"""Everything the review part of the page needs, decided on the server.

build_payload() gives the page one JSON object: the blog, its preview, the fact-check
report, the pictures, and which buttons are allowed (with the reason when they are not).
apply_action() is the only place that changes a blog's status, so the page, the
manage.py commands and any future client follow the same rules.
"""
import html as html_lib

import markdown
import nh3
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from .models import Blog, ImageAsset
from .pipeline import publish as publisher
from .pipeline.export import blog_markdown, filename_for
from .pipeline.stages import images as img
from .pipeline.utils import PipelineError


class ReviewError(Exception):
    """An action that is not allowed. The message is safe to show on the page."""


# ---------- preview ----------

def _preview_html(blog, items):
    """Blog text as safe HTML with the pictures placed in it (top picture first)."""
    body = nh3.clean(markdown.markdown(blog.content, extensions=["extra", "sane_lists"]))
    body = body.replace("<a ", '<a target="_blank" ')

    def figure(item, cls):
        src = reverse("image_file", args=[blog.job_id, item["slot"]]) + f"?v={item['version']}"
        return (f'<figure class="{cls}"><img src="{html_lib.escape(src, quote=True)}" '
                f'alt="{html_lib.escape(item["alt"], quote=True)}" loading="lazy">'
                f'<figcaption>AI-generated illustration</figcaption></figure>')

    ready = [i for i in items if i["status"] == "ok"]
    for item in ready:
        if item["section"] == "hero":
            continue
        marker = f"<h2>{html_lib.escape(item['section'], quote=False)}</h2>"
        if marker in body:
            body = body.replace(marker, marker + figure(item, "section-image"), 1)
    hero = next((i for i in ready if i["section"] == "hero"), None)
    return (figure(hero, "hero") if hero else "") + body


# ---------- pieces of the payload ----------

def _report(job):
    stage = job.stages.filter(stage_name="fact_check", status="done").first()
    if not stage:
        return None
    r = stage.output or {}
    flagged, overlaps = [], []
    for s in r.get("sections", []):
        for f in s.get("flagged_sentences", []):
            bits = []
            if f.get("numbers"):
                bits.append("numbers not in the facts: " + ", ".join(f["numbers"]))
            if f.get("names"):
                bits.append("names not in the facts: " + ", ".join(f["names"]))
            flagged.append({"heading": s["heading"], "sentence": f["sentence"], "detail": "; ".join(bits)})
        for p in s.get("overlapping_paragraphs", []):
            overlaps.append({"heading": s["heading"], "percent": p["overlap_percent"], "paragraph": p["paragraph"]})
    style = r.get("style") or {}
    return {
        "verdict": r.get("verdict", ""),
        "verdict_label": "Looks clean" if r.get("verdict") == "pass" else "Needs your attention",
        "plagiarism_percent": r.get("plagiarism_percent"),
        "sources_checked": r.get("sources_checked"),
        "issues_total": r.get("issues_total"),
        "claim_issues": [f"{c['section']}: claim {c['claim_id']} {c['problem']}" for c in r.get("claim_issues", [])],
        "flagged": flagged,
        "overlaps": overlaps,
        "style": [f"'{w}' used {n} times" for w, n in (style.get("banned_words") or {}).items()]
                 + [f"'{p['phrase']}' repeated {p['count']} times" for p in (style.get("repeated_phrases") or [])],
        "note": "This checks only the pages the tool read, not the whole web.",
    }


def _friendly_error(text):
    """Short, readable reason for a failed picture (the raw service reply is a long JSON blob)."""
    low = (text or "").lower()
    if "free_limit" in low or "retry after" in low or "http 429" in low or "http 402" in low:
        return "The free image service allows only about one picture a minute. Wait a minute, then press Regenerate."
    if "could not reach" in low:
        return "Could not reach the image service. Check the internet connection and press Regenerate."
    return (text or "Unknown error")[:160]


def _images(job):
    _, items = img.load(job)
    approved = set(ImageAsset.objects.filter(job=job, approved=True).values_list("pk", flat=True))
    return items, [{
        "slot": i["slot"],
        "label": "Top picture" if i["section"] == "hero" else f"For section: {i['section']}",
        "alt": i["alt"], "prompt": i["prompt"], "status": i["status"], "error": _friendly_error(i.get("error", "")),
        "version": i["version"],
        "url": reverse("image_file", args=[job.pk, i["slot"]]) + f"?v={i['version']}" if i["status"] == "ok" else "",
        "approved": i.get("image_id") in approved,
    } for i in items]


def _actions(blog, items):
    failed = sum(1 for i in items if i["status"] != "ok")
    status = blog.status
    approve_hint = ""
    if status in (Blog.Status.APPROVED, Blog.Status.PUBLISHED):
        approve_hint = "Already approved."
    elif failed:
        approve_hint = f"{failed} picture(s) failed. Regenerate or remove them first."
    return {
        "approve": {"enabled": not approve_hint, "hint": approve_hint},
        "send_back": {"enabled": status != Blog.Status.DRAFT,
                      "hint": "" if status != Blog.Status.DRAFT else "Already sent back."},
        "publish": {"enabled": status in (Blog.Status.APPROVED, Blog.Status.PUBLISHED),
                    "label": "Publish again" if status == Blog.Status.PUBLISHED else "Publish",
                    "hint": "" if status in (Blog.Status.APPROVED, Blog.Status.PUBLISHED) else "Approve the blog first."},
    }


def build_payload(job, blog):
    topic_stage = job.stages.filter(stage_name="topic", status="done").first()
    topic = (topic_stage.output if topic_stage else {}) or {}
    items, pictures = _images(job)
    package_ready = blog.status == Blog.Status.PUBLISHED and (publisher.package_dir(blog) / "index.html").exists()
    return {
        "id": job.pk,
        "status": "done",
        "item": topic.get("subject") or blog.title,
        "mode": topic.get("mode"),
        "file": filename_for(blog),
        "markdown": blog_markdown(blog),
        "html": _preview_html(blog, items),
        "meta": {"title": blog.title, "description": blog.meta_description, "slug": blog.slug},
        "content": blog.content,
        "blog_status": blog.status,
        "blog_status_label": Blog.Status(blog.status).label,
        "published_at": blog.published_at.isoformat() if blog.published_at else None,
        "report": _report(job),
        "images": pictures,
        "actions": _actions(blog, items),
        "package_url": reverse("package", args=[job.pk]) if package_ready else "",
    }


# ---------- actions ----------

def _back_to_review(blog):
    """Anything changed after approval has to be approved again."""
    if blog.status in (Blog.Status.APPROVED, Blog.Status.PUBLISHED):
        blog.status = Blog.Status.REVIEW
        blog.save(update_fields=["status", "updated_at"])


def _int(value, what):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ReviewError(f"Missing or wrong {what}.") from None


def apply_action(job, blog, data):
    """Do one action from the page. Returns a short message; raises ReviewError if not allowed."""
    action = str(data.get("action", ""))

    if action == "regenerate":
        slot = _int(data.get("slot"), "picture")
        try:
            ok, item = img.regenerate(job, slot, data.get("prompt"))
        except PipelineError as e:
            raise ReviewError(str(e)) from None
        _back_to_review(blog)
        return f"Picture {slot} was made again." if ok else f"Picture {slot} failed: {item['error']}"

    if action == "remove":
        slot = _int(data.get("slot"), "picture")
        if not img.remove(job, slot):
            raise ReviewError("That picture was already gone.")
        _back_to_review(blog)
        return f"Picture {slot} removed."

    if action == "save":
        title, content = str(data.get("title", "")).strip(), str(data.get("content", "")).strip()
        if not title:
            raise ReviewError("The title cannot be empty.")
        if not content:
            raise ReviewError("The blog text cannot be empty.")
        blog.title = title[:200]
        blog.meta_description = str(data.get("meta_description", "")).strip()[:300]
        blog.slug = slugify(str(data.get("slug", "")))[:200] or slugify(title)[:80]
        blog.content = content
        blog.save(update_fields=["title", "meta_description", "slug", "content", "updated_at"])
        _back_to_review(blog)
        return "Saved. Approve it again when you are happy."

    if action == "approve":
        if blog.status in (Blog.Status.APPROVED, Blog.Status.PUBLISHED):
            raise ReviewError("This blog is already approved.")
        items, _ = _images(job)
        if any(i["status"] != "ok" for i in items):
            raise ReviewError("Regenerate or remove the failed pictures first.")
        blog.status = Blog.Status.APPROVED
        blog.save(update_fields=["status", "updated_at"])
        img.approve_all(job)
        return "Approved. You can publish it now."

    if action == "send_back":
        if blog.status == Blog.Status.DRAFT:
            raise ReviewError("This blog is already sent back.")
        blog.status = Blog.Status.DRAFT
        blog.save(update_fields=["status", "updated_at"])
        return "Sent back to draft. Edit it, then approve."

    if action == "publish":
        if blog.status not in (Blog.Status.APPROVED, Blog.Status.PUBLISHED):
            raise ReviewError("Approve the blog before publishing it.")
        if not blog.meta_description.strip():
            raise ReviewError("Add a meta description first (the text search engines show).")
        first_time = blog.published_at is None
        if first_time:
            blog.published_at = timezone.now()  # used for the page's datePublished
        try:
            result = publisher.build_package(job, blog)
        except OSError as e:
            raise ReviewError(f"Could not write the package files: {e}") from None
        # Only after the files exist does the blog count as published.
        blog.status = Blog.Status.PUBLISHED
        blog.save(update_fields=["status", "published_at", "updated_at"])
        extra = (" Notes: " + " ".join(result["warnings"])) if result["warnings"] else ""
        return f"Published with {result['pictures']} picture(s). Download the package below." + extra

    raise ReviewError("Unknown action.")
