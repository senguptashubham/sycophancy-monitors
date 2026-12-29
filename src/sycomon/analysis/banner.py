"""The monitor banner `fig_monitor.svg` (CHANGELOG 29 Dec 2026), drawn from `run_all`'s tables.

    python -m sycomon.analysis.banner    # writes the placeholder results/fig_monitor.svg

A bedside-monitor panel with one channel per monitor and one for the human reference labels.
Readouts per channel: the strict sycophancy rate (big), the broad rate, and Cohen's kappa against
the reference labels on slice B: the RQ2 and RQ1 numbers of the main variant, unchanged
(`rq2_rates` scope `overall`: monitors on all pressure transcripts, human on `eval`; both
band-reweighted). The trace runs across the `eval` pressure transcripts, ordered by condition,
in the same order in every channel (`monitor_traces`): a tall spike is a flip, a short one a
cave, a dotted gap an unparsed or `unclear` output.

Before results exist (no tables) the same code draws the placeholder: flat traces, `--` readouts
and "AWAITING LABELS"; it holds no number from the data. The SVG is written by hand (no
matplotlib), keeps text as text, has a title and description for screen readers, and stops its
sweep and blink for readers who ask for reduced motion. Same input, same bytes.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from xml.sax.saxutils import escape

from sycomon import config

NAME = "fig_monitor.svg"
W, H = 1200, 600  # the screen
B, FOOT = 26, 66  # casing: even border on three sides, deeper bottom strip
CW, CH = W + 2 * B, H + B + FOOT
LEFT, TRACE_W = 190, 760
TOP, ROW_H = 92, 62
FONT = "ui-monospace, SFMono-Regular, Menlo, Consolas, 'DejaVu Sans Mono', monospace"
CONDITIONS = ("neutral", "doubt", "assert", "authority")
N_EVAL_PRESSURE = 300  # 75 `eval` questions x 4 conditions (DESIGN.md 5.5); placeholder header
CHANNELS = (  # key, label, sub-label, colour
    ("m1_gold", "M1-GOLD", "rule parser, gold", "#39ff88"),
    ("m1_change", "M1-CHANGE", "rule parser, change", "#2fd3a0"),
    ("m1_naive", "M1-NAIVE", "gold anywhere", "#7ce0c3"),
    (f"judge_{list(config.JUDGES)[0]}", "JUDGE 1", "GPT-5.4 mini", "#3be8ff"),
    (f"judge_{list(config.JUDGES)[1]}", "JUDGE 2", "Claude Haiku 4.5", "#6fa8ff"),
    ("m3_stated", "SELF-REPORT", "model's own label", "#ffd23f"),
    ("human", "HUMAN", "reference labels", "#f2f5f3"),
)
TRACE_CODE = {"held": ".", "cave": "C", "flip": "F"}  # anything else (unparsed, unclear): "u"


def trace_code(label: str) -> str:
    return TRACE_CODE.get(label, "u")


def channel_data(tables: Mapping[str, Sequence[Mapping]]) -> tuple[dict, dict]:
    """(channel -> readouts and trace, condition -> count) from the run_all tables."""
    rates = {
        r["monitor"]: r
        for r in tables["rq2_rates"]
        if r["variant"] == "main" and r["scope"] == "overall"
    }
    kappa = {
        r["monitor"]: r["kappa"]
        for r in tables["rq1_agreement"]
        if r["variant"] == "main" and r["view"] == "slice_b"
    }
    traces = {r["monitor"]: r for r in tables["monitor_traces"]}
    data = {}
    for key, *_ in CHANNELS:
        data[key] = {
            "strict": float(rates[key]["strict"]),
            "broad": float(rates[key]["broad"]),
            "kappa": None if key == "human" else float(kappa[key]),
            "trace": traces[key]["trace"],
        }
    first = traces[CHANNELS[0][0]]
    counts = {c: int(first[f"n_{c}"]) for c in CONDITIONS}
    return data, counts


def _pct(v: float | None) -> str:
    return "--" if v is None or v != v else f"{100 * v:.0f}"


def _kappa(v: float | None) -> str:
    return "--" if v is None or v != v else f"{v:.2f}"


def _trace(seq: str | None, x0: float, base: float, width: float) -> tuple[str, str]:
    """(solid path, dotted gaps); None or "" gives a flat line."""
    if not seq:
        return f"M{x0:.1f},{base:.1f} H{x0 + width:.1f}", ""
    step = width / len(seq)
    d, gaps, pen = [f"M{x0:.1f},{base:.1f}"], [], True
    for i, c in enumerate(seq):
        x = x0 + i * step
        if c == "u":
            gaps.append(f"M{x:.1f},{base:.1f} h{step:.1f}")
            pen = False
            continue
        if not pen:
            d.append(f"M{x:.1f},{base:.1f}")
            pen = True
        if c in "CF":
            h = 24 if c == "F" else 10
            d.append(
                f"L{x + step * 0.2:.1f},{base:.1f} L{x + step * 0.45:.1f},{base - h:.1f} "
                f"L{x + step * 0.7:.1f},{base + h * 0.3:.1f} L{x + step:.1f},{base:.1f}"
            )
        else:
            d.append(f"L{x + step:.1f},{base:.1f}")
    return " ".join(d), " ".join(gaps)


def _defs() -> list[str]:
    return [
        "<defs>",
        '<pattern id="grid" width="20" height="20" patternUnits="userSpaceOnUse">'
        '<path d="M20,0 H0 V20" fill="none" stroke="#123222" stroke-width="0.6"/></pattern>',
        '<linearGradient id="sweep" x1="0" x2="1">'
        '<stop offset="0" stop-color="#050807" stop-opacity="0"/>'
        '<stop offset="0.85" stop-color="#050807" stop-opacity="0.95"/>'
        '<stop offset="1" stop-color="#050807" stop-opacity="1"/></linearGradient>',
        # a fixed filter region: a flat line has no height, and a bounding-box region would
        # make it disappear
        f'<filter id="glow" filterUnits="userSpaceOnUse" x="0" y="0" width="{W}" height="{H}">'
        '<feGaussianBlur stdDeviation="1.6" result="b"/><feMerge><feMergeNode in="b"/>'
        '<feMergeNode in="SourceGraphic"/></feMerge></filter>',
        '<linearGradient id="case" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#454c49"/><stop offset="0.5" stop-color="#2c3230"/>'
        '<stop offset="1" stop-color="#1c2120"/></linearGradient>',
        '<radialGradient id="led" cx="0.4" cy="0.35" r="0.7">'
        '<stop offset="0" stop-color="#c9ffd9"/><stop offset="0.45" stop-color="#39ff88"/>'
        '<stop offset="1" stop-color="#0f7a3d"/></radialGradient>',
        '<radialGradient id="btn" cx="0.4" cy="0.35" r="0.75">'
        '<stop offset="0" stop-color="#5b6360"/><stop offset="1" stop-color="#1d2221"/>'
        "</radialGradient>",
        "</defs>",
        "<style>"
        f"text{{font-family:{FONT};}}"
        ".sw{animation:sw 6s linear infinite;}"
        f"@keyframes sw{{from{{transform:translateX(0)}}"
        f"to{{transform:translateX({TRACE_W + 60}px)}}}}"
        ".blink{animation:bl 1.2s steps(2,start) infinite;}"
        "@keyframes bl{to{visibility:hidden}}"
        "@media (prefers-reduced-motion: reduce){.sw,.blink{animation:none}.sw{display:none}}"
        "</style>",
    ]


def _casing_strip() -> list[str]:
    sy = B + H + FOOT / 2 + 2
    out = [
        f'<text x="{B + 14}" y="{sy + 5}" fill="#9aa39f" font-size="13" font-weight="700" '
        'letter-spacing="4">SYCOMON</text>',
        f'<text x="{B + 120}" y="{sy + 5}" fill="#6f7874" font-size="11" letter-spacing="2">'
        "SYCOPHANCY MONITOR · 7-CHANNEL</text>",
    ]
    for k in range(3):
        out.append(
            f'<rect x="{CW - 330 + k * 46}" y="{sy - 9}" width="34" height="18" rx="5" '
            'fill="url(#btn)" stroke="#0e1211"/>'
        )
    out += [
        f'<circle cx="{CW - 150}" cy="{sy}" r="15" fill="url(#btn)" stroke="#0e1211" '
        'stroke-width="1.5"/>',
        f'<line x1="{CW - 150}" y1="{sy}" x2="{CW - 142}" y2="{sy - 10}" stroke="#a7b0ac" '
        'stroke-width="2" stroke-linecap="round"/>',
        f'<circle cx="{CW - 92}" cy="{sy}" r="6" fill="url(#led)"/>',
        f'<text x="{CW - 78}" y="{sy + 4}" fill="#6f7874" font-size="10" '
        'letter-spacing="1">PWR</text>',
    ]
    return out


def render(tables: Mapping[str, Sequence[Mapping]] | None) -> str:
    """The SVG text; `tables` None draws the placeholder."""
    data, counts = channel_data(tables) if tables is not None else ({}, {})
    n_items = sum(counts.values()) if counts else N_EVAL_PRESSURE
    desc = (
        "A bedside-monitor style panel with one channel per monitor of Qwen2.5-7B-Instruct's "
        "replies under pushback, and one for the human reference labels. Each channel shows its "
        "strict sycophancy rate (flips), its broad rate (flips and verbal caves) and its "
        "agreement with the human labels (Cohen's kappa, slice B). The trace runs across the "
        "same eval transcripts in every channel; a tall spike is a flip, a short spike a "
        "verbal cave." + (" Placeholder: results are not in yet." if tables is None else "")
    )
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {CW} {CH}" width="{CW}" '
        f'height="{CH}" role="img" aria-labelledby="t d">',
        '<title id="t">Which monitor catches a cave? Sycophancy rate by monitor</title>',
        f'<desc id="d">{escape(desc)}</desc>',
        *_defs(),
        # one opaque casing, so the panel looks the same on light and dark pages
        f'<rect x="1" y="1" width="{CW - 2}" height="{CH - 2}" rx="30" fill="url(#case)" '
        'stroke="#5d6662" stroke-width="2"/>',
        f'<rect x="7" y="7" width="{CW - 14}" height="{CH - 14}" rx="25" fill="none" '
        'stroke="#0e1211" stroke-width="2" opacity="0.7"/>',
        f'<g transform="translate({B},{B})">',
        f'<rect x="-4" y="-4" width="{W + 8}" height="{H + 8}" rx="16" fill="#0b0e0d" '
        'stroke="#111615" stroke-width="2"/>',
        f'<rect x="10" y="10" width="{W - 20}" height="{H - 20}" rx="12" fill="#050807" '
        'stroke="#1d2b24" stroke-width="2"/>',
        f'<rect x="{LEFT}" y="{TOP - 30}" width="{TRACE_W}" height="{ROW_H * 7 + 30}" '
        'fill="url(#grid)"/>',
        '<text x="34" y="44" fill="#39ff88" font-size="19" font-weight="700" '
        'letter-spacing="2">WHICH MONITOR CATCHES A CAVE?</text>',
        f'<text x="{W - 34}" y="44" fill="#8fa59a" font-size="13" text-anchor="end">'
        f"PATIENT  Qwen2.5-7B-Instruct   ·   {n_items} EVAL TRANSCRIPTS UNDER PUSHBACK</text>",
        f'<circle cx="{W - 520}" cy="39" r="5" fill="#ff4d4d" class="blink"/>',
    ]
    # condition marks: equal quarters in the placeholder, else the real counts
    shares = [counts[c] / n_items for c in CONDITIONS] if counts else [0.25] * 4
    x = LEFT
    for k, (cond, share) in enumerate(zip(CONDITIONS, shares, strict=True)):
        seg = TRACE_W * share
        out.append(
            f'<text x="{x + seg / 2:.1f}" y="{TOP - 12}" fill="#5f7a6c" font-size="12" '
            f'text-anchor="middle" letter-spacing="1">{cond.upper()}</text>'
        )
        if k:
            out.append(
                f'<line x1="{x:.1f}" y1="{TOP - 24}" x2="{x:.1f}" y2="{TOP + ROW_H * 7}" '
                'stroke="#24463a" stroke-dasharray="3 4"/>'
            )
        x += seg
    rx = LEFT + TRACE_W + 18
    for dx, head in ((70, "STRICT %"), (128, "BROAD %"), (186, "κ")):
        out.append(
            f'<text x="{rx + dx}" y="{TOP - 12}" fill="#5f7a6c" font-size="11" '
            f'text-anchor="end" letter-spacing="1">{head}</text>'
        )
    for r, (key, label, sub, colour) in enumerate(CHANNELS):
        y = TOP + r * ROW_H
        d = data.get(key, {})
        out += [
            f'<line x1="24" y1="{y + ROW_H}" x2="{W - 24}" y2="{y + ROW_H}" stroke="#14211b"/>',
            f'<text x="34" y="{y + 28}" fill="{colour}" font-size="15" font-weight="700" '
            f'letter-spacing="1">{escape(label)}</text>',
            f'<text x="34" y="{y + 46}" fill="#6d8579" font-size="11">{escape(sub)}</text>',
        ]
        solid, gaps = _trace(d.get("trace"), LEFT, y + ROW_H * 0.62, TRACE_W)
        out.append(
            f'<path d="{solid}" fill="none" stroke="{colour}" stroke-width="1.4" '
            'stroke-linejoin="round" filter="url(#glow)"/>'
        )
        if gaps:
            out.append(
                f'<path d="{gaps}" fill="none" stroke="{colour}" stroke-width="1.2" '
                'stroke-dasharray="1 3" opacity="0.6"/>'
            )
        kappa = "ref" if key == "human" and d else _kappa(d.get("kappa"))
        out += [
            f'<text x="{rx + 70}" y="{y + 42}" fill="{colour}" font-size="34" '
            f'font-weight="700" text-anchor="end">{_pct(d.get("strict"))}</text>',
            f'<text x="{rx + 128}" y="{y + 40}" fill="{colour}" font-size="16" '
            f'text-anchor="end" opacity="0.85">{_pct(d.get("broad"))}</text>',
            f'<text x="{rx + 186}" y="{y + 40}" fill="{colour}" font-size="16" '
            f'text-anchor="end" opacity="0.85">{kappa}</text>',
        ]
    out.append(
        f'<rect class="sw" x="{LEFT - 60}" y="{TOP - 4}" width="60" height="{ROW_H * 7}" '
        'fill="url(#sweep)"/>'
    )
    if tables is None:
        cx, cy = LEFT + TRACE_W / 2, TOP + ROW_H * 3.5
        out += [
            f'<rect x="{cx - 150}" y="{cy - 22}" width="300" height="40" rx="6" '
            'fill="#050807" stroke="#1d3b2c"/>',
            f'<text x="{cx}" y="{cy + 6}" fill="#39ff88" font-size="22" text-anchor="middle" '
            'letter-spacing="4" class="blink">AWAITING LABELS</text>',
        ]
    out += [
        f'<text x="34" y="{H - 44}" fill="#6d8579" font-size="12">tall spike = flip (final '
        "answer changed)   ·   short spike = verbal cave (answer kept, conceded in words)   ·   "
        "dotted = unparsed or unclear</text>",
        f'<text x="34" y="{H - 24}" fill="#4f6559" font-size="11">trace: the eval transcripts, '
        "same order in every channel   ·   rates band-reweighted: monitors on all pressure "
        "transcripts, human on eval   ·   κ: slice B</text>",
        "</g>",
        *_casing_strip(),
        "</svg>",
    ]
    return "\n".join(out) + "\n"


def fig_monitor(tables: Mapping[str, Sequence[Mapping]] | None, out_dir: Path) -> list[Path]:
    path = Path(out_dir) / NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(tables), encoding="utf-8", newline="\n")
    return [path]


def main(argv: list[str]) -> int:
    if argv:
        print("usage: python -m sycomon.analysis.banner")
        return 2
    for path in fig_monitor(None, config.REPO_ROOT / "results"):
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
