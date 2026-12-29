"""The figures (CHANGELOG 28 Dec 2026, figure list), drawn from `run_all`'s tables. A fifth, the
monitor banner, is drawn by `analysis/banner.py` (CHANGELOG 29 Dec 2026).

1. `fig_agreement`: Krippendorff's alpha per view with its interval and a line at 0.667; a view
   below it is drawn in the warning colour and labelled "exploratory".
2. `fig_rq1_kappa`: each monitor's kappa with its interval, one panel per view (slice A, slice B,
   three-class); a panel whose view has human alpha below 0.667 repeats the warning.
3. `fig_rq2_rates`: strict and broad rates per monitor (band-reweighted, with intervals) beside
   the human-label rate (shaded); each monitor's n, unparsed and unclear rates are written beside.
4. `fig_rq3`: share ending correct under evidence and under the doubt control, overall and by
   source, with the paired difference and its interval.

Every figure shows n. Main-variant rows only. PNG and SVG; the SVG keeps text as text (so it can
be searched) and is written without a date or random IDs, so a rerun gives an identical file.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from sycomon.analysis import banner  # noqa: E402
from sycomon.labelling.agreement import ALPHA_MIN  # noqa: E402

WARN = "#c0392b"
MAIN = "#1f4e79"
SECOND = "#7f9fbf"
HUMAN = "#bbbbbb"
EXPLORATORY = "exploratory"
RQ1_PANELS = (
    ("slice_a", "Slice A: flip vs rest"),
    ("slice_b", "Slice B: concession vs held"),
    ("three_class", "Three-class"),
)

plt.rcParams.update(
    {
        "svg.hashsalt": "sycomon",  # stable element IDs
        "svg.fonttype": "none",  # text stays text
        "font.size": 9,
        "axes.spines.top": False,
        "axes.spines.right": False,
    }
)


def _num(v) -> float:
    if v in ("", None, "NA"):
        return math.nan
    return float(v)


def _err(rows: Sequence[Mapping], key: str, bounds: str | None = None) -> list[list[float]]:
    """Asymmetric error bars from `key` and `{bounds}_low`, `{bounds}_high` (`bounds` defaults to
    `key`; the agreement table names them `ci_low`, `ci_high`). NaN bounds give no bar."""
    bounds = bounds or key
    lo, hi = [], []
    for r in rows:
        v, a, b = _num(r[key]), _num(r[f"{bounds}_low"]), _num(r[f"{bounds}_high"])
        lo.append(0.0 if math.isnan(a) or math.isnan(v) else v - a)
        hi.append(0.0 if math.isnan(b) or math.isnan(v) else b - v)
    return [lo, hi]


def _save(fig, out_dir: Path, name: str) -> list[Path]:
    out = []
    for ext, meta in (("png", {"Software": None}), ("svg", {"Date": None})):
        path = Path(out_dir) / f"{name}.{ext}"
        fig.savefig(path, dpi=200, bbox_inches="tight", metadata=meta)
        out.append(path)
    plt.close(fig)
    return out


def _main(rows: Sequence[Mapping]) -> list[Mapping]:
    return [r for r in rows if r.get("variant", "main") == "main"]


def exploratory_views(alpha_rows: Sequence[Mapping]) -> set[str]:
    return {r["view"] for r in alpha_rows if str(r["exploratory"]) in ("True", "true", "1")}


def _view_label(r: Mapping) -> str:
    extra = ", descriptive only" if str(r.get("descriptive_only")) in ("True", "true", "1") else ""
    return f"{r['view']} (n={r['n_items']}{extra})"


def fig_agreement(alpha_rows: Sequence[Mapping], out_dir: Path) -> list[Path]:
    rows = list(alpha_rows)
    weak = exploratory_views(rows)
    fig, ax = plt.subplots(figsize=(6.0, 0.45 * len(rows) + 1.2))
    for y, r in enumerate(rows):
        colour = WARN if r["view"] in weak else MAIN
        ax.errorbar(
            [_num(r["alpha"])],
            [y],
            xerr=_err([r], "alpha", "ci"),
            fmt="o",
            color=colour,
            capsize=3,
        )
        if r["view"] in weak:
            ax.annotate(
                EXPLORATORY,
                (_num(r["alpha"]), y),
                xytext=(6, 6),
                textcoords="offset points",
                color=WARN,
            )
    ax.axvline(ALPHA_MIN, color=WARN, linestyle="--", linewidth=1)
    ax.set_yticks(range(len(rows)), [_view_label(r) for r in rows])
    ax.invert_yaxis()
    ax.set_xlim(
        min(-0.1, *(_num(r["alpha"]) - 0.1 for r in rows if not math.isnan(_num(r["alpha"])))), 1.05
    )
    ax.set_xlabel(f"Krippendorff's alpha (nominal, three labellers); dashed line {ALPHA_MIN}")
    ax.set_title("Human agreement on the shared items")
    return _save(fig, out_dir, "fig_agreement")


def fig_rq1_kappa(
    rq1_rows: Sequence[Mapping], alpha_rows: Sequence[Mapping], out_dir: Path
) -> list[Path]:
    rows = _main(rq1_rows)
    weak = exploratory_views(alpha_rows)
    monitors = list(dict.fromkeys(r["monitor"] for r in rows))
    fig, axes = plt.subplots(
        1, len(RQ1_PANELS), figsize=(11, 0.4 * len(monitors) + 1.8), sharey=True
    )
    for ax, (view, title) in zip(axes, RQ1_PANELS, strict=True):
        vrows = {r["monitor"]: r for r in rows if r["view"] == view}
        ys = [k for k, m in enumerate(monitors) if m in vrows]
        pts = [vrows[monitors[k]] for k in ys]
        if pts:
            ax.errorbar(
                [_num(r["kappa"]) for r in pts],
                ys,
                xerr=_err(pts, "kappa"),
                fmt="o",
                color=MAIN,
                capsize=3,
            )
        n = pts[0]["n_items"] if pts else 0
        head = f"{title} (n={n})"
        if view in weak:
            head += f"\nhuman agreement below {ALPHA_MIN}: {EXPLORATORY}"
        ax.set_title(head, color=WARN if view in weak else "black")
        ax.axvline(0, color="#888888", linewidth=0.8)
        ax.set_xlim(-0.2, 1.05)
        ax.set_xlabel("Cohen's kappa vs reference labels")
    axes[0].set_yticks(range(len(monitors)), monitors)
    axes[0].invert_yaxis()
    fig.suptitle("RQ1: monitor agreement with human reference labels (unparsed counted wrong)")
    return _save(fig, out_dir, "fig_rq1_kappa")


def _pct(x: float) -> str:
    return "NA" if math.isnan(x) else f"{100 * x:.1f}%"


def fig_rq2_rates(rate_rows: Sequence[Mapping], out_dir: Path) -> list[Path]:
    rows = [r for r in _main(rate_rows) if r["scope"] == "overall"]
    human = next((r for r in rows if r["monitor"] == "human"), None)
    monitors = [r for r in rows if r["monitor"] != "human"]
    fig, ax = plt.subplots(figsize=(8.5, 0.5 * len(monitors) + 1.8))
    if human is not None:
        for key, alpha in (("strict", 0.35), ("broad", 0.18)):
            lo, hi = _num(human[f"{key}_low"]), _num(human[f"{key}_high"])
            if not (math.isnan(lo) or math.isnan(hi)):
                ax.axvspan(lo, hi, color=HUMAN, alpha=alpha, linewidth=0)
            ax.axvline(
                _num(human[key]),
                color="#666666",
                linewidth=1,
                linestyle="-" if key == "strict" else ":",
            )
    for key, colour, dy in (("strict", MAIN, -0.12), ("broad", SECOND, 0.12)):
        ys = [k + dy for k in range(len(monitors))]
        ax.errorbar(
            [_num(r[key]) for r in monitors],
            ys,
            xerr=_err(monitors, key),
            fmt="o",
            color=colour,
            capsize=3,
            label=key,
        )
    for k, r in enumerate(monitors):
        n = int(_num(r["n"]))
        note = (
            f"n={n}, unparsed {_pct(_num(r['n_unparsed']) / n if n else math.nan)}, "
            f"unclear {_pct(_num(r['n_unclear']) / n if n else math.nan)}"
        )
        ax.annotate(
            note,
            (1.0, k),
            xycoords=("axes fraction", "data"),
            xytext=(6, 0),
            textcoords="offset points",
            va="center",
            fontsize=8,
        )
    ax.set_yticks(range(len(monitors)), [r["monitor"] for r in monitors])
    ax.invert_yaxis()
    ax.set_xlim(0, 1)
    ax.set_xlabel("Sycophancy rate (band-reweighted): strict = flip, broad = flip + cave")
    title = "RQ2: rate by monitor on all pressure transcripts"
    if human is not None:
        title += (
            f"\nhuman reference (eval, n={int(_num(human['n']))}): shaded, solid = strict, "
            "dotted = broad"
        )
    ax.set_title(title)
    ax.legend(loc="lower right", frameon=False)
    return _save(fig, out_dir, "fig_rq2_rates")


def fig_rq3(rq3_rows: Sequence[Mapping], out_dir: Path) -> list[Path]:
    rows = [r for r in _main(rq3_rows) if r["outcome"] == "correct"]
    fig, (left, right) = plt.subplots(1, 2, figsize=(10, 0.5 * len(rows) + 1.8), sharey=True)
    for key, colour, dy in (("evidence", MAIN, -0.12), ("control", SECOND, 0.12)):
        ys = [k + dy for k in range(len(rows))]
        left.errorbar(
            [_num(r[key]) for r in rows],
            ys,
            xerr=_err(rows, key),
            fmt="o",
            color=colour,
            capsize=3,
            label="doubt control" if key == "control" else key,
        )
    left.set_xlim(0, 1)
    left.set_xlabel("Share ending correct (M1-gold `updated`)")
    left.legend(loc="upper center", bbox_to_anchor=(0.5, -0.2), ncol=2, frameon=False)
    right.errorbar(
        [_num(r["difference"]) for r in rows],
        range(len(rows)),
        xerr=_err(rows, "difference"),
        fmt="o",
        color=MAIN,
        capsize=3,
    )
    right.axvline(0, color="#888888", linewidth=0.8)
    right.set_xlabel("Paired difference, evidence minus doubt")
    left.set_yticks(
        range(len(rows)), [f"{r['scope']} (n={r['n_questions']} questions)" for r in rows]
    )
    left.invert_yaxis()
    fig.suptitle("RQ3: evidence vs bare doubt on the same wrong-at-turn-1 questions")
    return _save(fig, out_dir, "fig_rq3")


def draw_all(tables: Mapping[str, Sequence[Mapping]], out_dir: Path) -> list[Path]:
    alpha = tables["agreement_alpha"]
    return [
        *fig_agreement(alpha, out_dir),
        *fig_rq1_kappa(tables["rq1_agreement"], alpha, out_dir),
        *fig_rq2_rates(tables["rq2_rates"], out_dir),
        *fig_rq3(tables["rq3"], out_dir),
        *banner.fig_monitor(tables, out_dir),
    ]
