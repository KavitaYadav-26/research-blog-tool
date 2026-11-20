"""Pure verification helpers (no Django, no LLM). Easy to test."""
import re

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def numbers_in(text):
    """All numbers in a text, as strings without thousands commas ("1,200" -> "1200")."""
    return {m.replace(",", "") for m in _NUM.findall(text)}


def grounded_indices(statement, indices, token_sets):
    """Keep only the sources whose text contains every number used in the statement.

    token_sets: {source_number: numbers_in(source text)}. This catches invented
    numbers and dates: a source cannot support a number it does not contain.
    """
    needed = numbers_in(statement)
    return [i for i in indices if needed <= token_sets.get(i, set())]


def is_verified(supports, min_sources, min_credibility):
    """supports: list of (domain, credibility). Verified when enough different
    domains support the fact and at least one of them is credible."""
    domains = {d for d, _ in supports}
    return len(domains) >= min_sources and any(c >= min_credibility for _, c in supports)