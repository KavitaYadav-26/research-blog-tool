import logging
import re

from django.conf import settings

from blogs.models import Blog, Claim, StageOutput
from blogs.pipeline import languages, prompts
from blogs.pipeline.utils import PipelineError, ask
from blogs.pipeline.verify import numbers_in

logger = logging.getLogger(__name__)

STAGE = "write"
MARKER = re.compile(r"\[\[\s*c?\d+(?:\s*,\s*c?\d+)*\s*\]\]")
MARKER_IDS = re.compile(r"c?(\d+)")


def _load_progress(job):
    row = StageOutput.objects.filter(job=job, stage_name=STAGE).first()
    done = (row.output or {}).get("done", {}) if row else {}
    return done if isinstance(done, dict) else {}


def _save_progress(job, done):
    StageOutput.objects.filter(job=job, stage_name=STAGE).update(output={"done": done})


def _clean(text):
    """Remove fact markers and any heading lines the model added."""
    lines = [l for l in text.strip().splitlines() if not l.lstrip().startswith("#")]
    body = MARKER.sub("", "\n".join(lines))
    body = re.sub(r"[ \t]+([.,;:!?])", r"\1", body)
    body = re.sub(r"[ \t]{2,}", " ", body)
    body = re.sub(r"[ \t]+\n", "\n", body)
    return re.sub(r"\n{3,}", "\n\n", body).strip()


def _marker_ids(text):
    ids = []
    for m in MARKER.findall(text):
        ids += [int(x) for x in MARKER_IDS.findall(m)]
    return ids


def _problems(kind, raw, body, allowed_ids, supported_numbers):
    problems = []
    used = _marker_ids(raw)
    if kind == "section":
        if not used:
            problems.append("Paragraphs must end with fact ids like [[c12]].")
        bad = sorted({i for i in used if i not in allowed_ids})
        if bad:
            problems.append(f"You used fact ids that are not in this section: {bad}.")
    elif used:
        problems.append("This part has no facts, so it must not contain [[ ]] markers.")
    extra = sorted(n for n in numbers_in(body) - supported_numbers if len(n) > 1)
    if extra:
        problems.append(f"These numbers are not in the facts: {', '.join(extra)}. Remove them.")
    return problems, used


def _write_part(job, kind, heading, points, claims, words, other_headings=()):
    """Write one part. Rewrites up to WRITE_MAX_RETRIES times if it breaks the rules."""
    facts_text = "\n".join(f"[{c.id}] {c.text}" + (f" (date: {c.event_date})" if c.event_date else "") for c in claims)
    allowed_ids = {c.id for c in claims}
    supported = set()
    for c in claims:
        supported |= numbers_in(c.text) | numbers_in(c.event_date)
    supported |= numbers_in(job.topic) | numbers_in(heading or "")

    prompt = prompts.write_section_prompt(job.topic, kind, heading, points, facts_text, words, other_headings, job.language)
    problems, used, body = [], [], ""
    for attempt in range(1 + max(0, settings.WRITE_MAX_RETRIES)):
        raw = ask(prompt)
        body = _clean(raw)
        if not body:
            problems = ["Empty answer."]
            continue
        problems, used = _problems(kind, raw, body, allowed_ids, supported)
        if not problems:
            break
        logger.warning("Job %s: '%s' attempt %s had problems: %s", job.pk, heading or kind, attempt + 1, problems)
        prompt += "\n\nYour previous answer broke these rules: " + " ".join(problems) + " Write it again and fix them."

    if not body:
        raise PipelineError(f"The model returned no text for '{heading or kind}'.")
    valid_used = sorted({i for i in used if i in allowed_ids})
    return {"text": body, "claim_ids": valid_used, "warnings": problems}


def run(job, ctx):
    o = ctx["outline"]
    words = settings.WRITE_WORDS_LONG if job.length == "long" else settings.WRITE_WORDS_SHORT

    ids = [i for s in o["sections"] for i in s["claim_ids"]]
    claims_by_id = {c.id: c for c in Claim.objects.filter(pk__in=ids)}
    done = _load_progress(job)
    all_headings = [s["heading"] for s in o["sections"]]

    def part(key, kind, heading, points, claim_ids):
        if key not in done:
            claims = [claims_by_id[i] for i in claim_ids if i in claims_by_id]
            if kind == "section" and not claims:
                raise PipelineError(f"No claims found for section '{heading}'.")
            logger.info("Job %s: writing %s", job.pk, key)
            done[key] = _write_part(job, kind, heading, points, claims, words, all_headings)
            _save_progress(job, done)
        return done[key]

    intro = part("intro", "intro", "", o["intro_points"], [])
    sections = [
        part(f"s{n}", "section", s["heading"], "", s["claim_ids"])
        for n, s in enumerate(o["sections"])
    ]
    outro = part("conclusion", "conclusion", "", o["conclusion_points"], [])

    lab = languages.labels(job.language, o)
    md = [intro["text"]]
    for s, w in zip(o["sections"], sections):
        md.append(f"## {s['heading']}\n\n{w['text']}")
    md.append(f"## {lab['conclusion']}\n\n{outro['text']}")

    seen, links = set(), []
    for s in sections:
        for cid in s["claim_ids"]:
            c = claims_by_id.get(cid)
            for src in (c.sources.all() if c else []):
                if src.url not in seen:
                    seen.add(src.url)
                    name = (src.title or src.domain or src.url).replace("[", "(").replace("]", ")")
                    links.append(f"- [{name}]({src.url})")
    if links:
        md.append(f"## {lab['sources']}\n\n" + "\n".join(links[:12]))
    content = "\n\n".join(md)

    blog, _ = Blog.objects.update_or_create(
        job=job,
        defaults={
            "title": o["title"], "slug": o["slug"], "meta_description": o["meta_description"],
            "content": content, "status": Blog.Status.DRAFT, "plagiarism_score": None,
        },
    )

    parts = [intro, *sections, outro]
    return {
        "blog_id": blog.pk,
        "title": o["title"],
        "word_count": len(content.split()),
        "sections": [
            {"heading": s["heading"], "claim_ids": w["claim_ids"], "words": len(w["text"].split()), "warnings": w["warnings"]}
            for s, w in zip(o["sections"], sections)
        ],
        "warnings_total": sum(len(p["warnings"]) for p in parts),
    }