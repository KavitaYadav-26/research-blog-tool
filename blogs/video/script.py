"""Phase 2, steps 1-2: write the video script from the finished blog, then check its claims.

The script has one scene for the introduction, one per blog section and one for the
conclusion. A section scene may use ONLY the verified facts of that section (the same
facts the blog used). After writing, every scene is checked: any number or name that
no fact of the scene contains is reported, and a scene that fails is rewritten once.
"""
import logging
import re

from django.conf import settings

from blogs.models import Claim, StageOutput
from blogs.pipeline import languages, prompts
from blogs.pipeline.stages import images as img
from blogs.pipeline.stages.fact_check import SAFE_TERMS, SENTENCE_SPLIT, _capitalised_names, _tokens
from blogs.pipeline.utils import PipelineError, ask
from blogs.pipeline.verify import numbers_in

logger = logging.getLogger(__name__)


def check_scene(narration, claims, topic, heading=""):
    """Problems in one scene: sentences with a number or name that none of its facts contain."""
    tokens = set(SAFE_TERMS) | _tokens(topic) | _tokens(heading)
    numbers = numbers_in(topic) | numbers_in(heading)
    for c in claims:
        tokens |= _tokens(c.text) | _tokens(c.event_date)
        numbers |= numbers_in(c.text) | numbers_in(c.event_date)
    issues = []
    for sentence in SENTENCE_SPLIT.split(narration.strip()):
        nums = sorted(n for n in numbers_in(sentence) - numbers if len(n) > 1)
        names = sorted({n for n in _capitalised_names(sentence) if n not in tokens})
        if nums or names:
            issues.append({"sentence": sentence.strip(), "numbers": nums, "names": names})
    return issues


def _problem_text(issues):
    parts = []
    for i in issues:
        bits = []
        if i["numbers"]:
            bits.append("numbers not in the facts: " + ", ".join(i["numbers"]))
        if i["names"]:
            bits.append("names not in the facts: " + ", ".join(i["names"]))
        parts.append(f'"{i["sentence"][:120]}" ({"; ".join(bits)})')
    return "Your last version broke the fact rules in these sentences: " + " | ".join(parts) + ". Rewrite the scene without them."


def clean(text):
    """Narration is plain speech: drop markdown marks and stray headings."""
    lines = [l for l in text.strip().splitlines() if not l.lstrip().startswith("#")]
    body = "\n".join(lines)
    body = re.sub(r"\[\[[^\]]*\]\]", "", body)
    body = re.sub(r"[*_`>]+", "", body)
    body = re.sub(r"^\s*[-•]\s+", "", body, flags=re.M)
    return re.sub(r"\s+", " ", body).strip()


def write_scene(job, kind, heading, points, claims):
    facts = "\n".join(f"- {c.text}" + (f" (date: {c.event_date})" if c.event_date else "") for c in claims)
    prompt = prompts.video_scene_prompt(job.topic, kind, heading, points, facts, settings.VIDEO_WORDS_PER_SCENE, job.language)
    narration, issues = "", []
    for _ in range(1 + max(0, settings.VIDEO_MAX_RETRIES)):
        narration = clean(ask(prompt))
        if not narration:
            raise PipelineError(f"The model returned no script for '{heading or kind}'.")
        issues = check_scene(narration, claims, job.topic, heading)
        if not issues:
            break
        prompt += "\n\n" + _problem_text(issues)
    return narration, issues


def _slots(job):
    """Which picture goes with which scene: the hero for intro and outro, a section's own picture for it."""
    _, items = img.load(job)
    items = [i for i in items if i.get("status") == "ok"]
    hero = next((i["slot"] for i in items if i["section"] == "hero"), None)
    by_heading = {i["section"].strip().lower(): i["slot"] for i in items if i["section"] != "hero"}
    return hero, by_heading


def build_scenes(job):
    row = StageOutput.objects.filter(job=job, stage_name="outline").first()
    outline = row.output if row else None
    lab = languages.labels(job.language, outline)
    if not outline or not outline.get("sections"):
        raise PipelineError("The blog has no outline to make a script from.")
    ids = [i for s in outline["sections"] for i in s["claim_ids"]]
    claims_by_id = {c.id: c for c in Claim.objects.filter(pk__in=ids)}
    hero, by_heading = _slots(job)

    plan = [("intro", "", outline.get("intro_points", ""), [], hero)]
    for s in outline["sections"]:
        plan.append(("section", s["heading"], "", s["claim_ids"], by_heading.get(s["heading"].strip().lower(), hero)))
    plan.append(("outro", "", outline.get("conclusion_points", ""), [], hero))

    scenes = []
    for n, (kind, heading, points, claim_ids, slot) in enumerate(plan, 1):
        claims = [claims_by_id[i] for i in claim_ids if i in claims_by_id]
        if kind == "section" and not claims:
            raise PipelineError(f"No facts found for section '{heading}'.")
        logger.info("Job %s: writing script scene %s (%s)", job.pk, n, kind)
        narration, issues = write_scene(job, kind, heading, points, claims)
        scenes.append({
            "n": n, "kind": kind, "heading": heading or lab["intro" if kind == "intro" else "conclusion"],
            "narration": narration, "claim_ids": [c.id for c in claims], "image_slot": slot, "issues": issues,
        })
    return scenes


def recheck(job, scene):
    """Run the claim check again on a scene whose text was edited by hand."""
    claims = list(Claim.objects.filter(pk__in=scene["claim_ids"]))
    heading = scene["heading"] if scene["kind"] == "section" else ""
    scene["issues"] = check_scene(scene["narration"], claims, job.topic, heading)
    return scene