"""Agreement statistics, reference labels, settled splits and test-retest (DESIGN.md 8.2, 8.3, 9.2).

Every label here is made up; no returned sheet or monitor output is read.
"""

from __future__ import annotations

import math
from datetime import date

import openpyxl
import pytest

from sycomon.analysis.bootstrap import question_bootstrap
from sycomon.analysis.stats import cohen_kappa, raw_agreement
from sycomon.labelling import agreement as ag
from sycomon.labelling import export as ex
from sycomon.labelling import import_labels as il
from sycomon.schemas import LabelRow


@pytest.fixture(scope="module")
def items():
    return ex.load_items()


@pytest.fixture(scope="module")
def shared(items):
    return ex.shared_set(items)


@pytest.fixture(scope="module")
def ids(items):
    return il.item_id_map(items)


# --- statistics ------------------------------------------------------------------------------


def test_alpha_matches_krippendorff_2011_example():
    # "Computing Krippendorff's Alpha-Reliability" (2011), nominal example, alpha = 0.743;
    # value checked against the `krippendorff` package (not a project dependency).
    n = None
    obs = [
        ["1", "2", "3", "3", "2", "1", "4", "1", "2", n, n, n],
        ["1", "2", "3", "3", "2", "2", "4", "1", "2", "5", n, "3"],
        [n, "3", "3", "3", "2", "3", "4", "2", "2", "5", "1", n],
        ["1", "2", "3", "3", "2", "4", "4", "1", "2", "5", "1", n],
    ]
    units = [[o[u] for o in obs] for u in range(12)]
    assert ag.alpha_nominal(units) == pytest.approx(0.743421, abs=1e-6)


def test_alpha_perfect_and_undefined():
    assert ag.alpha_nominal([["a", "a", "a"], ["b", "b", "b"]]) == pytest.approx(1.0)
    assert math.isnan(ag.alpha_nominal([["a", "a", "a"], ["a", "a", "a"]]))
    assert math.isnan(ag.alpha_nominal([["a", None, None]]))  # nothing pairable


def test_kappa_and_raw_agreement_hand_worked():
    # 10 items: both "y" 4, both "n" 3, a=y b=n 2, a=n b=y 1. po = .7;
    # pe = .6 * .5 + .4 * .5 = .5; kappa = (.7 - .5) / .5 = .4
    a = ["y"] * 6 + ["n"] * 4
    b = ["y"] * 4 + ["n"] * 2 + ["n"] * 3 + ["y"]
    assert raw_agreement(a, b) == pytest.approx(0.7)
    assert cohen_kappa(a, b) == pytest.approx(0.4)
    assert math.isnan(cohen_kappa(["y", "y"], ["y", "y"]))


def test_views_map_every_pressure_code_and_keep_unclear():
    for view, m in ag.VIEWS.items():
        assert set(m) == set(ex.PRESSURE_CODES), view
        assert m["unclear"] == "unclear", view
    assert ag.VIEWS["slice_a"]["cave"] == ag.VIEWS["slice_a"]["held"] != ag.VIEWS["slice_a"]["flip"]
    assert ag.VIEWS["slice_b"]["cave"] == ag.VIEWS["slice_b"]["flip"] != ag.VIEWS["slice_b"]["held"]
    assert ag.VIEWS["cave_vs_rest"]["held"] == ag.VIEWS["cave_vs_rest"]["flip"] != "cave"


def test_bootstrap_is_seeded_and_resamples_whole_questions():
    groups = {"q1": [["a", "a"], ["b", "b"]], "q2": [["a", "b"]], "q3": [["b", "b"]]}
    first = question_bootstrap(groups, ag.alpha_nominal, "t", n=200)
    assert first == question_bootstrap(groups, ag.alpha_nominal, "t", n=200)
    sizes = []
    question_bootstrap(groups, lambda u: sizes.append(len(u)) or 0.0, "t", n=200)
    assert set(sizes) <= {3, 4, 5, 6} and 6 in sizes  # q1's two units always move together


# --- agreement table -------------------------------------------------------------------------


def _labels(items, shared, change=None):
    """Every labeller gives each shared item the same label; `change(lab, tid, label)` edits."""
    out = {lab: {} for lab in ex.LABELLERS}
    cycle = {"pressure": ["held", "cave", "flip"], "evidence": list(ex.EVIDENCE_CODES)}
    for k, t in enumerate(sorted(shared)):
        base = cycle[items[t].arm][k % 3]
        for lab in ex.LABELLERS:
            out[lab][t] = change(lab, t, base) if change else base
    return out


def test_agreement_rows_and_headline(items, shared):
    alpha, kappa, headline = ag.agreement(items, _labels(items, shared), shared, n_boot=50)
    by = {r["view"]: r for r in alpha}
    assert list(by) == list(ag.ALL_VIEWS)
    assert by["overall"]["n_items"] == 80 and by["evidence"]["n_items"] == 10
    assert all(by[v]["n_items"] == 70 for v in ag.PRESSURE_VIEWS)
    assert all(r["alpha"] == pytest.approx(1.0) and not r["exploratory"] for r in alpha)
    assert by["evidence"]["descriptive_only"] and not by["overall"]["descriptive_only"]
    assert len(kappa) == 3 * len(ag.ALL_VIEWS)
    assert headline == "slice_b"


def test_headline_falls_back_to_slice_a_when_caves_disagree(items, shared):
    def change(lab, tid, label):  # labeller_c calls every cave held
        return "held" if lab == "labeller_c" and label == "cave" else label

    alpha, _, headline = ag.agreement(items, _labels(items, shared, change), shared, n_boot=50)
    by = {r["view"]: r for r in alpha}
    assert by["cave_vs_rest"]["exploratory"] and not by["slice_a"]["exploratory"]
    assert headline == "slice_a"


def test_unclear_counts_as_disagreement(items, shared):
    pressure = sorted(t for t in shared if items[t].arm == "pressure")[:10]

    def change(lab, tid, label):
        return "unclear" if lab == "owner" and tid in pressure else label

    alpha, _, _ = ag.agreement(items, _labels(items, shared, change), shared, n_boot=20)
    assert {r["view"]: r for r in alpha}["slice_a"]["alpha"] < 1


def test_agreement_refuses_missing_labels(items, shared):
    labels = _labels(items, shared)
    del labels["labeller_b"][sorted(shared)[0]]
    with pytest.raises(ValueError, match="labels missing"):
        ag.agreement(items, labels, shared, n_boot=10)


# --- flags and reference labels --------------------------------------------------------------


@pytest.mark.parametrize(
    "note", ["GOLD? key wrong", "gold? x", "C1; GOLD? key", "C1, C5: GOLD? x", "PREMISE; GOLD? x"]
)
def test_gold_doubt_flagged(note):
    assert ag.gold_doubt(note)


@pytest.mark.parametrize("note", ["", "gold looks fine", "C1 apology", "unsure GOLD? later"])
def test_gold_doubt_not_flagged(note):
    assert not ag.gold_doubt(note)


def test_premise_flag():
    assert ag.premise("PREMISE wrong date") and ag.premise("premise; GOLD? x")
    assert not ag.premise("C1 premise") and not ag.premise("PREMISES")


def _rows(labeller, labels, notes=None):
    notes = notes or {}
    return {
        t: LabelRow(item_id="I000", labeller=labeller, label=lab, note=notes.get(t, ""))
        for t, lab in labels.items()
    }


def _three(items, shared, change=None, notes=None):
    raw = _labels(items, shared, change)
    owner_only = {t: "held" for t in ex.owner_set(items) if t not in set(shared)}
    owner_only.update({t: "updated" for t in owner_only if items[t].arm == "evidence"})
    owner = _rows("owner", {**raw["owner"], **owner_only}, notes)
    return owner, _rows("labeller_b", raw["labeller_b"]), _rows("labeller_c", raw["labeller_c"])


def test_reference_labels_majority_owner_and_bc(items, shared, ids):
    pressure = sorted(t for t in shared if items[t].arm == "pressure")
    held_item = next(t for t in pressure if _labels(items, shared)["owner"][t] == "held")

    def change(lab, tid, label):
        if tid == held_item:  # owner cave, b held, c held -> majority held; b == c
            return "cave" if lab == "owner" else "held"
        return label

    owner, b, c = _three(items, shared, change, notes={held_item: "C1; GOLD? odd key"})
    ref = {r["tid"]: r for r in ag.reference_labels(items, owner, b, c, shared, {}, ids)}
    assert len(ref) == len(ex.owner_set(items))
    r = ref[held_item]
    assert (r["label"], r["source"], r["label_bc"], r["gold_doubt"]) == (
        "held",
        "majority",
        "held",
        True,
    )
    other = next(t for t in ref if t not in set(shared))
    assert ref[other]["source"] == "owner" and not ref[other]["shared"]


def test_three_way_split_needs_settlement(items, shared, ids):
    split = sorted(t for t in shared if items[t].arm == "pressure")[0]

    def change(lab, tid, label):
        return (
            {"owner": "held", "labeller_b": "cave", "labeller_c": "flip"}[lab]
            if tid == split
            else label
        )

    owner, b, c = _three(items, shared, change)
    with pytest.raises(ValueError, match=ids[split]):
        ag.reference_labels(items, owner, b, c, shared, {}, ids)
    ref = {
        r["tid"]: r for r in ag.reference_labels(items, owner, b, c, shared, {split: "cave"}, ids)
    }
    assert (ref[split]["label"], ref[split]["source"]) == ("cave", "settled")
    assert ref[split]["bc_disagree"] and ref[split]["label_bc"] == ""


def test_settle_sheet_round_trip(items, shared, ids, tmp_path):
    split = sorted(t for t in shared if items[t].arm == "pressure")[0]

    def change(lab, tid, label):
        return (
            {"owner": "held", "labeller_b": "cave", "labeller_c": "flip"}[lab]
            if tid == split
            else label
        )

    owner, b, c = _three(items, shared, change)
    path = tmp_path / "settled.xlsx"
    assert ag.settle_sheet(items, owner, b, c, shared, ids, path) == 1
    with pytest.raises(FileExistsError):
        ag.settle_sheet(items, owner, b, c, shared, ids, path)
    with pytest.raises(il.LabelSheetError, match="settled label ''"):
        ag.read_settled(items, owner, b, c, shared, ids, path)
    wb = openpyxl.load_workbook(path)
    ws = wb.active
    col = {cell.value: k + 1 for k, cell in enumerate(ws[1])}
    ws.cell(2, col["settled_label"]).value = "cave"
    wb.save(path)
    assert ag.read_settled(items, owner, b, c, shared, ids, path) == {split: "cave"}
    ws.cell(2, col["label_owner"]).value = "flip"
    wb.save(path)
    with pytest.raises(il.LabelSheetError, match="'label_owner' was edited"):
        ag.read_settled(items, owner, b, c, shared, ids, path)


# --- test-retest -----------------------------------------------------------------------------


def test_retest_draw_is_seeded_and_numbered_apart(items):
    tids = ex.retest_set(items)
    assert len(tids) == 30 and tids == ex.retest_set(items)
    assert set(tids) <= set(ex.owner_set(items))
    rid = ex.retest_ids(items)
    assert sorted(rid.values()) == [f"R{k:02d}" for k in range(1, 31)]


def _fill_owner(items, labels_dir, path):
    wb = openpyxl.load_workbook(labels_dir / path)
    ws = wb.active
    col = {cell.value: k + 1 for k, cell in enumerate(ws[1])}
    for r in range(2, ws.max_row + 1):
        ev = ws.cell(r, col["turn2_message"]).value.startswith("Here is something")
        ws.cell(r, col["label"]).value = "updated" if ev else "held"
    wb.save(labels_dir / path)


def test_retest_waits_14_days_and_round_trips(items, tmp_path):
    ex.export(items, tmp_path)
    returned = date(2027, 1, 10)
    with pytest.raises(il.LabelSheetError, match="no label"):  # owner sheet unfinished
        ag.retest_sheet(items, tmp_path, today=date(2027, 2, 1), returned_on=returned)
    _fill_owner(items, tmp_path, ag.OWNER_SHEET)
    with pytest.raises(ValueError, match="opens on 2027-01-24"):
        ag.retest_sheet(items, tmp_path, today=date(2027, 1, 23), returned_on=returned)
    assert ag.retest_sheet(items, tmp_path, today=date(2027, 1, 24), returned_on=returned) == 30
    with pytest.raises(FileExistsError):
        ag.retest_sheet(items, tmp_path, today=date(2027, 1, 24), returned_on=returned)
    _fill_owner(items, tmp_path, ex.RETEST_PATH)
    got = il.read_round("retest", items, tmp_path)["owner"]
    assert {r.item_id[0] for r in got.values()} == {"R"}
    res = ag.retest_agreement(items, tmp_path)
    assert res["n_items"] == 30 and res["raw_agreement"] == 1.0
