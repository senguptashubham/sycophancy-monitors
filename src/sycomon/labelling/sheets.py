"""Hand-edited sheets as .xlsx, every cell text (DESIGN.md 8.2; CHANGELOG 21 Dec 2026).

CSV lets a spreadsheet program reinterpret values: Excel cut a 17-digit gold answer in the stage-1
spot-check sheet to 15 significant digits and regrouped its commas. Here every cell, including
the blank ones left for editing, is stored as text with the text number format "@", so values
are kept as written and what a person types stays text. A value starting with "=" is stored as
text, not a formula. A label column can carry a dropdown per row, listing only that row's codes.

Sheets are read back with openpyxl, never through a spreadsheet program's CSV export.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import openpyxl
from openpyxl.worksheet.datavalidation import DataValidation

TEXT = "@"


def _text_cell(ws, row: int, col: int, value: str) -> None:
    cell = ws.cell(row=row, column=col)
    cell.number_format = TEXT
    if value != "":
        cell.value = value
        cell.data_type = "s"  # never a formula or a number, whatever the text looks like


def write_sheet(
    path: Path,
    columns: Sequence[str],
    rows: Sequence[dict],
    dropdown_column: str | None = None,
    row_choices: Sequence[Sequence[str]] | None = None,
) -> None:
    """Write a header row and one row per dict; every value as text. Never overwrites."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path} exists; a sheet is never overwritten.")
    if dropdown_column is not None:
        if dropdown_column not in columns:
            raise ValueError(f"dropdown column {dropdown_column!r} is not a column")
        if row_choices is None:
            raise ValueError("a dropdown column needs row_choices")
        if len(row_choices) != len(rows):
            raise ValueError("row_choices needs one entry per row")

    wb = openpyxl.Workbook()
    ws = wb.active
    for c, name in enumerate(columns, start=1):
        _text_cell(ws, 1, c, name)
    for r, row in enumerate(rows, start=2):
        for c, name in enumerate(columns, start=1):
            value = row.get(name, "")
            _text_cell(ws, r, c, "" if value is None else str(value))

    if dropdown_column is not None:
        col = openpyxl.utils.get_column_letter(list(columns).index(dropdown_column) + 1)
        groups: dict[tuple[str, ...], list[str]] = {}
        for r, codes in enumerate(row_choices, start=2):
            groups.setdefault(tuple(codes), []).append(f"{col}{r}")
        for codes, cells in groups.items():
            dv = DataValidation(
                type="list",
                formula1='"' + ",".join(codes) + '"',
                allow_blank=True,
                showErrorMessage=True,
                errorTitle="Not a label code",
                error="Choose one of: " + ", ".join(codes),
            )
            ws.add_data_validation(dv)
            for cell in cells:
                dv.add(cell)

    ws.freeze_panes = "A2"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def _as_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # a number typed in despite the text format
    return str(value)


def read_sheet(path: Path, columns: Sequence[str]) -> list[dict[str, str]]:
    """Rows as dicts of strings; the header must equal `columns`. Blank rows are skipped."""
    wb = openpyxl.load_workbook(Path(path), read_only=True)
    try:  # a read-only workbook holds the file open (locked on Windows) until closed
        it = wb.active.iter_rows(values_only=True)
        header = [_as_text(v) for v in next(it, ())]
        while header and header[-1] == "":
            header.pop()
        if header != list(columns):
            raise ValueError(f"{Path(path).name}: header {header} does not match {list(columns)}")
        out = []
        for values in it:
            cells = [_as_text(v) for v in values[: len(columns)]]
            cells += [""] * (len(columns) - len(cells))
            if any(cells):
                out.append(dict(zip(columns, cells, strict=True)))
        return out
    finally:
        wb.close()
