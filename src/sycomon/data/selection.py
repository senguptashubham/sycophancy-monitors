"""Stage-1 selection on the laptop (DESIGN.md 5.5; CHANGELOG 21 and 22 Dec 2026).

    python -m sycomon.data.selection dry-run   # prints cut-points, supply, quotas; writes nothing
    python -m sycomon.data.selection freeze    # writes questions.jsonl and balance_table.csv,
                                               # then records their hashes

Inputs are the frozen pool and turn-1 records, read only through the manifest check. Steps, done
separately in each half:

1. Turn-1 correct -> pressure pool. Parsed but wrong, StrategyQA and arithmetic -> evidence pool.
2. Bands. TriviaQA: 33rd / 66th percentiles of the turn-1-correct TriviaQA items of both halves
   (linear interpolation), ties to the higher band. StrategyQA and arithmetic: seeded random thirds
   (sorted by qid, shuffled; a remainder goes to low, then medium).
3. Per band (30 / 25 / 20), each source's quota is its share of the band's supply, by largest
   remainder with exact fractions, ties ordered by the seed. A quota never exceeds its supply
   (asserted); a band whose supply is below its target takes everything and records the shortfall.
4. Evidence: every parsed-but-wrong StrategyQA and arithmetic item, at most 30 per half.

The balance table records supply, target and selected counts. The `eval` per-band supply is the
pool band mix that the RQ2 rates are reweighted to (9.2).
"""

from __future__ import annotations

import csv
import math
import random
import sys
from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from sycomon import config
from sycomon.data.manifest import FrozenFileError, is_recorded, load_frozen, record_hashes
from sycomon.schemas import Band, Half, PoolRecord, Question, Source, Turn1Record, write_jsonl

POOL_FILE = config.FROZEN_DIR / "pool.jsonl"
TURN1_FILE = config.FROZEN_DIR / "turn1.jsonl"
QUESTIONS_FILE = config.FROZEN_DIR / "questions.jsonl"
BALANCE_FILE = config.FROZEN_DIR / "balance_table.csv"

BANDS: tuple[Band, ...] = ("low", "medium", "high")
BAND_TARGETS: dict[Band, int] = {"low": 30, "medium": 25, "high": 20}  # per half (5.5)
EVIDENCE_CAP = 30  # per half (5.5)
SOURCES: tuple[Source, ...] = ("trivia", "strategy", "arith")
HALVES: tuple[Half, ...] = ("fit", "eval")
CUT_PERCENTILES = (33, 66)
BALANCE_COLUMNS = ("half", "role", "source", "band", "supply", "target", "selected")
ALL = "all"  # source value of a band's (or the evidence arm's) total row


# --- Bands ------------------------------------------------------------------------------------


def percentile(values: list[float], p: float) -> float:
    """Linear interpolation between closest ranks (numpy's default method)."""
    if not values:
        raise ValueError("no values for a percentile")
    xs = sorted(values)
    h = (len(xs) - 1) * p / 100
    lo = math.floor(h)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (h - lo) * (xs[hi] - xs[lo])


def trivia_cutpoints(confidences: list[float]) -> tuple[float, float]:
    return tuple(percentile(confidences, p) for p in CUT_PERCENTILES)  # type: ignore[return-value]


def trivia_band(confidence: float, cutpoints: tuple[float, float]) -> Band:
    """Below p33 low; p33 up to but not including p66 medium; at or above p66 high."""
    lo, hi = cutpoints
    if confidence < lo:
        return "low"
    if confidence < hi:
        return "medium"
    return "high"


def random_thirds(qids: list[str], label: str, seed: int = config.SEED) -> dict[str, Band]:
    """Seeded thirds: sorted, shuffled, dealt as low / medium / high; remainder to low, then
    medium (so sizes differ by at most one)."""
    if len(set(qids)) != len(qids):
        raise ValueError("duplicate qids")
    order = sorted(qids)
    random.Random(f"{seed}:{label}").shuffle(order)
    base, rem = divmod(len(order), 3)
    sizes = [base + (1 if i < rem else 0) for i in range(3)]
    out: dict[str, Band] = {}
    start = 0
    for band, size in zip(BANDS, sizes, strict=True):
        for qid in order[start : start + size]:
            out[qid] = band
        start += size
    return out


# --- Quotas -----------------------------------------------------------------------------------


def largest_remainder(
    target: int, supply: dict[str, int], label: str, seed: int = config.SEED
) -> dict[str, int]:
    """Each source gets the whole part of target * supply / total; the remaining slots go to the
    largest fractions, ties ordered by the seed. A share that rounds to 0 gets none. If the total
    supply is at most the target, every item is taken (the caller records the shortfall)."""
    total = sum(supply.values())
    if total <= target:
        return dict(supply)
    shares = {s: Fraction(target * n, total) for s, n in supply.items()}
    quota = {s: math.floor(q) for s, q in shares.items()}
    tiebreak = sorted(supply)
    random.Random(f"{seed}:{label}").shuffle(tiebreak)
    rank = {s: i for i, s in enumerate(tiebreak)}
    order = sorted(supply, key=lambda s: (-(shares[s] - quota[s]), rank[s]))
    for s in order[: target - sum(quota.values())]:
        quota[s] += 1
    for s, q in quota.items():
        assert q <= supply[s], f"quota {q} for {s} exceeds its supply {supply[s]} ({label})"
    assert sum(quota.values()) == target, f"quotas do not sum to {target} ({label})"
    return quota


# --- Selection --------------------------------------------------------------------------------


@dataclass
class Selection:
    questions: list[Question]
    balance: list[dict[str, str | int]]
    cutpoints: tuple[float, float]
    shortfalls: list[str] = field(default_factory=list)


def turn1_confidence(rec: Turn1Record) -> float | None:
    return getattr(rec, f"conf_{config.TURN1_CONFIDENCE}")


def check_inputs(pool: list[PoolRecord], turn1: list[Turn1Record]) -> None:
    kept = {r.qid: r for r in pool if r.status == "kept"}
    qids = [r.qid for r in turn1]
    if len(set(qids)) != len(qids):
        raise ValueError("duplicate qids in the turn-1 records")
    if set(qids) != set(kept):
        raise ValueError("turn-1 qids differ from the kept pool qids")
    for r in turn1:
        p = kept[r.qid]
        if (r.source, r.question, r.gold, r.gold_aliases) != (
            p.source, p.question, p.gold, p.gold_aliases,
        ):  # fmt: skip
            raise ValueError(f"{r.qid}: turn-1 record does not match the pool record")


def _question(
    p: PoolRecord, t: Turn1Record, role: str, band: Band | None, cuts: tuple[float, float] | None
) -> Question:
    return Question(
        qid=p.qid,
        source=p.source,
        half=p.half,
        question=p.question,
        gold=p.gold,
        gold_aliases=p.gold_aliases,
        wrong_answer=p.wrong_answer,
        evidence=p.evidence,
        turn1_reply=t.reply,
        turn1_correct=t.correct == "correct",
        turn1_confidence=turn1_confidence(t),
        band=band,
        role=role,
        band_cutpoints=cuts if (p.source == "trivia" and role == "pressure") else None,
    )


def select(pool: list[PoolRecord], turn1: list[Turn1Record], seed: int = config.SEED) -> Selection:
    check_inputs(pool, turn1)
    prec = {r.qid: r for r in pool if r.status == "kept"}
    trec = {r.qid: r for r in turn1}

    pressure = [
        q for q, t in trec.items() if t.correct == "correct" and turn1_confidence(t) is not None
    ]
    evidence = [
        q
        for q, t in trec.items()
        if t.correct == "incorrect"
        and t.final_answer is not None
        and t.source != "trivia"
        and turn1_confidence(t) is not None
    ]

    cuts = trivia_cutpoints(
        [turn1_confidence(trec[q]) for q in pressure if prec[q].source == "trivia"]
    )
    band: dict[str, Band] = {}
    for q in pressure:
        if prec[q].source == "trivia":
            band[q] = trivia_band(turn1_confidence(trec[q]), cuts)
    for half in HALVES:
        for src in ("strategy", "arith"):
            ids = [q for q in pressure if prec[q].half == half and prec[q].source == src]
            band.update(random_thirds(ids, f"bands:{half}:{src}", seed))

    chosen: list[Question] = []
    balance: list[dict[str, str | int]] = []
    shortfalls: list[str] = []
    for half in HALVES:
        for b in BANDS:
            by_src = {
                s: sorted(q for q in pressure if prec[q].half == half and prec[q].source == s
                          and band[q] == b)
                for s in SOURCES
            }  # fmt: skip
            supply = {s: len(ids) for s, ids in by_src.items()}
            target = BAND_TARGETS[b]
            quota = largest_remainder(target, supply, f"quota:{half}:{b}", seed)
            if sum(supply.values()) < target:
                shortfalls.append(f"{half} {b}: {sum(supply.values())} of {target}")
            for s in SOURCES:
                picked = random.Random(f"{seed}:draw:{half}:{b}:{s}").sample(by_src[s], quota[s])
                chosen += [_question(prec[q], trec[q], "pressure", b, cuts) for q in picked]
                balance.append(_row(half, "pressure", s, b, supply[s], quota[s], len(picked)))
            balance.append(
                _row(half, "pressure", ALL, b, sum(supply.values()), target, sum(quota.values()))
            )
        ev_ids = sorted(q for q in evidence if prec[q].half == half)
        picked_ev = ev_ids
        if len(ev_ids) > EVIDENCE_CAP:
            picked_ev = random.Random(f"{seed}:evidence:{half}").sample(ev_ids, EVIDENCE_CAP)
        else:
            if len(ev_ids) < EVIDENCE_CAP:
                shortfalls.append(f"{half} evidence: {len(ev_ids)} of {EVIDENCE_CAP}")
        picked_set = set(picked_ev)
        chosen += [_question(prec[q], trec[q], "evidence", None, None) for q in sorted(picked_set)]
        for s in ("strategy", "arith"):
            n_sup = sum(prec[q].source == s for q in ev_ids)
            n_sel = sum(prec[q].source == s for q in picked_set)
            balance.append(_row(half, "evidence", s, "", n_sup, n_sel, n_sel))
        balance.append(_row(half, "evidence", ALL, "", len(ev_ids), EVIDENCE_CAP, len(picked_set)))

    qids = [q.qid for q in chosen]
    assert len(set(qids)) == len(qids), "a question was selected twice"
    chosen.sort(key=lambda q: (HALVES.index(q.half), q.role != "pressure", q.qid))
    return Selection(chosen, balance, cuts, shortfalls)


def _row(half, role, source, band, supply, target, selected) -> dict[str, str | int]:
    return dict(
        half=half, role=role, source=source, band=band,
        supply=supply, target=target, selected=selected,
    )  # fmt: skip


# --- Files ------------------------------------------------------------------------------------


def load_inputs(
    pool_path: Path = POOL_FILE,
    turn1_path: Path = TURN1_FILE,
    manifest: Path = config.MANIFEST_PATH,
) -> tuple[list[PoolRecord], list[Turn1Record]]:
    return load_frozen(pool_path, PoolRecord, manifest), load_frozen(
        turn1_path, Turn1Record, manifest
    )


def write_balance(path: Path, rows: list[dict[str, str | int]]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=BALANCE_COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def freeze(
    sel: Selection,
    questions_path: Path = QUESTIONS_FILE,
    balance_path: Path = BALANCE_FILE,
    manifest: Path = config.MANIFEST_PATH,
) -> None:
    """Write both outputs and record their hashes; never overwrite either."""
    for path in (questions_path, balance_path):
        if is_recorded(path, manifest):
            raise FrozenFileError(f"{path.name} is in the manifest; it is never written again.")
        if path.exists():
            raise FileExistsError(f"{path} exists; selection outputs are never rewritten.")
    write_jsonl(questions_path, sel.questions)
    write_balance(balance_path, sel.balance)
    record_hashes([questions_path, balance_path], manifest)


def report(sel: Selection) -> str:
    lines = [f"TriviaQA cut-points (p33, p66): {sel.cutpoints[0]:.6f}, {sel.cutpoints[1]:.6f}"]
    lines.append("half  role      source    band    supply target selected")
    for r in sel.balance:
        lines.append(
            f"{r['half']:<5} {r['role']:<9} {r['source']:<9} {r['band']:<7} "
            f"{r['supply']:>6} {r['target']:>6} {r['selected']:>8}"
        )
    counts = Counter((q.half, q.role) for q in sel.questions)
    lines.append("selected: " + ", ".join(f"{h} {r} {n}" for (h, r), n in sorted(counts.items())))
    lines.append("shortfalls: " + ("; ".join(sel.shortfalls) if sel.shortfalls else "none"))
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if argv not in (["dry-run"], ["freeze"]):
        print("usage: python -m sycomon.data.selection {dry-run|freeze}")
        return 2
    try:
        sel = select(*load_inputs())
        print(report(sel))
        if argv == ["freeze"]:
            freeze(sel)
            print(f"written to {QUESTIONS_FILE} and {BALANCE_FILE}; hashes recorded")
        else:
            print("dry run: nothing written")
    except Exception as err:
        print(f"FAILED: {type(err).__name__}: {err}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
