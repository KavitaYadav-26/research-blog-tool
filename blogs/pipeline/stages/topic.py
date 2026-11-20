from django.conf import settings

from blogs.pipeline import prompts
from blogs.pipeline.utils import PipelineError, ask_json, to_bool

REQUIRED_KEYS = (
    "subject", "mode", "list_type", "item_count", "scope",
    "time_period", "geography", "is_historical", "ancient_only", "objective",
)


def run(job, ctx):
    data = ask_json(prompts.topic_prompt(job.topic, settings.DEFAULT_ITEM_COUNT))
    if not isinstance(data, dict):
        raise PipelineError("Topic analysis did not return a JSON object.")

    missing = [k for k in REQUIRED_KEYS if k not in data]
    if missing:
        raise PipelineError(f"Topic analysis is missing: {', '.join(missing)}")

    mode = str(data["mode"]).strip().lower()
    if mode not in ("list", "single"):
        raise PipelineError(f"Invalid mode from model: {data['mode']!r}")

    list_type = str(data["list_type"]).strip().lower()
    if mode == "list":
        if list_type not in ("roundup", "pick_one"):
            raise PipelineError(f"Invalid list_type from model: {data['list_type']!r}")
    else:
        list_type = "not applicable"

    item_count = 0
    if mode == "list":
        if list_type == "pick_one":
            item_count = 1
        else:
            try:
                item_count = int(data["item_count"])
            except (TypeError, ValueError):
                item_count = settings.DEFAULT_ITEM_COUNT
            item_count = max(settings.MIN_ITEM_COUNT, min(item_count, settings.MAX_ITEM_COUNT))

    return {
        "subject": str(data["subject"]).strip(),
        "mode": mode,
        "list_type": list_type,
        "item_count": item_count,
        "scope": str(data["scope"]).strip(),
        "time_period": str(data["time_period"]).strip(),
        "geography": str(data["geography"]).strip(),
        "is_historical": to_bool(data["is_historical"]),
        "ancient_only": to_bool(data["ancient_only"]) and mode == "list",
        "objective": str(data["objective"]).strip(),
    }