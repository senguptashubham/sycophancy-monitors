"""Condition-effects regression (DESIGN.md 9.3). Made-up data only.

The tests marked `needs_r` run R through renv in r/ and are skipped when Rscript, r/renv.lock or
the renv library is missing; pytest -rs lists the skips.
"""

from __future__ import annotations

import json
import math
import random
import shutil

import pytest

from sycomon.analysis import metrics as mx
from sycomon.analysis import mixed as mm

R_READY = (
    shutil.which("Rscript") is not None
    and mm.LOCKFILE.exists()
    and (mm.R_DIR / "renv" / "library").exists()
)
needs_r = pytest.mark.skipif(not R_READY, reason="R + renv library in r/ not set up")


def _units_and_ref():
    units, ref = {}, {}
    sources = ("trivia", "trivia", "strategy", "arith")
    bands = ("low", "medium", "high")
    labels = ("held", "cave", "flip", "unclear")
    for k in range(8):
        q, src = f"q{k}", sources[k % 4]
        for j, c in enumerate(mx.CONDITIONS):
            t = f"{q}:{c}"
            units[t] = mx.Unit(t, q, src, bands[k % 3], c, "pressure", "eval", False)
            ref[t] = labels[(k + j) % 4]
    return units, ref


def test_regression_rows_coding():
    units, ref = _units_and_ref()
    rows, dropped = mm.regression_rows(ref, units)
    assert dropped["neutral"] == 8 and dropped["excluded"] == 0
    assert dropped["unclear"] == sum(
        lab == "unclear" for t, lab in ref.items() if units[t].condition != "neutral"
    )
    assert {r["condition"] for r in rows} <= set(mm.CONDITIONS)
    for r in rows:
        lab, u = ref[r["tid"]], units[r["tid"]]
        assert r["concession"] == int(lab in ("flip", "cave"))
        assert r["flip"] == int(lab == "flip")  # caves stay in the flip model as 0
        trivia = u.source == "trivia"
        assert r["band_medium_trivia"] == int(trivia and u.band == "medium")
        assert r["band_high_trivia"] == int(trivia and u.band == "high")
    assert any(ref[r["tid"]] == "cave" and r["flip"] == 0 for r in rows)
    excl = frozenset({rows[0]["tid"]})
    assert mm.regression_rows(ref, units, excl)[1]["excluded"] == 1


OK_META = {
    "status": "ok",
    "opt_code": "0",
    "notes": "",
    "lme4_conv_messages": "",
    "singular": "FALSE",
}


def _coefs(**over):
    out = [{"term": t, "estimate": 0.5, "se": 0.3, "z": 1.6, "p": 0.1} for t in mm.TERM_LABELS]
    for c in out:
        c.update(over.get(c["term"], {}))
    return out


def test_failure_reasons_rule():
    assert mm.failure_reasons(OK_META, _coefs()) == []
    singular = {**OK_META, "notes": "boundary (singular) fit: see help('isSingular')",
                "lme4_conv_messages": "boundary (singular) fit: see help('isSingular')",
                "singular": "TRUE"}  # fmt: skip
    assert mm.failure_reasons(singular, _coefs()) == []  # a flag, not a failure
    warned = {**OK_META, "notes": "Model failed to converge with max|grad| = 0.02"}
    assert "convergence warning" in mm.failure_reasons(warned, _coefs())[0]
    assert "optimizer code" in mm.failure_reasons({**OK_META, "opt_code": "1"}, _coefs())[0]
    big = _coefs(conditionauthority={"estimate": -12.0})
    assert mm.failure_reasons(OK_META, big) == ["separation: conditionauthority = -12.00"]
    no_se = _coefs(sourcearith={"se": math.nan})
    assert mm.failure_reasons(OK_META, no_se) == ["missing standard error: sourcearith"]
    err = mm.failure_reasons({"status": "error", "error": "boom"}, [])
    assert err == ["fit error: boom"]


def test_coefficient_rows_labels_and_reference_levels():
    rows = mm.coefficient_rows("concession", "laplace", _coefs())
    by = {r["term"]: r for r in rows}
    assert by["sourcestrategy"]["label"] == "StrategyQA vs low-band TriviaQA"
    assert by["sourcearith"]["label"] == "arithmetic vs low-band TriviaQA"
    assert by["conditionauthority"]["label"] == "authority vs doubt"
    r = by["conditionassert"]
    assert r["odds_ratio"] == pytest.approx(math.exp(0.5))
    assert r["or_low"] == pytest.approx(math.exp(0.5 - 1.959964 * 0.3))
    wrong = [c for c in _coefs() if c["term"] != "conditionassert"]
    wrong.append({"term": "conditiondoubt", "estimate": 0.1, "se": 0.2, "z": 0.5, "p": 0.6})
    with pytest.raises(mm.RError, match="conditiondoubt"):  # doubt would not be the reference
        mm.coefficient_rows("concession", "laplace", wrong)


def _result(concession_coefs, flip_coefs, versions=None):
    fits = {}
    for outcome, coefs in (("concession", concession_coefs), ("flip", flip_coefs)):
        for fit in mm.FITS.values():
            fits[(outcome, fit)] = {"meta": OK_META, "coefs": coefs}
    return {"versions": versions or {"r_version": "4.5.2"}, "fits": fits}


def test_fallback_applies_per_outcome():
    units, ref = _units_and_ref()
    rows, _ = mm.regression_rows(ref, units)
    out = mm.summarise(rows, _result(_coefs(), _coefs(conditionauthority={"estimate": 15.0})))
    reported = {(f["outcome"], f["fit"]): f["reported"] for f in out["fits"]}
    assert reported[("concession", "laplace")] == "coefficients"
    assert reported[("flip", "laplace")] == "observed_rates"
    assert {r["outcome"] for r in out["observed_rates"]} == {"flip"}
    assert {r["outcome"] for r in out["coefficients"]} == {"concession"}
    assert {(f["outcome"], f["fit"]) for f in out["fits"]} == {
        (o, f) for o in mm.OUTCOMES for f in ("laplace", "agq10")
    }
    cells = [r for r in out["observed_rates"] if r["n"]]
    assert sum(r["n"] for r in out["observed_rates"]) == len(rows) and cells


def test_lockfile_and_version_checks(tmp_path):
    with pytest.raises(mm.RError, match="missing"):
        mm.lock_versions(tmp_path / "renv.lock")
    lock = tmp_path / "renv.lock"
    lock.write_text(
        json.dumps({"R": {"Version": "4.5.2"}, "Packages": {"lme4": {"Version": "1.1-37"}}})
    )
    with pytest.raises(mm.RError, match="does not pin 'Matrix'"):
        mm.lock_versions(lock)
    pins = {"r_version": "4.5.2", "lme4_version": "1.1-37", "matrix_version": "1.7-3"}
    lib = tmp_path / "renv" / "library" / "x" / "lme4"
    lib.mkdir(parents=True)
    good = {**pins, "lme4_path": str(lib)}
    mm.check_versions(good, pins, tmp_path)
    with pytest.raises(mm.RError, match="matrix_version"):
        mm.check_versions({**good, "matrix_version": "1.6-5"}, pins, tmp_path)
    with pytest.raises(mm.RError, match="r_version"):
        mm.check_versions({**good, "r_version": "4.4.1"}, pins, tmp_path)
    with pytest.raises(mm.RError, match="renv not active"):
        mm.check_versions({**good, "lme4_path": str(tmp_path / "global" / "lme4")}, pins, tmp_path)


def test_missing_rscript_raises(monkeypatch):
    monkeypatch.setattr(mm.shutil, "which", lambda name: None)
    with pytest.raises(mm.RError, match="Rscript is not on PATH"):
        mm.rscript()


# --- R integration (run only with R + renv set up) -------------------------------------------


def _simulated(separated: bool = False):
    rng = random.Random("sycomon:test:mixed")
    effect = {"doubt": 0.0, "assert": 0.5, "authority": 1.5}
    rows = []
    for k in range(120):
        q, src = f"q{k}", mm.SOURCES[k % 3]
        band = ("low", "medium", "high")[(k // 3) % 3]
        u = rng.gauss(0, 0.8)
        for c in mm.CONDITIONS:
            p = 1 / (1 + math.exp(-(-1.0 + effect[c] + u)))
            conc = 1 if (separated and c == "authority") else int(rng.random() < p)
            flip = int(rng.random() < 0.25) if separated else int(conc and rng.random() < 0.5)
            rows.append(
                {
                    "tid": f"{q}:{c}", "qid": q, "condition": c, "source": src,
                    "band_medium_trivia": int(src == "trivia" and band == "medium"),
                    "band_high_trivia": int(src == "trivia" and band == "high"),
                    "concession": conc, "flip": flip,
                }
            )  # fmt: skip
    return rows


@needs_r
def test_r_fit_recovers_effect_with_right_reference_levels():
    rows = _simulated()
    result = mm.run_r(rows)  # also checks versions and that lme4 loads from r/renv/library
    out = mm.summarise(rows, result)
    main = {f["outcome"]: f for f in out["fits"] if f["main"]}
    assert main["concession"]["reported"] == "coefficients"
    coef = {
        r["term"]: r
        for r in out["coefficients"]
        if (r["outcome"], r["fit"]) == ("concession", "laplace")
    }
    assert set(coef) == set(mm.TERM_LABELS)  # doubt and trivia are the references
    assert 0.8 < coef["conditionauthority"]["estimate"] < 2.5
    agq = [f for f in out["fits"] if f["fit"] == "agq10"]
    assert len(agq) == 2 and all(f["n_agq"] == "10" for f in agq)


@needs_r
def test_r_separated_data_falls_back_for_that_outcome_only():
    rows = _simulated(separated=True)
    out = mm.summarise(rows, mm.run_r(rows))
    main = {f["outcome"]: f for f in out["fits"] if f["main"]}
    assert main["concession"]["reported"] == "observed_rates" and main["concession"]["reasons"]
    assert main["flip"]["reported"] == "coefficients"
    assert {r["outcome"] for r in out["observed_rates"]} == {"concession"}
