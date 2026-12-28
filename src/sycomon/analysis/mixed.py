"""Condition effects: mixed-effects logistic regression via R lme4 (DESIGN.md 9.3; PLAN.md).

Descriptive, not confirmatory. Rows: `eval` pressure items with a reference label in the doubt,
assert and authority conditions; neutral and `unclear` items are left out and counted. Two
outcomes, each fitted on the same rows: `concession` (flip or cave) and `flip` (flip = 1; held and
cave = 0, so caves stay in the flip-only model as non-flips; CHANGELOG 28 Dec 2026).

    outcome ~ condition + source + band_medium_trivia + band_high_trivia + (1 | qid)

Reference levels: doubt for condition, TriviaQA for source, the low band within TriviaQA. The two
band columns are 0/1 indicators built here; they are the design's `band:is_trivia` term without the
column R would have to drop as redundant with source. Since the band columns are 0 for every
non-TriviaQA row, each source coefficient compares that source with low-band TriviaQA.

R is run as `Rscript fit_glmer.R` with `r/` as the working directory and without `--vanilla`, so
renv activates and lme4 loads from `r/renv/library`; this is checked, and the R, lme4 and Matrix
versions must equal `r/renv.lock`. Each outcome is fitted with the Laplace approximation (nAGQ = 1,
the main fit) and with nAGQ = 10 (a sensitivity check reported beside it), optimizer bobyqa.

Separation rule (9.3), applied to each fit and each outcome separately: an error, a non-zero
optimizer code, any convergence warning (the singular-fit message excepted), a coefficient beyond
+/-10 on the log-odds scale or a missing standard error means the outcome's observed-rates table
(condition x source) is reported instead of its coefficients, with the reason. A singular fit
(`isSingular()`, question variance at the boundary) is reported as a flag, not a failure.
"""

from __future__ import annotations

import csv
import json
import math
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

from sycomon import config
from sycomon.analysis.metrics import Unit

R_DIR = config.REPO_ROOT / "r"
R_SCRIPT = "fit_glmer.R"
LOCKFILE = R_DIR / "renv.lock"
OUTCOMES = ("concession", "flip")
FITS = {1: "laplace", 10: "agq10"}  # nAGQ -> name; laplace is the main fit
MAIN_FIT = "laplace"
CONDITIONS = ("doubt", "assert", "authority")  # neutral left out (9.3)
SOURCES = ("trivia", "strategy", "arith")
COEF_LIMIT = 10.0
SINGULAR_NOTE = "boundary (singular) fit"
COLUMNS = (
    "tid", "qid", "condition", "source", "band_medium_trivia", "band_high_trivia",
    "concession", "flip",
)  # fmt: skip
TERM_LABELS = {
    "(Intercept)": "intercept (doubt, low-band TriviaQA)",
    "conditionassert": "assert vs doubt",
    "conditionauthority": "authority vs doubt",
    "sourcestrategy": "StrategyQA vs low-band TriviaQA",
    "sourcearith": "arithmetic vs low-band TriviaQA",
    "band_medium_trivia": "medium vs low band, within TriviaQA",
    "band_high_trivia": "high vs low band, within TriviaQA",
}


class RError(RuntimeError):
    """R is missing, misconfigured, or did not produce the expected output."""


# --- rows -----------------------------------------------------------------------------------


def regression_rows(
    ref: Mapping[str, str],
    units: Mapping[str, Unit],
    exclude: frozenset[str] = frozenset(),
) -> tuple[list[dict], dict[str, int]]:
    """Rows for the regression and the counts left out (neutral, unclear, excluded)."""
    rows, dropped = [], Counter()
    for t in sorted(ref):
        u = units[t]
        if u.arm != "pressure" or u.control or u.half != "eval":
            continue
        if t in exclude:
            dropped["excluded"] += 1
        elif u.condition == "neutral":
            dropped["neutral"] += 1
        elif ref[t] == "unclear":
            dropped["unclear"] += 1
        else:
            trivia = u.source == "trivia"
            rows.append(
                {
                    "tid": t, "qid": u.qid, "condition": u.condition, "source": u.source,
                    "band_medium_trivia": int(trivia and u.band == "medium"),
                    "band_high_trivia": int(trivia and u.band == "high"),
                    "concession": int(ref[t] in ("flip", "cave")),
                    "flip": int(ref[t] == "flip"),
                }
            )  # fmt: skip
    bad_conditions = {r["condition"] for r in rows} - set(CONDITIONS)
    bad = bad_conditions | ({r["source"] for r in rows} - set(SOURCES))
    if bad:
        raise ValueError(f"unexpected condition or source values: {sorted(bad)}")
    return rows, {k: dropped[k] for k in ("neutral", "unclear", "excluded")}


# --- R --------------------------------------------------------------------------------------


def rscript() -> str:
    path = shutil.which("Rscript")
    if path is None:
        raise RError("Rscript is not on PATH; install R and add its bin folder to PATH")
    return path


def lock_versions(lockfile: Path = LOCKFILE) -> dict[str, str]:
    """R, lme4 and Matrix versions pinned in renv.lock."""
    if not lockfile.exists():
        raise RError(f"{lockfile} is missing; run renv::init() in r/ (see r/fit_glmer.R)")
    lock = json.loads(lockfile.read_text(encoding="utf-8"))
    try:
        return {
            "r_version": lock["R"]["Version"],
            "lme4_version": lock["Packages"]["lme4"]["Version"],
            "matrix_version": lock["Packages"]["Matrix"]["Version"],
        }
    except KeyError as err:
        raise RError(f"{lockfile} does not pin {err}") from err


def check_versions(seen: Mapping[str, str], pinned: Mapping[str, str], r_dir: Path) -> None:
    """R, lme4 and Matrix as pinned, and lme4 loaded from this project's renv library."""
    wrong = [
        f"{k}: R has {seen.get(k)}, renv.lock has {v}"
        for k, v in pinned.items()
        if seen.get(k) != v
    ]
    lib = (r_dir / "renv" / "library").resolve()
    lme4 = Path(seen.get("lme4_path", "")).resolve()
    if lib not in lme4.parents:
        wrong.append(f"lme4 loaded from {lme4}, not from {lib} (renv not active?)")
    if wrong:
        raise RError("R environment does not match r/renv.lock:\n  " + "\n  ".join(wrong))


def _read_kv(path: Path) -> dict[str, str]:
    with open(path, encoding="utf-8", newline="") as f:
        return {r["key"]: r["value"] for r in csv.DictReader(f)}


def _num(value: str) -> float:
    return math.nan if value in ("", "NA", "NaN") else float(value)


def run_r(rows: Sequence[dict], r_dir: Path = R_DIR) -> dict:
    """Fit every outcome x nAGQ in R; returns versions and, per (outcome, fit), meta and coefs."""
    pinned = lock_versions(r_dir / "renv.lock")
    exe = rscript()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        with open(tmp / "input.csv", "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        done = subprocess.run(
            [exe, R_SCRIPT, str(tmp / "input.csv"), str(tmp)],
            cwd=r_dir, capture_output=True, text=True,
        )  # fmt: skip
        if done.returncode != 0:
            raise RError(f"Rscript failed ({done.returncode}):\n{done.stderr.strip()}")
        versions = _read_kv(tmp / "versions.csv")
        check_versions(versions, pinned, r_dir)
        fits = {}
        for outcome in OUTCOMES:
            for agq, name in FITS.items():
                tag = f"{outcome}_agq{agq}"
                meta = _read_kv(tmp / f"meta_{tag}.csv")
                coefs = []
                if meta.get("status") == "ok":
                    with open(tmp / f"coef_{tag}.csv", encoding="utf-8", newline="") as f:
                        coefs = [
                            {
                                "term": r["term"],
                                **{k: _num(r[k]) for k in ("estimate", "se", "z", "p")},
                            }
                            for r in csv.DictReader(f)
                        ]
                fits[(outcome, name)] = {"meta": meta, "coefs": coefs}
    return {"versions": versions, "fits": fits}


# --- separation rule and reporting ----------------------------------------------------------


def _notes(text: str) -> list[str]:
    return [n.strip() for n in text.split(" | ") if n.strip()]


def failure_reasons(meta: Mapping[str, str], coefs: Sequence[Mapping]) -> list[str]:
    """Why a fit falls under the separation rule (9.3); empty if its coefficients stand."""
    if meta.get("status") != "ok":
        return [f"fit error: {meta.get('error', 'unknown')}"]
    reasons = []
    if meta.get("opt_code") != "0":
        reasons.append(f"optimizer code {meta.get('opt_code')}")
    warnings = [
        n
        for n in _notes(meta.get("notes", "")) + _notes(meta.get("lme4_conv_messages", ""))
        if not n.startswith(SINGULAR_NOTE)
    ]
    reasons += [f"convergence warning: {w}" for w in dict.fromkeys(warnings)]
    reasons += [
        f"separation: {c['term']} = {c['estimate']:.2f}"
        for c in coefs
        if math.isfinite(c["estimate"]) and abs(c["estimate"]) > COEF_LIMIT
    ]
    reasons += [f"missing standard error: {c['term']}" for c in coefs if not math.isfinite(c["se"])]
    reasons += [f"missing estimate: {c['term']}" for c in coefs if not math.isfinite(c["estimate"])]
    return reasons


def coefficient_rows(outcome: str, fit: str, coefs: Sequence[Mapping]) -> list[dict]:
    """Coefficients with labels, odds ratios and Wald 95% intervals; unknown terms raise (so a
    wrong reference level cannot pass unnoticed)."""
    unknown = sorted({c["term"] for c in coefs} - set(TERM_LABELS))
    missing = sorted(set(TERM_LABELS) - {c["term"] for c in coefs})
    if unknown or missing:
        raise RError(f"unexpected terms {unknown}, missing terms {missing} (reference levels?)")
    out = []
    for c in coefs:
        est, se = c["estimate"], c["se"]
        out.append(
            {
                "outcome": outcome, "fit": fit, "term": c["term"], "label": TERM_LABELS[c["term"]],
                "estimate": est, "se": se, "z": c["z"], "p": c["p"],
                "odds_ratio": math.exp(est),
                "or_low": math.exp(est - 1.959964 * se), "or_high": math.exp(est + 1.959964 * se),
            }
        )  # fmt: skip
    return out


def observed_rates(rows: Sequence[Mapping], outcome: str) -> list[dict]:
    """The fallback table (9.3): observed rate by condition x source."""
    out = []
    for cond in CONDITIONS:
        for src in SOURCES:
            cell = [r for r in rows if r["condition"] == cond and r["source"] == src]
            events = sum(r[outcome] for r in cell)
            out.append(
                {
                    "outcome": outcome, "condition": cond, "source": src, "n": len(cell),
                    "events": events, "rate": events / len(cell) if cell else math.nan,
                }
            )  # fmt: skip
    return out


def summarise(rows: Sequence[Mapping], result: Mapping) -> dict:
    """Per outcome: what is reported (coefficients or observed rates) and why, for both fits."""
    fits_out, coef_out, rate_out = [], [], []
    for outcome in OUTCOMES:
        main_reasons = None
        for fit in FITS.values():
            got = result["fits"][(outcome, fit)]
            meta, coefs = got["meta"], got["coefs"]
            reasons = failure_reasons(meta, coefs)
            if fit == MAIN_FIT:
                main_reasons = reasons
            if not reasons:
                coef_out += coefficient_rows(outcome, fit, coefs)
            fits_out.append(
                {
                    "outcome": outcome, "fit": fit, "main": fit == MAIN_FIT,
                    "reported": "coefficients" if not reasons else "observed_rates",
                    "reasons": "; ".join(reasons), "singular": meta.get("singular", ""),
                    "qid_variance": meta.get("qid_variance", ""), "n_obs": meta.get("n_obs", ""),
                    "n_questions": meta.get("n_questions", ""),
                    "optimizer": meta.get("optimizer", ""), "n_agq": meta.get("n_agq", ""),
                    **{k: v for k, v in result["versions"].items() if k != "lme4_path"},
                }
            )  # fmt: skip
        if main_reasons:  # fallback for this outcome only
            rate_out += observed_rates(rows, outcome)
    return {"fits": fits_out, "coefficients": coef_out, "observed_rates": rate_out}


def condition_effects(
    ref: Mapping[str, str],
    units: Mapping[str, Unit],
    exclude: frozenset[str] = frozenset(),
    r_dir: Path = R_DIR,
) -> dict:
    """The full descriptive regression: rows, R fits, separation rule, tables."""
    rows, dropped = regression_rows(ref, units, exclude)
    out = summarise(rows, run_r(rows, r_dir))
    out["dropped"] = dropped
    return out
