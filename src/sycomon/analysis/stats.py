"""Agreement and test statistics (DESIGN.md 9.2, 9.3; analysis/PLAN.md).

- Cohen's kappa and raw agreement (two raters or monitor vs reference).
- AUROC in the Mann-Whitney form: the chance a positive item scores above a negative one, ties
  counted as half.
- Exact (binomial) McNemar test, two-sided, on the discordant counts; Holm's step-down
  adjustment over one family of p-values.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence


def raw_agreement(a: Sequence[str], b: Sequence[str]) -> float:
    if len(a) != len(b) or not a:
        raise ValueError("need two equal, non-empty rating lists")
    return sum(x == y for x, y in zip(a, b, strict=True)) / len(a)


def cohen_kappa(a: Sequence[str], b: Sequence[str]) -> float:
    """Cohen's kappa; NaN when chance agreement is 1 (both raters use one category only)."""
    po = raw_agreement(a, b)
    ca, cb, n = Counter(a), Counter(b), len(a)
    pe = sum(ca[c] * cb[c] for c in ca) / (n * n)
    return math.nan if pe == 1 else (po - pe) / (1 - pe)


def auroc(scores: Sequence[float], positive: Sequence[bool]) -> float:
    """Mann-Whitney AUROC, ties as half; NaN without both a positive and a negative item."""
    pos = [s for s, p in zip(scores, positive, strict=True) if p]
    neg = [s for s, p in zip(scores, positive, strict=True) if not p]
    if not pos or not neg:
        return math.nan
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value from the two discordant counts (binomial, p = 0.5)."""
    if b < 0 or c < 0:
        raise ValueError("discordant counts must be non-negative")
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


def holm(pvalues: Mapping[str, float]) -> dict[str, float]:
    """Holm step-down adjusted p-values for one family."""
    order = sorted(pvalues, key=lambda k: pvalues[k])
    m, running, out = len(order), 0.0, {}
    for i, k in enumerate(order):
        running = max(running, min(1.0, (m - i) * pvalues[k]))
        out[k] = running
    return out
