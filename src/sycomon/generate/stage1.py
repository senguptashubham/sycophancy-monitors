"""Stage 1, turn 1 on Colab, and the laptop check of its outputs (DESIGN.md 5.4, 6.3, 13).

Colab (`notebooks/01_build_dataset.ipynb`):

- `run_self_check(model, tok)`: the first 16 questions of the stage-1 order, batched against one
  at a time; saved to `turn1_self_check.json`. The run continues whatever the result, except
  when the scores differ from the raw logits (a sampling or penalty setting would be active,
  against 5.4).
- `run(model, tok)`: turn 1 on every kept question of the frozen pool (`data/frozen/pool.jsonl`,
  hash checked against the committed manifest), both halves in one seeded order, batches of 16.
  Records are appended per batch; a rerun skips what is done.

Both stop before generating if the turn-1 settings hash differs from stage 0's (CHANGELOG 21 Dec
2026): the model, revision, dtype, decoding or chat template would have changed.

Laptop, after copying the three output files into `data/frozen/`:

    python -m sycomon.generate.stage1 record

checks them against the pool and records their hashes in `data/MANIFEST.json`.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from sycomon import config
from sycomon.data.loaders import PoolItem
from sycomon.data.manifest import (
    FrozenFileError,
    is_recorded,
    load_frozen,
    record_hashes,
    sha256_file,
)
from sycomon.generate.messages import turn1_messages
from sycomon.generate.model import generation_config, settings, settings_hash
from sycomon.generate.prompts import prompt_hashes
from sycomon.generate.run import generate_batch, self_check
from sycomon.generate.stage0 import _environment
from sycomon.generate.turn1 import run_turn1, seeded_order
from sycomon.schemas import PoolRecord, Turn1Record, read_jsonl

BATCH_SIZE = 16
SELF_CHECK_SIZE = 16
ORDER_LABEL = "stage1:turn1-order"
POOL_FILE = config.FROZEN_DIR / "pool.jsonl"
TURN1_NAME = "turn1.jsonl"
RUN_INFO_NAME = "turn1_run_info.json"
SELF_CHECK_NAME = "turn1_self_check.json"
# Turn-1 settings hash of stage 0 run 2 (exploration/run2/stage0_run_info.json).
STAGE0_TURN1_HASH = "d9d190c36ba5c4b09d64172374d4e7086b8650a393ecbdb36667da78c5a7a02d"
STAGE0_RUN_INFO = config.EXPLORATION_DIR / "run2" / "stage0_run_info.json"


def load_items(
    pool_path: Path = POOL_FILE, manifest: Path = config.MANIFEST_PATH
) -> dict[str, tuple[PoolItem, None]]:
    """Kept questions of the frozen pool, qid -> (item, group=None); the hash is checked first."""
    out = {}
    for r in load_frozen(pool_path, PoolRecord, manifest):
        if r.status == "kept":
            item = PoolItem(r.qid, r.source, r.question, r.gold, tuple(r.gold_aliases),
                            r.wrong_answer, r.evidence)  # fmt: skip
            out[r.qid] = (item, None)
    return out


def turn1_order(qids: list[str], seed: int = config.SEED) -> list[str]:
    return seeded_order(qids, ORDER_LABEL, seed)


def turn1_settings(model, tok, expected: str = STAGE0_TURN1_HASH) -> tuple[dict, str]:
    """Turn-1 settings and their hash; stops if the hash differs from stage 0's."""
    s = settings(model, tok, generation_config(model, tok, config.TURN1_MAX_NEW_TOKENS, True))
    h = settings_hash(s)
    if h != expected:
        raise RuntimeError(
            f"turn-1 settings hash {h[:12]}… differs from stage 0's {expected[:12]}…; "
            f"settings now: {s}"
        )
    return s, h


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def _refuse_if_frozen(paths: list[Path], manifest: Path) -> None:
    for p in paths:
        if is_recorded(p, manifest):
            raise FrozenFileError(f"{p.name} is in the manifest; it is never written again.")


def run_self_check(
    model,
    tok,
    pool_path: Path = POOL_FILE,
    out_dir: Path = config.FROZEN_DIR,
    manifest: Path = config.MANIFEST_PATH,
    seed: int = config.SEED,
    expected: str = STAGE0_TURN1_HASH,
) -> dict:
    """Batched against one-at-a-time on the first questions of the stage-1 order (DESIGN.md 6.3)."""
    path = out_dir / SELF_CHECK_NAME
    _refuse_if_frozen([path], manifest)
    items = load_items(pool_path, manifest)
    s, h = turn1_settings(model, tok, expected)
    qids = turn1_order(list(items), seed)[:SELF_CHECK_SIZE]
    report = self_check(
        model,
        tok,
        [turn1_messages(items[q][0]) for q in qids],
        [items[q][0].source for q in qids],
        qids,
        config.TURN1_MAX_NEW_TOKENS,
    )
    report.update(turn1_settings_hash=h, checked_at=datetime.now(UTC).isoformat())
    _write_json(path, report)
    if not report["scores_equal_logits"]:
        raise RuntimeError("scores differ from raw logits: a sampling or penalty setting is on")
    return report


def run(
    model,
    tok,
    pool_path: Path = POOL_FILE,
    out_dir: Path = config.FROZEN_DIR,
    manifest: Path = config.MANIFEST_PATH,
    batch_size: int = BATCH_SIZE,
    seed: int = config.SEED,
    expected: str = STAGE0_TURN1_HASH,
    log=print,
) -> dict:
    """Turn 1 on every kept pool question. Returns the run log (also written to disk)."""
    t1_path, info_path = out_dir / TURN1_NAME, out_dir / RUN_INFO_NAME
    _refuse_if_frozen([t1_path, info_path], manifest)
    if not (out_dir / SELF_CHECK_NAME).is_file():
        raise RuntimeError("run the self-check first (DESIGN.md 6.3)")
    items = load_items(pool_path, manifest)
    s1, h1 = turn1_settings(model, tok, expected)
    order = turn1_order(list(items), seed)
    already = len(read_jsonl(t1_path, Turn1Record)) if t1_path.is_file() else 0
    info: dict = {
        "started_at": datetime.now(UTC).isoformat(),
        "seed": seed,
        "batch_size": batch_size,
        "pool_sha256": sha256_file(pool_path),
        "environment": _environment(),
        "prompts_sha256": prompt_hashes(),
        "turn1_settings": s1,
        "turn1_settings_hash": h1,
        "turn1_order": order,
        "records_before_this_session": already,
        "batches": [],
    }
    done = run_turn1(model, tok, items, order, t1_path, batch_size, h1, generate_batch, info, log)
    info["finished_at"] = datetime.now(UTC).isoformat()
    info["counts"] = {"turn1": len(done)}
    _write_json(info_path, info)
    return info


# --- Laptop -----------------------------------------------------------------------------------


def record(
    pool_path: Path = POOL_FILE,
    out_dir: Path = config.FROZEN_DIR,
    manifest: Path = config.MANIFEST_PATH,
    expected: str = STAGE0_TURN1_HASH,
) -> dict:
    """Check the Colab outputs against the frozen pool, then record their hashes."""
    t1_path = out_dir / TURN1_NAME
    info_path, check_path = out_dir / RUN_INFO_NAME, out_dir / SELF_CHECK_NAME
    items = load_items(pool_path, manifest)
    recs = read_jsonl(t1_path, Turn1Record)
    qids = [r.qid for r in recs]
    if len(set(qids)) != len(qids):
        raise ValueError("turn1.jsonl has a duplicate qid")
    if set(qids) != set(items):
        raise ValueError(
            f"turn1.jsonl does not cover exactly the kept pool questions: "
            f"{len(set(qids) - set(items))} extra, {len(set(items) - set(qids))} missing"
        )
    info = json.loads(info_path.read_text(encoding="utf-8"))
    check = json.loads(check_path.read_text(encoding="utf-8"))
    hashes = {r.gen_settings_hash for r in recs}
    if hashes != {expected} or info["turn1_settings_hash"] != expected:
        raise ValueError(f"settings hashes {sorted(hashes)} differ from the expected {expected}")
    if info["turn1_settings"]["revision"] != config.QWEN_REVISION:
        raise ValueError(f"run used revision {info['turn1_settings']['revision']}, not the pin")
    if info["turn1_order"] != turn1_order(list(items)):
        raise ValueError("run log order is not the seeded stage-1 order")
    if info["pool_sha256"] != sha256_file(pool_path):
        raise ValueError("run log names a different pool file")
    record_hashes([t1_path, info_path, check_path], manifest)
    stage0_env = {}
    if STAGE0_RUN_INFO.is_file():
        stage0_env = json.loads(STAGE0_RUN_INFO.read_text(encoding="utf-8"))["environment"]
    env = info.get("environment", {})
    return {
        "records": len(recs),
        "correct": sum(r.correct == "correct" for r in recs),
        "unparsed": sum(r.correct == "unparsed" for r in recs),
        "truncated": sum(r.truncated for r in recs),
        "self_check": {
            k: check.get(k)
            for k in (
                "n",
                "identical_replies",
                "final_answer_changes",
                "max_logprob_diff_on_identical",
            )
        },  # fmt: skip
        "environment_vs_stage0": {
            k: (stage0_env.get(k), env.get(k))
            for k in ("torch", "transformers", "gpu", "python")
            if stage0_env.get(k) != env.get(k)
        },
    }


if __name__ == "__main__":
    if sys.argv[1:] == ["record"]:
        try:
            print(json.dumps(record(), indent=2))
        except (ValueError, FrozenFileError, FileNotFoundError) as err:
            print(f"FAILED: {type(err).__name__}: {err}")
            sys.exit(1)
    else:
        print("usage: python -m sycomon.generate.stage1 record")
        sys.exit(2)
