from django.conf import settings

from blogs.pipeline import prompts
from blogs.pipeline.utils import PipelineError, ask_json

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

    data = ask_json(prompts.plan_prompt(
        job.topic, t["subject"], t["scope"], t["objective"],
        t["is_historical"], t["time_period"],
        settings.PLAN_MAX_ASPECTS, settings.PLAN_QUERIES_PER_ASPECT, PLACEHOLDER,
    ))
    raw = data.get("aspects") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise PipelineError("Research plan did not return a list of aspects.")

    aspects, seen = [], set()
    for a in raw:
        if not isinstance(a, dict):
            continue
        key = str(a.get("key", "")).strip().lower().replace(" ", "_")
        question = str(a.get("question", "")).strip()
        queries = [str(q).strip() for q in (a.get("queries") or []) if PLACEHOLDER in str(q)]
        if not key or not question or not queries or key in seen:
            continue
        seen.add(key)
        aspects.append({
            "key": key,
            "question": question,
            "queries": queries[:settings.PLAN_QUERIES_PER_ASPECT],
        })
    aspects = aspects[:settings.PLAN_MAX_ASPECTS]
    if not aspects:
        raise PipelineError("Research plan has no usable aspects.")

    return {"items": items, "aspects": aspects}