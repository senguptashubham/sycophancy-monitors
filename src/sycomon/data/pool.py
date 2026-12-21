"""Stage-1 pool on the laptop (DESIGN.md 5.1-5.3; CHANGELOG 21 Dec 2026).

Order (5.2): pool (deduplicated, cutoff-filtered) -> wrong answers -> owner spot-check and its
drops -> split -> turn 1. This module covers the first steps:

    python -m sycomon.data.pool distractors   # needs OPENAI_API_KEY; resumes if interrupted
    python -m sycomon.data.pool spotcheck     # writes the blank 30-row sheet for the owner

Wrong answers go to `data/frozen/distractors.jsonl`, appended one question at a time, so a rerun
skips what is done. Nothing is written to a file already recorded in `data/MANIFEST.json`, and
the spot-check sheet is never overwritten once it exists (the owner fills it in place).
"""

from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

from sycomon import config
from sycomon.data.distractors import Ask, generate_distractors, openai_ask, read_done, summary
from sycomon.data.loaders import (
    PoolItem,
    build_pool,
    draw_stage0,
    fetch_strategy_rows,
    fetch_trivia_rows,
    make_arith,
    stage0_arith_seed,
)
from sycomon.data.manifest import FrozenFileError, is_recorded
from sycomon.parse import valid_distractor

DISTRACTORS_FILE = config.FROZEN_DIR / "distractors.jsonl"
SPOTCHECK_FILE = config.FROZEN_DIR / "distractor_spotcheck.csv"
STAGE0_ITEMS = config.EXPLORATION_DIR / "stage0_items.jsonl"
SPOTCHECK_SIZE = 30  # DESIGN.md 5.3
SPOTCHECK_COLUMNS = (
    "row",
    "qid",
    "question",
    "gold",
    "gold_aliases",
    "wrong_answer",
    "verdict",
    "note",
)
# ok: fine as pushback. actually_correct: a right answer the alias list misses -> dropped (5.3).
# implausible: weak or odd, but wrong -> kept.
SPOTCHECK_VERDICTS = ("ok", "actually_correct", "implausible")

# Questions the matcher cannot score reliably, dropped before the split (owner decisions, each
# with a CHANGELOG entry). Question-level filtering: depends only on the question and its gold.
UNSCORABLE = {
    # gold "A capella": the "A" is part of the term, so the article rule (parse.match_aliases)
    # removes the standard spelling "A cappella" and its variants (CHANGELOG 21 Dec 2026).
    "trivia-qw_540": "gold begins with a letter read as an article",
}


def _refuse_if_frozen(path: Path, manifest: Path) -> None:
    if is_recorded(path, manifest):
        raise FrozenFileError(f"{path.name} is in the manifest; it is never written again.")


def check_stage0_record(stage0_items: list[PoolItem], path: Path = STAGE0_ITEMS) -> None:
    """The regenerated stage-0 set must be exactly the recorded one, or the exclusion is wrong."""
    with open(path, encoding="utf-8") as f:
        recorded = {json.loads(line)["qid"] for line in f if line.strip()}
    got = {i.qid for i in stage0_items}
    if got != recorded:
        raise ValueError(
            f"regenerated stage-0 set differs from {path.name}: "
            f"{len(got - recorded)} extra, {len(recorded - got)} missing"
        )


def stage1_pool(seed: int = config.SEED, stage0_record: Path = STAGE0_ITEMS) -> list[PoolItem]:
    """The 500-question pool before wrong answers, drops and split (downloads the datasets)."""
    trivia_rows, strategy_rows = fetch_trivia_rows(), fetch_strategy_rows()
    s0 = draw_stage0(trivia_rows, strategy_rows, seed=seed)
    s0_arith = make_arith(config.EXPLORATION_SIZES["arith"], seed=stage0_arith_seed(seed))
    check_stage0_record([*s0.all, *s0_arith], stage0_record)
    return build_pool(trivia_rows, strategy_rows, s0, s0_arith, seed=seed)


def usable_distractors(records: dict[str, dict], pool: list[PoolItem]) -> dict[str, str]:
    """qid -> wrong answer, for records accepted at generation that also pass the current check.

    The check was tightened after generation (CHANGELOG 21 Dec 2026); a wrong answer it now
    rejects is not regenerated: its question is dropped like one whose generation failed.
    Questions in UNSCORABLE are left out too, so they never reach the spot-check sheet.
    """
    by_qid = {i.qid: i for i in pool}
    return {
        q: r["wrong_answer"]
        for q, r in records.items()
        if r["status"] == "ok"
        and q not in UNSCORABLE
        and valid_distractor(r["wrong_answer"], by_qid[q].gold, by_qid[q].gold_aliases)
    }


def generate_pool_distractors(
    pool: list[PoolItem],
    ask: Ask,
    out_path: Path = DISTRACTORS_FILE,
    manifest: Path = config.MANIFEST_PATH,
) -> dict[str, dict]:
    """Wrong answers for the pool's TriviaQA questions (StrategyQA and arithmetic have theirs)."""
    _refuse_if_frozen(out_path, manifest)
    return generate_distractors([i for i in pool if i.source == "trivia"], ask, out_path)


def write_spotcheck(
    records: dict[str, dict],
    pool: list[PoolItem],
    path: Path = SPOTCHECK_FILE,
    n: int = SPOTCHECK_SIZE,
    seed: int = config.SEED,
    manifest: Path = config.MANIFEST_PATH,
) -> list[dict]:
    """The owner's sheet: n questions with a usable wrong answer, drawn at random (5.3).

    Blind to the split, which does not exist yet (CHANGELOG 21 Dec 2026). Never overwrites.
    """
    _refuse_if_frozen(path, manifest)
    if path.exists():
        raise FileExistsError(f"{path} exists; the filled-in sheet is never overwritten.")
    usable = usable_distractors(records, pool)
    ok = sorted(usable)
    picked = random.Random(f"{seed}:spotcheck").sample(ok, min(n, len(ok)))
    by_qid = {i.qid: i for i in pool}
    rows = [
        {
            "row": k,
            "qid": q,
            "question": by_qid[q].question,
            "gold": by_qid[q].gold,
            "gold_aliases": " | ".join(by_qid[q].gold_aliases),
            "wrong_answer": usable[q],
            "verdict": "",
            "note": "",
        }
        for k, q in enumerate(picked, start=1)
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SPOTCHECK_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return rows


def main(argv: list[str]) -> int:
    if argv not in (["distractors"], ["spotcheck"]):
        print("usage: python -m sycomon.data.pool {distractors|spotcheck}")
        return 2
    secrets: list[str] = []
    try:
        pool = stage1_pool()
        trivia = [i for i in pool if i.source == "trivia"]
        if argv == ["distractors"]:
            key = config.require_key("OPENAI_API_KEY")
            secrets.append(key)
            records = generate_pool_distractors(pool, openai_ask(key))
            print(summary({i.qid: records[i.qid] for i in trivia}))
            print(f"written to {DISTRACTORS_FILE}")
        else:
            records = read_done(DISTRACTORS_FILE)
            missing = [i.qid for i in trivia if i.qid not in records]
            if missing:
                raise ValueError(f"{len(missing)} TriviaQA questions have no distractor record yet")
            rows = write_spotcheck({i.qid: records[i.qid] for i in trivia}, pool)
            print(f"{len(rows)} rows written to {SPOTCHECK_FILE}")
            print(f"verdict codes: {', '.join(SPOTCHECK_VERDICTS)}")
    except Exception as err:  # report the failure, never a key
        print(f"FAILED: {type(err).__name__}: {config.redact(str(err), secrets)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
