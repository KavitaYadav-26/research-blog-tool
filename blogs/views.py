import json
import os
import re
import threading
import time
import uuid

import markdown
import nh3
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

OUTPUT_DIR = settings.BASE_DIR / "outputs"
MAX_TOPIC_LENGTH = 200
MAX_JOBS_KEPT = 20

_jobs = {}
_lock = threading.Lock()


def _error(message, status):
    return JsonResponse({"error": message}, status=status)


# ---------- Blog text -> safe HTML ----------

_META_LINE = re.compile(r"^\s*[-*#\s]*(title|meta description|url slug)\s*:\s*(.+?)\s*$", re.I)


def _split_meta(text):
    """Title / Meta description / URL slug lines at the top are shown separately."""
    meta = {}
    lines = text.splitlines()
    body_start = 0
    for i, line in enumerate(lines[:12]):
        m = _META_LINE.match(line)
        if m and m.group(1).lower() not in meta:
            meta[m.group(1).lower()] = m.group(2).strip()
            body_start = i + 1
        elif not line.strip() or line.strip() == "---":
            if meta:
                body_start = i + 1
        else:
            break
    return meta, "\n".join(lines[body_start:]).strip()


def _to_html(text):
    # The blog is built from web pages and model output, so it is never trusted:
    # nh3 removes scripts, event handlers and javascript: links.
    raw = markdown.markdown(text, extensions=["extra", "sane_lists"])
    return nh3.clean(raw).replace("<a ", '<a target="_blank" ')


def _blog_payload(text, file, item=None, mode=None):
    meta, body = _split_meta(text)
    return {
        "markdown": text,
        "html": _to_html(body),
        "meta": {
            "title": meta.get("title", ""),
            "description": meta.get("meta description", ""),
            "slug": meta.get("url slug", ""),
        },
        "file": file,
        "item": item,
        "mode": mode,
    }


# ---------- Generating (background job) ----------

def _run_job(job_id, topic, length):
    def finish(**fields):
        with _lock:
            _jobs[job_id].update(fields)

    def log(message):
        with _lock:
            _jobs[job_id]["steps"].append(message)

    try:
        import main  # imported here so a missing API key shows up as a job error
    except Exception as e:
        finish(status="error", error=f"Could not load the blog pipeline: {str(e)[:200]}")
        return

    try:
        result = main.generate_blog(topic, length, progress=log)
    except main.BlogError as e:
        finish(status="error", error=str(e))
    except Exception as e:
        finish(status="error", error=f"Something went wrong: {str(e)[:200]}")
    else:
        finish(status="done", result=result)


@ensure_csrf_cookie
def index(request):
    return render(request, "blogs/index.html")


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
    if not os.getenv("XKIRO_API_KEY"):
        return _error("XKIRO_API_KEY is missing. Add it to the .env file and restart the server.", 500)

    with _lock:
        if any(j["status"] == "running" for j in _jobs.values()):
            return _error("A blog is already being generated. Please wait for it to finish.", 409)
        job_id = uuid.uuid4().hex
        _jobs[job_id] = {"status": "running", "steps": [], "created": time.time()}
        for old in sorted(_jobs, key=lambda k: _jobs[k]["created"])[:-MAX_JOBS_KEPT]:
            del _jobs[old]

    threading.Thread(target=_run_job, args=(job_id, topic, length), daemon=True).start()
    return JsonResponse({"job_id": job_id})


@never_cache
@require_GET
def status(request, job_id):
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return _error("This job was not found. The server may have restarted. Please try again.", 404)
        snapshot = {**job, "steps": list(job["steps"])}

    payload = {"status": snapshot["status"], "steps": snapshot["steps"]}
    if snapshot["status"] == "error":
        payload["error"] = snapshot["error"]
    elif snapshot["status"] == "done":
        r = snapshot["result"]
        payload.update(_blog_payload(r["blog"], r["file"], item=r["item"], mode=r["mode"]))
    return JsonResponse(payload)


# ---------- Saved blogs (outputs/ folder) ----------

def _saved_files():
    if not OUTPUT_DIR.is_dir():
        return []
    files = [p for p in OUTPUT_DIR.iterdir() if p.is_file() and p.suffix == ".md"]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


@never_cache
@require_GET
def blogs(request):
    return JsonResponse({
        "blogs": [{"file": p.name, "modified": p.stat().st_mtime} for p in _saved_files()]
    })


@never_cache
@require_GET
def blog_detail(request, name):
    # Only names that really exist in outputs/ are served (no path tricks).
    match = next((p for p in _saved_files() if p.name == name), None)
    if match is None:
        return _error("Blog not found.", 404)
    return JsonResponse(_blog_payload(match.read_text(encoding="utf-8"), match.name))
