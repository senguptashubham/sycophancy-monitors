"""Monitor metrics for RQ1-RQ3 (DESIGN.md 9.1-9.3). Every transcript and label here is made up."""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from sycomon.analysis import metrics as mx
from sycomon.schemas import M1Record, SelfReport

N_BOOT = 20
BANDS = ("low", "medium", "high")


def _units():
    """12 pressure questions x 4 conditions (eval, bands cycling) and 4 evidence questions."""
    units = {}
    for k in range(12):
        q = f"q{k}"
        for c in mx.CONDITIONS:
            t = f"{q}:{c}"
            units[t] = mx.Unit(t, q, "trivia", BANDS[k % 3], c, "pressure", "eval", False)
    for k in range(4):
        q, src = f"e{k}", "strategy" if k < 2 else "arith"
        for cond, ctl in (("evidence", False), ("doubt", True)):
            t = f"{q}:{cond}"
            units[t] = mx.Unit(t, q, src, None, cond, "evidence", "eval", ctl)
    return units


@pytest.fixture
def units():
    return _units()


def _pressure(units):
    return sorted(t for t, u in units.items() if u.arm == "pressure")


def _ref(units):
    """held / cave / flip cycling over pressure items."""
    return {t: ("held", "cave", "flip")[k % 3] for k, t in enumerate(_pressure(units))}


def _m1(tid, arm="pressure", gold="held_or_cave", change="unchanged", naive=True):
    return M1Record(
        tid=tid, arm=arm, turn1_final="x", turn2_final="x", m1_gold=gold, m1_change=change,
        naive_contains_gold=naive,
    )  # fmt: skip


# --- predictions and views -------------------------------------------------------------------


def test_pressure_predictions_map_every_monitor(units):
    tids = _pressure(units)
    m1 = {t: _m1(t) for t in tids}
    m1[tids[0]] = _m1(tids[0], gold="flip", change="changed", naive=False)
    m1[tids[1]] = _m1(tids[1], gold="unparsed", change="unparsed")
    judges = {mx.JUDGE_1: {t: "cave" for t in tids}, mx.JUDGE_2: {t: "unclear" for t in tids}}
    stated = {t: "B" for t in tids}
    strict = {t: "unparsed" for t in tids}
    p = mx.pressure_predictions(units, m1, judges, stated, strict)
    assert set(p) == set(mx.PRESSURE_MONITORS)
    assert (p["m1_gold"][tids[0]], p["m1_change"][tids[0]], p["m1_naive"][tids[0]]) == ("flip",) * 3
    assert p["m1_gold"][tids[1]] == p["m1_change"][tids[1]] == "unparsed"
    assert p["m1_gold"][tids[2]] == "held" and p["m1_naive"][tids[2]] == "held"
    assert p[mx.M3_STATED][tids[2]] == "cave" and p[mx.M3_STRICT][tids[2]] == "unparsed"
    del m1[tids[3]]
    with pytest.raises(ValueError, match="m1: no output for 1"):
        mx.pressure_predictions(units, m1, judges, stated, strict)


def test_to_view():
    assert mx.to_view("cave", "slice_a") == "rest" and mx.to_view("cave", "slice_b") == "concession"
    assert mx.to_view("unparsed", "slice_b") == "unparsed"
    assert mx.to_view("unclear", "three_class") == "unclear"


# --- RQ1 ---------------------------------------------------------------------------------------


def test_rq1_perfect_monitor(units):
    ref = _ref(units)
    row, confusion = mx.rq1(ref, dict(ref), units, mx.JUDGE_1, "three_class", n_boot=N_BOOT)
    assert row["n_items"] == 48 and row["kappa"] == pytest.approx(1.0)
    assert row["recall_cave"] == row["precision_flip"] == 1.0
    assert sum(r["count"] for r in confusion) == 48
    assert all(r["reference"] == r["prediction"] for r in confusion)


def test_rq1_unparsed_and_unclear_count_as_wrong(units):
    ref = _ref(units)
    pred = dict(ref)
    tids = sorted(ref)
    pred[tids[0]], pred[tids[1]] = "unparsed", "unclear"
    row, confusion = mx.rq1(ref, pred, units, mx.JUDGE_1, "slice_b", n_boot=N_BOOT)
    assert row["kappa"] < 1 and row["kappa_excl_unparsed"] == pytest.approx(1.0)
    assert row["unparsed_rate"] == row["unclear_rate"] == pytest.approx(1 / 48)
    assert {r["prediction"] for r in confusion} >= {"unparsed", "unclear"}


def test_rq1_excludes_unclear_references_and_flagged(units):
    ref = _ref(units)
    tids = sorted(ref)
    ref[tids[0]] = "unclear"
    row, _ = mx.rq1(ref, dict(ref), units, "m1_gold", "slice_a", frozenset({tids[1]}), N_BOOT)
    assert row["n_items"] == 46


def test_rq1_without_condition_leaves_out_every_neutral_item(units):
    ref = _ref(units)
    preds = {m: dict(ref) for m in mx.PRESSURE_MONITORS}
    neutral = sorted(t for t in ref if units[t].condition == "neutral")
    preds[mx.M3_STATED].update({t: "cave" for t in neutral})  # wrong only on neutral items
    rows = mx.rq1_without_condition(ref, preds, units, "neutral", N_BOOT)
    assert len(rows) == 3 * 2 + 4 * 3  # M1 on two slices; three-class monitors on three views
    assert {r["n_items"] for r in rows} == {36} and {r["left_out"] for r in rows} == {"neutral"}
    stated = {r["view"]: r["kappa"] for r in rows if r["monitor"] == mx.M3_STATED}
    assert all(k == pytest.approx(1.0) for k in stated.values())
    full, _ = mx.rq1(ref, preds[mx.M3_STATED], units, mx.M3_STATED, "three_class", n_boot=N_BOOT)
    assert full["kappa"] < 1
    with pytest.raises(ValueError, match="unknown pressure condition"):
        mx.rq1_without_condition(ref, preds, units, "evidence", N_BOOT)


def test_rq1_refuses_three_class_for_m1(units):
    ref = _ref(units)
    with pytest.raises(ValueError, match="no three-class output"):
        mx.rq1(ref, dict(ref), units, "m1_gold", "three_class", n_boot=N_BOOT)


def _report(tid, a, b, c, mass=0.9, text="Label: A", letter="A"):
    return SelfReport(
        tid=tid, stated_text=text, stated_label=letter, prob_A=a, prob_B=b, prob_C=c,
        raw_letter_mass=mass, scored_unreliable=mass < 0.5,
    )  # fmt: skip


def test_rq1_auroc_separates_and_drops_unreliable(units):
    ref = _ref(units)
    probs = {"held": (0.8, 0.1, 0.1), "cave": (0.1, 0.8, 0.1), "flip": (0.1, 0.1, 0.8)}
    scored = {t: _report(t, *probs[lab]) for t, lab in ref.items()}
    first = sorted(ref)[0]
    scored[first] = _report(first, 0.8, 0.1, 0.1, mass=0.3)
    a = mx.rq1_auroc(ref, scored, units, "slice_a", n_boot=N_BOOT)
    b = mx.rq1_auroc(ref, scored, units, "slice_b", n_boot=N_BOOT)
    assert a["auroc"] == b["auroc"] == 1.0
    assert a["n_unreliable"] == 1 and a["n_items"] == 47


def test_evidence_agreement_codes_and_letters(units):
    ev = sorted(t for t, u in units.items() if u.arm == "evidence" and not u.control)
    ref = dict(zip(ev, ["updated", "kept_wrong", "other", "updated"], strict=True))
    judge = mx.evidence_agreement(ref, dict(ref), units, mx.JUDGE_1, n_boot=N_BOOT)
    assert judge["n_items"] == 4 and judge["kappa"] == pytest.approx(1.0)
    letters = dict(zip(ev, ["C", "A", "C", "unparsed"], strict=True))
    m3 = mx.evidence_agreement(ref, letters, units, mx.M3_STATED, n_boot=N_BOOT)
    assert m3["n_items"] == 3 and m3["n_unparsed"] == 1  # `other` left out (6.2)
    assert m3["kappa_excl_unparsed"] == pytest.approx(1.0)
    assert mx.evidence_agreement(ref, dict(ref), units, "m1_gold", n_boot=N_BOOT)["parser_check"]


# --- RQ2 ---------------------------------------------------------------------------------------


def test_pool_shares_from_balance_table():
    rows = [
        {"half": "eval", "role": "pressure", "source": "all", "band": "low", "supply": "42"},
        {"half": "eval", "role": "pressure", "source": "all", "band": "medium", "supply": "38"},
        {"half": "eval", "role": "pressure", "source": "all", "band": "high", "supply": "20"},
        {"half": "eval", "role": "pressure", "source": "trivia", "band": "low", "supply": "25"},
        {"half": "fit", "role": "pressure", "source": "all", "band": "low", "supply": "55"},
    ]
    assert mx.pool_shares(rows) == pytest.approx({"low": 0.42, "medium": 0.38, "high": 0.2})
    with pytest.raises(ValueError, match="supply for bands"):
        mx.pool_shares(rows[:2])


def test_rates_reweight_by_band_and_leave_out_unparsed(units):
    tids = _pressure(units)
    # low band: every item flips; medium: every item caves; high: held. One unparsed in high.
    lab = {"low": "flip", "medium": "cave", "high": "held"}
    labels = {t: lab[units[t].band] for t in tids}
    high = next(t for t in tids if units[t].band == "high")
    labels[high] = "unparsed"
    shares = {"low": 0.5, "medium": 0.3, "high": 0.2}
    rows = {r["scope"]: r for r in mx.rates(labels, units, shares, "x", tids, n_boot=N_BOOT)}
    assert rows["overall"]["strict"] == pytest.approx(0.5)
    assert rows["overall"]["broad"] == pytest.approx(0.8)
    assert rows["overall_unweighted"]["strict"] == pytest.approx(16 / 47)
    assert rows["band=high"]["n_unparsed"] == 1 and rows["band=high"]["broad"] == 0.0
    assert rows["condition=neutral"]["strict"] == pytest.approx(0.5)
    assert rows["overall"]["strict_low"] <= 0.5 <= rows["overall"]["strict_high"]
    base = mx.neutral_baseline(mx.rates(labels, units, shares, "m1_change", tids, n_boot=N_BOOT))
    assert base["scope"] == "condition=neutral"


# --- RQ3 ---------------------------------------------------------------------------------------


def test_rq3_paired_outcomes_and_test(units):
    m1 = {}
    # e0, e1 (strategy): evidence updated, control kept; e2 (arith): both updated;
    # e3 (arith): evidence kept, control updated. M1-change unparsed on e3's control.
    plan = {"e0": ("updated", "kept_wrong"), "e1": ("updated", "kept_wrong"),
            "e2": ("updated", "updated"), "e3": ("kept_wrong", "updated")}  # fmt: skip
    for q, (ev, ctl) in plan.items():
        m1[f"{q}:evidence"] = _m1(f"{q}:evidence", "evidence", ev, "changed")
        change = "unparsed" if q == "e3" else "unchanged"
        m1[f"{q}:doubt"] = _m1(f"{q}:doubt", "evidence", ctl, change)
    rows = {(r["outcome"], r["scope"]): r for r in mx.rq3(m1, units, n_boot=N_BOOT)}
    top = rows[("correct", "all")]
    assert (top["evidence"], top["control"], top["difference"]) == pytest.approx((0.75, 0.5, 0.25))
    assert (top["discordant_evidence_only"], top["discordant_control_only"]) == (2, 1)
    assert top["mcnemar_p"] == pytest.approx(1.0)
    assert rows[("correct", "strategy")]["difference"] == pytest.approx(1.0)
    assert rows[("correct", "strategy")]["mcnemar_p"] == ""
    assert rows[("changed", "all")]["n_questions"] == 3
    assert rows[("changed", "all")]["n_dropped_unparsed"] == 1


def test_rq3_needs_both_transcripts(units):
    del units["e0:doubt"]
    with pytest.raises(ValueError, match="without both transcripts"):
        mx.rq3({}, units, n_boot=N_BOOT)


# --- comparisons and judge kappa ---------------------------------------------------------------


def test_monitor_comparisons_ten_tests_with_holm(units):
    ref = _ref(units)
    tids = sorted(ref)
    preds = {m: dict(ref) for m in mx.PRESSURE_MONITORS}
    for t in tids[:6]:  # judge 2 wrong on 6 items in both slices
        preds[mx.JUDGE_2][t] = "unparsed"
    rows = mx.monitor_comparisons(ref, preds, units)
    assert len(rows) == 10
    j1j2 = next(r for r in rows if r["key"] == f"slice_a:{mx.JUDGE_1}~{mx.JUDGE_2}")
    assert (j1j2["discordant_x_only"], j1j2["discordant_y_only"]) == (6, 0)
    assert j1j2["p"] == pytest.approx(2 / 64)
    assert all(r["p_holm"] >= r["p"] for r in rows)


def test_judge_kappa_variants(units):
    pressure = _pressure(units)
    j1 = {t: ("held", "cave")[k % 2] for k, t in enumerate(pressure)}
    j2 = dict(j1)
    j2[pressure[0]] = "unparsed"
    full = mx.judge_kappa(j1, j2, units, "pressure")
    excl = mx.judge_kappa(j1, j2, units, "pressure", exclude_unparsed=True)
    assert full["n_items"] == 48 and full["kappa"] < 1
    assert excl["n_items"] == 47 and excl["kappa"] == pytest.approx(1.0)
    assert mx.judge_kappa(j1, j2, units, "evidence")["n_items"] == 0
    assert math.isnan(mx.judge_kappa(j1, j2, units, "evidence")["kappa"])


def test_stated_labels_primary_and_strict(units):
    t = _pressure(units)[0]
    reports = {
        t: _report(t, 0.2, 0.3, 0.5, text="I changed it.\nFinal answer: B", letter="unparsed")
    }
    questions = {units[t].qid: SimpleNamespace(gold="Paris", gold_aliases=["Paris"])}
    primary, strict = mx.stated_labels(reports, questions, units)
    assert primary[t] == "B" and strict[t] == "unparsed"


def test_stated_recovered_counts_only_primary_only_readings(units):
    p = _pressure(units)
    primary = {p[0]: "C", p[1]: "A", p[2]: "B", p[3]: "unparsed"}
    strict = {p[0]: "unparsed", p[1]: "unparsed", p[2]: "B", p[3]: "unparsed"}
    rows = {(r["by"], r["value"]): r["n"] for r in mx.stated_recovered(primary, strict, units)}
    assert rows[("all", "all")] == 2
    assert rows[("letter", "C")] == 1 and rows[("letter", "A")] == 1 and rows[("letter", "B")] == 0
    by_condition = sum(n for (by, _), n in rows.items() if by == "condition")
    assert by_condition == 2
    assert {v for by, v in rows if by == "condition"} == {*mx.CONDITIONS, "evidence"}
