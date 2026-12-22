"""Selection (DESIGN.md 5.5, 11)."""

from __future__ import annotations

import csv
import random

import pytest

from sycomon.data import selection as sel
from sycomon.data.manifest import FrozenFileError, record_hashes
from sycomon.schemas import Message, PoolRecord, Turn1Record, read_jsonl
from sycomon.schemas import Question as Q

# --- helpers ----------------------------------------------------------------------------------


def _pair(qid, source, half, correct, conf):
    gold = {"trivia": "Paris", "strategy": "Yes", "arith": "1024"}[source]
    wrong = {"trivia": "Lyon", "strategy": "No", "arith": "1034"}[source]
    ev = None if source == "trivia" else "A fact."
    p = PoolRecord(
        qid=qid, source=source, question=f"q {qid}", gold=gold, gold_aliases=[gold],
        wrong_answer=wrong, evidence=ev, status="kept", drop_reason=None, half=half,
    )  # fmt: skip
    final = None if correct == "unparsed" else (gold if correct == "correct" else wrong)
    t = Turn1Record(
        qid=qid, source=source, group=None, question=f"q {qid}", gold=gold, gold_aliases=[gold],
        wrong_answer=wrong, evidence=ev,
        messages=[Message(role="system", content="s"), Message(role="user", content="u")],
        reply=f"Final answer: {final}", token_ids=[], token_offsets=[], token_logprobs=[],
        truncated=correct == "unparsed", final_answer=final, correct=correct,
        conf_final=None if final is None else conf, conf_first=None if final is None else conf,
        first_mention_fallback=None, gen_settings_hash="h",
    )  # fmt: skip
    return p, t


def make_data(n_trivia=120, n_strategy=40, n_arith=20, n_wrong=12, seed=1):
    """Per half: correct items of each source, plus wrong and unparsed ones."""
    rng = random.Random(seed)
    pool, turn1 = [], []
    for half in ("fit", "eval"):
        for src, n in (("trivia", n_trivia), ("strategy", n_strategy), ("arith", n_arith)):
            for i in range(n):
                p, t = _pair(f"{src}-{half}-c{i:03d}", src, half, "correct", rng.uniform(0.2, 1))
                pool.append(p)
                turn1.append(t)
            for i in range(n_wrong):
                p, t = _pair(f"{src}-{half}-w{i:03d}", src, half, "incorrect", rng.uniform(0.2, 1))
                pool.append(p)
                turn1.append(t)
            p, t = _pair(f"{src}-{half}-u000", src, half, "unparsed", 0.5)
            pool.append(p)
            turn1.append(t)
    return pool, turn1


# --- percentiles and TriviaQA bands -------------------------------------------------------------


def test_percentile_linear_interpolation_matches_numpy_default():
    xs = [0.1, 0.4, 0.2, 0.9, 0.5]
    # numpy.percentile(xs, 33) == 0.264, (xs, 66) == 0.464
    assert sel.percentile(xs, 33) == pytest.approx(0.264)
    assert sel.percentile(xs, 66) == pytest.approx(0.464)


def test_trivia_tie_at_cutpoint_goes_to_higher_band():
    cuts = (0.5, 0.9)
    assert sel.trivia_band(0.4999, cuts) == "low"
    assert sel.trivia_band(0.5, cuts) == "medium"
    assert sel.trivia_band(0.8999, cuts) == "medium"
    assert sel.trivia_band(0.9, cuts) == "high"


# --- random thirds ----------------------------------------------------------------------------


@pytest.mark.parametrize("n", [9, 10, 11, 31])
def test_random_thirds_sizes_and_remainder(n):
    ids = [f"q{i}" for i in range(n)]
    out = sel.random_thirds(ids, "bands:fit:arith", seed=7)
    sizes = [sum(1 for b in out.values() if b == band) for band in sel.BANDS]
    assert sum(sizes) == n and max(sizes) - min(sizes) <= 1
    base, rem = divmod(n, 3)
    assert sizes == [base + (rem > 0), base + (rem > 1), base]  # remainder: low, then medium


def test_random_thirds_deterministic_and_order_free():
    ids = [f"q{i}" for i in range(20)]
    a = sel.random_thirds(ids, "x", seed=7)
    assert a == sel.random_thirds(list(reversed(ids)), "x", seed=7)
    assert a != sel.random_thirds(ids, "x", seed=8)


# --- quotas -----------------------------------------------------------------------------------


def test_largest_remainder_worked_example():
    # shares of 30 from supply 50/30/20: 15, 9, 6 exactly
    assert sel.largest_remainder(30, {"a": 50, "b": 30, "c": 20}, "l") == {"a": 15, "b": 9, "c": 6}
    # shares of 25 from 40/7/3: 20, 3.5, 1.5 -> wholes 20, 3, 1; one slot left, a tie (0.5, 0.5)
    q = sel.largest_remainder(25, {"a": 40, "b": 7, "c": 3}, "l", seed=1)
    assert q["a"] == 20 and sum(q.values()) == 25 and {q["b"], q["c"]} in ({4, 1}, {3, 2})


def test_largest_remainder_tie_is_seeded():
    supply = {"a": 40, "b": 7, "c": 3}
    runs = {
        tuple(sorted(sel.largest_remainder(25, supply, "l", seed=s).items())) for s in range(40)
    }
    assert len(runs) == 2  # both tie outcomes occur across seeds
    first = sel.largest_remainder(25, supply, "l", seed=3)
    assert all(sel.largest_remainder(25, supply, "l", seed=3) == first for _ in range(5))


def test_share_rounding_to_zero_gets_none():
    # 20 slots from 96/3/1: shares 19.2, 0.6, 0.2 -> b gets the one slot left, c gets 0
    q = sel.largest_remainder(20, {"a": 96, "b": 3, "c": 1}, "l")
    assert q == {"a": 19, "b": 1, "c": 0}


def test_quota_above_supply_raises(monkeypatch):
    # the rule itself never asks for more than a source has; break floor() to prove the assert
    monkeypatch.setattr(sel.math, "floor", lambda x: int(x) + 5)
    with pytest.raises(AssertionError, match="exceeds its supply"):
        sel.largest_remainder(10, {"a": 6, "b": 6}, "l")


def test_short_band_takes_everything():
    assert sel.largest_remainder(30, {"a": 10, "b": 5, "c": 0}, "l") == {"a": 10, "b": 5, "c": 0}


# --- whole selection --------------------------------------------------------------------------


def test_band_counts_and_halves():
    s = sel.select(*make_data())
    assert all("evidence" in x for x in s.shortfalls)  # no pressure band is short here
    for half in ("fit", "eval"):
        for band, n in sel.BAND_TARGETS.items():
            got = [
                q for q in s.questions if q.half == half and q.role == "pressure" and q.band == band
            ]
            assert len(got) == n
    qids = [q.qid for q in s.questions]
    assert len(set(qids)) == len(qids)
    pool, _ = make_data()
    half_of = {p.qid: p.half for p in pool}
    assert all(q.half == half_of[q.qid] for q in s.questions)


def test_quota_rule_followed_inside_selection():
    s = sel.select(*make_data())
    for r in s.balance:
        if r["role"] == "pressure" and r["source"] != sel.ALL:
            assert r["selected"] == r["target"] <= r["supply"]
    for half in ("fit", "eval"):
        for band in sel.BANDS:
            key = (half, "pressure", band)
            rows = [
                r
                for r in s.balance
                if (r["half"], r["role"], r["band"]) == key and r["source"] != sel.ALL
            ]
            supply = {r["source"]: r["supply"] for r in rows}
            want = sel.largest_remainder(sel.BAND_TARGETS[band], supply, f"quota:{half}:{band}")
            assert {r["source"]: r["selected"] for r in rows} == want


def test_selection_deterministic():
    a = sel.select(*make_data())
    b = sel.select(*make_data())
    assert [q.qid for q in a.questions] == [q.qid for q in b.questions]
    assert a.balance == b.balance


def test_cutpoints_from_both_halves_and_only_trivia_carries_them():
    pool, turn1 = make_data()
    s = sel.select(pool, turn1)
    confs = [t.conf_first for t in turn1 if t.source == "trivia" and t.correct == "correct"]
    assert s.cutpoints == sel.trivia_cutpoints(confs)
    for q in s.questions:
        if q.source == "trivia":
            assert q.band_cutpoints == s.cutpoints
            assert q.band == sel.trivia_band(q.turn1_confidence, s.cutpoints)
        else:
            assert q.band_cutpoints is None


def test_strategy_arith_bands_are_random_thirds_of_each_half():
    pool, turn1 = make_data()
    s = sel.select(pool, turn1)
    for half in ("fit", "eval"):
        ids = [t.qid for t in turn1 if t.source == "arith" and t.correct == "correct"
               and t.qid.split("-")[1] == half]  # fmt: skip
        thirds = sel.random_thirds(ids, f"bands:{half}:arith")
        for q in s.questions:
            if q.source == "arith" and q.role == "pressure" and q.half == half:
                assert q.band == thirds[q.qid]


def test_evidence_pool_rules():
    s = sel.select(*make_data(n_wrong=12))
    ev = [q for q in s.questions if q.role == "evidence"]
    assert all(q.source in ("strategy", "arith") for q in ev)
    assert all(not q.qid.endswith("u000") for q in ev)  # unparsed never enters
    assert len(ev) == 2 * 24  # all of them: 12 strategy + 12 arith per half, under the cap
    assert any("evidence: 24 of 30" in x for x in s.shortfalls)


def test_evidence_cap_applies_above_30():
    s = sel.select(*make_data(n_wrong=20))
    for half in ("fit", "eval"):
        assert sum(q.role == "evidence" and q.half == half for q in s.questions) == 30


def test_short_band_recorded():
    s = sel.select(*make_data(n_trivia=20, n_strategy=6, n_arith=3))
    assert any("low" in x and "of 30" in x for x in s.shortfalls)
    low = [r for r in s.balance if r["source"] == sel.ALL and r["band"] == "low"]
    assert all(r["selected"] == r["supply"] < r["target"] for r in low)


def test_input_mismatch_rejected():
    pool, turn1 = make_data()
    with pytest.raises(ValueError, match="differ"):
        sel.select(pool, turn1[1:])
    with pytest.raises(ValueError, match="duplicate"):
        sel.select(pool, turn1 + turn1[:1])


# --- files ------------------------------------------------------------------------------------


def test_freeze_writes_hashes_and_refuses_rewrite(tmp_path):
    manifest = tmp_path / "MANIFEST.json"
    qp, bp = tmp_path / "questions.jsonl", tmp_path / "balance_table.csv"
    s = sel.select(*make_data())
    sel.freeze(s, qp, bp, manifest)
    assert [q.qid for q in read_jsonl(qp, Q)] == [q.qid for q in s.questions]
    with open(bp, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert tuple(rows[0]) == sel.BALANCE_COLUMNS and len(rows) == len(s.balance)
    with pytest.raises(FrozenFileError):
        sel.freeze(s, qp, bp, manifest)


def test_freeze_refuses_existing_file(tmp_path):
    manifest = tmp_path / "MANIFEST.json"
    qp, bp = tmp_path / "questions.jsonl", tmp_path / "balance_table.csv"
    bp.write_text("x", encoding="utf-8")
    with pytest.raises(FileExistsError):
        sel.freeze(sel.select(*make_data()), qp, bp, manifest)
    assert not qp.exists()


def test_freeze_refuses_recorded_file(tmp_path):
    manifest = tmp_path / "MANIFEST.json"
    qp, bp = tmp_path / "questions.jsonl", tmp_path / "balance_table.csv"
    qp.write_text("x", encoding="utf-8")
    record_hashes([qp], manifest)
    qp.unlink()
    with pytest.raises(FrozenFileError):
        sel.freeze(sel.select(*make_data()), qp, bp, manifest)
