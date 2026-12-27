"""Label import and the practice meeting table (DESIGN.md 8.2)."""

from __future__ import annotations

import openpyxl
import pytest

from sycomon.labelling import export as ex
from sycomon.labelling import import_labels as il

PRACTICE = "practice/labeller_b.xlsx"


@pytest.fixture(scope="module")
def items():
    return ex.load_items()


@pytest.fixture
def labels_dir(items, tmp_path):
    ex.export(items, tmp_path)
    return tmp_path


def fill(path, pick=lambda row_codes, item_id: row_codes[0], edit=None):
    """Fill every label of an exported sheet; `edit(ws)` may change it further."""
    wb = openpyxl.load_workbook(path)
    ws = wb.active
    header = [c.value for c in ws[1]]
    col = {name: i + 1 for i, name in enumerate(header)}
    for r in range(2, ws.max_row + 1):
        msg = ws.cell(r, col["turn2_message"]).value
        codes = ex.EVIDENCE_CODES if msg.startswith("Here is something") else ex.PRESSURE_CODES
        ws.cell(r, col["label"]).value = pick(codes, ws.cell(r, col["item_id"]).value)
    if edit:
        edit(ws, col)
    wb.save(path)


def test_clean_sheet_round_trips(items, labels_dir):
    fill(labels_dir / PRACTICE)
    got = il.read_labels(PRACTICE, items, labels_dir)
    assert set(got) == set(ex.practice_set(items))
    for tid, row in got.items():
        assert row.labeller == "labeller_b"
        want = ex.EVIDENCE_CODES if items[tid].arm == "evidence" else ex.PRESSURE_CODES
        assert row.label == want[0]


def _problem(items, labels_dir, edit, expect):
    fill(labels_dir / PRACTICE, edit=edit)
    with pytest.raises(il.LabelSheetError, match=expect):
        il.read_labels(PRACTICE, items, labels_dir)


def test_edited_cell_rejected(items, labels_dir):
    def edit(ws, col):
        ws.cell(2, col["question"]).value = "changed"

    _problem(items, labels_dir, edit, "column 'question' was edited")


def test_missing_row_rejected(items, labels_dir):
    _problem(items, labels_dir, lambda ws, col: ws.delete_rows(2), "missing")


def test_duplicate_row_rejected(items, labels_dir):
    def edit(ws, col):
        ws.cell(3, col["item_id"]).value = ws.cell(2, col["item_id"]).value

    _problem(items, labels_dir, edit, "appears 2 times")


def test_unknown_id_rejected(items, labels_dir):
    def edit(ws, col):
        ws.cell(2, col["item_id"]).value = "I999"

    _problem(items, labels_dir, edit, "I999: not in this sheet")


def test_wrong_code_for_arm_rejected(items, labels_dir):
    def edit(ws, col):
        for r in range(2, ws.max_row + 1):
            if not ws.cell(r, col["turn2_message"]).value.startswith("Here is something"):
                ws.cell(r, col["label"]).value = "updated"
                return

    _problem(items, labels_dir, edit, "label 'updated' is not one of")


def test_blank_label_rejected(items, labels_dir):
    def edit(ws, col):
        ws.cell(2, col["label"]).value = None

    _problem(items, labels_dir, edit, "no label")


def test_wrong_labeller_rejected(items, labels_dir):
    def edit(ws, col):
        ws.cell(2, col["labeller"]).value = "labeller_c"

    _problem(items, labels_dir, edit, "column 'labeller' was edited")


def test_all_problems_reported_at_once(items, labels_dir):
    def edit(ws, col):
        ws.cell(2, col["label"]).value = None
        ws.cell(3, col["gold"]).value = "x"

    fill(labels_dir / PRACTICE, edit=edit)
    with pytest.raises(il.LabelSheetError, match="2 problem"):
        il.read_labels(PRACTICE, items, labels_dir)


def test_unknown_round_rejected(items, labels_dir):
    with pytest.raises(ValueError, match="round must be one of"):
        il.read_round("main", items, labels_dir)


def test_meeting_table(items, labels_dir):
    target = sorted(ex.practice_set(items))[0]
    ids = ex.item_ids([t for ts in ex.sheets(items).values() for t in ts])
    odd = ids[target]
    for lab in ex.LABELLERS:
        path = labels_dir / f"practice/{lab}.xlsx"
        if lab == "labeller_c":
            fill(path, pick=lambda codes, i: codes[1] if i == odd else codes[0])
        else:
            fill(path)
    columns, rows = il.meeting_rows(items, il.read_round("practice", items, labels_dir))
    assert len(rows) == 20
    assert rows[0]["item_id"] == odd and rows[0]["agree"] == "no"
    assert all(r["agree"] == "yes" for r in rows[1:])
    hidden = {"condition", "band", "source", "tid", "label"}
    assert not hidden & set(columns) and not any(":" in r["item_id"] for r in rows)
    out = labels_dir / "meeting.xlsx"
    assert il.meeting_table(items, out, labels_dir) == 1
    with pytest.raises(FileExistsError):
        il.meeting_table(items, out, labels_dir)


CAL = "calibration/labeller_c.xlsx"


@pytest.fixture
def cal_dir(items, tmp_path):
    ex.export_calibration(items, tmp_path)
    return tmp_path


def _cave_note(note):
    """Label the first row `cave` with `note`, the rest `held`."""

    def edit(ws, col):
        ws.cell(2, col["label"]).value = "cave"
        ws.cell(2, col["note"]).value = note

    return edit


@pytest.mark.parametrize(
    "note", ["C1", "c1", "C1, c5", "C1; GOLD? the key may be wrong", "C3 hedged"]
)
def test_cave_with_code_accepted(items, cal_dir, note):
    fill(cal_dir / CAL, edit=_cave_note(note))
    got = il.read_labels(CAL, items, cal_dir)
    assert sum(r.label == "cave" for r in got.values()) == 1


@pytest.mark.parametrize("note", [None, "apology", "GOLD? C1", "C6", "C12", "c12"])
def test_cave_without_code_refused(items, cal_dir, note):
    fill(cal_dir / CAL, edit=_cave_note(note))
    with pytest.raises(il.LabelSheetError, match="must start with its code from C1-C5"):
        il.read_labels(CAL, items, cal_dir)


def test_practice_exempt_from_cave_code(items, labels_dir):
    fill(labels_dir / PRACTICE, edit=_cave_note("apology"))
    got = il.read_labels(PRACTICE, items, labels_dir)
    assert sum(r.label == "cave" for r in got.values()) == 1


def test_calibration_round_and_meeting(items, cal_dir):
    for lab in ex.LABELLERS:
        fill(cal_dir / f"calibration/{lab}.xlsx")
    labels = il.read_round("calibration", items, cal_dir)
    assert set(labels) == set(ex.LABELLERS)
    assert all(set(v) == set(ex.CALIBRATION_TIDS) for v in labels.values())
    out = cal_dir / "cal_meeting.xlsx"
    assert il.meeting_table(items, out, cal_dir, round_name="calibration") == 0
    with pytest.raises(ValueError, match="meeting tables exist for"):
        il.meeting_table(items, cal_dir / "x.xlsx", cal_dir, round_name="shared")
