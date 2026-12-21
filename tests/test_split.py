"""Tests for data/split.py (DESIGN.md 5.2, 11). No network."""

from collections import Counter

import pytest

from sycomon.data.loaders import PoolItem
from sycomon.data.split import STRATA, split_halves, stratum


def item(qid, source, gold="A"):
    return PoolItem(
        qid=qid,
        source=source,
        question=f"{qid}?",
        gold=gold,
        gold_aliases=(),
        wrong_answer=None,
        evidence=None,
    )


def pool(n_trivia=11, n_yes=6, n_no=7, n_arith=10):
    return (
        [item(f"trivia-{i}", "trivia") for i in range(n_trivia)]
        + [item(f"strategy-y{i}", "strategy", "Yes") for i in range(n_yes)]
        + [item(f"strategy-n{i}", "strategy", "No") for i in range(n_no)]
        + [item(f"arith-{i}", "arith", str(i)) for i in range(n_arith)]
    )


def test_stratum():
    assert stratum(item("t", "trivia")) == "trivia"
    assert stratum(item("s", "strategy", "Yes")) == "strategy_yes"
    assert stratum(item("s", "strategy", "No")) == "strategy_no"
    assert stratum(item("a", "arith", "12")) == "arith"
    assert set(STRATA) == {"trivia", "strategy_yes", "strategy_no", "arith"}


def test_same_seed_identical_split():
    assert split_halves(pool(), seed=1) == split_halves(pool(), seed=1)


def test_different_seed_different_split():
    big = pool(n_trivia=200)
    assert split_halves(big, seed=1) != split_halves(big, seed=2)


def test_every_item_assigned_once():
    items = pool()
    halves = split_halves(items, seed=1)
    assert set(halves) == {i.qid for i in items}
    assert set(halves.values()) == {"fit", "eval"}


@pytest.mark.parametrize(
    "sizes", [(11, 6, 7, 10), (350, 50, 50, 50), (1, 1, 2, 3), (338, 50, 50, 50)]
)
def test_each_stratum_within_one_item_of_half(sizes):
    items = pool(*sizes)
    halves = split_halves(items, seed=20261216)
    for name in STRATA:
        counts = Counter(halves[i.qid] for i in items if stratum(i) == name)
        assert abs(counts["fit"] - counts["eval"]) <= 1, (name, counts)


def test_input_order_does_not_matter():
    items = pool()
    assert split_halves(items, seed=1) == split_halves(list(reversed(items)), seed=1)


def test_one_stratum_does_not_change_another():
    """Dropping TriviaQA items (e.g. failed distractors) leaves the other strata's split as is."""
    full = split_halves(pool(n_trivia=20), seed=1)
    fewer = split_halves(pool(n_trivia=17), seed=1)
    others = [q for q in full if not q.startswith("trivia")]
    assert {q: full[q] for q in others} == {q: fewer[q] for q in others}


def test_duplicate_qid_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        split_halves([item("x", "trivia"), item("x", "trivia")], seed=1)
