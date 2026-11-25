import logging
import re

from django.conf import settings

from blogs.pipeline import prompts
from blogs.pipeline.utils import PipelineError, ask_json

logger = logging.getLogger(__name__)

PLACEHOLDER = "{item}"


def final_items(ctx):
    """The items the blog will cover, after dating (if dating applied)."""
    dating = ctx["dating"]
    if dating.get("applies"):
        return [r["item"] for r in dating["section_a"] + dating["section_b"]]
    return list(ctx["discovery"]["items"])


def run(job, ctx):
    t = ctx["topic"]
    items = final_items(ctx)
    if not items:
        raise PipelineError("No items to research.")

    prompt = prompts.plan_prompt(
        job.topic, t["subject"], t["scope"], t["objective"],
        t["is_historical"], t["time_period"],
        settings.PLAN_MAX_ASPECTS, settings.PLAN_QUERIES_PER_ASPECT, PLACEHOLDER,
    )
    aspects = []
    for attempt in (1, 2):
        data = ask_json(prompt)
        aspects = _usable_aspects(data, items)
        if aspects:
            break
        logger.warning("Job %s: research plan attempt %s had no usable aspects. Model said: %s",
                       job.pk, attempt, str(data)[:400])
        prompt += ('\n\nYour last answer could not be used. Return JSON {"aspects": [...]}. Every aspect needs "key", '
                   f'"question" and "queries", and every query must contain the exact text {PLACEHOLDER}.')
    if not aspects:
        raise PipelineError("Research plan has no usable aspects.")

    return {"items": items, "aspects": aspects}


def _with_placeholder(query, items):
    """Make sure the query holds {item}: swap an item name that is already written, or put {item} in front."""
    if PLACEHOLDER in query:
        return query
    for name in sorted(items, key=len, reverse=True):
        if name and re.search(re.escape(name), query, re.I):
            return re.sub(re.escape(name), PLACEHOLDER, query, count=1, flags=re.I)
    return f"{PLACEHOLDER} {query}"


def _usable_aspects(data, items=()):
    raw = data.get("aspects") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    aspects, seen = [], set()
    for a in raw:
        if not isinstance(a, dict):
            continue
        key = str(a.get("key", "")).strip().lower().replace(" ", "_")
        question = str(a.get("question", "")).strip()
        queries = []
        for q in a.get("queries") or []:
            q = str(q).strip()
            if q:
                queries.append(_with_placeholder(q, items))   # the model forgot the placeholder: add it
        if not key or not queries or key in seen:
            continue
        if PLACEHOLDER not in question:
            question = (question or key.replace("_", " ")) + f" ({PLACEHOLDER})"
        seen.add(key)
        aspects.append({"key": key, "question": question, "queries": queries[:settings.PLAN_QUERIES_PER_ASPECT]})
    return aspects[:settings.PLAN_MAX_ASPECTS]