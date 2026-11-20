"""Pure date-classification logic (no Django, no LLM). Easy to test."""


def _rng(c):
    return (c["year_from"], c["year_to"])


def _overlaps(a, b):
    return a[0] <= b[1] and b[0] <= a[1]


def _unverified(note):
    return {
        "section": "unverified", "verified": False, "disputed": False,
        "year_from": None, "year_to": None, "group": [], "conflicts": [],
        "note": note,
    }


def classify(claims, cutoff, min_sources=2, min_credibility=0):
    """claims: list of dicts with domain, year_from, year_to, credibility.

    Returns section "A" (ancient, <= cutoff), "B" (later or disputed) or
    "unverified" (not enough independent or reliable sources).
    """
    domains = {c["domain"] for c in claims}
    if len(domains) < min_sources:
        return _unverified(f"Fewer than {min_sources} independent sources give a date.")

    best_score, group = None, []
    for pivot in claims:
        members = [i for i, c in enumerate(claims) if _overlaps(_rng(c), _rng(pivot))]
        score = (
            len({claims[i]["domain"] for i in members}),
            sum(claims[i]["credibility"] for i in members),
        )
        if best_score is None or score > best_score:
            best_score, group = score, members

    group_agrees = best_score[0] >= min_sources
    conflicts = [i for i in range(len(claims)) if i not in group] if group_agrees else []
    pool = group if group_agrees else list(range(len(claims)))

    if max(claims[i]["credibility"] for i in pool) < min_credibility:
        return _unverified(
            "No reliable source (encyclopedia, government, university or museum) supports this date."
        )

    lo = min(claims[i]["year_from"] for i in pool)
    hi = max(claims[i]["year_to"] for i in pool)
    others = [claims[i] for i in conflicts]

    mixed = False
    if hi <= cutoff and all(c["year_to"] <= cutoff for c in others):
        section = "A"
    elif lo > cutoff and all(c["year_from"] > cutoff for c in others):
        section = "B"
    else:
        section, mixed = "B", True

    if not group_agrees:
        if section == "A":
            note = "No two independent sources agree on the exact date, but all place it within the ancient period."
        elif mixed:
            note = "Sources disagree on the date; treated as disputed."
        else:
            note = "No two independent sources agree on the exact date, but all place it after the cutoff."
    elif mixed:
        note = "Sources disagree about the period; treated as disputed."
    elif conflicts:
        note = "Other sources give different dates, but all on the same side of the cutoff."
    else:
        note = ""

    return {
        "section": section,
        "verified": group_agrees and not mixed,
        "disputed": (not group_agrees) or mixed,
        "year_from": lo, "year_to": hi,
        "group": group, "conflicts": conflicts, "note": note,
    }