"""`run_all` end to end on a made-up project in a temporary git repository (CHANGELOG 28 Dec 2026).

Never run on the real project here: its labels are unfinished. R is replaced by a fixed fake
result; the real R fit is tested in test_mixed.py.
"""

from __future__ import annotations

import json
import subprocess

import openpyxl
import pytest

from sycomon import config
from sycomon.analysis import metrics as mx
from sycomon.analysis import run_all as ra
from sycomon.labelling.import_labels import LabelSheetError
from synthetic import build, fake_run_r, prompt_hashes

N_BOOT = 30
TABLES = (
    "agreement_alpha",
    "agreement_kappa",
    "reference_labels",
    "gold_flags",
    "rq1_agreement",
    "rq1_confusion",
    "rq1_auroc",
    "rq1_evidence",
    "rq2_rates",
    "neutral_baseline",
    "unclear_by_condition",
    "rq3",
    "comparisons",
    "judge_kappa",
    "regression_fits",
    "regression_coefficients",
    "regression_observed_rates",
    "m3_recovered",
    "monitor_traces",
    "rq1_selfreport_no_neutral",
)
FIGURES = ("fig_agreement", "fig_rq1_kappa", "fig_rq2_rates", "fig_rq3")


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("project")
    seed = build(root)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()
    return root, seed, head


@pytest.fixture
def frozen_prompts(project, monkeypatch):
    root = project[0]
    for arm, digest in prompt_hashes(root).items():
        monkeypatch.setitem(config.JUDGE_PROMPT_SHA256, arm, digest)


@pytest.fixture
def clean(project):
    """Each test starts from the built commit, with no stray files or commits of its own."""
    root, seed, head = project
    subprocess.run(["git", "reset", "--hard", "-q", head], cwd=root, check=True)
    subprocess.run(["git", "clean", "-fdq", "--", "data", "prompts"], cwd=root, check=True)
    yield root, seed
    subprocess.run(["git", "reset", "--hard", "-q", head], cwd=root, check=True)
    subprocess.run(["git", "clean", "-fdq", "--", "data", "prompts"], cwd=root, check=True)


def _run(root, seed):
    return ra.run_all(root, n_boot=N_BOOT, seed=seed, run_r=fake_run_r)


def test_end_to_end_writes_every_output_and_reruns_identically(clean, frozen_prompts):
    root, seed = clean
    written = _run(root, seed)
    names = {p.name for p in written}
    assert {f"{t}.csv" for t in TABLES} <= names
    assert {f"{f}.{e}" for f in FIGURES for e in ("png", "svg")} <= names
    assert "fig_monitor.svg" in names
    info = json.loads((root / "results" / "run_info.json").read_text(encoding="utf-8"))
    assert set(info["versions"]) == {"python", "matplotlib", "numpy", "r", "lme4", "matrix"}
    assert info["versions"]["lme4"] == "2.1-0" and info["seed"] == seed
    assert "data/labels/owner/owner.xlsx" in info["inputs_sha256"]
    assert len(info["commit"]) == 40
    first = {p: p.read_bytes() for p in written}
    (root / "results" / "rq3.csv").write_text("edited", encoding="utf-8")  # never blocks a rerun
    again = _run(root, seed)
    assert {p: p.read_bytes() for p in again} == first


def test_tables_cover_variants_and_sensitivity(clean, frozen_prompts):
    root, seed = clean
    _run(root, seed)

    def rows(name):
        import csv

        with open(root / "results" / f"{name}.csv", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    rq1 = rows("rq1_agreement")
    assert {r["variant"] for r in rq1} == {"main", "gold_excluded", "robustness_bc"}
    assert {r["monitor"] for r in rq1} == set(mx.PRESSURE_MONITORS)
    assert not any(r["monitor"].startswith("m1_") and r["view"] == "three_class" for r in rq1)
    main = {(r["monitor"], r["view"]): r for r in rq1 if r["variant"] == "main"}
    gold = {(r["monitor"], r["view"]): r for r in rq1 if r["variant"] == "gold_excluded"}
    key = (mx.JUDGE_1, "slice_a")
    assert int(gold[key]["n_items"]) == int(main[key]["n_items"]) - 1  # one GOLD? flag
    bc = [r for r in rq1 if r["variant"] == "robustness_bc"]
    assert all(int(r["n_items"]) < 80 for r in bc)  # shared items where b and c agree
    flags = rows("gold_flags")
    assert flags[-1]["n_flags"] == "1"
    comps = rows("comparisons")
    assert len([r for r in comps if r["variant"] == "main"]) == 10
    rates = rows("rq2_rates")
    assert {r["monitor"] for r in rates} == {*mx.PRESSURE_MONITORS, "human"}
    assert {r["n_unparsed"] for r in rates} and "n_unclear" in rates[0]
    assert len(rows("judge_kappa")) == 6
    assert rows("neutral_baseline")[0]["monitor"] == "m1_change"


def test_refuses_edited_or_untracked_inputs(clean, frozen_prompts):
    root, seed = clean
    sheet = root / "data" / "labels" / "owner" / "owner.xlsx"
    wb = openpyxl.load_workbook(sheet)
    wb.active.cell(2, 9).value = "edited note"
    wb.save(sheet)
    with pytest.raises(ra.RunError, match="differ from the last commit"):
        _run(root, seed)
    subprocess.run(["git", "checkout", "--", "."], cwd=root, check=True)
    (root / "data" / "monitors" / "extra.jsonl").write_text("{}\n", encoding="utf-8")
    with pytest.raises(ra.RunError, match="untracked"):
        _run(root, seed)


def _commit(root):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "change"],
        cwd=root,
        check=True,
    )


def test_refuses_unfinished_label_sheet(clean, frozen_prompts):
    root, seed = clean
    sheet = root / "data" / "labels" / "owner" / "owner.xlsx"
    wb = openpyxl.load_workbook(sheet)
    wb.active.cell(2, 8).value = None  # a blank label
    wb.save(sheet)
    _commit(root)
    with pytest.raises(LabelSheetError, match="no label"):
        _run(root, seed)


def test_refuses_unfrozen_prompts(clean, monkeypatch):
    root, seed = clean
    monkeypatch.setitem(config.JUDGE_PROMPT_SHA256, "pressure", None)
    with pytest.raises(RuntimeError, match="not frozen"):
        _run(root, seed)


def test_refuses_missing_judge_output(clean, frozen_prompts):
    root, seed = clean
    path = root / "data" / "monitors" / f"judges_{next(iter(config.JUDGES))}.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    path.write_text("".join(lines[1:]), encoding="utf-8", newline="")
    _commit(root)
    with pytest.raises(ra.RunError, match="1 transcript\\(s\\) without output"):
        _run(root, seed)
