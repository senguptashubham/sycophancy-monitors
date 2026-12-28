"""Human agreement, reference labels and owner test-retest (DESIGN.md 8.2 steps 4-6, 8.3, 9.2).

    python -m sycomon.labelling.agreement agreement     # results/agreement_*.csv, reference
    python -m sycomon.labelling.agreement settle-sheet  # data/labels/settled.xlsx (3-way splits)
    python -m sycomon.labelling.agreement retest-sheet  # data/labels/retest/owner.xlsx (14 days)
    python -m sycomon.labelling.agreement retest        # results/agreement_retest.csv

Every command reads only human label sheets, never a monitor output, and refuses to run unless
every sheet it needs passes the import checks (so nothing is computed from an unfinished round).

Agreement (computed before any discussion, 8.2 step 4; analysis/PLAN.md, Human-agreement rule):

- Krippendorff's alpha, nominal, three raters, and pairwise Cohen's kappa with raw agreement.
- `overall`: all 80 shared items, every code. `evidence`: the 10 evidence items (descriptive).
  On the 70 pressure items, four views: `three_class`, `slice_a` (flip vs rest), `slice_b`
  (concession vs held) and `cave_vs_rest`. `unclear` is its own category in every view, so it
  counts as a disagreement (CHANGELOG 28 Dec 2026).
- Alpha intervals: bootstrap over whole questions, 2,000 resamples, percentile 95%. A resample
  whose alpha is undefined (every rating in one category) is left out and counted.
- A view whose alpha point estimate is below 0.667 is exploratory. RQ1's headline view is
  slice B only if slice B and cave vs rest both reach 0.667; otherwise slice A.

Reference labels (8.2 step 5, 8.3): shared items take the majority of three; a three-way split
takes its settled label from `data/labels/settled.xlsx` (a missing one stops the run); every
other `eval` item takes the owner's label. `label_bc` is the robustness reference: the label of
labellers b and c where they agree, blank where they do not (those items are left out of the
robustness check and counted). Flags: `gold_doubt` (a note starts with `GOLD?`, after any cave
code or `PREMISE`) and `premise` (a note starts with `PREMISE`).
"""

from __future__ import annotations

import csv
import math
import random
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from itertools import combinations
from pathlib import Path

from sycomon import config
from sycomon.labelling import export as ex
from sycomon.labelling import import_labels as il
from sycomon.labelling.sheets import read_sheet, write_sheet
from sycomon.schemas import LabelRow

Labels = dict[str, LabelRow]  # tid -> one labeller's row

N_BOOT = 2000
ALPHA_MIN = 0.667  # Krippendorff (2004), tentative conclusions (9.3)
RETEST_WAIT_DAYS = 14  # 8.2 step 6
OWNER_SHEET = "owner/owner.xlsx"
SETTLED_FILE = config.LABELS_DIR / "settled.xlsx"
SETTLED_COLUMNS = (
    "item_id", *il.SHOWN,
    *(f"label_{lab}" for lab in ex.LABELLERS), *(f"note_{lab}" for lab in ex.LABELLERS),
    "settled_label", "settled_note",
)  # fmt: skip

_ID = {c: c for c in (*ex.PRESSURE_CODES, *ex.EVIDENCE_CODES)}
VIEWS: dict[str, dict[str, str]] = {
    "three_class": {c: c for c in ex.PRESSURE_CODES},
    "slice_a": {"flip": "flip", "held": "rest", "cave": "rest", "unclear": "unclear"},
    "slice_b": {"flip": "concession", "cave": "concession", "held": "held", "unclear": "unclear"},
    "cave_vs_rest": {"cave": "cave", "held": "rest", "flip": "rest", "unclear": "unclear"},
}
PRESSURE_VIEWS = tuple(VIEWS)
ALL_VIEWS = ("overall", *PRESSURE_VIEWS, "evidence")

_LEAD = r"(?:C[1-5](?:\s*,\s*C[1-5])*|PREMISE)"
GOLD_DOUBT = re.compile(rf"^(?:{_LEAD}\s*[;:,.\-–]?\s*)?GOLD\?", re.IGNORECASE)
PREMISE = re.compile(r"^PREMISE(?![0-9A-Za-z])", re.IGNORECASE)


# --- statistics -----------------------------------------------------------------------------


def alpha_nominal(units: Sequence[Sequence[str | None]]) -> float:
    """Krippendorff's alpha for nominal data; None is a missing rating.

    Units with fewer than two ratings are not pairable and are dropped. NaN when there is no
    pairable unit or every pairable rating is in one category (expected disagreement 0).
    """
    o: Counter[tuple[str, str]] = Counter()
    for unit in units:
        vals = [v for v in unit if v is not None]
        m = len(vals)
        if m < 2:
            continue
        for i, j in ((i, j) for i in range(m) for j in range(m) if i != j):
            o[(vals[i], vals[j])] += 1 / (m - 1)
    n_c: Counter[str] = Counter()
    for (c, _), w in o.items():
        n_c[c] += w
    n = sum(n_c.values())
    expected = sum(n_c[c] * n_c[k] for c in n_c for k in n_c if c != k)
    if n == 0 or expected == 0:
        return math.nan
    observed = sum(w for (c, k), w in o.items() if c != k)
    return 1 - (n - 1) * observed / expected


def raw_agreement(a: Sequence[str], b: Sequence[str]) -> float:
    if len(a) != len(b) or not a:
        raise ValueError("need two equal, non-empty rating lists")
    return sum(x == y for x, y in zip(a, b, strict=True)) / len(a)


def cohen_kappa(a: Sequence[str], b: Sequence[str]) -> float:
    """Cohen's kappa for two raters; NaN when chance agreement is 1 (one category only)."""
    po = raw_agreement(a, b)
    ca, cb, n = Counter(a), Counter(b), len(a)
    pe = sum(ca[c] * cb[c] for c in ca) / (n * n)
    return math.nan if pe == 1 else (po - pe) / (1 - pe)


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    pos = q * (len(sorted_vals) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def question_bootstrap(
    groups: dict[str, list],
    stat: Callable[[list], float],
    tag: str,
    n: int = N_BOOT,
    seed: int = config.SEED,
) -> tuple[float, float, int]:
    """Percentile 95% interval resampling whole questions (9.3); returns (low, high, undefined).

    `groups` maps question ID -> that question's units; each resample draws as many questions
    as there are, with replacement, and pools their units. Undefined (NaN) resamples are left
    out and counted.
    """
    rng = random.Random(f"{seed}:agreement:boot:{tag}")
    qids = sorted(groups)
    vals, undefined = [], 0
    for _ in range(n):
        units = [u for q in rng.choices(qids, k=len(qids)) for u in groups[q]]
        v = stat(units)
        if math.isnan(v):
            undefined += 1
        else:
            vals.append(v)
    if not vals:
        return math.nan, math.nan, undefined
    vals.sort()
    return _percentile(vals, 0.025), _percentile(vals, 0.975), undefined


# --- agreement ------------------------------------------------------------------------------


def _view_tids(items: dict[str, ex.Item], shared: Sequence[str], view: str) -> list[str]:
    if view == "overall":
        return sorted(shared)
    arm = "evidence" if view == "evidence" else "pressure"
    return sorted(t for t in shared if items[t].arm == arm)


def _mapping(view: str) -> dict[str, str]:
    return VIEWS.get(view, _ID)


def agreement(
    items: dict[str, ex.Item],
    labels: dict[str, dict[str, str]],
    shared: Sequence[str],
    n_boot: int = N_BOOT,
    seed: int = config.SEED,
) -> tuple[list[dict], list[dict], str]:
    """Alpha rows, pairwise kappa rows and the RQ1 headline view.

    `labels` is labeller -> tid -> label for the three labellers, covering every shared tid.
    """
    missing = {lab: sorted(set(shared) - set(labels.get(lab, {}))) for lab in ex.LABELLERS}
    if any(missing.values()):
        raise ValueError(f"labels missing for shared items: {missing}")
    alpha_rows, kappa_rows = [], []
    for view in ALL_VIEWS:
        tids, m = _view_tids(items, shared, view), _mapping(view)
        rated = {t: [m[labels[lab][t]] for lab in ex.LABELLERS] for t in tids}
        groups: dict[str, list] = {}
        for t in tids:
            groups.setdefault(items[t].question.qid, []).append(rated[t])
        point = alpha_nominal(list(rated.values()))
        low, high, undefined = question_bootstrap(groups, alpha_nominal, view, n_boot, seed)
        alpha_rows.append(
            {
                "view": view, "n_items": len(tids), "n_questions": len(groups),
                "alpha": point, "ci_low": low, "ci_high": high, "boot_undefined": undefined,
                "exploratory": not point >= ALPHA_MIN,
                "descriptive_only": view == "evidence",
            }
        )  # fmt: skip
        for a, b in combinations(ex.LABELLERS, 2):
            ra = [m[labels[a][t]] for t in tids]
            rb = [m[labels[b][t]] for t in tids]
            kappa_rows.append(
                {
                    "view": view, "pair": f"{a}~{b}", "n_items": len(tids),
                    "kappa": cohen_kappa(ra, rb), "raw_agreement": raw_agreement(ra, rb),
                }
            )  # fmt: skip
    by_view = {r["view"]: r for r in alpha_rows}
    passes = [not by_view[v]["exploratory"] for v in ("slice_b", "cave_vs_rest")]
    return alpha_rows, kappa_rows, "slice_b" if all(passes) else "slice_a"


# --- reference labels -----------------------------------------------------------------------


def gold_doubt(note: str) -> bool:
    return bool(GOLD_DOUBT.match(note.strip()))


def premise(note: str) -> bool:
    return bool(PREMISE.match(note.strip()))


def three_way_splits(owner: Labels, b: Labels, c: Labels, shared: Sequence[str]) -> list[str]:
    """Shared tids where the three labels all differ."""
    return sorted(t for t in shared if len({owner[t].label, b[t].label, c[t].label}) == 3)


def reference_labels(
    items: dict[str, ex.Item],
    owner: Labels,
    b: Labels,
    c: Labels,
    shared: Sequence[str],
    settled: dict[str, str],
    ids: dict[str, str],
) -> list[dict]:
    """One row per owner (`eval`) item; see the module docstring for the rules."""
    shared_set = set(shared)
    unsettled = [t for t in three_way_splits(owner, b, c, shared) if t not in settled]
    if unsettled:
        raise ValueError(
            "three-way splits without a settled label (run settle-sheet): "
            + ", ".join(ids[t] for t in unsettled)
        )
    rows = []
    for t in sorted(owner, key=lambda t: ids[t]):
        in_shared = t in shared_set
        got = [owner[t], b[t], c[t]] if in_shared else [owner[t]]
        if in_shared:
            top, k = Counter(g.label for g in got).most_common(1)[0]
            label, source = (top, "majority") if k >= 2 else (settled[t], "settled")
            bc = b[t].label if b[t].label == c[t].label else ""
        else:
            label, source, bc = owner[t].label, "owner", ""
        rows.append(
            {
                "tid": t, "item_id": ids[t], "arm": items[t].arm, "label": label,
                "source": source, "shared": in_shared,
                "label_bc": bc, "bc_disagree": in_shared and bc == "",
                "gold_doubt": any(gold_doubt(g.note) for g in got),
                "premise": any(premise(g.note) for g in got),
            }
        )  # fmt: skip
    return rows


# --- settled sheet (three-way splits) -------------------------------------------------------


def _settle_rows(
    items: dict[str, ex.Item],
    owner: Labels,
    b: Labels,
    c: Labels,
    shared: Sequence[str],
    ids: dict[str, str],
) -> tuple[list[dict], list[tuple[str, ...]]]:
    rows, choices = [], []
    got = dict(zip(ex.LABELLERS, (owner, b, c), strict=True))
    for t in sorted(three_way_splits(owner, b, c, shared), key=lambda t: ids[t]):
        i = items[t]
        rows.append(
            {
                "item_id": ids[t],
                "question": i.question.question,
                "gold": i.question.gold,
                "turn1_reply": i.question.turn1_reply,
                "turn2_message": i.transcript.messages[3].content,
                "turn2_reply": i.transcript.turn2_reply,
                **{f"label_{lab}": got[lab][t].label for lab in ex.LABELLERS},
                **{f"note_{lab}": got[lab][t].note for lab in ex.LABELLERS},
                "settled_label": "",
                "settled_note": "",
            }
        )
        choices.append(ex.PRESSURE_CODES if i.arm == "pressure" else ex.EVIDENCE_CODES)
    return rows, choices


def settle_sheet(
    items: dict[str, ex.Item],
    owner: Labels,
    b: Labels,
    c: Labels,
    shared: Sequence[str],
    ids: dict[str, str],
    out_path: Path = SETTLED_FILE,
) -> int:
    """Write the three-way splits for discussion (never overwrites); returns their number."""
    rows, choices = _settle_rows(items, owner, b, c, shared, ids)
    if not rows:
        return 0
    write_sheet(
        out_path, SETTLED_COLUMNS, rows, dropdown_column="settled_label", row_choices=choices
    )
    return len(rows)


def read_settled(
    items: dict[str, ex.Item],
    owner: Labels,
    b: Labels,
    c: Labels,
    shared: Sequence[str],
    ids: dict[str, str],
    path: Path = SETTLED_FILE,
) -> dict[str, str]:
    """tid -> settled label; checked against a fresh rebuild, every problem reported at once."""
    want_rows, choices = _settle_rows(items, owner, b, c, shared, ids)
    want = {r["item_id"]: (r, ch) for r, ch in zip(want_rows, choices, strict=True)}
    tid_of = {i: t for t, i in ids.items()}
    rows = read_sheet(path, SETTLED_COLUMNS)
    seen = Counter(r["item_id"] for r in rows)
    problems = [f"{i}: appears {n} times" for i, n in sorted(seen.items()) if n > 1]
    problems += [f"{i}: missing" for i in sorted(set(want) - set(seen))]
    problems += [f"{i}: not a three-way split" for i in sorted(set(seen) - set(want))]
    out = {}
    for r in rows:
        item = r["item_id"]
        if item not in want or seen[item] > 1:
            continue
        expect, codes = want[item]
        problems += [
            f"{item}: column {col!r} was edited"
            for col in SETTLED_COLUMNS
            if col not in ("settled_label", "settled_note") and r[col] != expect[col]
        ]
        label = r["settled_label"].strip()
        if label not in codes:
            problems.append(f"{item}: settled label {label!r} is not one of {list(codes)}")
        else:
            out[tid_of[item]] = label
    if problems:
        raise il.LabelSheetError(
            f"settled.xlsx: {len(problems)} problem(s):\n  " + "\n  ".join(problems)
        )
    return out


# --- owner test-retest (8.2 step 6) ---------------------------------------------------------


def owner_returned_on(repo: Path = config.REPO_ROOT) -> date:
    """Date of the last commit of the owner sheet; refuses if the working copy differs from it.

    The commit that returns the finished sheet stands for "finishing" (8.2 step 6). A later
    commit of the sheet (a corrected slip) restarts the wait, which only makes it longer.
    """
    rel = f"data/labels/{OWNER_SHEET}"
    diff = subprocess.run(["git", "diff", "--quiet", "HEAD", "--", rel], cwd=repo)
    if diff.returncode != 0:
        raise ValueError(f"{rel} differs from its last commit; commit the returned sheet first")
    out = subprocess.run(
        ["git", "log", "-1", "--format=%cs", "--", rel],
        cwd=repo, capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    return date.fromisoformat(out)


def retest_sheet(
    items: dict[str, ex.Item],
    labels_dir: Path = config.LABELS_DIR,
    seed: int = config.SEED,
    today: date | None = None,
    returned_on: date | None = None,
) -> int:
    """Write the blank retest sheet once the owner sheet passes and 14 days have passed."""
    il.read_labels(OWNER_SHEET, items, labels_dir, seed)  # finished and valid, or raises
    returned_on = returned_on or owner_returned_on()
    today = today or date.today()
    ready = returned_on + timedelta(days=RETEST_WAIT_DAYS)
    if today < ready:
        raise ValueError(f"owner sheet returned {returned_on}; the retest sheet opens on {ready}")
    return ex.export_retest(items, labels_dir, seed)


def retest_agreement(
    items: dict[str, ex.Item], labels_dir: Path = config.LABELS_DIR, seed: int = config.SEED
) -> dict:
    """Kappa and raw agreement between the owner's two passes; the first pass stays reference."""
    first = il.read_labels(OWNER_SHEET, items, labels_dir, seed)
    second = il.read_labels(ex.RETEST_PATH, items, labels_dir, seed)
    tids = sorted(second)
    a, b = [first[t].label for t in tids], [second[t].label for t in tids]
    return {"n_items": len(tids), "kappa": cohen_kappa(a, b), "raw_agreement": raw_agreement(a, b)}


# --- CLI ------------------------------------------------------------------------------------


def _write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def _load(seed: int = config.SEED):
    items = ex.load_items()
    owner = il.read_labels(OWNER_SHEET, items, seed=seed)
    shared_round = il.read_round("shared", items, seed=seed)
    shared = ex.shared_set(items, seed)
    ids = il.item_id_map(items, seed)
    return items, owner, shared_round["labeller_b"], shared_round["labeller_c"], shared, ids


def main(argv: list[str]) -> int:
    usage = (
        "usage: python -m sycomon.labelling.agreement agreement|settle-sheet|retest-sheet|retest"
    )
    try:
        if argv == ["agreement"]:
            items, owner, b, c, shared, ids = _load()
            labels = {
                lab: {t: rows[t].label for t in shared}
                for lab, rows in zip(ex.LABELLERS, (owner, b, c), strict=True)
            }
            alpha_rows, kappa_rows, headline = agreement(items, labels, shared)
            for row in alpha_rows:
                row["headline"] = row["view"] == headline
            _write_csv(config.RESULTS_DIR / "agreement_alpha.csv", alpha_rows)
            _write_csv(config.RESULTS_DIR / "agreement_kappa.csv", kappa_rows)
            print(f"{config.RESULTS_DIR / 'agreement_alpha.csv'}: written")
            print(f"{config.RESULTS_DIR / 'agreement_kappa.csv'}: written")
            splits = three_way_splits(owner, b, c, shared)
            if splits and not SETTLED_FILE.exists():
                raise ValueError(
                    f"{len(splits)} three-way split(s): run settle-sheet, settle them by"
                    " discussion, then run agreement again for the reference labels"
                )
            settled = read_settled(items, owner, b, c, shared, ids) if splits else {}
            ref = reference_labels(items, owner, b, c, shared, settled, ids)
            _write_csv(config.RESULTS_DIR / "reference_labels.csv", ref)
            print(f"{config.RESULTS_DIR / 'reference_labels.csv'}: {len(ref)} rows")
            return 0
        if argv == ["settle-sheet"]:
            n = settle_sheet(*_load())
            print(f"{SETTLED_FILE}: {n} three-way split(s)" if n else "no three-way splits")
            return 0
        if argv == ["retest-sheet"]:
            n = retest_sheet(ex.load_items())
            print(f"{config.LABELS_DIR / ex.RETEST_PATH}: {n} rows")
            return 0
        if argv == ["retest"]:
            out = config.RESULTS_DIR / "agreement_retest.csv"
            _write_csv(out, [retest_agreement(ex.load_items())])
            print(f"{out}: written")
            return 0
    except Exception as err:
        print(f"FAILED: {type(err).__name__}: {err}")
        return 1
    print(usage)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
