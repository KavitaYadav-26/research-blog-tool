import logging

from django.conf import settings

from blogs.models import Claim, StageOutput
from blogs.pipeline import prompts
from blogs.pipeline.sources import source_row
from blogs.pipeline.stages.plan import PLACEHOLDER
from blogs.pipeline.utils import PipelineError, ask_json, gather_sources
from blogs.pipeline.verify import grounded_indices, is_verified, numbers_in

logger = logging.getLogger(__name__)

STAGE = "research"
FACT = "fact"


def _load_progress(job):
    """Units finished before an earlier failure. Saved in this stage's own output."""
    row = StageOutput.objects.filter(job=job, stage_name=STAGE).first()
    done = (row.output or {}).get("done", {}) if row else {}
    return done if isinstance(done, dict) else {}


def _save_progress(job, done):
    StageOutput.objects.filter(job=job, stage_name=STAGE).update(output={"done": done})


def _valid_indices(raw, count):
    out = []
    for x in raw if isinstance(raw, list) else []:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if 1 <= i <= count and i not in out:
            out.append(i)
    return out


def _extract_and_store(job, item, aspect, pages):
    """One LLM call over the pages; save every supported fact in the claim ledger."""
    sources_text = "\n\n".join(
        f"[{i}] {p['title']}\n{p['text']}" for i, p in enumerate(pages, 1)
    )
    data = ask_json(prompts.research_prompt(
        item, aspect["question"], job.topic, sources_text, settings.RESEARCH_MAX_FACTS,
    ))
    if not isinstance(data, dict):
        raise PipelineError(f"Research returned invalid data for {item}.")

    token_sets = {i: numbers_in(p["text"]) for i, p in enumerate(pages, 1)}
    cache = {}
    counts = {"verified": 0, "unverified": 0, "conflicts": 0, "dropped": 0}

    def store(statement, raw_sources, date_text, conflict_note=""):
        statement = str(statement or "").strip()
        if not statement:
            return
        indices = grounded_indices(
            statement, _valid_indices(raw_sources, len(pages)), token_sets,
        )
        if not indices:
            counts["dropped"] += 1  # no listed source contains the statement's numbers
            return
        rows = [source_row(job, pages[i - 1], cache) for i in indices]
        verified = not conflict_note and is_verified(
            [(r.domain, r.credibility_score) for r in rows],
            settings.MIN_INDEPENDENT_SOURCES, settings.MIN_SOURCE_CREDIBILITY,
        )
        claim = Claim.objects.create(
            job=job, item=item, aspect=aspect["key"], kind=FACT, text=statement,
            event_date=str(date_text or "")[:50], verified=verified,
            conflict_flag=bool(conflict_note), note=conflict_note,
        )
        claim.sources.set(rows)
        if not conflict_note:
            counts["verified" if verified else "unverified"] += 1

    for f in data.get("facts") or []:
        if isinstance(f, dict):
            store(f.get("statement"), f.get("sources"), f.get("date_text"))

    for c in data.get("conflicts") or []:
        if not isinstance(c, dict):
            continue
        note = f"Sources disagree: {str(c.get('topic', '')).strip()}"[:300]
        stored = 0
        for v in c.get("versions") or []:
            if isinstance(v, dict):
                store(v.get("statement"), v.get("sources"), "", conflict_note=note)
                stored += 1
        counts["conflicts"] += 1 if stored else 0
    return counts


def _followup_queries(item, aspect, used):
    count = settings.RESEARCH_FOLLOWUP_QUERY_COUNT
    data = ask_json(prompts.followup_queries_prompt(item, aspect["question"], used, count))
    raw = data.get("queries") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    return [q for q in (str(x).strip() for x in raw) if q and q not in used][:count]


def _corroborate(job, item, aspect):
    """Search again for facts that are still unverified, using the fact's own words,
    and add any new sources that really state the same fact. Returns how many
    facts became verified."""
    limit = settings.RESEARCH_CORROBORATE_MAX
    if limit <= 0:
        return 0
    claims = list(
        Claim.objects.filter(
            job=job, item=item, aspect=aspect["key"], kind=FACT,
            verified=False, conflict_flag=False,
        ).order_by("id")[:limit]
    )

    newly = 0
    for claim in claims:
        try:
            query = " ".join(claim.text.split()[:settings.RESEARCH_CORROBORATE_QUERY_WORDS])
            if item.lower() not in query.lower():
                query = f"{item} {query}"
            pages = gather_sources([query])
            if not pages:
                continue
            sources_text = "\n\n".join(
                f"[{i}] {p['title']}\n{p['text']}" for i, p in enumerate(pages, 1)
            )
            data = ask_json(prompts.corroboration_prompt(item, claim.text, sources_text))
            raw = data.get("sources") if isinstance(data, dict) else None
            token_sets = {i: numbers_in(p["text"]) for i, p in enumerate(pages, 1)}
            indices = grounded_indices(claim.text, _valid_indices(raw, len(pages)), token_sets)
            if not indices:
                continue
            cache = {}
            claim.sources.add(*[source_row(job, pages[i - 1], cache) for i in indices])
            if is_verified(
                [(r.domain, r.credibility_score) for r in claim.sources.all()],
                settings.MIN_INDEPENDENT_SOURCES, settings.MIN_SOURCE_CREDIBILITY,
            ):
                claim.verified = True
                claim.save(update_fields=["verified"])
                newly += 1
        except Exception as e:  # one failed check must not lose the rest of the unit
            logger.warning("Job %s: corroboration failed for '%s': %s", job.pk, item, str(e)[:150])
    return newly


def _research_unit(job, item, aspect):
    """Research one aspect of one item. Searches again (up to RESEARCH_MAX_ROUNDS)
    while too few facts are verified."""
    Claim.objects.filter(job=job, item=item, aspect=aspect["key"], kind=FACT).delete()

    queries = [q.replace(PLACEHOLDER, item) for q in aspect["queries"]]
    used, pages = [], []
    counts = {"verified": 0, "unverified": 0, "conflicts": 0, "dropped": 0}
    note, rounds = "", 0
    max_rounds = max(1, settings.RESEARCH_MAX_ROUNDS)

    while rounds < max_rounds:
        rounds += 1
        used += queries
        known = {p["url"] for p in pages}
        pages += [p for p in gather_sources(queries) if p["url"] not in known]
        pages = pages[:settings.SEARCH_MAX_PAGES_DEEP]
        if not pages:
            note = "No web sources found."
            break

        Claim.objects.filter(job=job, item=item, aspect=aspect["key"], kind=FACT).delete()
        counts = _extract_and_store(job, item, aspect, pages)
        if counts["verified"] >= settings.RESEARCH_MIN_VERIFIED or rounds >= max_rounds:
            break
        try:
            queries = _followup_queries(item, aspect, used)
        except Exception as e:
            note = f"Follow-up search stopped: {str(e)[:150]}"
            break
        if not queries:
            break

    corroborated = _corroborate(job, item, aspect) if pages else 0
    counts["verified"] += corroborated
    counts["unverified"] -= corroborated

    return {"item": item, "aspect": aspect["key"], "rounds": rounds,
            "pages": len(pages), "note": note, "corroborated": corroborated, **counts}


def run(job, ctx):
    items, aspects = ctx["plan"]["items"], ctx["plan"]["aspects"]
    done = _load_progress(job)

    for item in items:
        for aspect in aspects:
            key = f"{item}||{aspect['key']}"
            if key in done:
                continue
            logger.info("Job %s: researching '%s' / %s", job.pk, item, aspect["key"])
            done[key] = _research_unit(job, item, aspect)
            _save_progress(job, done)  # a failure later resumes from here

    units = [done[f"{i}||{a['key']}"] for i in items for a in aspects]
    totals = {
        k: sum(u.get(k, 0) for u in units)
        for k in ("verified", "unverified", "conflicts", "dropped", "corroborated")
    }
    return {"units": units, "totals": totals}