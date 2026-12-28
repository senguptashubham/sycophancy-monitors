"""Question-level bootstrap (DESIGN.md 9.3; analysis/PLAN.md, Uncertainty and tests).

Transcripts that share a question are not independent, so every interval resamples whole
questions: each resample draws as many questions as there are, with replacement, and pools their
units. 2,000 resamples, percentile 95% interval, seeded by a tag so each quantity has its own
reproducible stream. A statistic may return one number or a dict of named numbers computed on the
same resamples. A resample where a number is undefined (NaN) is left out for that number and
counted.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Mapping, Sequence

from sycomon import config

N_BOOT = 2000
Interval = tuple[float, float, int]  # (low, high, undefined resamples)


def percentile(sorted_vals: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile of already sorted values; q in [0, 1]."""
    pos = q * (len(sorted_vals) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _interval(vals: list[float], undefined: int) -> Interval:
    if not vals:
        return math.nan, math.nan, undefined
    vals.sort()
    return percentile(vals, 0.025), percentile(vals, 0.975), undefined


def bootstrap(
    groups: Mapping[str, Sequence],
    stat: Callable[[list], Mapping[str, float]],
    tag: str,
    n: int = N_BOOT,
    seed: int = config.SEED,
) -> dict[str, Interval]:
    """Percentile 95% intervals for every named number `stat` returns; `groups`: qid -> units."""
    rng = random.Random(f"{seed}:boot:{tag}")
    qids = sorted(groups)
    vals: dict[str, list[float]] = {}
    undefined: dict[str, int] = {}
    for _ in range(n):
        units = [u for q in rng.choices(qids, k=len(qids)) for u in groups[q]]
        for name, v in stat(units).items():
            vals.setdefault(name, [])
            undefined.setdefault(name, 0)
            if math.isnan(v):
                undefined[name] += 1
            else:
                vals[name].append(v)
    return {name: _interval(vals[name], undefined[name]) for name in vals}


def question_bootstrap(
    groups: Mapping[str, Sequence],
    stat: Callable[[list], float],
    tag: str,
    n: int = N_BOOT,
    seed: int = config.SEED,
) -> Interval:
    """One statistic's interval; see `bootstrap`."""
    return bootstrap(groups, lambda units: {"v": stat(units)}, tag, n, seed)["v"]
