"""Fuzzy filename similarity (minor typos / morphology)."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path

_WORD_RE = re.compile(r"\w+", re.UNICODE)

# Common Ukrainian/Russian letter confusions for light normalization
_CHAR_FOLD = str.maketrans(
    {
        "ё": "е",
        "й": "и",
        "ї": "і",
        "є": "е",
        "ґ": "г",
    }
)


def _norm(text: str) -> str:
    return text.casefold().translate(_CHAR_FOLD)


def filename_fuzzy_score(query: str, filename: str) -> float:
    """
    Return 0..1 similarity between user query and a filename.

    Tuned for minor typos like директору/директора, премія/премия.
    """
    q = _norm(query.strip())
    if not q:
        return 0.0

    stem = _norm(Path(filename).stem)
    full = _norm(filename)

    full_score = SequenceMatcher(None, q, stem).ratio()
    full_score = max(full_score, SequenceMatcher(None, q, full).ratio() * 0.95)

    q_tokens = _WORD_RE.findall(q)
    name_tokens = _WORD_RE.findall(stem)
    if not q_tokens:
        return full_score

    token_scores: list[float] = []
    for qt in q_tokens:
        best = 0.0
        if qt in stem:
            best = 1.0
        else:
            for nt in name_tokens:
                best = max(best, SequenceMatcher(None, qt, nt).ratio())
                # Prefix tolerance (премі/премія)
                n = min(len(qt), len(nt))
                if n >= 3 and (qt.startswith(nt[: n - 1]) or nt.startswith(qt[: n - 1])):
                    best = max(best, 0.82)
                if abs(len(qt) - len(nt)) <= 2 and n >= 4:
                    best = max(best, SequenceMatcher(None, qt, nt).ratio())
        token_scores.append(best)

    token_avg = sum(token_scores) / len(token_scores)
    # All tokens should be reasonably present
    token_min = min(token_scores)
    score = 0.25 * full_score + 0.55 * token_avg + 0.20 * token_min
    return max(0.0, min(1.0, score))


def is_fuzzy_hit(query: str, filename: str, *, threshold: float = 0.72) -> bool:
    return filename_fuzzy_score(query, filename) >= threshold
