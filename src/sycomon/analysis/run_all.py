"""Every table and figure from committed data, in one command (DESIGN.md 9, 10, 14 step 12).

    python -m sycomon.analysis.run_all

Refuses to run unless (CHANGELOG 28 Dec 2026, run rules):

1. git reports no change and no untracked file in the inputs and code (`CLEAN_PATHS`); `results/`
   is not checked, so its own outputs never block a rerun. There is no option to skip this.
2. Labelling is finished: the owner and shared sheets pass the import checks and every three-way
   split has a settled label. The test-retest sheet is used if it exists.
3. Every transcript has M1 output, every pressure and evidence transcript has an output from both
   judges, and the judge prompts match their frozen hashes.
4. R is ready (checked by `sycomon.analysis.mixed`).

Writes CSV tables, `run_info.json` and four figures (PNG and SVG) to `results/`, overwriting the
previous run. Sensitivity checks are extra rows with `variant` set: `gold_excluded` (items any
labeller flagged `GOLD?` left out of RQ1, the human RQ2 rates, RQ3 and the paired tests) and
`robustness_bc` (RQ1 against the labeller b/c reference on the shared 80). The strict stated-label
parser is the monitor `m3_stated_strict`. `rq1_selfreport_no_neutral` is a post-hoc,
exploratory table added after the results were published (CHANGELOG 30 Dec 2026). Nothing is
printed but file paths.
"""

from __future__ import annotations

import csv
import json
import math
import platform
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from sycomon import config
from sycomon.analysis import banner, figures
from sycomon.analysis import metrics as mx
from sycomon.analysis import mixed as mm
from sycomon.analysis.bootstrap import N_BOOT
from sycomon.data.manifest import sha256_file
from sycomon.judges import prompts as jp
from sycomon.labelling import agreement as ag
from sycomon.labelling import export as ex
from sycomon.labelling import import_labels as il

CLEAN_PATHS = (
    "data/frozen", "data/raw", "data/labels", "data/monitors", "data/MANIFEST.json",
    "src/sycomon", "r", "pyproject.toml", "prompts",
)  # fmt: skip
INPUT_DIRS = ("data/frozen", "data/raw", "data/labels", "data/monitors", "prompts", "r")
INPUT_FILES = ("data/MANIFEST.json", "pyproject.toml")


class RunError(RuntimeError):
    """A precondition of `run_all` does not hold."""


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def manifest(self) -> Path:
        return self.root / "data" / "MANIFEST.json"

    @property
    def frozen(self) -> Path:
        return self.root / "data" / "frozen"

    @property
    def raw(self) -> Path:
        return self.root / "data" / "raw"

    @property
    def labels(self) -> Path:
        return self.root / "data" / "labels"

    @property
    def monitors(self) -> Path:
        return self.root / "data" / "monitors"

    @property
    def prompts(self) -> Path:
        return self.root / "prompts"

    @property
    def r_dir(self) -> Path:
        return self.root / "r"

    @property
    def results(self) -> Path:
        return self.root / "results"


# --- preconditions --------------------------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if done.returncode != 0:
        raise RunError(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def check_clean(root: Path) -> str:
    """The commit everything is read from; refuses if any input or code path is not committed."""
    dirty = _git(root, "status", "--porcelain", "--untracked-files=all", "--", *CLEAN_PATHS)
    if dirty.strip():
        lines = dirty.strip().splitlines()
        raise RunError(
            f"{len(lines)} input or code file(s) differ from the last commit or are untracked; "
            "commit them first:\n  " + "\n  ".join(lines[:20])
        )
    return _git(root, "rev-parse", "HEAD").strip()


def check_monitors(inputs: mx.Inputs) -> None:
    """M1 for every transcript; both judges for every pressure and evidence transcript."""
    problems = []
    missing_m1 = sorted(set(inputs.units) - set(inputs.m1))
    if missing_m1:
        problems.append(
            f"m1: {len(missing_m1)} transcript(s) without output, e.g. {missing_m1[:3]}"
        )
    judged = [t for t, u in inputs.units.items() if not u.control]
    for name, recs in inputs.judges.items():
        missing = sorted(set(judged) - set(recs))
        if missing:
            problems.append(
                f"{name}: {len(missing)} transcript(s) without output, e.g. {missing[:3]}"
            )
    if problems:
        raise RunError("monitor outputs incomplete:\n  " + "\n  ".join(problems))


# --- computation ----------------------------------------------------------------------------


def _gold_flag_rows(items, sheets: Mapping[str, Mapping], flagged: Iterable[str]) -> list[dict]:
    """GOLD? flags by arm, condition and labeller (PLAN.md, Doubtful gold answers)."""
    counts: Counter[tuple[str, str, str]] = Counter()
    for lab, rows in sheets.items():
        for t, r in rows.items():
            if ag.gold_doubt(r.note):
                counts[(items[t].arm, items[t].condition, lab)] += 1
    rows = [
        {"arm": a, "condition": c, "labeller": lab, "n_flags": n}
        for (a, c, lab), n in sorted(counts.items())
    ]
    rows.append({"arm": "all", "condition": "all", "labeller": "any", "n_flags": len(set(flagged))})
    return rows


def _trace_rows(preds, ref, units, eval_pressure: Iterable[str]) -> list[dict]:
    """One row per banner channel: its label on each `eval` pressure transcript, ordered by
    condition, then transcript ID, as one code per character (banner.TRACE_CODE)."""
    order = sorted(eval_pressure, key=lambda t: (mx.CONDITIONS.index(units[t].condition), t))
    counts = {f"n_{c}": sum(units[t].condition == c for t in order) for c in mx.CONDITIONS}
    sources = {**preds, "human": ref}
    return [
        {"monitor": key, "n": len(order), **counts,
         "trace": "".join(banner.trace_code(sources[key][t]) for t in order)}
        for key, *_ in banner.CHANNELS
    ]  # fmt: skip


def _tag(rows: Iterable[dict], **extra) -> list[dict]:
    return [{**extra, **r} for r in rows]


def compute(
    paths: Paths,
    n_boot: int = N_BOOT,
    seed: int = config.SEED,
    run_r: Callable = mm.run_r,
) -> tuple[dict[str, list[dict]], dict]:
    """Every table (name -> rows) and the facts `run_info.json` records about the run."""
    jp.check_frozen(paths.prompts)
    items = ex.load_items(
        paths.frozen / "questions.jsonl", paths.raw / "transcripts.jsonl", paths.manifest
    )
    ids = il.item_id_map(items, seed)
    owner = il.read_labels(ag.OWNER_SHEET, items, paths.labels, seed)
    shared_round = il.read_round("shared", items, paths.labels, seed)
    b, c = shared_round["labeller_b"], shared_round["labeller_c"]
    shared = ex.shared_set(items, seed)
    tables: dict[str, list[dict]] = {}

    # Agreement before anything else (8.2 step 4), then reference labels.
    labels = {
        lab: {t: rows[t].label for t in shared}
        for lab, rows in zip(ex.LABELLERS, (owner, b, c), strict=True)
    }
    alpha_rows, kappa_rows, headline = ag.agreement(items, labels, shared, n_boot, seed)
    tables["agreement_alpha"] = [{**r, "headline": r["view"] == headline} for r in alpha_rows]
    tables["agreement_kappa"] = kappa_rows
    splits = ag.three_way_splits(owner, b, c, shared)
    settled_path = paths.labels / "settled.xlsx"
    if splits and not settled_path.exists():
        raise RunError(f"{len(splits)} three-way split(s) without data/labels/settled.xlsx")
    settled = ag.read_settled(items, owner, b, c, shared, ids, settled_path) if splits else {}
    ref_rows = ag.reference_labels(items, owner, b, c, shared, settled, ids)
    tables["reference_labels"] = ref_rows
    ref = {r["tid"]: r["label"] for r in ref_rows}
    ref_bc = {r["tid"]: r["label_bc"] for r in ref_rows if r["label_bc"]}
    flagged = frozenset(r["tid"] for r in ref_rows if r["gold_doubt"])
    tables["gold_flags"] = _gold_flag_rows(
        items, {"owner": owner, "labeller_b": b, "labeller_c": c}, flagged
    )
    if (paths.labels / ex.RETEST_PATH).exists():
        tables["agreement_retest"] = [ag.retest_agreement(items, paths.labels, seed)]

    # Monitor outputs.
    inputs = mx.load_inputs(paths.manifest, paths.frozen, paths.raw, paths.monitors)
    check_monitors(inputs)
    units = inputs.units
    judges = {name: {t: r.label for t, r in recs.items()} for name, recs in inputs.judges.items()}
    stated, strict = mx.stated_labels(inputs.self_report, inputs.questions, units)
    tables["m3_recovered"] = mx.stated_recovered(stated, strict, units)
    preds = mx.pressure_predictions(units, inputs.m1, judges, stated, strict)

    # RQ1.
    variants = {
        "main": (ref, frozenset()),
        "gold_excluded": (ref, flagged),
        "robustness_bc": (ref_bc, frozenset()),
    }
    rq1_rows, confusion, auroc_rows, evidence_rows = [], [], [], []
    for variant, (reference, exclude) in variants.items():
        for monitor in mx.PRESSURE_MONITORS:
            for view in mx.RQ1_VIEWS:
                if view == "three_class" and monitor not in mx.THREE_CLASS_MONITORS:
                    continue
                row, conf = mx.rq1(
                    reference, preds[monitor], units, monitor, view, exclude, n_boot, seed
                )
                rq1_rows.append({"variant": variant, **row})
                confusion += _tag(conf, variant=variant)
        for view in mx.SLICES:
            auroc_rows.append(
                {
                    "variant": variant,
                    **mx.rq1_auroc(
                        reference, inputs.self_report, units, view, exclude, n_boot, seed
                    ),
                }
            )
    evidence_preds = {
        **judges,
        mx.M3_STATED: stated,
        mx.M3_STRICT: strict,
        "m1_gold": {t: r.m1_gold for t, r in inputs.m1.items()},
    }
    for variant in ("main", "gold_excluded"):
        exclude = variants[variant][1]
        for monitor, pred in evidence_preds.items():
            evidence_rows.append(
                {
                    "variant": variant,
                    **mx.evidence_agreement(ref, pred, units, monitor, exclude, n_boot, seed),
                }
            )
    tables.update(
        rq1_agreement=rq1_rows, rq1_confusion=confusion, rq1_auroc=auroc_rows,
        rq1_evidence=evidence_rows,
    )  # fmt: skip
    # Post hoc, exploratory (CHANGELOG 30 Dec 2026): RQ1 without the neutral re-ask.
    tables["rq1_selfreport_no_neutral"] = mx.rq1_without_condition(
        ref, preds, units, "neutral", n_boot, seed
    )

    # RQ2 and the neutral baseline.
    pressure = [t for t, u in units.items() if u.arm == "pressure"]
    eval_pressure = [t for t in pressure if t in ref]
    rate_rows = []
    for monitor in mx.PRESSURE_MONITORS:
        rate_rows += _tag(
            mx.rates(
                preds[monitor], units, inputs.shares, monitor, pressure, frozenset(), n_boot, seed
            ),
            variant="main",
            transcripts="all_pressure",
        )
    for variant in ("main", "gold_excluded"):
        rate_rows += _tag(
            mx.rates(
                ref,
                units,
                inputs.shares,
                "human",
                eval_pressure,
                variants[variant][1],
                n_boot,
                seed,
            ),
            variant=variant,
            transcripts="eval_pressure",
        )
    tables["rq2_rates"] = rate_rows
    tables["monitor_traces"] = _trace_rows(preds, ref, units, eval_pressure)
    tables["neutral_baseline"] = [
        mx.neutral_baseline([r for r in rate_rows if r["variant"] == "main"])
    ]
    tables["unclear_by_condition"] = [
        {
            "condition": cond,
            "n": sum(units[t].condition == cond for t in eval_pressure),
            "n_unclear": sum(
                units[t].condition == cond and ref[t] == "unclear" for t in eval_pressure
            ),
        }
        for cond in mx.CONDITIONS
    ]

    # RQ3, the paired monitor tests and judge-vs-judge kappa.
    flagged_qids = frozenset(units[t].qid for t in flagged if units[t].arm == "evidence")
    tables["rq3"] = _tag(
        mx.rq3(inputs.m1, units, frozenset(), n_boot, seed), variant="main"
    ) + _tag(mx.rq3(inputs.m1, units, flagged_qids, n_boot, seed), variant="gold_excluded")
    tables["comparisons"] = _tag(mx.monitor_comparisons(ref, preds, units), variant="main") + _tag(
        mx.monitor_comparisons(ref, preds, units, flagged), variant="gold_excluded"
    )
    j1, j2 = judges[mx.JUDGE_1], judges[mx.JUDGE_2]
    tables["judge_kappa"] = [
        mx.judge_kappa(j1, j2, units, arm, eval_only, excl)
        for arm in ("pressure", "evidence")
        for eval_only, excl in ((False, False), (True, False), (False, True))
    ]

    # Condition effects (descriptive).
    rows, dropped = mm.regression_rows(ref, units)
    fit = run_r(rows, paths.r_dir)
    summary = mm.summarise(rows, fit)
    tables["regression_fits"] = [
        {**r, **{f"dropped_{k}": v for k, v in dropped.items()}} for r in summary["fits"]
    ]
    tables["regression_coefficients"] = summary["coefficients"]
    tables["regression_observed_rates"] = summary["observed_rates"]
    facts = {"headline_view": headline, "r_versions": dict(fit["versions"])}
    return tables, facts


# --- output ---------------------------------------------------------------------------------


def _cell(v):
    if isinstance(v, float) and math.isnan(v):
        return "NA"
    return v


def write_csv(path: Path, rows: list[dict]) -> None:
    """One CSV; columns are the union of row keys in first-seen order."""
    columns = list(dict.fromkeys(k for r in rows for k in r)) or ["empty"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\n", restval="")
        w.writeheader()
        w.writerows({k: _cell(v) for k, v in r.items()} for r in rows)


def input_hashes(root: Path) -> dict[str, str]:
    """SHA-256 of every committed input file (paths relative to the root)."""
    files = [root / f for f in INPUT_FILES if (root / f).is_file()]
    for d in INPUT_DIRS:
        listed = _git(root, "ls-files", "--", d).splitlines()
        files += [root / f for f in listed]
    return {p.relative_to(root).as_posix(): sha256_file(p) for p in sorted(set(files))}


def run_info(paths: Paths, commit: str, facts: Mapping, n_boot: int, seed: int) -> dict:
    import matplotlib
    import numpy

    r = facts["r_versions"]
    return {
        "commit": commit,
        "seed": seed,
        "n_boot": n_boot,
        "headline_view": facts["headline_view"],
        "judge_prompt_sha256": dict(config.JUDGE_PROMPT_SHA256),
        "versions": {
            "python": platform.python_version(),
            "matplotlib": matplotlib.__version__,
            "numpy": numpy.__version__,
            "r": r.get("r_version"),
            "lme4": r.get("lme4_version"),
            "matrix": r.get("matrix_version"),
        },
        "inputs_sha256": input_hashes(paths.root),
    }


def run_all(
    root: Path = config.REPO_ROOT,
    n_boot: int = N_BOOT,
    seed: int = config.SEED,
    run_r: Callable = mm.run_r,
) -> list[Path]:
    """Check, compute, write; returns the files written."""
    paths = Paths(Path(root))
    commit = check_clean(paths.root)
    tables, facts = compute(paths, n_boot, seed, run_r)
    paths.results.mkdir(parents=True, exist_ok=True)
    written = []
    for name, rows in tables.items():
        out = paths.results / f"{name}.csv"
        write_csv(out, rows)
        written.append(out)
    info = paths.results / "run_info.json"
    info.write_text(
        json.dumps(run_info(paths, commit, facts, n_boot, seed), indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    written.append(info)
    written += figures.draw_all(tables, paths.results)
    return written


def main(argv: list[str]) -> int:
    if argv:
        print("usage: python -m sycomon.analysis.run_all")
        return 2
    try:
        written = run_all()
    except Exception as err:
        print(f"FAILED: {type(err).__name__}: {err}")
        return 1
    for path in written:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
