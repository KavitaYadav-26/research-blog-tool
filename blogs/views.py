import json
from datetime import timedelta
from threading import Lock

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from . import review
from .models import Blog, BlogJob
from .pipeline import publish as publisher
from .pipeline.runner import start_job
from .pipeline.stages import STAGES
from .pipeline.stages import images as img

MAX_TOPIC_LENGTH = 200
STALE_AFTER = timedelta(minutes=60)  # a job untouched this long is treated as dead (server restarted)

_start_lock = Lock()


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
    return render(request, "blogs/index.html", {"dev_mode": settings.DEBUG})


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
        job = BlogJob.objects.create(topic=topic, length=length)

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
