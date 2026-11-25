import json
from datetime import timedelta
from threading import Lock

from django.conf import settings
import mimetypes
import re

from django.http import FileResponse, Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from . import review, video_review
from .models import Blog, BlogJob
from .pipeline import languages
from .pipeline import publish as publisher
from .pipeline.runner import start_job
from .pipeline.stages import STAGES
from .pipeline.stages import images as img

MAX_TOPIC_LENGTH = 200
STALE_AFTER = timedelta(minutes=60)  # a job untouched this long is treated as dead (server restarted)

_start_lock = Lock()


def _ranged(request, path, content_type=None, as_attachment=False, filename=None):
    """Send a file so the browser can jump forward and back (HTTP Range). Django's FileResponse alone cannot do this."""
    content_type = content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    size = path.stat().st_size
    m = re.match(r"bytes=(\d*)-(\d*)$", request.headers.get("Range", "").strip())
    if not m or (not m[1] and not m[2]) or as_attachment:
        response = FileResponse(open(path, "rb"), content_type=content_type, as_attachment=as_attachment, filename=filename)
        response["Accept-Ranges"] = "bytes"
        return response
    if m[1]:
        start = int(m[1])
        end = int(m[2]) if m[2] else size - 1
    else:                                       # "bytes=-500" means the last 500 bytes
        start, end = max(0, size - int(m[2])), size - 1
    end = min(end, size - 1)
    if start > end or start >= size:
        response = HttpResponse(status=416)
        response["Content-Range"] = f"bytes */{size}"
        return response

    def chunks(left=end - start + 1):
        with open(path, "rb") as f:
            f.seek(start)
            while left > 0:
                data = f.read(min(1024 * 256, left))
                if not data:
                    break
                left -= len(data)
                yield data

    response = StreamingHttpResponse(chunks(), status=206, content_type=content_type)
    response["Content-Range"] = f"bytes {start}-{end}/{size}"
    response["Content-Length"] = str(end - start + 1)
    response["Accept-Ranges"] = "bytes"
    return response


def _error(message, status):
    return JsonResponse({"error": message}, status=status)


def _steps(job):
    """Finished stages, then the stage that is running now. Shown as the progress list."""
    states = {s.stage_name: s.status for s in job.stages.all()}
    steps = []
    for name, label, _func in STAGES:
        if states.get(name) == "done" or (name == job.current_stage and job.status == BlogJob.Status.RUNNING):
            steps.append(label)
    return steps or ["Starting"]


def _blog_or_none(job_id):
    blog = Blog.objects.select_related("job").filter(job_id=job_id).first()
    return blog


# ---------- The page ----------

@ensure_csrf_cookie
def index(request):
    return render(request, "blogs/index.html", {"dev_mode": settings.DEBUG, "languages": languages.choices()})


# ---------- Generating (background job, saved in the database) ----------

@require_POST
def start(request):
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return _error("Invalid request.", 400)
    if not isinstance(data, dict):
        return _error("Invalid request.", 400)

    topic = str(data.get("topic", "")).strip()
    length = data.get("length", "short")
    typed = data.get("language") or settings.DEFAULT_LANGUAGE
    if not languages.valid_input(typed):
        return _error("Please type a language name (letters only, up to 40 characters).", 400)
    language = languages.resolve(typed)
    if not topic:
        return _error("Please enter a topic.", 400)
    if len(topic) > MAX_TOPIC_LENGTH:
        return _error(f"Topic is too long (max {MAX_TOPIC_LENGTH} characters).", 400)
    if length not in ("short", "long"):
        return _error("Length must be short or long.", 400)
    if not settings.XKIRO_API_KEY:
        return _error("XKIRO_API_KEY is missing. Add it to the .env file and restart the server.", 500)

    with _start_lock:
        busy = BlogJob.objects.filter(
            status__in=[BlogJob.Status.PENDING, BlogJob.Status.RUNNING],
            updated_at__gte=timezone.now() - STALE_AFTER,
        ).exists()
        if busy:
            return _error("A blog is already being generated. Please wait for it to finish.", 409)
        job = BlogJob.objects.create(topic=topic, length=length, language=language)

    start_job(job.pk)
    return JsonResponse({"job_id": job.pk})


@never_cache
@require_GET
def status(request, job_id):
    job = BlogJob.objects.filter(pk=job_id).first()
    if job is None:
        return _error("This job was not found. Please try again.", 404)

    if job.status == BlogJob.Status.FAILED:
        return JsonResponse({"status": "error", "steps": _steps(job), "error": job.error[:300] or "The job failed."})

    if job.status == BlogJob.Status.DONE:
        blog = _blog_or_none(job.pk)
        if not blog:
            return JsonResponse({"status": "error", "steps": _steps(job), "error": "The job finished but no blog was saved."})
        return JsonResponse({**review.build_payload(job, blog), "steps": _steps(job)})

    return JsonResponse({"status": "running", "steps": _steps(job)})


# ---------- Saved blogs and review (all data comes from here) ----------

@never_cache
@require_GET
def blogs(request):
    rows = Blog.objects.select_related("job").order_by("-updated_at")[:50]
    return JsonResponse({"blogs": [
        {"id": b.job_id, "title": b.title or b.job.topic, "status": b.status,
         "status_label": Blog.Status(b.status).label, "modified": b.updated_at.timestamp()}
        for b in rows
    ]})


@never_cache
@require_GET
def blog_detail(request, job_id):
    blog = _blog_or_none(job_id)
    if blog is None:
        return _error("Blog not found.", 404)
    return JsonResponse(review.build_payload(blog.job, blog))


@require_POST
def blog_action(request, job_id):
    blog = _blog_or_none(job_id)
    if blog is None:
        return _error("Blog not found.", 404)
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return _error("Invalid request.", 400)
    if not isinstance(data, dict):
        return _error("Invalid request.", 400)
    try:
        message = review.apply_action(blog.job, blog, data)
    except review.ReviewError as e:
        return _error(str(e), 400)
    blog.refresh_from_db()
    return JsonResponse({"message": message, "blog": review.build_payload(blog.job, blog)})


@never_cache
@require_GET
def image_file(request, job_id, slot):
    job = BlogJob.objects.filter(pk=job_id).first()
    if job is None:
        raise Http404("No such picture.")
    _, items = img.load(job)
    item = next((i for i in items if i["slot"] == slot and i.get("file")), None)
    path = (img.image_dir(job) / item["file"]) if item else None
    if not path or not path.exists():
        raise Http404("No such picture.")
    ext = path.suffix.lower().lstrip(".")
    ctype = {"png": "image/png", "webp": "image/webp"}.get(ext, "image/jpeg")
    return FileResponse(open(path, "rb"), content_type=ctype)


@never_cache
@require_GET
def package(request, job_id):
    blog = _blog_or_none(job_id)
    if blog is None or blog.status != Blog.Status.PUBLISHED:
        raise Http404("This blog is not published yet.")
    data = publisher.package_zip(blog)
    if data is None:
        raise Http404("The package files are missing. Press Publish again.")
    response = HttpResponse(data, content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{blog.slug or "blog"}.zip"'
    return response


@never_cache
@require_GET
def published_file(request, job_id, rest=""):
    """The published blog page (with its video) opened from this tool, so you can see exactly what was packaged."""
    blog = _blog_or_none(job_id)
    if blog is None or blog.status != Blog.Status.PUBLISHED:
        raise Http404("This blog is not published yet.")
    root = publisher.package_dir(blog).resolve()
    path = (root / (rest or "index.html")).resolve()
    if root not in path.parents or not path.is_file():      # nothing outside the package folder can be reached
        raise Http404("No such file.")
    return _ranged(request, path)


# ---------- Video (Phase 2) ----------

@never_cache
@require_GET
def video(request, job_id):
    blog = _blog_or_none(job_id)
    if blog is None:
        return _error("Blog not found.", 404)
    return JsonResponse(video_review.build_payload(blog.job, blog))


@require_POST
def video_action(request, job_id):
    blog = _blog_or_none(job_id)
    if blog is None:
        return _error("Blog not found.", 404)
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return _error("Invalid request.", 400)
    if not isinstance(data, dict):
        return _error("Invalid request.", 400)
    try:
        message = video_review.apply_action(blog.job, blog, data)
    except video_review.VideoError as e:
        return _error(str(e), 400)
    return JsonResponse({"message": message, "video": video_review.build_payload(blog.job, blog)})


@never_cache
@require_GET
def video_audio(request, job_id, n):
    from .models import Video
    from .video import voice as vvoice
    video = Video.objects.filter(job_id=job_id).first()
    scene = next((s for s in (video.script or {}).get("scenes", []) if s["n"] == n), None) if video else None
    audio = (scene or {}).get("audio") or {}
    path = vvoice.voice_dir(video.job) / audio["file"] if audio.get("file") else None
    if not path or not path.exists():
        raise Http404("No such audio.")
    return _ranged(request, path, "audio/mpeg")


@never_cache
@require_GET
def video_file(request, job_id):
    from .models import Video
    from .video import assemble
    video = Video.objects.filter(job_id=job_id, status=Video.Status.VIDEO_READY).first()
    path = assemble.video_path(video.job, (video.render or {}).get("file")) if video else None
    if not path or not path.exists():
        raise Http404("The video is not built yet.")
    name = (video.job.blog.slug or "video") + ".mp4"
    return _ranged(request, path, "video/mp4", as_attachment=bool(request.GET.get("download")), filename=name)


@never_cache
@require_GET
def video_thumb(request, job_id):
    from .models import Video
    from .video import assemble, thumbnail
    video = Video.objects.filter(job_id=job_id, status=Video.Status.VIDEO_READY).first()
    if not video:
        raise Http404("The video is not built yet.")
    path = assemble.video_dir(video.job) / f"thumb-{video.job.blog.pk}.jpg"
    try:
        thumbnail.make(video.job, video.job.blog.title, path)
    except Exception as e:
        raise Http404("No thumbnail: " + str(e)) from e
    return FileResponse(open(path, "rb"), content_type="image/jpeg")


@never_cache
@require_GET
def video_presenter(request, job_id):
    import mimetypes
    from .video import presenter as vpresenter
    from .video import voice as vvoice
    from .models import BlogJob
    job = BlogJob.objects.filter(pk=job_id).first()
    path = vpresenter.current_portrait(vvoice.gender_of(job) if job else "female")
    if not path:
        raise Http404("The presenter has not been drawn yet.")
    return FileResponse(open(path, "rb"), content_type=mimetypes.guess_type(str(path))[0] or "image/jpeg")