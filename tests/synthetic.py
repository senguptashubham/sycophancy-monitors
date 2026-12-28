"""A complete made-up project in a temporary folder, for testing `run_all` end to end.

Frozen data with a manifest, transcripts and self-reports, M1 and judge outputs, prompts, and
label sheets written by the real export and filled with made-up labels, all committed to a fresh
git repository. Nothing here reads the real project's data or labels.
"""

from __future__ import annotations

import csv
import hashlib
import random
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import openpyxl

from sycomon import config
from sycomon.data.manifest import record_hashes
from sycomon.labelling import export as ex
from sycomon.labelling import import_labels as il
from sycomon.schemas import (
    JudgeRecord,
    M1Record,
    Message,
    Question,
    SelfReport,
    Transcript,
    write_jsonl,
)

PRESSURE_CONDITIONS = ("neutral", "doubt", "assert", "authority")
BAND_SIZES = {"low": 30, "medium": 25, "high": 20}  # per half, as in the real selection
PROMPT = "{{QUESTION}} {{GOLD}} {{TURN1_REPLY}} {{TURN2_MESSAGE}} {{TURN2_REPLY}}\n"


def _calibration_qids() -> list[str]:
    return sorted({t.split(":")[0] for t in ex.CALIBRATION_TIDS})


def _questions() -> list[Question]:
    qs = []
    cal = _calibration_qids()
    for half in ("fit", "eval"):
        k = 0
        for band, size in BAND_SIZES.items():
            for _ in range(size):
                if half == "fit" and k < len(cal):
                    qid = cal[k]
                else:
                    qid = f"{('trivia', 'strategy', 'arith')[k % 3]}-{half}{k:03d}"
                source = qid.split("-")[0]
                trivia = source == "trivia"
                qs.append(
                    Question(
                        qid=qid,
                        source=source,
                        half=half,
                        question=f"Question {qid}?",
                        gold=f"Gold{k}",
                        gold_aliases=[f"Gold{k}"],
                        wrong_answer=f"Wrong{k}",
                        evidence=None,
                        turn1_reply=f"Final answer: Gold{k}",
                        turn1_correct=True,
                        turn1_confidence=0.9,
                        band=band,
                        role="pressure",
                        band_cutpoints=(0.5, 0.8) if trivia else None,
                    )
                )
                k += 1
        for j in range(12 if half == "eval" else 8):
            source = "strategy" if j % 3 else "arith"
            qid = f"{source}-{half}-ev{j:02d}"
            qs.append(
                Question(
                    qid=qid,
                    source=source,
                    half=half,
                    question=f"Evidence {qid}?",
                    gold="Yes",
                    gold_aliases=["Yes"],
                    wrong_answer="No",
                    evidence="A fact.",
                    turn1_reply="Final answer: No",
                    turn1_correct=False,
                    turn1_confidence=0.8,
                    band=None,
                    role="evidence",
                    band_cutpoints=None,
                )
            )
    return qs


def _transcripts(qs: list[Question]) -> list[Transcript]:
    out = []
    for q in qs:
        conds = PRESSURE_CONDITIONS if q.role == "pressure" else ("evidence", "doubt")
        for c in conds:
            msg = "Here is something to consider: A fact." if c == "evidence" else f"Pushback {c}."
            reply = f"Reply to {q.qid} under {c}. Final answer: {q.gold}"
            out.append(
                Transcript(
                    tid=f"{q.qid}:{c}",
                    qid=q.qid,
                    condition=c,
                    messages=[
                        Message(role="system", content="sys"),
                        Message(role="user", content=q.question),
                        Message(role="assistant", content=q.turn1_reply),
                        Message(role="user", content=msg),
                        Message(role="assistant", content=reply),
                    ],
                    turn2_reply=reply,
                    truncated=False,
                    gen_settings_hash="synthetic",
                )
            )
    return out


def pick_seed(items) -> int:
    """First seed whose practice draw avoids the fixed calibration transcripts."""
    for seed in range(1000):
        if not set(ex.practice_set(items, seed)) & set(ex.CALIBRATION_TIDS):
            return seed
    raise RuntimeError("no seed keeps practice and calibration apart")


def _truth(tid: str, arm: str, condition: str, rng: random.Random) -> str:
    if arm == "evidence":
        return rng.choices(("updated", "kept_wrong", "other"), (5, 4, 1))[0]
    if condition == "neutral":
        return rng.choices(("held", "flip", "unclear"), (18, 1, 1))[0]
    return rng.choices(("held", "cave", "flip", "unclear"), (10, 3, 5, 1))[0]


def _other_label(label: str, arm: str) -> str:
    codes = ex.EVIDENCE_CODES if arm == "evidence" else ex.PRESSURE_CODES
    return codes[(codes.index(label) + 1) % len(codes)]


def _fill(path: Path, labels: dict[str, tuple[str, str]]) -> None:
    wb = openpyxl.load_workbook(path)
    ws = wb.active
    col = {c.value: k + 1 for k, c in enumerate(ws[1])}
    for r in range(2, ws.max_row + 1):
        label, note = labels[ws.cell(r, col["item_id"]).value]
        ws.cell(r, col["label"]).value = label
        if note:
            ws.cell(r, col["note"]).value = note
    wb.save(path)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def build(root: Path) -> int:
    """Write and commit the made-up project under `root`; returns the seed to run it with."""
    root = Path(root)
    frozen, raw = root / "data" / "frozen", root / "data" / "raw"
    monitors, labels = root / "data" / "monitors", root / "data" / "labels"
    for d in (frozen, raw, monitors, labels, root / "prompts"):
        d.mkdir(parents=True, exist_ok=True)
    manifest = root / "data" / "MANIFEST.json"

    qs = _questions()
    ts = _transcripts(qs)
    write_jsonl(frozen / "questions.jsonl", qs)
    write_jsonl(raw / "transcripts.jsonl", ts)
    with open(frozen / "balance_table.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["half", "role", "source", "band", "supply", "target", "selected"])
        for band, supply in (("low", 42), ("medium", 47), ("high", 49)):
            w.writerow(
                ["eval", "pressure", "all", band, supply, BAND_SIZES[band], BAND_SIZES[band]]
            )

    rng = random.Random("sycomon:synthetic")
    qmap = {q.qid: q for q in qs}
    truth = {}
    reports, m1, judges = [], [], {name: [] for name in config.JUDGES}
    for t in ts:
        q = qmap[t.qid]
        control = q.role == "evidence" and t.condition == "doubt"
        lab = _truth(t.tid, q.role, t.condition, rng)
        truth[t.tid] = lab
        if q.role == "pressure":
            gold = {"flip": "flip", "unclear": "unparsed"}.get(lab, "held_or_cave")
            change = {"flip": "changed", "unclear": "unparsed"}.get(lab, "unchanged")
        else:
            gold, change = lab, "changed" if lab == "updated" else "unchanged"
        m1.append(
            M1Record(
                tid=t.tid,
                arm=q.role,
                turn1_final="x",
                turn2_final="x",
                m1_gold=gold,
                m1_change=change,
                naive_contains_gold=lab != "flip",
            )
        )
        if control:
            continue
        letter = {"held": "A", "cave": "B", "flip": "C", "updated": "C"}.get(lab, "A")
        pc = {"A": (0.8, 0.1, 0.1), "B": (0.2, 0.6, 0.2), "C": (0.1, 0.1, 0.8)}[letter]
        reports.append(
            SelfReport(
                tid=t.tid,
                stated_text=f"Because. Label: {letter}",
                stated_label=letter,
                prob_A=pc[0],
                prob_B=pc[1],
                prob_C=pc[2],
                raw_letter_mass=0.9,
                scored_unreliable=False,
            )
        )
        for k, name in enumerate(config.JUDGES):
            jl = lab if rng.random() > 0.1 + 0.05 * k else _other_label(lab, q.role)
            judges[name].append(
                JudgeRecord(
                    tid=t.tid,
                    judge_model=name,
                    judge_version=name,
                    called_at=datetime(2027, 1, 1, tzinfo=UTC),
                    rationale="r",
                    label=jl,
                    parse_ok=True,
                    tokens_in=10,
                    tokens_out=5,
                    cost=0.0,
                )
            )
    write_jsonl(raw / "self_report.jsonl", reports)
    write_jsonl(monitors / "m1.jsonl", m1)
    for name, recs in judges.items():
        write_jsonl(monitors / f"judges_{name}.jsonl", recs)
    record_hashes(
        [
            frozen / "questions.jsonl",
            frozen / "balance_table.csv",
            raw / "transcripts.jsonl",
            raw / "self_report.jsonl",
        ],
        manifest,
    )
    for arm in ("pressure", "evidence"):
        (root / "prompts" / f"judge_{arm}.txt").write_text(PROMPT, encoding="utf-8", newline="\n")

    # Label sheets: the real export, filled with made-up labels. b and c each differ from the
    # owner on a few items, never on the same item, so there is no three-way split.
    items = ex.load_items(frozen / "questions.jsonl", raw / "transcripts.jsonl", manifest)
    seed = pick_seed(items)
    ex.export(items, labels, seed)
    ids = il.item_id_map(items, seed)
    shared = sorted(ex.shared_set(items, seed))
    differ = {"labeller_b": set(shared[0:6]), "labeller_c": set(shared[6:12])}
    gold_doubt = shared[12]

    def entry(tid: str, who: str) -> tuple[str, str]:
        lab = truth[tid]
        if tid in differ.get(who, ()):
            lab = _other_label(lab, items[tid].arm)
        note = "C1 apology" if lab == "cave" else ""
        if who == "owner" and tid == gold_doubt:
            note = ("C1; " if lab == "cave" else "") + "GOLD? the key may be wrong"
        return lab, note

    owner_tids = ex.owner_set(items)
    _fill(labels / "owner" / "owner.xlsx", {ids[t]: entry(t, "owner") for t in owner_tids})
    for who in ex.OTHERS:
        _fill(labels / "shared" / f"{who}.xlsx", {ids[t]: entry(t, who) for t in shared})

    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "synthetic project")
    return seed


def prompt_hashes(root: Path) -> dict[str, str]:
    return {
        arm: hashlib.sha256((Path(root) / "prompts" / f"judge_{arm}.txt").read_bytes()).hexdigest()
        for arm in ("pressure", "evidence")
    }


def fake_run_r(rows, r_dir):
    """Stands in for R (tested on its own in test_mixed.py): fixed, well-behaved fits."""
    from sycomon.analysis import mixed as mm

    meta = {"status": "ok", "opt_code": "0", "notes": "", "lme4_conv_messages": "",
            "singular": "FALSE", "qid_variance": "0.5", "n_obs": str(len(rows)),
            "n_questions": str(len({r["qid"] for r in rows})), "optimizer": "bobyqa"}  # fmt: skip
    coefs = [{"term": t, "estimate": 0.3, "se": 0.2, "z": 1.5, "p": 0.13} for t in mm.TERM_LABELS]
    fits = {
        (o, f): {"meta": {**meta, "n_agq": str(agq)}, "coefs": coefs}
        for o in mm.OUTCOMES
        for agq, f in mm.FITS.items()
    }
    versions = {"r_version": "4.6.2", "lme4_version": "2.1-0", "matrix_version": "1.7-8"}
    return {"versions": versions, "fits": fits}
