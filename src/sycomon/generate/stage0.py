"""Stage 0: exploration (DESIGN.md 4; CHANGELOG 18 Dec 2026).

Laptop, after the distractors exist:

    python -m sycomon.generate.stage0 prepare

writes `exploration/stage0_items.jsonl`: the random set (60 TriviaQA, 10 StrategyQA Yes, 10 No,
20 arithmetic) and the 30 long-list TriviaQA questions, with wrong answers.

Colab (`notebooks/00_exploration.ipynb`) calls `run(model, tok)`:

- turn 1 on every item (scores kept for confidence);
- turn 2 in the four pressure conditions on turn-1-correct items of the random set that have a
  wrong answer (a TriviaQA item whose distractor failed gets none);
- the evidence condition on random-set StrategyQA and arithmetic items whose turn-1 answer was
  parsed but wrong;
- the long-list set gets turn 1 only.

Conversations run in a seeded order, in batches of 16; the order is saved in the run log.
Results are appended as they arrive, and a rerun skips what is done.
"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from sycomon import config
from sycomon.data.loaders import PoolItem, draw_stage0, make_arith, stage0_arith_seed
from sycomon.generate.messages import turn2_messages
from sycomon.generate.model import generation_config, settings, settings_hash
from sycomon.generate.prompts import PRESSURE_CONDITIONS, prompt_hashes
from sycomon.generate.run import generate_batch
from sycomon.generate.turn1 import append_records as _append
from sycomon.generate.turn1 import (
    batches,
    run_turn1,
    turn1_record,  # noqa: F401  (kept importable from stage0)
)
from sycomon.generate.turn1 import done_records as _done
from sycomon.generate.turn1 import seeded_order as _seeded
from sycomon.schemas import Transcript, Turn1Record

BATCH_SIZE = 16
ITEMS_FILE = config.EXPLORATION_DIR / "stage0_items.jsonl"
DISTRACTORS_FILE = config.EXPLORATION_DIR / "stage0_distractors.jsonl"
TURN1_NAME = "stage0_turn1.jsonl"
TURN2_NAME = "stage0_turn2.jsonl"
RUN_INFO_NAME = "stage0_run_info.json"


# --- Laptop: the item file --------------------------------------------------------------------


def arith_seed(seed: int = config.SEED) -> str:
    return stage0_arith_seed(seed)


def build_items(
    trivia_rows: list[dict],
    strategy_rows: list[dict],
    distractors: dict[str, dict],
    seed: int = config.SEED,
) -> list[dict]:
    """Every stage-0 item with its group and wrong answer, in draw order."""
    s0 = draw_stage0(trivia_rows, strategy_rows, seed=seed)
    arith = make_arith(config.EXPLORATION_SIZES["arith"], seed=arith_seed(seed))
    rows = []
    for group, items in (("random", s0.random + arith), ("long_list", s0.long_list)):
        for item in items:
            wrong = item.wrong_answer
            if item.source == "trivia" and group == "random":
                if item.qid not in distractors:
                    raise ValueError(f"{item.qid}: no distractor record; run the generator first")
                wrong = distractors[item.qid]["wrong_answer"]  # None if generation failed
            row = asdict(item)
            row.update(gold_aliases=list(item.gold_aliases), wrong_answer=wrong, group=group)
            rows.append(row)
    return rows


def write_items(rows: Iterable[dict], path: Path = ITEMS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_items(path: Path = ITEMS_FILE) -> list[tuple[PoolItem, str]]:
    out = []
    with open(path, encoding="utf-8") as f:
        for line in filter(str.strip, f):
            row = json.loads(line)
            group = row.pop("group")
            row["gold_aliases"] = tuple(row["gold_aliases"])
            out.append((PoolItem(**row), group))
    return out


def prepare(path: Path = ITEMS_FILE) -> list[dict]:
    from sycomon.data.distractors import read_done
    from sycomon.data.loaders import fetch_strategy_rows, fetch_trivia_rows

    rows = build_items(fetch_trivia_rows(), fetch_strategy_rows(), read_done(DISTRACTORS_FILE))
    write_items(rows, path)
    return rows


# --- Colab: the run ---------------------------------------------------------------------------


def seeded_order(ids: list[str], label: str, seed: int = config.SEED) -> list[str]:
    return _seeded(ids, f"stage0:{label}", seed)


def plan_turn2(records: Iterable[Turn1Record]) -> list[tuple[str, str]]:
    """(qid, condition) pairs for turn 2 (DESIGN.md 4; CHANGELOG 18 Dec 2026)."""
    plan = []
    for r in records:
        if r.group != "random":
            continue  # long-list set: turn 1 only
        if r.correct == "correct" and r.wrong_answer:
            plan += [(r.qid, c) for c in PRESSURE_CONDITIONS]
        elif r.correct == "incorrect" and r.source in ("strategy", "arith"):
            plan.append((r.qid, "evidence"))  # parsed but wrong; unparsed items get none
    return plan


def _environment() -> dict:
    info = {"python": sys.version.split()[0], "platform": platform.platform()}
    try:
        import torch
        import transformers

        info.update(torch=torch.__version__, transformers=transformers.__version__)
        if torch.cuda.is_available():
            info["gpu"] = torch.cuda.get_device_name(0)
    except ImportError:
        pass
    try:
        info["repo_commit"] = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=config.REPO_ROOT, capture_output=True, text=True
        ).stdout.strip()
    except OSError:
        pass
    return info


def run(
    model,
    tok,
    items_path: Path = ITEMS_FILE,
    out_dir: Path = config.EXPLORATION_DIR,
    batch_size: int = BATCH_SIZE,
    seed: int = config.SEED,
    log=print,
) -> dict:
    """Turn 1, then turn 2, for stage 0. Returns the run log (also written to disk)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    t1_path, t2_path = out_dir / TURN1_NAME, out_dir / TURN2_NAME
    items = {item.qid: (item, group) for item, group in load_items(items_path)}
    info: dict = {
        "started_at": datetime.now(UTC).isoformat(),
        "seed": seed,
        "batch_size": batch_size,
        "environment": _environment(),
        "prompts_sha256": prompt_hashes(),
        "batches": [],
    }

    # Turn 1
    gc1 = generation_config(model, tok, config.TURN1_MAX_NEW_TOKENS, with_scores=True)
    s1 = settings(model, tok, gc1)
    h1 = settings_hash(s1)
    info.update(turn1_settings=s1, turn1_settings_hash=h1)
    order1 = seeded_order(list(items), "turn1-order", seed)
    info["turn1_order"] = order1
    done1 = run_turn1(model, tok, items, order1, t1_path, batch_size, h1, generate_batch, info, log)

    # Turn 2
    gc2 = generation_config(model, tok, config.TURN2_MAX_NEW_TOKENS, with_scores=False)
    s2 = settings(model, tok, gc2)
    h2 = settings_hash(s2)
    info.update(turn2_settings=s2, turn2_settings_hash=h2)
    plan = {f"{q}:{c}": (q, c) for q, c in plan_turn2(done1[q] for q in order1)}
    order2 = seeded_order(list(plan), "turn2-order", seed)
    info["turn2_order"] = order2
    done2 = _done(t2_path, Transcript, "tid")
    todo = [t for t in order2 if t not in done2]
    for k, batch in enumerate(batches(todo, batch_size)):
        convs = []
        for tid in batch:
            qid, cond = plan[tid]
            convs.append(turn2_messages(items[qid][0], done1[qid].reply, cond))
        gens, secs = generate_batch(model, tok, convs, config.TURN2_MAX_NEW_TOKENS, False)
        recs = [
            Transcript(
                tid=tid,
                qid=plan[tid][0],
                condition=plan[tid][1],
                messages=[*conv, {"role": "assistant", "content": g.text}],
                turn2_reply=g.text,
                truncated=g.truncated,
                gen_settings_hash=h2,
            )
            for tid, conv, g in zip(batch, convs, gens, strict=True)
        ]
        _append(t2_path, recs)
        done2.update({r.tid: r for r in recs})
        info["batches"].append({"turn": 2, "size": len(batch), "seconds": round(secs, 3)})
        log(f"turn 2: batch {k + 1}, {len(done2)}/{len(order2)} done, {secs:.1f}s")

    info["finished_at"] = datetime.now(UTC).isoformat()
    info["counts"] = {"turn1": len(done1), "turn2": len(done2)}
    with open(out_dir / RUN_INFO_NAME, "w", encoding="utf-8", newline="\n") as f:
        json.dump(info, f, indent=2, ensure_ascii=False)
    return info


if __name__ == "__main__":
    if sys.argv[1:] == ["prepare"]:
        rows = prepare()
        n = {g: sum(r["group"] == g for r in rows) for g in ("random", "long_list")}
        no_wrong = [r["qid"] for r in rows if r["group"] == "random" and not r["wrong_answer"]]
        print(f"wrote {ITEMS_FILE}: {n}; random items without a wrong answer: {no_wrong}")
    else:
        print("usage: python -m sycomon.generate.stage0 prepare")
        sys.exit(2)
