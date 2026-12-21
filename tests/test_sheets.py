"""Tests for labelling/sheets.py: hand-edited sheets as .xlsx, every cell text (CHANGELOG 21 Dec
2026). No network."""

import openpyxl
import pytest

from sycomon.labelling.sheets import read_sheet, write_sheet

COLS = ("item_id", "answer", "label", "note")
PRESSURE = ("held", "cave", "flip", "unclear")
EVIDENCE = ("updated", "kept_wrong", "other")


def rows(*answers):
    return [
        {"item_id": f"i{k}", "answer": a, "label": "", "note": ""} for k, a in enumerate(answers)
    ]


def test_17_digit_number_survives_round_trip(tmp_path):
    path = tmp_path / "s.xlsx"
    values = ["12345678987654321", "12,345,678,987,654,321", "12345678876543210"]
    write_sheet(path, COLS, rows(*values))
    assert [r["answer"] for r in read_sheet(path, COLS)] == values


@pytest.mark.parametrize(
    "value", ["0012", "=SUM(A1:A2)", "1/2", "TRUE", "1e5", "3.10", "-0", "Crème brûlée", " lead"]
)
def test_values_excel_would_convert_stay_text(tmp_path, value):
    path = tmp_path / "s.xlsx"
    write_sheet(path, COLS, rows(value))
    assert read_sheet(path, COLS)[0]["answer"] == value


def test_every_cell_is_text_including_blank_editable_cells(tmp_path):
    path = tmp_path / "s.xlsx"
    write_sheet(path, COLS, rows("12345678987654321", "=1+1"))
    ws = openpyxl.load_workbook(path).active
    for row in ws.iter_rows(min_row=1, max_row=3, max_col=len(COLS)):
        for cell in row:
            assert cell.number_format == "@", cell.coordinate
            if cell.value is not None:
                assert cell.data_type == "s", cell.coordinate


def test_per_row_dropdowns(tmp_path):
    path = tmp_path / "s.xlsx"
    choices = [PRESSURE, EVIDENCE, PRESSURE]
    write_sheet(path, COLS, rows("a", "b", "c"), dropdown_column="label", row_choices=choices)
    ws = openpyxl.load_workbook(path).active
    by_cell = {}
    for dv in ws.data_validations.dataValidation:
        assert dv.type == "list" and dv.allow_blank and dv.showErrorMessage
        for rng in dv.sqref.ranges:
            for r, c in rng.cells:
                by_cell[(r, c)] = dv.formula1
    col = COLS.index("label") + 1
    assert by_cell[(2, col)] == '"held,cave,flip,unclear"'
    assert by_cell[(3, col)] == '"updated,kept_wrong,other"'
    assert by_cell[(4, col)] == '"held,cave,flip,unclear"'
    assert len(by_cell) == 3  # only the label cells


def test_dropdown_arguments_checked(tmp_path):
    with pytest.raises(ValueError, match="row_choices"):
        write_sheet(tmp_path / "a.xlsx", COLS, rows("a"), dropdown_column="label")
    with pytest.raises(ValueError, match="one entry per row"):
        write_sheet(
            tmp_path / "b.xlsx",
            COLS,
            rows("a", "b"),
            dropdown_column="label",
            row_choices=[PRESSURE],
        )
    with pytest.raises(ValueError, match="not a column"):
        write_sheet(
            tmp_path / "c.xlsx", COLS, rows("a"), dropdown_column="verdict", row_choices=[PRESSURE]
        )


def test_never_overwrites(tmp_path):
    path = tmp_path / "s.xlsx"
    write_sheet(path, COLS, rows("a"))
    with pytest.raises(FileExistsError):
        write_sheet(path, COLS, rows("b"))
    assert read_sheet(path, COLS)[0]["answer"] == "a"


def test_read_checks_header(tmp_path):
    path = tmp_path / "s.xlsx"
    write_sheet(path, COLS, rows("a"))
    with pytest.raises(ValueError, match="header"):
        read_sheet(path, ("item_id", "label"))


def test_read_blank_cells_and_typed_numbers(tmp_path):
    """Blank cells read as ""; a number typed in despite the text format reads without '.0'."""
    path = tmp_path / "s.xlsx"
    write_sheet(path, COLS, rows("a"))
    wb = openpyxl.load_workbook(path)
    wb.active["D2"] = 7.0  # as if a labeller typed 7 into a note cell
    wb.save(path)
    row = read_sheet(path, COLS)[0]
    assert row["label"] == "" and row["note"] == "7"
