import logging
from urllib.parse import urlparse

from django.conf import settings

from blogs.models import Claim, Source
from blogs.pipeline import prompts
from blogs.pipeline.dating_logic import classify
from blogs.pipeline.stages.discovery import find_items, make_queries
from blogs.pipeline.utils import (
    PipelineError, ask_json, credibility_score, gather_sources, to_bool,
)

logger = logging.getLogger(__name__)


def _domain(url):
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _year(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if settings.DATE_YEAR_MIN <= n <= settings.DATE_YEAR_MAX else None


def _dedupe(items):
    """Drop a name that is contained in a longer name ("Shore Temple" vs
    "Mamallapuram Shore Temple"), and exact duplicates."""
    keep = []
    for it in items:
        low = it.lower()
        if any(low != o.lower() and low in o.lower() for o in items):
            continue
        if low not in [k.lower() for k in keep]:
            keep.append(it)
    return keep


def _source_row(job, page, cache):
    if page["url"] not in cache:
        domain = _domain(page["url"])
        row, _ = Source.objects.get_or_create(
            job=job,
            url=page["url"],
            defaults={
                "title": page["title"],
                "domain": domain,
                "credibility_score": credibility_score(domain),
                "content": page["text"],
            },
        )
        cache[page["url"]] = row
    return cache[page["url"]]


def _date_item(job, t, item, cutoff, min_sources):
    pages = gather_sources([q.format(item=item) for q in prompts.DATING_QUERIES])
    if not pages:
        return {"item": item, "section": "excluded", "reason": "No web sources found."}

    sources_text = "\n\n".join(
        f"[{i}] {p['title']}\n{p['text']}" for i, p in enumerate(pages, 1)
    )
    data = ask_json(prompts.dating_prompt(item, job.topic, t["subject"], sources_text))
    if not isinstance(data, dict):
        raise PipelineError(f"Dating returned invalid data for {item}.")

    if not to_bool(data.get("fits_topic", True)):
        return {
            "item": item,
            "section": "excluded",
            "reason": f"Does not fit the topic: {str(data.get('fits_reason', ''))[:200]}",
        }

    cache = {}
    structure = []  # dicts for classify(), plus the Claim row
    summary = []
    for raw in data.get("claims") or []:
        if not isinstance(raw, dict):
            continue
        try:
            idx = int(raw.get("source"))
        except (TypeError, ValueError):
            continue
        if not 1 <= idx <= len(pages):
            continue
        source = _source_row(job, pages[idx - 1], cache)
        kind = str(raw.get("kind", "")).strip().lower()
        date_text = str(raw.get("date_text", ""))[:50]
        evidence = str(raw.get("evidence", "")).strip()

        if kind == "tradition":
            claim = Claim.objects.create(
                job=job, item=item, kind="tradition_date",
                text=evidence, event_date=date_text,
            )
            claim.sources.add(source)
            continue
        if kind != "structure":
            continue

        y_from, y_to = _year(raw.get("year_from")), _year(raw.get("year_to"))
        if y_from is None or y_to is None:
            continue
        if y_from > y_to:
            y_from, y_to = y_to, y_from

        claim = Claim.objects.create(
            job=job, item=item, kind="origin_date", text=evidence,
            event_date=date_text, year_from=y_from, year_to=y_to,
        )
        claim.sources.add(source)
        structure.append({
            "claim": claim, "domain": source.domain,
            "year_from": y_from, "year_to": y_to,
            "credibility": source.credibility_score,
        })
        summary.append({
            "date_text": date_text, "year_from": y_from, "year_to": y_to,
            "url": source.url, "domain": source.domain,
        })

    if not structure:
        return {"item": item, "section": "excluded", "reason": "No source gives a usable date."}

    result = classify(
        structure, cutoff, min_sources,
        min_credibility=settings.MIN_SOURCE_CREDIBILITY,
    )

    for i in result["group"]:
        c = structure[i]["claim"]
        c.verified = result["verified"]
        c.save(update_fields=["verified"])
    for i in result["conflicts"]:
        c = structure[i]["claim"]
        c.conflict_flag = True
        c.note = result["note"]
        c.save(update_fields=["conflict_flag", "note"])

    if result["section"] == "unverified":
        return {"item": item, "section": "excluded", "reason": result["note"], "dates": summary}

    return {
        "item": item,
        "section": result["section"],
        "year_from": result["year_from"],
        "year_to": result["year_to"],
        "verified": result["verified"],
        "disputed": result["disputed"],
        "note": result["note"],
        "dates": summary,
    }


def _classify_into(r, section_a, section_b, excluded):
    if r["section"] == "A":
        section_a.append(r)
    elif r["section"] == "B":
        section_b.append(r)
    else:
        excluded.append({"item": r["item"], "reason": r["reason"]})


def run(job, ctx):
    t = ctx["topic"]
    items = ctx["discovery"]["items"]
    if not t["ancient_only"]:
        return {"applies": False, "items": items}

    cutoff = settings.ANCIENT_CUTOFF_YEAR
    min_sources = settings.MIN_INDEPENDENT_SOURCES
    count = t["item_count"]

    # Safe to re-run after a failure: remove claims left by an earlier attempt.
    Claim.objects.filter(job=job, kind__in=["origin_date", "tradition_date"]).delete()

    examined, used_queries = [], []
    section_a, section_b, excluded = [], [], []
    rounds_done, refill_note = 0, ""

    batch = _dedupe(items)
    while True:
        for item in batch:
            examined.append(item)
            logger.info("Job %s: dating '%s'", job.pk, item)
            _classify_into(
                _date_item(job, t, item, cutoff, min_sources),
                section_a, section_b, excluded,
            )

        if len(section_a) >= count or rounds_done >= settings.MAX_DISCOVERY_ROUNDS:
            break

        # Not enough ancient items yet: search again, aimed at the earliest ones.
        rounds_done += 1
        try:
            queries = make_queries(job, t, cutoff, examined, used_queries)
            used_queries += queries
            limit = max(
                settings.REFILL_MIN_BATCH,
                min((count - len(section_a)) * settings.REFILL_BATCH_MULTIPLIER,
                    settings.REFILL_MAX_BATCH),
            )
            batch, _urls = find_items(
                job, t, queries, limit, prompts.task_early_candidates(limit, cutoff),
                exclude=examined, max_pages=settings.SEARCH_MAX_PAGES_DEEP,
            )
            batch = _dedupe(batch)
        except Exception as e:
            logger.warning("Job %s: extra discovery stopped: %s", job.pk, e)
            refill_note = f"Extra discovery stopped: {str(e)[:150]}"
            break
        if not batch:
            refill_note = "Extra discovery found no new items."
            break

    a_found = len(section_a)
    section_a = section_a[:count]

    # Verified later-period items first, disputed ones after.
    section_b.sort(key=lambda r: r["disputed"])
    for r in section_b[settings.LATER_SECTION_MAX:]:
        reason = "Disputed date" if r["disputed"] else f"Later period ({r['year_from']} to {r['year_to']})"
        reason += "; Section B is full."
        if r["note"]:
            reason += " " + r["note"]
        excluded.append({"item": r["item"], "reason": reason})
    section_b = section_b[:settings.LATER_SECTION_MAX]

    return {
        "applies": True,
        "cutoff": cutoff,
        "requested": count,
        "a_found": a_found,
        "extra_rounds": rounds_done,
        "examined": len(examined),
        "refill_note": refill_note,
        "section_a": section_a,
        "section_b": section_b,
        "excluded": excluded,
    }