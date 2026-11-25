import logging
import re

from django.conf import settings
from django.utils.text import slugify

from blogs.models import Claim
from blogs.pipeline import languages, prompts
from blogs.pipeline.utils import PipelineError, ask_json

logger = logging.getLogger(__name__)

USABLE_KINDS = ("fact", "origin_date")

DUP_THRESHOLD = 0.6   # share of words two claims have in common before the shorter one is dropped
STOP = {"the", "and", "that", "this", "with", "for", "are", "was", "were", "its", "has", "have", "had",
        "from", "into", "which", "also", "during", "their", "they", "them", "than", "then", "over", "across"}


def _content_words(text):
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in STOP}


def _dedupe(claims):
    """Drop claims that say almost the same thing as a longer claim. No LLM call."""
    kept = []
    for c in sorted(claims, key=lambda c: -len(c.text)):
        w = _content_words(c.text)
        same = any(len(w & k) >= 3 and len(w & k) / min(len(w), len(k)) >= DUP_THRESHOLD for _, k in kept)
        if not same:
            kept.append((c, w))
    return sorted((c for c, _ in kept), key=lambda c: c.id)


def _fact_line(c):
    label = c.aspect or "origin"
    date = f" (date: {c.event_date})" if c.event_date else ""
    return f"[{c.id}] ({label}) {c.text}{date}"


def _group_claims(job, items):
    """Verified, non-conflicting claims per item, in the order of `items`."""
    rows = Claim.objects.filter(
        job=job, verified=True, conflict_flag=False, kind__in=USABLE_KINDS,
    ).order_by("id")
    by_item = {it.lower(): [] for it in items}
    for c in rows:
        key = c.item.lower()
        if key in by_item:
            by_item[key].append(c)
    return {it: _dedupe(by_item[it.lower()]) for it in items}


def _unique_ints(raw, allowed, used):
    out = []
    for x in raw if isinstance(raw, list) else []:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i in allowed and i not in used and i not in out:
            out.append(i)
    return out


def _slug(data, title, job):
    """The web address part. A non-English title has no usable letters, so the model gives English words for it."""
    if languages.is_english(job.language):
        return slugify(title)[:80]
    return slugify(str(data.get("slug", "")))[:80] or f"blog-{job.pk}"


def _labels(data, job):
    """Introduction / Conclusion / Sources in this language, only for a language that has no ready-made headings."""
    if languages.has_builtin_labels(job.language):
        return {}
    raw = data.get("labels") if isinstance(data.get("labels"), dict) else {}
    return {k: languages._short(raw.get(k)) for k in languages.KEYS if languages._short(raw.get(k))}


def run(job, ctx):
    t = ctx["topic"]
    planned = ctx["plan"]["items"]
    grouped = _group_claims(job, planned)

    kept, skipped = [], []
    for item in planned:
        n = len(grouped[item])
        if n >= settings.OUTLINE_MIN_FACTS_PER_ITEM:
            kept.append(item)
        else:
            skipped.append({
                "item": item,
                "reason": f"Only {n} verified fact(s); needs {settings.OUTLINE_MIN_FACTS_PER_ITEM}.",
            })
    if not kept:
        raise PipelineError(
            "No item has enough verified facts to write about. In .env, lower MIN_SOURCE_CREDIBILITY "
            "or add trusted sites to CREDIBLE_DOMAINS, then run the job again."
        )

    allowed, blocks = {}, []
    for item in kept:
        claims = grouped[item][:settings.OUTLINE_MAX_FACTS_PER_ITEM]
        for c in claims:
            allowed[c.id] = item
        blocks.append(f"ITEM: {item}\n" + "\n".join(_fact_line(c) for c in claims))

    data = ask_json(prompts.outline_prompt(
        job.topic, t["subject"], t["scope"], t["objective"], t["mode"], t["list_type"],
        "\n\n".join(blocks), settings.OUTLINE_MAX_SECTIONS, job.language,
    ))
    if not isinstance(data, dict) or not isinstance(data.get("sections"), list):
        raise PipelineError("Outline did not return a list of sections.")

    used, sections = set(), []
    for s in data["sections"]:
        if not isinstance(s, dict):
            continue
        heading = str(s.get("heading", "")).strip()
        ids = _unique_ints(s.get("claim_ids"), allowed, used)
        if not heading or not ids:
            continue
        used.update(ids)
        sections.append({"heading": heading, "item": str(s.get("item", "")).strip(), "claim_ids": ids})

    # Roundup: every kept item must get a section, even if the model forgot one.
    if t["mode"] == "list" and t["list_type"] == "roundup":
        covered = {allowed[i] for s in sections for i in s["claim_ids"]}
        for item in kept:
            if item in covered:
                continue
            ids = [c.id for c in grouped[item][:settings.OUTLINE_MAX_FACTS_PER_ITEM] if c.id not in used]
            if ids:
                used.update(ids)
                sections.append({"heading": item, "item": item, "claim_ids": ids})

    if not sections:
        raise PipelineError("Outline has no usable sections.")

    title = str(data.get("title", "")).strip()[:100] or job.topic
    return {
        "title": title,
        "slug": _slug(data, title, job),
        "labels": _labels(data, job),
        "meta_description": str(data.get("meta_description", "")).strip()[:160],
        "intro_points": str(data.get("intro_points", "")).strip() or t["objective"],
        "conclusion_points": str(data.get("conclusion_points", "")).strip() or "Sum up the main points.",
        "sections": sections,
        "skipped_items": skipped,
        "facts_available": len(allowed),
        "facts_used": len(used),
    }