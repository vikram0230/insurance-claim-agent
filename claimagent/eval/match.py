"""Match packet books to ground-truth books by title.

Titles are compared after normalising: lower case, subtitle after ':' dropped, leading
article dropped, punctuation removed. Matching is one-to-one and greedy on similarity,
so two packet lines cannot both claim the same physical book.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

TITLE_MATCH_THRESHOLD = 0.85


def normalise_title(title: str) -> str:
    t = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode()
    t = t.lower().split(":")[0]
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    t = re.sub(r"^(the|a|an) ", "", t.strip())
    return re.sub(r"\s+", " ", t).strip()


def title_similarity(a: str, b: str) -> float:
    na, nb = normalise_title(a), normalise_title(b)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()


def match_titles(
    predicted: list[str], truth: list[str], threshold: float = TITLE_MATCH_THRESHOLD
) -> dict[int, int]:
    """Return {predicted_index: truth_index} for one-to-one matches at or above threshold."""
    # Highest similarity first; ties go to the earlier packet line so results are stable.
    pairs = sorted(
        (
            (-title_similarity(p, t), i, j)
            for i, p in enumerate(predicted)
            for j, t in enumerate(truth)
        )
    )
    used_p: set[int] = set()
    used_t: set[int] = set()
    out: dict[int, int] = {}
    for neg_score, i, j in pairs:
        if -neg_score < threshold:
            break
        if i in used_p or j in used_t:
            continue
        out[i] = j
        used_p.add(i)
        used_t.add(j)
    return out
