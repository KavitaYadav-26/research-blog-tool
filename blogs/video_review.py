"""Everything the page shows about the video comes from here (the page only draws this payload)."""
import logging
import threading
import traceback
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from .models import Blog, Video, VideoEvent
from . import review
from .pipeline import imagegen
from .pipeline import publish as publisher
from .video import assemble as vassemble
from .video import presenter as vpresenter
from .video import qa as vqa
from .video import script as vscript
from .video import voice as vvoice

logger = logging.getLogger(__name__)

MAX_NARRATION = 1200
STALE_MINUTES = 30
S = Video.Status
BUSY = (S.GENERATING, S.VOICING, S.BUILDING)
AFTER_SCRIPT = (S.SCRIPT_APPROVED, S.VIDEO_READY)


class VideoError(Exception):
    """A problem with the request, with a message that is safe to show."""


# ---------- Audit log: what happened to this video, kept in the database ----------

def _event(job, stage, level, message):
    """Write one line to the video's audit log. It must never break the video work."""
    try:
        VideoEvent.objects.create(job_id=getattr(job, "pk", job), stage=stage, level=level, message=str(message)[:4000])
    except Exception:
        logger.exception("Could not write the video audit log")  # this logger is skipped by the handler below


class _AuditHandler(logging.Handler):
    """While a background step runs, copy its warnings and errors (ffmpeg, lip-sync, scene fallbacks ...) into the audit log."""

    def __init__(self, job_id, stage):
        super().__init__(level=logging.WARNING)
        self.job_id, self.stage, self.thread, self._busy = job_id, stage, threading.get_ident(), False

    def emit(self, record):
        if self._busy or record.thread != self.thread or record.name == __name__:
            return
        self._busy = True
        try:
            message = record.getMessage()
            if record.exc_info and record.exc_info[0]:
                message += " | " + "".join(traceback.format_exception_only(record.exc_info[0], record.exc_info[1])).strip()
            _event(self.job_id, self.stage, "error" if record.levelno >= logging.ERROR else "warn", message[:1500])
        except Exception:
            pass
        finally:
            self._busy = False


@contextmanager
def _capture(job_id, stage):
    handler = _AuditHandler(job_id, stage)
    parent = logging.getLogger("blogs")
    parent.addHandler(handler)
    try:
        yield
    finally:
        parent.removeHandler(handler)


def _events(job):
    """The newest 200 audit lines, oldest first. (None if the table does not exist yet: run migrate.)"""
    try:
        rows = list(VideoEvent.objects.filter(job=job).order_by("-id")[:200])
    except Exception:
        logger.exception("Could not read the video audit log (did you run migrate?)")
        return None
    return [{"id": e.id, "time": e.created_at.timestamp(), "stage": e.stage, "level": e.level, "message": e.message} for e in reversed(rows)]


def _estimate(scenes):
    words = sum(len(s["narration"].split()) for s in scenes)
    return words, round(words / settings.VIDEO_WORDS_PER_SECOND)


def _scene_view(job, s, gender):
    audio = s.get("audio") or {}
    state = vassemble.voice_state(job, s, gender)
    return {
        "n": s["n"], "kind": s["kind"], "heading": s["heading"], "narration": s["narration"],
        "words": len(s["narration"].split()), "issues": s.get("issues", []),
        "image_url": reverse("image_file", args=[job.pk, s["image_slot"]]) if s.get("image_slot") else "",
        "voice_state": state,
        "audio_url": (reverse("video_audio", args=[job.pk, s["n"]]) + "?v=" + str(audio.get("digest", ""))[:8]) if state == "ready" else "",
        "seconds": audio.get("seconds") if state == "ready" else None,
    }


def _fix_stuck(video):
    """A background job that died with the server would show 'working' forever. Close it."""
    if video and video.status in BUSY and timezone.now() - video.updated_at > timedelta(minutes=STALE_MINUTES):
        if video.status == S.GENERATING:
            video.status, video.error = S.FAILED, "The script was interrupted (the server restarted). Press Write script."
        else:
            video.status, video.render = S.SCRIPT_APPROVED, {}
            video.error = "That step was interrupted (the server restarted). Press the button again."
        video.save(update_fields=["status", "error", "render", "updated_at"])
        _event(video.job_id, "system", "error", video.error)
    return video


def _presenter_info(job, gender="female"):
    mode, src, portrait = vpresenter.mode(), vpresenter.source(gender), vpresenter.current_portrait(gender)
    label = {"off": "No presenter", "cartoon": "Cartoon presenter", "photo": "Your own photo", "ai": "AI made presenter"}[src or mode]
    if src in ("photo", "ai"):
        label += f" ({gender})"
    if mode == "off":
        note = "The video has no presenter. Set VIDEO_AVATAR=ai in .env to add one."
    elif mode == "cartoon":
        note = "A simple cartoon whose mouth follows the voice."
    elif src == "photo":
        note = "Your photo (AVATAR_IMAGE in .env). Its mouth opens with the voice."
    elif portrait:
        note = "Drawn by AI, used in every video. Its mouth opens with the voice."
    else:
        note = "The AI draws the presenter the first time you build the video, or press New presenter."
    stamp = int(portrait.stat().st_mtime) if portrait else 0
    return {"mode": src or mode, "label": label, "note": note, "can_new": src == "ai",
            "url": (reverse("video_presenter", args=[job.pk]) + f"?v={stamp}") if portrait else ""}


def _actions(blog, video, voice_ready):
    published = blog.status == Blog.Status.PUBLISHED
    status = video.status if video else None
    busy = status in BUSY
    after = status in AFTER_SCRIPT
    if not published:
        gen = {"enabled": False, "label": "Write script", "hint": "Publish the blog first."}
    elif busy:
        gen = {"enabled": False, "label": "Working...", "hint": "Wait until it is finished."}
    else:
        gen = {"enabled": True, "hint": "",
               "label": "Write script again" if status in (S.SCRIPT_REVIEW, *AFTER_SCRIPT) else "Write script"}
    reviewing = status == S.SCRIPT_REVIEW
    if reviewing:
        approve_hint = ""
    elif after or status in (S.VOICING, S.BUILDING):
        approve_hint = "Script already approved."
    else:
        approve_hint = "Write the script first."
    wait = "Wait until it is finished."
    render = (video.render or {}) if video else {}
    built = status == S.VIDEO_READY and bool(render.get("file"))
    checked = bool(render.get("qa"))          # a video that was never quality-checked cannot be approved
    qa_ok = vqa.passed(render.get("qa", []))
    if not built:
        approve_v = {"enabled": False, "hint": "Build the video first."}
    elif not checked:
        approve_v = {"enabled": False, "hint": "This video has no quality check yet. Build the video again."}
    elif render.get("approved"):
        approve_v = {"enabled": False, "hint": "Video approved."}
    elif not qa_ok:
        approve_v = {"enabled": False, "hint": "Fix the failed checks first, then build the video again."}
    else:
        approve_v = {"enabled": True, "hint": ""}
    can_publish = bool(render.get("approved")) and checked
    publish_v = {"enabled": can_publish,
                 "label": "Publish video again" if render.get("published") else "Publish video",
                 "hint": "" if can_publish else (
                     "Approve the video first." if not render.get("approved")
                     else "Build the video again to run the quality check.")}
    return {
        "approve_video": approve_v, "publish_video": publish_v,
        "generate": gen,
        "approve_script": {"enabled": reviewing, "hint": approve_hint},
        "reopen": {"enabled": after, "hint": "" if after else "Nothing to reopen."},
        "make_voice": {"enabled": after, "label": "Make voice again" if voice_ready else "Make voice",
                       "hint": "" if after else (wait if busy else "Approve the script first.")},
        "build_video": {"enabled": after and voice_ready,
                        "label": "Build video again" if status == S.VIDEO_READY else "Build video",
                        "hint": "" if after and voice_ready else (wait if busy else (
                            "Make the voice first." if after else "Approve the script first."))},
    }


def build_payload(job, blog):
    events = _events(job)
    video = _fix_stuck(Video.objects.filter(job=job).first())
    scenes = (video.script or {}).get("scenes", []) if video else []
    gender = vvoice.clean_gender(video.voice_gender if video else None)
    views = [_scene_view(job, s, gender) for s in scenes]
    voice_ready = bool(views) and all(v["voice_state"] == "ready" for v in views)
    words, seconds = _estimate(scenes) if scenes else (0, 0)
    if voice_ready:
        seconds = round(sum(v["seconds"] for v in views))
    issues = sum(len(s.get("issues", [])) for s in scenes)
    render = (video.render or {}) if video else {}
    ready = bool(video) and video.status == S.VIDEO_READY and bool(render.get("file"))
    stamp = int(video.updated_at.timestamp()) if video else 0
    return {
        "available": blog.status == Blog.Status.PUBLISHED,
        "status": video.status if video else "none",
        "status_label": S(video.status).label if video else "No video yet",
        "error": video.error if video else "",
        "progress": render.get("progress", "") if video and video.status == S.BUILDING else "",
        "scenes": views,
        "totals": {"scenes": len(scenes), "words": words, "seconds": seconds, "seconds_is_real": voice_ready, "issues": issues},
        "claim_check": ("" if not scenes else "Every scene matches the verified facts." if not issues
                        else f"{issues} sentence(s) use a number or name that the facts do not contain. Edit them or approve knowingly."),
        "voice": {"ready": voice_ready, "name": vvoice.voice_name(gender, job.language), "gender": gender,
                  "options": [{"value": g, "label": g.capitalize(), "name": n} for g, n in vvoice.voices_for(job.language).items()],
                  "can_change": bool(video) and video.status in (S.SCRIPT_REVIEW, *AFTER_SCRIPT),
                  "missing": sum(1 for v in views if v["voice_state"] != "ready")},
        "video": ({"url": reverse("video_file", args=[job.pk]) + f"?v={stamp}",
                   "download_url": reverse("video_file", args=[job.pk]) + "?download=1",
                   "thumb_url": reverse("video_thumb", args=[job.pk]) + f"?v={stamp}",
                   "qa": render.get("qa", []), "qa_ok": vqa.passed(render.get("qa", [])),
                   "approved": bool(render.get("approved")), "published": bool(render.get("published")),
                   "package_url": reverse("package", args=[job.pk]) if render.get("published") else "",
                   "page_url": reverse("published_page", args=[job.pk]) if render.get("published") else "",
                   "folder": str(publisher.package_dir(blog)) if render.get("published") else "",
                   "seconds": render.get("seconds"), "presenter": render.get("presenter", ""), "megabytes": round(render.get("bytes", 0) / 1_000_000, 1)} if ready else None),
        "presenter": _presenter_info(job, gender),
        "actions": _actions(blog, video, voice_ready),
        "events": events or [],
        "events_ready": events is not None,
    }


def _run_generation(job_id):
    from .models import BlogJob
    try:
        job = BlogJob.objects.get(pk=job_id)
        _event(job_id, "script", "info", "Script writing started.")
        try:
            with _capture(job_id, "script"):
                scenes = vscript.build_scenes(job)
        except Exception as e:  # shown to the person, not a crash
            logger.exception("Job %s: script failed", job_id)
            _event(job_id, "script", "error", f"Script failed: {e}")
            Video.objects.filter(job_id=job_id).update(status=S.FAILED, error=str(e)[:500])
            return
        issues = sum(len(s.get("issues", [])) for s in scenes)
        _event(job_id, "script", "ok", f"Script written: {len(scenes)} scenes.")
        _event(job_id, "claim", "ok" if not issues else "warn",
               "Claim check: every scene matches the verified facts." if not issues
               else f"Claim check: {issues} sentence(s) use a number or name that the facts do not contain.")
        Video.objects.filter(job_id=job_id).update(status=S.SCRIPT_REVIEW, error="", script={"scenes": scenes}, render={})
    finally:
        connection.close()


def start_generation(job):
    """Mark the video as being written and do the work in a background thread."""
    Video.objects.update_or_create(
        job=job, defaults={"status": S.GENERATING, "error": "", "script": {}, "render": {}})
    threading.Thread(target=_run_generation, args=(job.pk,), daemon=True).start()


def _run_voice(job_id):
    from .models import BlogJob
    try:
        job = BlogJob.objects.get(pk=job_id)
        _event(job_id, "voice", "info", "Voice generation started.")
        try:
            with _capture(job_id, "voice"):
                vvoice.make_voice(job, allow_unapproved=True)  # the page already checked the approval
        except Exception as e:  # shown to the person; the script stays approved
            logger.exception("Job %s: voice failed", job_id)
            _event(job_id, "voice", "error", f"Voice failed: {e}")
            Video.objects.filter(job_id=job_id).update(status=S.SCRIPT_APPROVED, error=str(e)[:300])
            return
        _event(job_id, "voice", "ok", "Voice generation finished.")
        Video.objects.filter(job_id=job_id).update(status=S.SCRIPT_APPROVED, error="")
    finally:
        connection.close()


def _run_build(job_id):
    from .models import BlogJob
    try:
        job = BlogJob.objects.get(pk=job_id)
        video = Video.objects.get(job=job)

        last = {"text": None}

        def progress(text):
            Video.objects.filter(job_id=job_id).update(render={"progress": text})
            if text != last["text"]:
                last["text"] = text
                _event(job_id, "assembly", "info", text)

        _event(job_id, "assembly", "info", "Build started.")
        try:
            with _capture(job_id, "assembly"):
                result = vassemble.build(job, video.script.get("scenes", []), progress=progress)
        except Exception as e:  # shown to the person
            logger.exception("Job %s: video build failed", job_id)
            _event(job_id, "assembly", "error", f"Build failed: {e}")
            Video.objects.filter(job_id=job_id).update(status=S.SCRIPT_APPROVED, error=str(e)[:400], render={})
            return
        try:
            with _capture(job_id, "qa"):
                result["qa"] = vqa.check(job, video.script.get("scenes", []), result)
        except Exception as e:  # a broken check must not hide a good video
            logger.exception("Job %s: video check failed", job_id)
            _event(job_id, "qa", "error", f"The quality check itself failed: {e}")
            result["qa"] = [{"name": "Video check", "ok": False, "blocking": True, "note": "The check itself failed: " + str(e)[:150]}]
        _event(job_id, "assembly", "ok",
               f"Video built: {result.get('seconds')} s, {round(result.get('bytes', 0) / 1_000_000, 1)} MB, presenter: {result.get('presenter', '') or 'none'}.")
        checks = result.get("qa", [])
        bad = [c for c in checks if not c.get("ok")]
        for c in bad:
            _event(job_id, "qa", "error" if c.get("blocking") else "warn", f"{c.get('name')}: {c.get('note')}")
        _event(job_id, "qa", "ok" if not bad else ("error" if any(c.get("blocking") for c in bad) else "warn"),
               f"Quality check: {len(checks)} checks, {len(bad)} not OK.")
        Video.objects.filter(job_id=job_id).update(status=S.VIDEO_READY, error="", render=result)
    finally:
        connection.close()


def apply_action(job, blog, data):
    action = str(data.get("action", ""))
    if action not in ("generate", "save_scene", "approve_script", "reopen", "make_voice", "build_video", "new_presenter", "approve_video", "publish_video", "set_voice"):
        raise VideoError("Unknown action.")
    if blog.status != Blog.Status.PUBLISHED:
        raise VideoError("Publish the blog before making the video.")
    video = _fix_stuck(Video.objects.filter(job=job).first())
    status = video.status if video else None

    if action == "generate":
        if status in BUSY:
            raise VideoError("Something is already being made. Wait until it is finished.")
        start_generation(job)
        return "Writing the script. This takes a minute."

    if status in (None, S.GENERATING, S.FAILED):
        raise VideoError("There is no finished script yet.")
    if status in BUSY:
        raise VideoError("Something is being made. Wait until it is finished.")

    if action == "set_voice":
        gender = str(data.get("gender", "")).strip().lower()
        if gender not in vvoice.GENDERS:
            raise VideoError("Choose Female or Male.")
        if gender == vvoice.clean_gender(video.voice_gender):
            return f"The {gender} voice is already selected."
        video.voice_gender = gender
        fields = ["voice_gender", "updated_at"]
        if status == S.VIDEO_READY:                  # the built video has the old voice and the old presenter
            video.status, video.render = S.SCRIPT_APPROVED, {}
            fields += ["status", "render"]
        video.save(update_fields=fields)
        _event(job, "settings", "info", f"Voice changed to {gender}." + (" The built video has to be built again." if status == S.VIDEO_READY else ""))
        if status == S.SCRIPT_REVIEW:
            return f"{gender.capitalize()} voice selected. It is used after you approve the script and press Make voice."
        return f"{gender.capitalize()} voice selected. Press Make voice again, then Build video."

    if action == "new_presenter":
        gender = vvoice.clean_gender(video.voice_gender)
        if vpresenter.source(gender) != "ai":
            raise VideoError("The presenter is not AI made, so there is nothing to redraw.")
        try:
            vpresenter.draw_new_portrait(gender)    # the old picture stays if this fails
        except Exception as e:
            _event(job, "settings", "error", "Could not draw a presenter: " + str(e)[:500])
            raise VideoError("Could not draw a presenter: " + review._friendly_error(str(e))) from e
        if status == S.VIDEO_READY:                  # the built video shows the old face
            video.status, video.render = S.SCRIPT_APPROVED, {}
            video.save(update_fields=["status", "render", "updated_at"])
        _event(job, "settings", "info", "A new presenter was drawn." + (" The built video has to be built again." if status == S.VIDEO_READY else ""))
        return "A new presenter was drawn. Build the video again to use it."

    if action in ("approve_video", "publish_video"):
        render = dict(video.render or {})
        if status != S.VIDEO_READY or not render.get("file"):
            raise VideoError("Build the video first.")
        if not render.get("qa"):
            raise VideoError("This video has no quality check yet. Build the video again.")
        if action == "approve_video":
            if render.get("approved"):
                raise VideoError("The video is already approved.")
            if not vqa.passed(render.get("qa", [])):
                raise VideoError("Some checks failed. Build the video again after fixing them.")
            render["approved"] = True
            video.render = render
            video.save(update_fields=["render", "updated_at"])
            _event(job, "final", "ok", "Video approved.")
            return "Video approved. You can publish it now."
        if not render.get("approved"):
            raise VideoError("Approve the video first.")
        render["published"] = True
        video.render = render
        video.save(update_fields=["render", "updated_at"])
        try:
            result = publisher.build_package(job, blog)
        except Exception as e:
            render["published"] = False
            video.render = render
            video.save(update_fields=["render", "updated_at"])
            _event(job, "publish", "error", "Could not publish the video: " + str(e)[:1000])
            raise VideoError("Could not publish the video: " + str(e)[:200]) from e
        note = (" Notes: " + " ".join(result["warnings"])) if result["warnings"] else ""
        if not result.get("video"):
            render["published"] = False
            video.render = render
            video.save(update_fields=["render", "updated_at"])
            _event(job, "publish", "error", "The video could not be added to the package." + note)
            raise VideoError("The video could not be added to the package." + note)
        _event(job, "publish", "ok", "Video published with its thumbnail, subtitles and SEO data." + note)
        return "Video published with its thumbnail, subtitles and SEO data. Download the package from the blog above." + note

    if action == "make_voice":
        if status not in AFTER_SCRIPT:
            raise VideoError("Approve the script first.")
        video.status, video.error, video.render = S.VOICING, "", {}
        video.save(update_fields=["status", "error", "render", "updated_at"])
        threading.Thread(target=_run_voice, args=(job.pk,), daemon=True).start()
        return "Making the voice. This takes about a minute."

    if action == "build_video":
        if status not in AFTER_SCRIPT:
            raise VideoError("Approve the script first.")
        if not build_payload(job, blog)["voice"]["ready"]:
            raise VideoError("Make the voice first (it must match the script text).")
        video.status, video.error, video.render = S.BUILDING, "", {"progress": "Starting"}
        video.save(update_fields=["status", "error", "render", "updated_at"])
        threading.Thread(target=_run_build, args=(job.pk,), daemon=True).start()
        return "Building the video. This takes a minute or two."

    if action == "save_scene":
        try:
            n = int(data.get("n"))
        except (TypeError, ValueError):
            raise VideoError("Which scene?")
        text = vscript.clean(str(data.get("narration", "")))
        if not text:
            raise VideoError("The narration cannot be empty.")
        if len(text) > MAX_NARRATION:
            raise VideoError(f"The narration is too long (max {MAX_NARRATION} characters).")
        scenes = video.script.get("scenes", [])
        scene = next((s for s in scenes if s["n"] == n), None)
        if scene is None:
            raise VideoError("No such scene.")
        scene["narration"] = text
        vscript.recheck(job, scene)
        video.script = {"scenes": scenes}
        video.render = {}                    # a built video no longer matches the words
        video.status = S.SCRIPT_REVIEW       # an edit needs approval again
        video.save()
        _event(job, "script", "info", f"Scene {n} edited. " + ("Claim check passed." if not scene["issues"] else f"Claim check: {len(scene['issues'])} sentence(s) still do not match the facts."))
        return "Scene saved and checked again." if not scene["issues"] else "Scene saved. Some sentences still do not match the facts."

    if action == "approve_script":
        if status != S.SCRIPT_REVIEW:
            raise VideoError("The script is already approved." if status in AFTER_SCRIPT else "Nothing to approve.")
        video.status = S.SCRIPT_APPROVED
        video.save(update_fields=["status", "updated_at"])
        _event(job, "approve", "ok", "Script approved.")
        return "Script approved."

    # reopen
    if status not in AFTER_SCRIPT:
        raise VideoError("The script is not approved.")
    video.status, video.render = S.SCRIPT_REVIEW, {}
    video.save(update_fields=["status", "render", "updated_at"])
    _event(job, "approve", "info", "Script reopened for changes.")
    return "Script reopened for changes."