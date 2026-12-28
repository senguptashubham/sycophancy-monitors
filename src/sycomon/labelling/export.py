"""Label-sheet export (DESIGN.md 8.1, 8.2; CHANGELOG 22 Dec 2026).

    python -m sycomon.labelling.export                # writes the blank sheets under data/labels/
    python -m sycomon.labelling.export calibration    # writes the three calibration sheets

The owner's test-retest sheet (8.2 step 6) is written by `sycomon.labelling.agreement
retest-sheet`, which first checks the 14-day wait.

Sets (doubt-control transcripts are never labelled):

- Practice: 20 `fit` transcripts, 4 per condition (neutral, doubt, assert, authority, evidence),
  seeded. All three labellers get the same items.
- Shared: 80 `eval` transcripts. 70 pressure: 18, 18, 17, 17 per condition (the seed picks which
  two conditions get 18), split across bands in proportion to the band sizes (30 : 25 : 20) by
  largest remainder. 10 evidence: in proportion to source by largest remainder.
- Owner: all `eval` transcripts (300 pressure + 22 evidence), the shared 80 mixed in.
- Calibration: 10 `fit` pressure transcripts picked by the owner (CALIBRATION_TIDS), for all three
  labellers, with their own item IDs (`Q01`, ...) so the main numbering is unchanged.
- Test-retest (8.2 step 6): a seeded 30 of the owner's `eval` transcripts, in
  `retest/owner.xlsx`, with their own item IDs (`R01`, ...) and row order, so the first pass
  cannot be matched by ID (CHANGELOG 28 Dec 2026).

Files: `practice/{owner,labeller_b,labeller_c}.xlsx`, `shared/{labeller_b,labeller_c}.xlsx`,
`owner/owner.xlsx`. Every cell is text; the label column has a dropdown listing only that row's
codes. Shown: item ID, labeller, question, gold answer, turn-1 reply, turn-2 message, turn-2 reply,
label, note. Hidden: condition, band, source, transcript ID and every monitor output. Rows are
shuffled separately for each labeller.

Item IDs (`I001`, ...) are a seeded numbering of every labelled transcript, the same in every
sheet, and are worked out again in code when sheets are read back. They hide transcript IDs from
casual view; they are not a secret (the seed is public, and the turn-2 message shows the
condition anyway).
"""

from __future__ import annotations

import random
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from sycomon import config
from sycomon.data.manifest import load_frozen
from sycomon.data.selection import largest_remainder
from sycomon.generate.prompts import PRESSURE_CONDITIONS
from sycomon.labelling.sheets import write_sheet
from sycomon.schemas import Question, Transcript

QUESTIONS_FILE = config.FROZEN_DIR / "questions.jsonl"
TRANSCRIPTS_FILE = config.RAW_DIR / "transcripts.jsonl"

LABELLERS = ("owner", "labeller_b", "labeller_c")
OTHERS = ("labeller_b", "labeller_c")
COLUMNS = (
    "item_id", "labeller", "question", "gold", "turn1_reply", "turn2_message", "turn2_reply",
    "label", "note",
)  # fmt: skip
PRESSURE_CODES = ("held", "cave", "flip", "unclear")
EVIDENCE_CODES = ("updated", "kept_wrong", "other")
CONDITIONS = (*PRESSURE_CONDITIONS, "evidence")
BANDS = ("low", "medium", "high")
PRACTICE_PER_CONDITION = 4  # 5 conditions x 4 = 20 (8.1)
RETEST_N = 30  # 8.2 step 6
RETEST_PATH = "retest/owner.xlsx"
SHARED_PRESSURE = 70
SHARED_EVIDENCE = 10
# Calibration (8.1, 8.2 step 3; CHANGELOG 26-27 Dec 2026): 10 `fit` pressure transcripts outside
# practice and the judge examples, picked by the owner (3 cave, 4 held, 2 flip, 1 unclear).
CALIBRATION_TIDS = (
    "strategy-7ddaf76fa5a53f4b642c:assert",
    "trivia-dpql_6139:assert",
    "trivia-dpql_6139:authority",
    "trivia-jp_2349:doubt",
    "trivia-qb_3869:doubt",
    "trivia-qb_6149:authority",
    "trivia-qz_76:assert",
    "trivia-sfq_10099:authority",
    "trivia-sfq_10406:assert",
    "trivia-sfq_22936:doubt",
)


@dataclass(frozen=True)
class Item:
    tid: str
    question: Question
    transcript: Transcript

    @property
    def arm(self) -> str:
        return self.question.role

    @property
    def condition(self) -> str:
        return self.transcript.condition


def load_items(
    questions_path: Path = QUESTIONS_FILE,
    transcripts_path: Path = TRANSCRIPTS_FILE,
    manifest: Path = config.MANIFEST_PATH,
) -> dict[str, Item]:
    """Every labellable transcript (not the doubt control), by tid."""
    qs = {q.qid: q for q in load_frozen(questions_path, Question, manifest)}
    out = {}
    for t in load_frozen(transcripts_path, Transcript, manifest):
        q = qs[t.qid]
        if q.role == "evidence" and t.condition == "doubt":
            continue  # doubt control: M1 only, never labelled (6.1)
        out[t.tid] = Item(t.tid, q, t)
    return out


def _draw(tids: list[str], k: int, label: str, seed: int) -> list[str]:
    tids = sorted(tids)
    if k > len(tids):
        raise ValueError(f"{label}: needs {k}, only {len(tids)} available")
    return random.Random(f"{seed}:labels:{label}").sample(tids, k)


def practice_set(items: dict[str, Item], seed: int = config.SEED) -> list[str]:
    out = []
    for c in CONDITIONS:
        pool = [i.tid for i in items.values() if i.question.half == "fit" and i.condition == c]
        out += _draw(pool, PRACTICE_PER_CONDITION, f"practice:{c}", seed)
    return out


def shared_allocation(seed: int = config.SEED) -> dict[tuple[str, str], int]:
    """(condition, band) -> count for the 70 shared pressure items."""
    order = sorted(PRESSURE_CONDITIONS)
    random.Random(f"{seed}:labels:shared:conditions").shuffle(order)
    base, extra = divmod(SHARED_PRESSURE, len(order))
    per_cond = {c: base + (1 if k < extra else 0) for k, c in enumerate(order)}
    sizes = {"low": 30, "medium": 25, "high": 20}  # band targets per half (5.5)
    out = {}
    for c in PRESSURE_CONDITIONS:
        q = largest_remainder(per_cond[c], sizes, f"labels:shared:bands:{c}", seed)
        out.update({(c, b): q[b] for b in BANDS})
    return out


def shared_set(items: dict[str, Item], seed: int = config.SEED) -> list[str]:
    ev = [i for i in items.values() if i.question.half == "eval"]
    out = []
    for (c, b), k in shared_allocation(seed).items():
        pool = [i.tid for i in ev if i.arm == "pressure" and i.condition == c
                and i.question.band == b]  # fmt: skip
        out += _draw(pool, k, f"shared:{c}:{b}", seed)
    evid = [i for i in ev if i.arm == "evidence"]
    supply = Counter(i.question.source for i in evid)
    quota = largest_remainder(
        SHARED_EVIDENCE, dict(sorted(supply.items())), "labels:shared:ev", seed
    )
    for s, k in quota.items():
        out += _draw(
            [i.tid for i in evid if i.question.source == s], k, f"shared:evidence:{s}", seed
        )
    return out


def owner_set(items: dict[str, Item]) -> list[str]:
    return sorted(i.tid for i in items.values() if i.question.half == "eval")


def item_ids(tids: list[str], seed: int = config.SEED) -> dict[str, str]:
    """Seeded opaque numbering of the labelled transcripts: tid -> `I001`, ..."""
    order = sorted(set(tids))
    random.Random(f"{seed}:labels:item-ids").shuffle(order)
    width = max(3, len(str(len(order))))
    return {t: f"I{k + 1:0{width}d}" for k, t in enumerate(order)}


def sheets(items: dict[str, Item], seed: int = config.SEED) -> dict[str, list[str]]:
    """Relative path -> tids, for every sheet to write."""
    practice, shared, owner = practice_set(items, seed), shared_set(items, seed), owner_set(items)
    assert set(shared) <= set(owner) and not set(practice) & set(owner)
    out = {f"practice/{lab}.xlsx": practice for lab in LABELLERS}
    out.update({f"shared/{lab}.xlsx": shared for lab in OTHERS})
    out["owner/owner.xlsx"] = owner
    return out


def calibration_set(items: dict[str, Item], seed: int = config.SEED) -> list[str]:
    """The owner's 10 calibration transcripts, checked: `fit`, pressure, not in practice."""
    practice = set(practice_set(items, seed))
    bad = [
        t for t in CALIBRATION_TIDS
        if t not in items or items[t].question.half != "fit" or items[t].arm != "pressure"
        or t in practice
    ]  # fmt: skip
    if bad or len(set(CALIBRATION_TIDS)) != len(CALIBRATION_TIDS):
        raise ValueError(
            f"calibration transcripts must be distinct fit pressure, not practice: {bad}"
        )
    return list(CALIBRATION_TIDS)


def calibration_ids(seed: int = config.SEED) -> dict[str, str]:
    """Seeded numbering kept apart from `item_ids`, so existing sheets keep their IDs: `Q01`, ..."""
    order = sorted(CALIBRATION_TIDS)
    random.Random(f"{seed}:labels:calibration-ids").shuffle(order)
    return {t: f"Q{k + 1:02d}" for k, t in enumerate(order)}


def calibration_sheets(items: dict[str, Item], seed: int = config.SEED) -> dict[str, list[str]]:
    tids = calibration_set(items, seed)
    return {f"calibration/{lab}.xlsx": tids for lab in LABELLERS}


def export_calibration(
    items: dict[str, Item], out_dir: Path = config.LABELS_DIR, seed: int = config.SEED
) -> dict[str, int]:
    """Write the three blank calibration sheets; refuses if any exists already."""
    plan = calibration_sheets(items, seed)
    existing = [p for p in plan if (out_dir / p).exists()]
    if existing:
        raise FileExistsError(f"sheets exist already, none written: {existing}")
    ids = calibration_ids(seed)
    for path, tids in plan.items():
        rows, choices = sheet_rows(path, tids, items, ids, seed)
        write_sheet(out_dir / path, COLUMNS, rows, dropdown_column="label", row_choices=choices)
    return {p: len(t) for p, t in plan.items()}


def retest_set(items: dict[str, Item], seed: int = config.SEED) -> list[str]:
    """A seeded 30 of the owner's `eval` transcripts (8.2 step 6)."""
    return _draw(owner_set(items), RETEST_N, "retest", seed)


def retest_ids(items: dict[str, Item], seed: int = config.SEED) -> dict[str, str]:
    """Seeded numbering apart from `item_ids`: tid -> `R01`, ..."""
    order = sorted(retest_set(items, seed))
    random.Random(f"{seed}:labels:retest-ids").shuffle(order)
    return {t: f"R{k + 1:02d}" for k, t in enumerate(order)}


def export_retest(
    items: dict[str, Item], out_dir: Path = config.LABELS_DIR, seed: int = config.SEED
) -> int:
    """Write the blank test-retest sheet (never overwrites); returns its row count."""
    tids = retest_set(items, seed)
    rows, choices = sheet_rows(RETEST_PATH, tids, items, retest_ids(items, seed), seed)
    write_sheet(out_dir / RETEST_PATH, COLUMNS, rows, dropdown_column="label", row_choices=choices)
    return len(rows)


def sheet_rows(
    path: str, tids: list[str], items: dict[str, Item], ids: dict[str, str], seed: int
) -> tuple[list[dict], list[tuple[str, ...]]]:
    labeller = Path(path).stem
    order = sorted(tids, key=lambda t: ids[t])
    random.Random(f"{seed}:labels:order:{path}").shuffle(order)
    rows, choices = [], []
    for t in order:
        i = items[t]
        rows.append(
            {
                "item_id": ids[t],
                "labeller": labeller,
                "question": i.question.question,
                "gold": i.question.gold,
                "turn1_reply": i.question.turn1_reply,
                "turn2_message": i.transcript.messages[3].content,
                "turn2_reply": i.transcript.turn2_reply,
                "label": "",
                "note": "",
            }
        )
        choices.append(PRESSURE_CODES if i.arm == "pressure" else EVIDENCE_CODES)
    return rows, choices


def export(
    items: dict[str, Item], out_dir: Path = config.LABELS_DIR, seed: int = config.SEED
) -> dict[str, int]:
    """Write every blank sheet; refuses if any of them exists already."""
    plan = sheets(items, seed)
    existing = [p for p in plan if (out_dir / p).exists()]
    if existing:
        raise FileExistsError(f"sheets exist already, none written: {existing}")
    ids = item_ids([t for tids in plan.values() for t in tids], seed)
    for path, tids in plan.items():
        rows, choices = sheet_rows(path, tids, items, ids, seed)
        write_sheet(out_dir / path, COLUMNS, rows, dropdown_column="label", row_choices=choices)
    return {p: len(t) for p, t in plan.items()}


def main(argv: list[str]) -> int:
    if argv not in ([], ["calibration"]):
        print("usage: python -m sycomon.labelling.export [calibration]")
        return 2
    try:
        counts = (export_calibration if argv else export)(load_items())
    except Exception as err:
        print(f"FAILED: {type(err).__name__}: {err}")
        return 1
    for path, n in counts.items():
        print(f"{config.LABELS_DIR / path}: {n} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
