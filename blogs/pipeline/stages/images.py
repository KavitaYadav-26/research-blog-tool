"""Create AI illustrations that match the blog's actual content.

One LLM call reads the finished blog and plans the pictures (what to draw for which section).
Then each picture is generated with a free image service. Nothing is copied from the internet.
Every picture is saved to generated_images/<job id>/ and recorded in the ImageAsset ledger.
A human previews, regenerates or removes pictures on the review page: /review/<job id>/
The helper functions below are also used by that page and by manage.py review_job.
"""
import logging
import re

from django.conf import settings

from blogs.models import Blog, ImageAsset, StageOutput
from blogs.pipeline import imagegen, prompts
from blogs.pipeline.stages.fact_check import _split_parts
from blogs.pipeline.utils import PipelineError, ask_json

logger = logging.getLogger(__name__)

from blogs.pipeline import languages  # noqa: E402

STAGE = "images"
# Used to make a regenerated picture different from the one before it.
VARIATIONS = ["", "from a different angle", "wide composition", "at golden hour",
              "at dusk with warm lamp light", "seen from far away"]


def image_dir(job):
    return settings.BASE_DIR / "generated_images" / str(job.pk)


def final_prompt(base, version):
    extra = VARIATIONS[(version - 1) % len(VARIATIONS)]
    return f"{base.strip().rstrip('.')}{', ' + extra if extra else ''}. {prompts.IMAGE_STYLE}"


# ---------- stored state (one JSON list on the stage row) ----------

def load(job):
    row = StageOutput.objects.filter(job=job, stage_name=STAGE).first()
    items = (row.output or {}).get("images", []) if row else []
    return row, items


def save(row, items):
    row.output = {**(row.output or {}), "images": items}
    row.save()


def _find(items, slot):
    return next((i for i in items if i["slot"] == slot), None)


# ---------- one picture ----------

def generate_slot(job, item):
    """Make (or remake) the picture for one slot. Records success or the error on `item`."""
    item["version"] = item.get("version", 0) + 1
    try:
        data, ext, label = imagegen.generate(final_prompt(item["prompt"], item["version"]))
    except imagegen.ImageGenError as e:
        item["status"], item["error"] = "failed", str(e)[:300]
        logger.warning("Job %s slot %s: %s", job.pk, item["slot"], e)
        return False

    folder = image_dir(job)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{item['slot']}-v{item['version']}.{ext}"
    (folder / name).write_bytes(data)
    old = item.get("file")
    if old and old != name:
        (folder / old).unlink(missing_ok=True)

    fields = {
        "image_url": f"generated_images/{job.pk}/{name}", "source_page": "",
        "author": f"AI-generated ({label})", "license": "AI-generated illustration",
        "caption": item["alt"][:300], "approved": False,
    }
    asset = ImageAsset.objects.filter(pk=item.get("image_id")).first() if item.get("image_id") else None
    if asset:
        for k, v in fields.items():
            setattr(asset, k, v)
        asset.save()
    else:
        asset = ImageAsset.objects.create(job=job, **fields)
    item.update(file=name, status="ok", error="", model=label, image_id=asset.pk)
    return True


def regenerate(job, slot, new_prompt=None):
    row, items = load(job)
    item = _find(items, slot)
    if not row or not item:
        raise PipelineError("That picture does not exist.")
    if new_prompt and new_prompt.strip():
        item["prompt"] = new_prompt.strip()[:600]
    ok = generate_slot(job, item)
    save(row, items)
    return ok, item


def remove(job, slot):
    row, items = load(job)
    item = _find(items, slot)
    if not row or not item:
        return False
    if item.get("image_id"):
        ImageAsset.objects.filter(pk=item["image_id"]).delete()
    if item.get("file"):
        (image_dir(job) / item["file"]).unlink(missing_ok=True)
    save(row, [i for i in items if i["slot"] != slot])
    return True


def remove_asset(job, asset_pk):
    """Remove a picture by its ImageAsset id (used by manage.py review_job)."""
    _, items = load(job)
    item = next((i for i in items if i.get("image_id") == asset_pk), None)
    if item:
        return remove(job, item["slot"])
    n, _ = ImageAsset.objects.filter(job=job, pk=asset_pk).delete()
    return bool(n)


def approve_all(job):
    ImageAsset.objects.filter(job=job).update(approved=True)


# ---------- the stage ----------

def _squeeze(text, limit):
    return re.sub(r"\s+", " ", re.sub(r"\[[^\]]*\]\([^)]*\)", "", text)).strip()[:limit]


def _clean_plan(data, headings, max_images):
    """Keep only well-formed picture plans that point at a real section."""
    lookup = {h.strip().lower(): h for h in headings}
    plan, used = [], set()
    for p in (data.get("images") if isinstance(data, dict) else None) or []:
        if not isinstance(p, dict):
            continue
        section = str(p.get("section", "")).strip()
        key = "hero" if section.lower() == "hero" else lookup.get(section.lower())
        prompt, alt = str(p.get("prompt", "")).strip(), str(p.get("alt", "")).strip()
        if not key or key in used or len(prompt) < 10:
            continue
        used.add(key)
        plan.append({"section": key, "prompt": prompt[:600], "alt": (alt or prompt)[:200]})
    plan.sort(key=lambda p: p["section"] != "hero")
    return plan[:max_images]


def run(job, ctx):
    blog = Blog.objects.filter(job=job).first()
    if not blog or not blog.content.strip():
        raise PipelineError("There is no written blog to illustrate.")

    sections = [(h, t) for h, t in _split_parts(blog.content) if h and h.strip().lower() not in languages.skip_headings(languages.labels(job.language, ctx.get("outline")))]
    if not sections:
        raise PipelineError("The blog has no sections to illustrate.")
    sections_text = "\n\n".join(f"## {h}\n{_squeeze(t, 350)}" for h, t in sections)
    max_images = 1 + len(sections)  # one hero picture + one picture per section, no fixed cap

    data = ask_json(prompts.image_plan_prompt(blog.title, ctx["topic"]["subject"], sections_text, max_images))
    plan = _clean_plan(data, [h for h, _ in sections], max_images)
    if not plan:
        raise PipelineError("The model did not give a usable picture plan.")

    for asset in ImageAsset.objects.filter(job=job):
        if asset.image_url.startswith("generated_images/"):
            (settings.BASE_DIR / asset.image_url).unlink(missing_ok=True)
    ImageAsset.objects.filter(job=job).delete()

    items = []
    for n, p in enumerate(plan, 1):
        item = {"slot": n, "section": p["section"], "prompt": p["prompt"], "alt": p["alt"], "version": 0,
                "status": "pending", "file": "", "image_id": None, "error": "", "model": ""}
        generate_slot(job, item)
        items.append(item)

    ok = sum(1 for i in items if i["status"] == "ok")
    note = "" if ok == len(items) else "Some pictures failed. Regenerate them on the review page."
    return {"images": items, "provider": imagegen.provider_name(), "generated": ok, "failed": len(items) - ok, "note": note}