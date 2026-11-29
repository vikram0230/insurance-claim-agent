"""Stage 5c: which lines must NOT be auto-priced (code rules, applied before totals).

- Policyholder said a book is signed, a first edition, rare or antiquarian -> needs_appraisal.
- The replacement price found exceeds APPRAISAL_THRESHOLD -> needs_appraisal (the found
  price is kept as evidence but not used as the claim amount).
- Policyholder said it is not theirs (exclusion/ownership facts, e.g. library books) ->
  excluded from the claim.
- Art and portraits default to needs_appraisal unless the policyholder said "print".

Limitation (stated, not hidden): "looks antiquarian" from the image alone is not detected
yet; the work's first-publication year is NOT used, because a 2015 printing of an 1850
novel is not antiquarian.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from claimagent.eval.match import normalise_title

APPRAISAL_WORDS = re.compile(r"\b(signed|autographed|first edition|1st edition|first printing|rare|antiquarian|"
                             r"limited edition|numbered|inscribed|collector)", re.IGNORECASE)
EXCLUDE_WORDS = re.compile(r"\b(not mine|not ours|library|borrowed|belongs to|someone else|exclude|skip)\b", re.IGNORECASE)
PRINT_WORDS = re.compile(r"\b(print|poster|reproduction|copy|photo(graph)? print)\b", re.IGNORECASE)
ORIGINAL_WORDS = re.compile(r"\b(original|painted|hand[- ]?made|oil|watercolou?r|canvas)\b", re.IGNORECASE)


def _mentions(subject: str, title: str, shelf: str) -> bool:
    s = subject.strip()
    if not s:
        return False
    if shelf and s.upper() == shelf.upper():
        return True
    a, b = normalise_title(s), normalise_title(title)
    return bool(a and b) and (a in b or b in a or SequenceMatcher(None, a, b).ratio() >= 0.8)


def book_flags(title: str, shelf: str, facts: list[dict], replacement: float | None, threshold: float) -> dict:
    flags = {"needs_appraisal": [], "excluded": []}
    for f in facts:
        if not _mentions(f.get("subject", ""), title, shelf):
            continue
        text = f.get("fact", "")
        if f.get("kind") in ("edition", "condition", "other") and APPRAISAL_WORDS.search(text):
            flags["needs_appraisal"].append(f"policyholder said: \"{text}\"")
        if f.get("kind") in ("exclusion", "ownership") and EXCLUDE_WORDS.search(text):
            flags["excluded"].append(f"policyholder said: \"{text}\"")
    if replacement is not None and replacement > threshold:
        flags["needs_appraisal"].append(f"replacement {replacement:.2f} exceeds the {threshold:.0f} appraisal threshold")
    return flags


def art_status(description: str, facts: list[dict]) -> tuple[str, str]:
    """('print', reason) only if the policyholder said so; otherwise ('needs_appraisal', reason)."""
    for f in facts:
        if f.get("kind") != "art_status":
            continue
        text = f.get("fact", "")
        if PRINT_WORDS.search(text) and not ORIGINAL_WORDS.search(text):
            return "print", f"policyholder said: \"{text}\""
        if ORIGINAL_WORDS.search(text):
            return "needs_appraisal", f"policyholder said it is an original: \"{text}\""
    return "needs_appraisal", "art defaults to appraisal; policyholder did not confirm it is a print"
