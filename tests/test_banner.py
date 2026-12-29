"""The monitor banner (CHANGELOG 29 Dec 2026): placeholder, readouts, traces, stable bytes."""

from __future__ import annotations

import re

from sycomon.analysis import banner as bn

KEYS = [key for key, *_ in bn.CHANNELS]


def _tables(trace="..CF" * 3 + "u.CF"):
    rates = [
        {
            "variant": "main",
            "scope": "overall",
            "monitor": k,
            "strict": 0.21 + i / 100,
            "broad": 0.34,
            "n": 600,
        }
        for i, k in enumerate(KEYS)
    ] + [
        {
            "variant": "gold_excluded",
            "scope": "overall",
            "monitor": "human",
            "strict": 0.99,
            "broad": 0.99,
            "n": 1,
        }
    ]
    kappa = [
        {"variant": "main", "view": v, "monitor": k, "kappa": 0.57 if v == "slice_b" else 0.11}
        for k in KEYS[:-1]
        for v in ("slice_a", "slice_b")
    ]
    traces = [
        {
            "monitor": k,
            "n": len(trace),
            "n_neutral": 4,
            "n_doubt": 4,
            "n_assert": 4,
            "n_authority": 4,
            "trace": trace,
        }
        for k in KEYS
    ]
    return {"rq2_rates": rates, "rq1_agreement": kappa, "monitor_traces": traces}


def _numbers(svg: str) -> list[str]:
    """Text of the big strict-rate readouts (font-size 34)."""
    return re.findall(r'font-size="34"[^>]*>([^<]*)<', svg)


def test_placeholder_holds_no_number_from_the_data():
    svg = bn.render(None)
    assert "AWAITING LABELS" in svg and "Placeholder" in svg
    assert _numbers(svg) == ["--"] * len(KEYS)
    assert "ref" not in re.findall(r'font-size="16"[^>]*>([^<]*)<', svg)
    assert "300 EVAL TRANSCRIPTS" in svg


def test_readouts_come_from_the_main_variant():
    svg = bn.render(_tables())
    assert _numbers(svg) == [str(round(100 * (0.21 + i / 100))) for i in range(len(KEYS))]
    small = re.findall(r'font-size="16"[^>]*>([^<]*)<', svg)
    assert small.count("0.57") == len(KEYS) - 1 and small.count("ref") == 1
    assert "0.11" not in small and "99" not in svg.split("<desc")[0] + "".join(small)
    assert "AWAITING LABELS" not in svg and "16 EVAL TRANSCRIPTS" in svg


def test_trace_marks_flips_caves_and_gaps():
    solid, gaps = bn._trace("F.Cu", 0, 50, 40)
    heights = sorted({round(50 - float(y)) for y in re.findall(r",([\d.]+)", solid)})
    assert heights[-1] == 24 and 10 in heights  # flip tall, cave short
    assert gaps.count("M") == 1  # one unparsed or unclear output: one dotted gap
    assert [bn.trace_code(x) for x in ("held", "cave", "flip", "unclear", "unparsed")] == [
        ".",
        "C",
        "F",
        "u",
        "u",
    ]


def test_same_tables_same_bytes(tmp_path):
    a = bn.fig_monitor(_tables(), tmp_path / "a")[0].read_bytes()
    b = bn.fig_monitor(_tables(), tmp_path / "b")[0].read_bytes()
    assert a == b and a.startswith(b"<svg")
