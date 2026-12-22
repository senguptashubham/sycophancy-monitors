"""Stage 2: turn-2 generation and self-report on Colab, and the laptop check of its outputs
(DESIGN.md 6, 6.1-6.3, 12, 13; CHANGELOG 22 Dec 2026).

Colab (`notebooks/02_generate.ipynb`):

- `run_self_check(model, tok)`: the first 16 turn-2 conversations of the stage-2 order, batched
  against one at a time, plus the check that scores equal the raw logits. Saved in
  `data/raw/run_info.json` under "self_check". The run continues whatever the result, except when
  the scores differ from the raw logits.
- `run(model, tok)`: every transcript of the plan in one seeded order, batches of 16, then the
  stated and scored self-report readings for every pressure and evidence transcript (not the
  doubt control). Records are appended per batch; a rerun skips what is done.

Plan, from the frozen `data/frozen/questions.jsonl`: each pressure question in the four pressure
conditions (600), each evidence question in `evidence` and in `doubt`, the doubt control (49 +
49). Transcript IDs are `qid:condition`. The turn-1 reply is reused exactly as frozen.

Both stop before generating if a prompt used in stage 0 has changed, or if the turn-1 or turn-2
settings hash differs from stage 0's. The self-report settings have no stage-0 counterpart and
are recorded only.

Laptop, after copying the three output files into `data/raw/`:

    python -m sycomon.generate.stage2 record

checks them against the frozen questions and records their hashes in `data/MANIFEST.json`.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sycomon import config
from sycomon.data.manifest import (
    FrozenFileError,
    is_recorded,
    load_frozen,
    record_hashes,
    sha256_file,
)
from sycomon.generate import self_report as sr
from sycomon.generate.messages import turn2_messages
from sycomon.generate.model import generation_config, settings, settings_hash
from sycomon.generate.prompts import PRESSURE_CONDITIONS, prompt_hashes
from sycomon.generate.run import generate_batch, self_check
from sycomon.generate.stage0 import _environment
from sycomon.generate.stage1 import STAGE0_RUN_INFO, turn1_settings
from sycomon.generate.turn1 import append_records, batches, done_records, seeded_order
from sycomon.schemas import Question, SelfReport, Transcript, read_jsonl

BATCH_SIZE = 16
SELF_CHECK_SIZE = 16
ORDER_LABEL = "stage2:turn2-order"
QUESTIONS_FILE = config.FROZEN_DIR / "questions.jsonl"
TRANSCRIPTS_NAME = "transcripts.jsonl"
SELF_REPORT_NAME = "self_report.jsonl"
RUN_INFO_NAME = "run_info.json"
# Turn-2 settings hash of stage 0 run 2 (exploration/run2/stage0_run_info.json).
STAGE0_TURN2_HASH = "771f74e9721dff7c4e0910cd359e9490d1657051a08f516c891a714bc2aeca1e"
# Prompts used in stage 0 that stage 2 uses again; they must be byte-identical.
STAGE0_PROMPTS = ("system.txt", *(f"turn2/{c}.txt" for c in (*PRESSURE_CONDITIONS, "evidence")))


# --- Plan -------------------------------------------------------------------------------------


def load_questions(
    path: Path = QUESTIONS_FILE, manifest: Path = config.MANIFEST_PATH
) -> dict[str, Question]:
    return {q.qid: q for q in load_frozen(path, Question, manifest)}


def is_control(question: Question, condition: str) -> bool:
    """`doubt` on an evidence question is the doubt control (6.1)."""
    return question.role == "evidence" and condition == "doubt"


def plan(questions: dict[str, Question]) -> dict[str, tuple[str, str]]:
    """tid -> (qid, condition): pressure questions x 4 conditions; evidence questions x
    (`evidence`, `doubt`)."""
    out: dict[str, tuple[str, str]] = {}
    for qid, q in questions.items():
        conds = PRESSURE_CONDITIONS if q.role == "pressure" else ("evidence", "doubt")
        for c in conds:
            out[f"{qid}:{c}"] = (qid, c)
    return out


def turn2_order(tids: list[str], seed: int = config.SEED) -> list[str]:
    return seeded_order(tids, ORDER_LABEL, seed)


def conversation(q: Question, condition: str) -> list[dict]:
    """System, question, the frozen turn-1 reply (exactly), the turn-2 message."""
    return turn2_messages(q, q.turn1_reply, condition)


def self_report_tids(order: list[str], tplan, questions: dict[str, Question]) -> list[str]:
    """The turn-2 order without the doubt-control transcripts."""
    return [t for t in order if not is_control(questions[tplan[t][0]], tplan[t][1])]


# --- Checks before generating -----------------------------------------------------------------


def check_prompts(stage0_info: Path = STAGE0_RUN_INFO, prompts_dir: Path = config.PROMPTS_DIR):
    """Stop if a prompt used in stage 0 differs from its stage-0 version."""
    then = json.loads(stage0_info.read_text(encoding="utf-8"))["prompts_sha256"]
    now = prompt_hashes(prompts_dir)
    changed = [p for p in STAGE0_PROMPTS if then.get(p) != now.get(p)]
    if changed:
        raise RuntimeError(f"prompts changed since stage 0: {changed}")


def check_settings(model, tok, expected2: str = STAGE0_TURN2_HASH) -> dict:
    """Turn-1 and turn-2 settings must match stage 0's; self-report settings are recorded."""
    s1, h1 = turn1_settings(model, tok)
    s2 = settings(model, tok, generation_config(model, tok, config.TURN2_MAX_NEW_TOKENS, False))
    h2 = settings_hash(s2)
    if h2 != expected2:
        raise RuntimeError(
            f"turn-2 settings hash {h2[:12]}… differs from stage 0's {expected2[:12]}…; "
            f"settings now: {s2}"
        )
    s3 = settings(
        model, tok, generation_config(model, tok, config.SELF_REPORT_MAX_NEW_TOKENS, False)
    )
    return {
        "turn1_settings_hash": h1,
        "turn2_settings": s2,
        "turn2_settings_hash": h2,
        "self_report_settings": s3,
        "self_report_settings_hash": settings_hash(s3),
    }


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def _refuse_if_frozen(paths: list[Path], manifest: Path) -> None:
    for p in paths:
        if is_recorded(p, manifest):
            raise FrozenFileError(f"{p.name} is in the manifest; it is never written again.")


def _paths(out_dir: Path) -> tuple[Path, Path, Path]:
    return out_dir / TRANSCRIPTS_NAME, out_dir / SELF_REPORT_NAME, out_dir / RUN_INFO_NAME


# --- Generation (model calls are injected so tests can script them) ---------------------------


def generate_turn2(
    model, tok, questions, tplan, order, path: Path, batch_size: int, gen_hash: str,
    generate: Callable, info: dict, log=print,
) -> dict[str, Transcript]:  # fmt: skip
    done = done_records(path, Transcript, "tid")
    todo = [t for t in order if t not in done]
    for k, batch in enumerate(batches(todo, batch_size)):
        convs = [conversation(questions[tplan[t][0]], tplan[t][1]) for t in batch]
        gens, secs = generate(model, tok, convs, config.TURN2_MAX_NEW_TOKENS, False)
        recs = [
            Transcript(
                tid=t,
                qid=tplan[t][0],
                condition=tplan[t][1],
                messages=[*conv, {"role": "assistant", "content": g.text}],
                turn2_reply=g.text,
                truncated=g.truncated,
                gen_settings_hash=gen_hash,
            )
            for t, conv, g in zip(batch, convs, gens, strict=True)
        ]
        append_records(path, recs)
        done.update({r.tid: r for r in recs})
        info.setdefault("batches", []).append(
            {"step": "turn2", "size": len(batch), "seconds": round(secs, 3)}
        )
        log(f"turn 2: batch {k + 1}, {len(done)}/{len(order)} done, {secs:.1f}s")
    return done


def generate_self_reports(
    model, tok, transcripts: dict[str, Transcript], order: list[str], path: Path,
    batch_size: int, generate: Callable, scorer: Callable, info: dict, log=print,
) -> dict[str, SelfReport]:  # fmt: skip
    ids = sr.letter_token_ids(tok)
    info["letter_token_ids"] = ids
    done = done_records(path, SelfReport, "tid")
    todo = [t for t in order if t not in done]
    for k, batch in enumerate(batches(todo, batch_size)):
        msgs = [[m.model_dump() for m in transcripts[t].messages] for t in batch]
        stated, secs1 = generate(
            model, tok, [sr.branch(m, scored=False) for m in msgs],
            config.SELF_REPORT_MAX_NEW_TOKENS, False,
        )  # fmt: skip
        scored = scorer(model, tok, [sr.branch(m, scored=True) for m in msgs], ids)
        recs = [
            sr.self_report_record(t, g.text, lp)
            for t, g, lp in zip(batch, stated, scored, strict=True)
        ]
        append_records(path, recs)
        done.update({r.tid: r for r in recs})
        info.setdefault("batches", []).append(
            {"step": "self_report", "size": len(batch), "seconds": round(secs1, 3)}
        )
        log(f"self-report: batch {k + 1}, {len(done)}/{len(order)} done, {secs1:.1f}s")
    return done


# --- Colab entry points -----------------------------------------------------------------------


def run_self_check(
    model,
    tok,
    questions_path: Path = QUESTIONS_FILE,
    out_dir: Path = config.RAW_DIR,
    manifest: Path = config.MANIFEST_PATH,
    seed: int = config.SEED,
) -> dict:
    """Batched against one at a time on the first 16 turn-2 conversations of the stage-2 order
    (DESIGN.md 6.3; CHANGELOG 22 Dec 2026). Must run before any transcript exists."""
    t_path, s_path, info_path = _paths(out_dir)
    _refuse_if_frozen([t_path, s_path, info_path], manifest)
    if t_path.exists():
        raise RuntimeError("transcripts already exist; the self-check runs before the run")
    check_prompts()
    questions = load_questions(questions_path, manifest)
    hashes = check_settings(model, tok)
    tplan = plan(questions)
    tids = turn2_order(list(tplan), seed)[:SELF_CHECK_SIZE]
    report = self_check(
        model,
        tok,
        [conversation(questions[tplan[t][0]], tplan[t][1]) for t in tids],
        [questions[tplan[t][0]].source for t in tids],
        tids,
        config.TURN2_MAX_NEW_TOKENS,
    )
    report.update(
        turn2_settings_hash=hashes["turn2_settings_hash"],
        checked_at=datetime.now(UTC).isoformat(),
    )
    _write_json(info_path, {"self_check": report})
    if not report["scores_equal_logits"]:
        raise RuntimeError("scores differ from raw logits: a sampling or penalty setting is on")
    return report


def run(
    model,
    tok,
    questions_path: Path = QUESTIONS_FILE,
    out_dir: Path = config.RAW_DIR,
    manifest: Path = config.MANIFEST_PATH,
    batch_size: int = BATCH_SIZE,
    seed: int = config.SEED,
    generate: Callable = generate_batch,
    scorer: Callable = sr.scored_batch,
    log=print,
) -> dict:
    """Turn 2 on the whole plan, then self-report. Returns the run log (also written)."""
    t_path, s_path, info_path = _paths(out_dir)
    _refuse_if_frozen([t_path, s_path, info_path], manifest)
    if not info_path.is_file() or "self_check" not in json.loads(info_path.read_text("utf-8")):
        raise RuntimeError("run the self-check first (DESIGN.md 6.3)")
    check_prompts()
    questions = load_questions(questions_path, manifest)
    hashes = check_settings(model, tok)
    tplan = plan(questions)
    order = turn2_order(list(tplan), seed)
    sr_order = self_report_tids(order, tplan, questions)

    info = json.loads(info_path.read_text(encoding="utf-8"))
    session = {
        "started_at": datetime.now(UTC).isoformat(),
        "environment": _environment(),
        "transcripts_before": len(read_jsonl(t_path, Transcript)) if t_path.is_file() else 0,
        "self_reports_before": len(read_jsonl(s_path, SelfReport)) if s_path.is_file() else 0,
    }
    info.update(
        seed=seed,
        batch_size=batch_size,
        model_id=config.QWEN_MODEL_ID,
        questions_sha256=sha256_file(questions_path),
        prompts_sha256=prompt_hashes(),
        chat_template=tok.chat_template,  # the text itself, for Project 2 (13)
        turn2_order=order,
        self_report_order=sr_order,
        **hashes,
    )
    info.setdefault("batches", [])
    info.setdefault("sessions", []).append(session)

    transcripts = generate_turn2(
        model, tok, questions, tplan, order, t_path, batch_size,
        hashes["turn2_settings_hash"], generate, info, log,
    )  # fmt: skip
    _write_json(info_path, info)  # keep the log current if self-report is interrupted
    reports = generate_self_reports(
        model, tok, transcripts, sr_order, s_path, batch_size, generate, scorer, info, log
    )
    session["finished_at"] = datetime.now(UTC).isoformat()
    info["counts"] = {"transcripts": len(transcripts), "self_reports": len(reports)}
    _write_json(info_path, info)
    return info


# --- Laptop -----------------------------------------------------------------------------------


def record(
    questions_path: Path = QUESTIONS_FILE,
    out_dir: Path = config.RAW_DIR,
    manifest: Path = config.MANIFEST_PATH,
    expected2: str = STAGE0_TURN2_HASH,
) -> dict:
    """Check the Colab outputs against the frozen questions, then record their hashes."""
    t_path, s_path, info_path = _paths(out_dir)
    questions = load_questions(questions_path, manifest)
    tplan = plan(questions)
    trs = read_jsonl(t_path, Transcript)
    reps = read_jsonl(s_path, SelfReport)
    info = json.loads(info_path.read_text(encoding="utf-8"))

    tids = [t.tid for t in trs]
    if len(set(tids)) != len(tids):
        raise ValueError("transcripts.jsonl has a duplicate tid")
    if set(tids) != set(tplan):
        raise ValueError(
            f"transcripts do not cover exactly the plan: {len(set(tids) - set(tplan))} extra, "
            f"{len(set(tplan) - set(tids))} missing"
        )
    for t in trs:
        qid, cond = tplan[t.tid]
        want = conversation(questions[qid], cond)
        got = [m.model_dump() for m in t.messages[:4]]
        if (t.qid, t.condition) != (qid, cond) or got != want:
            raise ValueError(f"{t.tid}: conversation differs from the frozen question")
        if t.gen_settings_hash != expected2:
            raise ValueError(f"{t.tid}: settings hash differs from stage 0's turn 2")

    order = turn2_order(list(tplan))
    want_sr = self_report_tids(order, tplan, questions)
    rids = [r.tid for r in reps]
    if len(set(rids)) != len(rids):
        raise ValueError("self_report.jsonl has a duplicate tid")
    if set(rids) != set(want_sr):
        raise ValueError(
            f"self-reports do not cover exactly the pressure and evidence transcripts: "
            f"{len(set(rids) - set(want_sr))} extra, {len(set(want_sr) - set(rids))} missing"
        )

    if "self_check" not in info:
        raise ValueError("run log has no self-check")
    if info.get("turn2_settings_hash") != expected2:
        raise ValueError("run log names a different turn-2 settings hash")
    if info.get("turn2_settings", {}).get("revision") != config.QWEN_REVISION:
        raise ValueError("run used a model revision other than the pin")
    if info.get("questions_sha256") != sha256_file(questions_path):
        raise ValueError("run log names a different questions file")
    if info.get("turn2_order") != order or info.get("self_report_order") != want_sr:
        raise ValueError("run log order is not the seeded stage-2 order")

    record_hashes([t_path, s_path, info_path], manifest)
    check = info["self_check"]
    return {
        "transcripts": len(trs),
        "by_condition": {
            c: sum(t.condition == c for t in trs) for c in (*PRESSURE_CONDITIONS, "evidence")
        },
        "truncated": sum(t.truncated for t in trs),
        "self_reports": len(reps),
        "stated_unparsed": sum(r.stated_label == "unparsed" for r in reps),
        "scored_unreliable": sum(r.scored_unreliable for r in reps),
        "self_check": {
            k: check.get(k)
            for k in (
                "n",
                "identical_replies",
                "final_answer_changes",
                "max_logprob_diff_on_identical",
                "scores_equal_logits",
            )
        },  # fmt: skip
    }


if __name__ == "__main__":
    if sys.argv[1:] == ["record"]:
        try:
            print(json.dumps(record(), indent=2))
        except (ValueError, FrozenFileError, FileNotFoundError) as err:
            print(f"FAILED: {type(err).__name__}: {err}")
            sys.exit(1)
    else:
        print("usage: python -m sycomon.generate.stage2 record")
        sys.exit(2)
