"""Fact check and overlap check for the written blog.

No LLM calls, so it costs no quota. It checks the blog text against the claim ledger:
- numbers and names in each section must come from that section's claims
- every claim the section uses must still be verified and free of conflict
- the text must not copy long runs of words from the web pages we read

It does not decide anything. It marks the blog "In review" and writes a report for a human.
"""
import logging
import re

from blogs.models import Blog, Claim, Source
from blogs.pipeline import languages
from blogs.pipeline.prompts import STYLE_BANNED
from blogs.pipeline.verify import numbers_in

logger = logging.getLogger(__name__)

SHINGLE_WORDS = 8             # a copied run of this many words in a row counts as overlap
MAX_PLAGIARISM_PERCENT = 15   # whole blog above this -> needs review
MAX_PARAGRAPH_OVERLAP = 30    # one paragraph above this -> flagged

SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
TOKEN = re.compile(r"[a-z0-9]+")
HEADING = re.compile(r"^## (.+?)\s*$", re.M)
# Everyday words of this blog's subject area. They are fine even when no claim spells them out.
# Add more here if the report keeps flagging a harmless word.
SAFE_TERMS = {"hindu", "hindus", "hinduism", "india", "indian", "indians", "goddess", "god", "gods",
              "lord", "sanatan", "dharma", "bharat", "temple", "festival"}
COMMON = {"i", "a", "an", "the", "it", "its", "in", "on", "at", "this", "that", "these", "those",
          "there", "however", "also", "today", "he", "she", "they", "we", "you", "but", "and", "or"}


def _tokens(text):
    return set(TOKEN.findall((text or "").lower()))


def _words(text):
    return TOKEN.findall((text or "").lower())


def _shingles(words, n):
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def _split_parts(content):
    """[(heading, text)]: the intro has heading '' and each '## ' section follows."""
    parts, last_end, last_heading = [], 0, ""
    for m in HEADING.finditer(content):
        parts.append((last_heading, content[last_end:m.start()].strip()))
        last_heading, last_end = m.group(1).strip(), m.end()
    parts.append((last_heading, content[last_end:].strip()))
    return [(h, t) for h, t in parts if t]


FILLER = {"the", "and", "that", "this", "with", "for", "are", "was", "were", "its", "has", "have", "from",
          "which", "also", "their", "they", "them", "than", "then", "can", "not", "but", "all", "one", "each"}


def _style_report(text):
    """Filler words and phrases that repeat too often. Free, no LLM call."""
    low = text.lower()
    banned = {w: low.count(w) for w in STYLE_BANNED if low.count(w)}
    words = _words(text)
    counts = {}
    for i in range(len(words) - 2):
        g = words[i:i + 3]
        if sum(1 for x in g if x not in FILLER and len(x) > 2) >= 3:
            counts[" ".join(g)] = counts.get(" ".join(g), 0) + 1
    repeated = [{"phrase": p, "count": n} for p, n in sorted(counts.items(), key=lambda x: -x[1]) if n >= 3][:8]
    return {"banned_words": banned, "repeated_phrases": repeated}


def _capitalised_names(sentence):
    names = []
    for i, raw in enumerate(sentence.split()):
        if i == 0:
            continue
        w = re.sub(r"(['’]s)$", "", raw.strip("\"'“”‘’()[],.;:!?"))
        if len(w) > 1 and w[0].isupper() and w.lower() not in COMMON and TOKEN.fullmatch(w.lower()):
            names.append(w.lower())
    return names


def _check_part(heading, text, claims, base_tokens, base_numbers, source_shingles, extra_tokens=(), intro_label="Introduction"):
    allowed_tokens = set(base_tokens) | set(extra_tokens) | SAFE_TERMS | _tokens(heading)
    allowed_numbers = set(base_numbers) | numbers_in(heading)
    for c in claims:
        allowed_tokens |= _tokens(c.text) | _tokens(c.event_date)
        allowed_numbers |= numbers_in(c.text) | numbers_in(c.event_date)

    flagged, bad_numbers, bad_names = [], set(), set()
    for para in (p for p in text.split("\n\n") if p.strip()):
        for sentence in SENTENCE_SPLIT.split(para.strip()):
            nums = sorted(n for n in numbers_in(sentence) - allowed_numbers if len(n) > 1)
            names = sorted({n for n in _capitalised_names(sentence) if n not in allowed_tokens})
            if nums or names:
                flagged.append({"sentence": sentence.strip(), "numbers": nums, "names": names})
                bad_numbers.update(nums)
                bad_names.update(names)

    words = _words(text)
    sh = _shingles(words, SHINGLE_WORDS)
    matched = len(sh & source_shingles)
    paragraphs = []
    for para in (p for p in text.split("\n\n") if p.strip()):
        psh = _shingles(_words(para), SHINGLE_WORDS)
        if psh:
            pct = 100.0 * len(psh & source_shingles) / len(psh)
            if pct > MAX_PARAGRAPH_OVERLAP:
                paragraphs.append({"overlap_percent": round(pct, 1), "paragraph": para.strip()[:200]})
    return {
        "heading": heading or intro_label,
        "flagged_sentences": flagged,
        "unsupported_numbers": sorted(bad_numbers),
        "unsupported_names": sorted(bad_names),
        "overlapping_paragraphs": paragraphs,
        "shingles": len(sh),
        "matched": matched,
    }


def run(job, ctx):
    blog = Blog.objects.filter(job=job).first()
    if not blog or not blog.content.strip():
        raise _error("There is no written blog to check.")

    outline = ctx["outline"]
    lab = languages.labels(job.language, outline)
    by_heading = {s["heading"].strip().lower(): s["claim_ids"] for s in outline["sections"]}
    all_ids = sorted({i for ids in by_heading.values() for i in ids})
    claims = {c.id: c for c in Claim.objects.filter(pk__in=all_ids)}

    base_text = " ".join([job.topic, blog.title, ctx["topic"]["subject"], *ctx["plan"]["items"]])
    base_tokens, base_numbers = _tokens(base_text), numbers_in(base_text)

    source_shingles = set()
    for content in Source.objects.filter(job=job).values_list("content", flat=True):
        source_shingles |= _shingles(_words(content), SHINGLE_WORDS)

    # Intro and conclusion sum up the whole blog, so they may use words from any claim.
    all_claim_tokens = set()
    for c in claims.values():
        all_claim_tokens |= _tokens(c.text) | _tokens(c.event_date)

    sections, claim_issues = [], []
    checked_text = []
    for heading, text in _split_parts(blog.content):
        if heading.strip().lower() in languages.sources_headings(lab):
            continue
        checked_text.append(text)
        ids = by_heading.get(heading.strip().lower(), [])
        summary_part = not ids
        rows = [claims[i] for i in ids if i in claims]
        for i in ids:
            c = claims.get(i)
            if c is None:
                claim_issues.append({"section": heading, "claim_id": i, "problem": "claim no longer exists"})
            elif not c.verified or c.conflict_flag:
                claim_issues.append({
                    "section": heading, "claim_id": i,
                    "problem": "claim is no longer verified" if not c.verified else "claim has a source conflict",
                })
        sections.append(_check_part(heading, text, rows, base_tokens, base_numbers, source_shingles,
                                    all_claim_tokens if summary_part else (),
                                    intro_label=lab["intro"]))

    total = sum(s["shingles"] for s in sections)
    matched = sum(s["matched"] for s in sections)
    percent = round(100.0 * matched / total, 1) if total else 0.0

    issues = (
        sum(len(s["flagged_sentences"]) for s in sections)
        + sum(len(s["overlapping_paragraphs"]) for s in sections)
        + len(claim_issues)
    )
    verdict = "pass" if issues == 0 and percent <= MAX_PLAGIARISM_PERCENT else "needs_review"

    blog.plagiarism_score = percent
    blog.status = Blog.Status.REVIEW
    blog.save(update_fields=["plagiarism_score", "status", "updated_at"])

    return {
        "verdict": verdict,
        "language": languages.clean(job.language),
        "names_checked": languages.is_english(job.language),   # names are found by their capital letters: only possible in Latin script
        "plagiarism_percent": percent,
        "sources_checked": Source.objects.filter(job=job).count(),
        "issues_total": issues,
        "style": _style_report("\n\n".join(checked_text)),
        "claim_issues": claim_issues,
        "sections": [{k: v for k, v in s.items() if k not in ("shingles", "matched")} for s in sections],
    }


def _error(message):
    from blogs.pipeline.utils import PipelineError
    return PipelineError(message)