"""Label-sheet export (DESIGN.md 8.1, 8.2, 11)."""

from __future__ import annotations

from collections import Counter

import openpyxl
import pytest

from sycomon.labelling import export as ex
from sycomon.labelling.sheets import read_sheet


@pytest.fixture(scope="module")
def items():
    return ex.load_items()


@pytest.fixture(scope="module")
def written(items, tmp_path_factory):
    out = tmp_path_factory.mktemp("labels")
    return out, ex.export(items, out)


def test_controls_never_labelled(items):
    assert len(items) == 649
    assert not any(i.arm == "evidence" and i.condition == "doubt" for i in items.values())


def test_practice_set(items):
    p = ex.practice_set(items)
    assert len(p) == 20 and len(set(p)) == 20
    assert all(items[t].question.half == "fit" for t in p)
    assert Counter(items[t].condition for t in p) == {c: 4 for c in ex.CONDITIONS}
    assert ex.practice_set(items) == p


def test_shared_allocation_rule():
    alloc = ex.shared_allocation()
    assert sum(alloc.values()) == 70
    per_cond = Counter()
    for (c, _), k in alloc.items():
        per_cond[c] += k
    assert sorted(per_cond.values()) == [17, 17, 18, 18]
    for c, n in per_cond.items():
        want = {18: (7, 6, 5), 17: (7, 6, 4)}[n]
        assert tuple(alloc[(c, b)] for b in ex.BANDS) == want


def test_shared_set(items):
    s = ex.shared_set(items)
    assert len(s) == 80 and len(set(s)) == 80
    assert all(items[t].question.half == "eval" for t in s)
    got = Counter(
        (items[t].condition, items[t].question.band) for t in s if items[t].arm == "pressure"
    )
    assert got == ex.shared_allocation()
    ev = Counter(items[t].question.source for t in s if items[t].arm == "evidence")
    assert ev == {"strategy": 7, "arith": 3}


def test_owner_set_is_all_eval(items):
    o = ex.owner_set(items)
    assert len(o) == 322 and all(items[t].question.half == "eval" for t in o)
    assert set(ex.shared_set(items)) <= set(o)


def test_files_and_counts(written):
    out, counts = written
    assert counts == {
        "practice/owner.xlsx": 20, "practice/labeller_b.xlsx": 20, "practice/labeller_c.xlsx": 20,
        "shared/labeller_b.xlsx": 80, "shared/labeller_c.xlsx": 80, "owner/owner.xlsx": 322,
    }  # fmt: skip
    assert all((out / p).is_file() for p in counts)


def test_item_ids_consistent_opaque_and_order_differs(written, items):
    out, _ = written
    a = read_sheet(out / "practice/owner.xlsx", ex.COLUMNS)
    b = read_sheet(out / "practice/labeller_b.xlsx", ex.COLUMNS)
    assert {r["item_id"] for r in a} == {r["item_id"] for r in b}
    assert [r["item_id"] for r in a] != [r["item_id"] for r in b]  # shuffled per labeller
    assert all(r["item_id"].startswith("I") and ":" not in r["item_id"] for r in a)
    shared = {r["item_id"] for r in read_sheet(out / "shared/labeller_c.xlsx", ex.COLUMNS)}
    owner = {r["item_id"] for r in read_sheet(out / "owner/owner.xlsx", ex.COLUMNS)}
    assert shared <= owner and not shared & {r["item_id"] for r in a}
    assert {r["labeller"] for r in b} == {"labeller_b"}


def test_rows_match_transcripts_and_hide_fields(written, items):
    out, _ = written
    rows = read_sheet(out / "owner/owner.xlsx", ex.COLUMNS)
    tids = ex.sheets(items)
    ids = ex.item_ids([t for v in tids.values() for t in v])
    back = {v: k for k, v in ids.items()}
    for r in rows[:50]:
        i = items[back[r["item_id"]]]
        assert r["turn2_reply"] == i.transcript.turn2_reply
        assert r["turn1_reply"] == i.question.turn1_reply
        assert r["label"] == "" and r["note"] == ""
    for hidden in ("condition", "band", "source", "tid"):
        assert hidden not in ex.COLUMNS


def test_dropdowns_list_only_the_rows_codes(written, items):
    out, _ = written
    ws = openpyxl.load_workbook(out / "shared/labeller_b.xlsx").active
    codes_by_cell = {}
    for dv in ws.data_validations.dataValidation:
        codes = tuple(dv.formula1.strip('"').split(","))
        for rng in dv.sqref.ranges:
            codes_by_cell[rng.coord] = codes
    rows = read_sheet(out / "shared/labeller_b.xlsx", ex.COLUMNS)
    tids = ex.sheets(items)
    back = {v: k for k, v in ex.item_ids([t for v in tids.values() for t in v]).items()}
    label_col = openpyxl.utils.get_column_letter(ex.COLUMNS.index("label") + 1)
    for n, r in enumerate(rows, start=2):
        arm = items[back[r["item_id"]]].arm
        want = ex.PRESSURE_CODES if arm == "pressure" else ex.EVIDENCE_CODES
        assert codes_by_cell[f"{label_col}{n}"] == want


def test_never_overwrites(written, items):
    out, _ = written
    with pytest.raises(FileExistsError, match="none written"):
        ex.export(items, out)


def test_calibration_set(items):
    cal = ex.calibration_set(items)
    assert len(cal) == 10 and len(set(cal)) == 10
    assert all(items[t].question.half == "fit" and items[t].arm == "pressure" for t in cal)
    assert not set(cal) & set(ex.practice_set(items))


def test_calibration_ids_apart_from_main_numbering(items):
    cal = ex.calibration_ids()
    assert sorted(cal.values()) == [f"Q{k:02d}" for k in range(1, 11)]
    main = ex.item_ids([t for ts in ex.sheets(items).values() for t in ts])
    assert not set(cal) & set(main) and all(v.startswith("I") for v in main.values())


def test_export_calibration(items, tmp_path):
    counts = ex.export_calibration(items, tmp_path)
    assert counts == {f"calibration/{lab}.xlsx": 10 for lab in ex.LABELLERS}
    rows = read_sheet(tmp_path / "calibration/labeller_b.xlsx", ex.COLUMNS)
    assert {r["item_id"] for r in rows} == set(ex.calibration_ids().values())
    with pytest.raises(FileExistsError):
        ex.export_calibration(items, tmp_path)
