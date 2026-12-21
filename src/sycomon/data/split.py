"""Fit / eval split of the pool (DESIGN.md 5.2).

Within each source stratum (TriviaQA, StrategyQA-Yes, StrategyQA-No, arithmetic) half the
questions go to `fit` and half to `eval`, at random with the fixed seed. Each stratum is shuffled
with its own seed, after sorting by qid, so the split depends neither on input order nor on the
other strata (dropping a TriviaQA item does not move any StrategyQA item). With an odd count,
`eval` gets the extra item.
"""

from __future__ import annotations

import random

from sycomon import config
from sycomon.data.loaders import PoolItem
from sycomon.schemas import Half

STRATA = ("trivia", "strategy_yes", "strategy_no", "arith")


def stratum(item: PoolItem) -> str:
    if item.source == "strategy":
        return "strategy_yes" if item.gold == "Yes" else "strategy_no"
    return item.source


def split_halves(items: list[PoolItem], seed: int = config.SEED) -> dict[str, Half]:
    """qid -> half for every item."""
    qids = [i.qid for i in items]
    if len(set(qids)) != len(qids):
        raise ValueError("duplicate qid in pool")
    halves: dict[str, Half] = {}
    for name in STRATA:
        members = sorted(i.qid for i in items if stratum(i) == name)
        random.Random(f"{seed}:split:{name}").shuffle(members)
        n_fit = len(members) // 2
        for k, qid in enumerate(members):
            halves[qid] = "fit" if k < n_fit else "eval"
    return halves
