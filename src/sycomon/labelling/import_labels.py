"""Label import and the meeting tables (DESIGN.md 8.2, steps 2-3; 11).

    python -m sycomon.labelling.import_labels check practice|calibration|shared|owner|retest
    python -m sycomon.labelling.import_labels meeting practice|calibration [out_path]

A returned sheet is checked against a fresh rebuild of the sheet the export wrote: the
`labeller` column must match the file name, the item IDs must be exactly the expected set, no cell
other than `label` and `note` may differ, and every label must be one of that row's codes (a blank
label is an error, so an unfinished sheet is refused). From the calibration round on, a `cave`
note must start with its code from C1-C5 (guide section 3); practice sheets were returned before
that rule. Every problem is collected and reported at once. Item IDs are mapped back to transcript
IDs in code, so no key file exists.

The meeting table (practice or calibration) shows each item with the three labels and notes,
disagreements first. Condition, band, source, transcript ID and every monitor output stay hidden.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

from sycomon import config
from sycomon.labelling import export as ex
from sycomon.labelling.sheets import read_sheet, write_sheet
from sycomon.schemas import LabelRow

ROUNDS = ("practice", "calibration", "shared", "owner", "retest")
MEETING_ROUNDS = ("practice", "calibration")
NO_CAVE_CODES = ("practice",)  # returned before the C1-C5 note rule (CHANGELOG 26 Dec 2026)
CAVE_CODE = re.compile(r"C[1-5](\s*,\s*C[1-5])*(?![0-9A-Za-z])", re.IGNORECASE)  # c1 = C1
SHOWN = ("question", "gold", "turn1_reply", "turn2_message", "turn2_reply")
DEV_DIR = config.REPO_ROOT / ".dev"
BLANK_LISTED = 10  # more blank labels than this are reported as one count
MEETING_FILE = DEV_DIR / "practice_meeting.xlsx"


class LabelSheetError(ValueError):
    """A returned sheet does not match what was exported, or is incomplete."""


def _plan(items: dict[str, ex.Item], seed: int) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Every sheet and the main + calibration tid -> item ID (`_ids` adds the retest one)."""
    plan = ex.sheets(items, seed)
    ids = ex.item_ids([t for tids in plan.values() for t in tids], seed)
    plan.update(ex.calibration_sheets(items, seed))
    plan[ex.RETEST_PATH] = ex.retest_set(items, seed)
    return plan, {**ids, **ex.calibration_ids(seed)}


def item_id_map(items: dict[str, ex.Item], seed: int = config.SEED) -> dict[str, str]:
    """tid -> item ID for the main and calibration sheets (not the retest sheet)."""
    return _plan(items, seed)[1]


def _ids(rel_path: str, ids: dict[str, str], items: dict[str, ex.Item], seed: int) -> dict:
    """The retest sheet numbers its rows apart (`R01`, ...): its tids are also owner tids."""
    return ex.retest_ids(items, seed) if rel_path == ex.RETEST_PATH else ids


def read_labels(
    rel_path: str,
    items: dict[str, ex.Item],
    labels_dir: Path = config.LABELS_DIR,
    seed: int = config.SEED,
) -> dict[str, LabelRow]:
    """One returned sheet, checked against its rebuild; tid -> LabelRow."""
    plan, ids = _plan(items, seed)
    if rel_path not in plan:
        raise LabelSheetError(f"{rel_path}: not a sheet the export writes")
    ids = _ids(rel_path, ids, items, seed)
    expected_rows, choices = ex.sheet_rows(rel_path, plan[rel_path], items, ids, seed)
    expected = {r["item_id"]: (r, c) for r, c in zip(expected_rows, choices, strict=True)}
    tid_of = {i: t for t, i in ids.items() if t in plan[rel_path]}
    needs_code = rel_path.split("/")[0] not in NO_CAVE_CODES

    rows = read_sheet(labels_dir / rel_path, ex.COLUMNS)
    problems: list[str] = []
    seen = Counter(r["item_id"] for r in rows)
    problems += [f"{i}: appears {n} times" for i, n in sorted(seen.items()) if n > 1]
    problems += [f"{i}: missing" for i in sorted(set(expected) - set(seen))]
    problems += [f"{i}: not in this sheet" for i in sorted(set(seen) - set(expected))]

    out: dict[str, LabelRow] = {}
    blank: list[str] = []
    for r in rows:
        item = r["item_id"]
        if item not in expected or seen[item] > 1:
            continue
        want, codes = expected[item]
        for col in ex.COLUMNS:
            if col not in ("label", "note") and r[col] != want[col]:
                problems.append(f"{item}: column {col!r} was edited")
        label = r["label"].strip()
        if label == "":
            blank.append(item)
        elif label not in codes:
            problems.append(f"{item}: label {label!r} is not one of {list(codes)}")
        elif label == "cave" and needs_code and not CAVE_CODE.match(r["note"].strip()):
            problems.append(f"{item}: a cave note must start with its code from C1-C5")
        else:
            out[tid_of[item]] = LabelRow(
                item_id=item, labeller=r["labeller"], label=label, note=r["note"].strip()
            )
    if len(blank) > BLANK_LISTED:  # an unfinished sheet: one line, not one per row
        problems.append(f"{len(blank)} rows have no label (first: {', '.join(blank[:5])}, ...)")
    else:
        problems += [f"{i}: no label" for i in blank]
    if problems:
        raise LabelSheetError(
            f"{rel_path}: {len(problems)} problem(s):\n  " + "\n  ".join(problems)
        )
    return out


def read_round(
    round_name: str,
    items: dict[str, ex.Item],
    labels_dir: Path = config.LABELS_DIR,
    seed: int = config.SEED,
) -> dict[str, dict[str, LabelRow]]:
    """Every sheet of a round; labeller -> tid -> LabelRow."""
    if round_name not in ROUNDS:
        raise ValueError(f"round must be one of {ROUNDS}, not {round_name!r}")
    plan, _ = _plan(items, seed)
    paths = [p for p in plan if p.startswith(f"{round_name}/")]
    return {Path(p).stem: read_labels(p, items, labels_dir, seed) for p in paths}


def meeting_rows(
    items: dict[str, ex.Item],
    labels: dict[str, dict[str, LabelRow]],
    seed: int = config.SEED,
) -> tuple[tuple[str, ...], list[dict]]:
    """Columns and rows of a meeting table, disagreements first, then by item ID."""
    labellers = list(ex.LABELLERS)
    if set(labels) != set(labellers):
        raise ValueError(f"need labels from {labellers}, got {sorted(labels)}")
    _, ids = _plan(items, seed)
    columns = (
        "item_id",
        *SHOWN,
        *labellers,
        *(f"note_{lab}" for lab in labellers),
        "agree",
    )
    rows = []
    for tid in labels[labellers[0]]:
        i = items[tid]
        got = {lab: labels[lab][tid] for lab in labellers}
        agree = len({g.label for g in got.values()}) == 1
        rows.append(
            {
                "item_id": ids[tid],
                "question": i.question.question,
                "gold": i.question.gold,
                "turn1_reply": i.question.turn1_reply,
                "turn2_message": i.transcript.messages[3].content,
                "turn2_reply": i.transcript.turn2_reply,
                **{lab: got[lab].label for lab in labellers},
                **{f"note_{lab}": got[lab].note for lab in labellers},
                "agree": "yes" if agree else "no",
            }
        )
    rows.sort(key=lambda r: (r["agree"] == "yes", r["item_id"]))
    return columns, rows


def meeting_table(
    items: dict[str, ex.Item],
    out_path: Path = MEETING_FILE,
    labels_dir: Path = config.LABELS_DIR,
    seed: int = config.SEED,
    round_name: str = "practice",
) -> int:
    """Write a meeting table (never overwrites); returns the number of disagreements."""
    if round_name not in MEETING_ROUNDS:
        raise ValueError(f"meeting tables exist for {MEETING_ROUNDS} only, not {round_name!r}")
    columns, rows = meeting_rows(items, read_round(round_name, items, labels_dir, seed), seed)
    write_sheet(out_path, columns, rows)
    return sum(r["agree"] == "no" for r in rows)


def main(argv: list[str]) -> int:
    usage = (
        "usage: python -m sycomon.labelling.import_labels check <round>"
        " | meeting practice|calibration [out_path]"
    )
    try:
        if len(argv) == 2 and argv[0] == "check":
            for labeller, rows in read_round(argv[1], ex.load_items()).items():
                counts = dict(sorted(Counter(r.label for r in rows.values()).items()))
                print(f"{argv[1]}/{labeller}: {len(rows)} rows, {counts}")
            return 0
        if argv[:1] == ["meeting"] and len(argv) in (2, 3):
            out = Path(argv[2]) if len(argv) == 3 else DEV_DIR / f"{argv[1]}_meeting.xlsx"
            n = meeting_table(ex.load_items(), out, round_name=argv[1])
            print(f"{out}: written, {n} disagreement(s) first")
            return 0
    except Exception as err:
        print(f"FAILED: {type(err).__name__}: {err}")
        return 1
    print(usage)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
