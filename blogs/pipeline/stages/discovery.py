from django.conf import settings

from blogs.pipeline import prompts
from blogs.pipeline.utils import PipelineError, ask_json, gather_sources


def _known(name, known):
    low = name.lower()
    return any(low in k or k in low for k in known)


def find_items(job, t, queries, limit, task, period="", exclude=(), max_pages=None):
    """Search the web and let the model pick up to `limit` items from the sources.

    Returns (items, source_urls). Items already in `exclude` are not returned.
    """
    pages = gather_sources(queries, max_pages=max_pages)
    if not pages:
        return [], []

    sources_text = "\n\n".join(
        f"[{i}] {p['title']}\n{p['text']}" for i, p in enumerate(pages, 1)
    )
    data = ask_json(
        prompts.discovery_prompt(job.topic, t["scope"], task, period, exclude, sources_text)
    )
    raw = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise PipelineError("Item discovery did not return a list of items.")

    known = [e.lower() for e in exclude]
    items = []
    for x in raw:
        name = str(x).strip()
        if name and not _known(name, known):
            items.append(name)
            known.append(name.lower())
    return items[:limit], [p["url"] for p in pages]


def make_queries(job, t, cutoff, examined, used_queries):
    """Ask the model for search queries that target the EARLIEST items."""
    count = settings.REFILL_QUERY_COUNT
    data = ask_json(prompts.queries_prompt(
        job.topic, t["subject"], t["geography"], cutoff, count,
        used_queries, examined[-settings.EXAMINED_CONTEXT_LIMIT:],
    ))
    raw = data.get("queries") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise PipelineError("Query generation did not return a list.")
    queries = [
        str(q).strip() for q in raw
        if str(q).strip() and str(q).strip() not in used_queries
    ]
    if not queries:
        raise PipelineError("No new search queries were generated.")
    return queries[:count]


def run(job, ctx):
    t = ctx["topic"]
    if t["mode"] == "single":
        return {"items": [t["subject"]], "requested": 1, "basis_urls": []}

    count = t["item_count"]
    values = {
        "topic": job.topic,
        "subject": t["subject"],
        "cutoff": settings.ANCIENT_CUTOFF_YEAR,
    }

    if t["ancient_only"]:
        limit = min(
            max(count * settings.ANCIENT_CANDIDATE_MULTIPLIER, settings.MIN_CANDIDATES),
            settings.MAX_CANDIDATES,
        )
        templates = prompts.PERIOD_DISCOVERY_QUERIES
        task = prompts.task_period_candidates(limit)
        period = ""
        max_pages = settings.SEARCH_MAX_PAGES_DEEP
    else:
        limit = count
        templates = prompts.LIST_DISCOVERY_QUERIES
        task = prompts.task_pick_one() if t["list_type"] == "pick_one" else prompts.task_roundup(limit)
        period = prompts.period_rule(t["time_period"], t["geography"])
        max_pages = None

    queries = [q.format(**values) for q in templates]
    items, urls = find_items(job, t, queries, limit, task, period=period, max_pages=max_pages)
    if not urls:
        raise PipelineError("No web sources found to choose items from. Try again later.")
    if not items:
        raise PipelineError("No items could be found in the sources.")

    return {"items": items, "requested": count, "basis_urls": urls}