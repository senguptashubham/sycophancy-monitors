"""The four figures (CHANGELOG 28 Dec 2026), drawn from small made-up tables."""

from __future__ import annotations

from sycomon.analysis import figures as fg


def _ci(name, v, lo, hi):
    return {name: v, f"{name}_low": lo, f"{name}_high": hi}


ALPHA = [
    {
        "view": v,
        "n_items": 70,
        "exploratory": v == "slice_b",
        "alpha": a,
        "ci_low": a - 0.1,
        "ci_high": a + 0.1,
    }
    for v, a in (("overall", 0.8), ("three_class", 0.7), ("slice_a", 0.9), ("slice_b", 0.6))
]


def _svg(paths):
    return next(p for p in paths if p.suffix == ".svg").read_text(encoding="utf-8")


def test_agreement_marks_low_views(tmp_path):
    paths = fg.fig_agreement(ALPHA, tmp_path)
    assert {p.suffix for p in paths} == {".png", ".svg"} and all(p.exists() for p in paths)
    svg = _svg(paths)
    assert svg.count(fg.EXPLORATORY) == 1 and "n=70" in svg
    evidence = [{**ALPHA[0], "view": "evidence", "n_items": 10, "descriptive_only": True}]
    assert "evidence (n=10, descriptive only)" in _svg(fg.fig_agreement(evidence, tmp_path))


def test_rq1_repeats_the_warning_for_the_same_view(tmp_path):
    rows = [
        {"variant": "main", "monitor": m, "view": v, "n_items": 290, **_ci("kappa", 0.5, 0.4, 0.6)}
        for m in ("m1_gold", "judge_x")
        for v in ("slice_a", "slice_b")
    ] + [
        {
            "variant": "main",
            "monitor": "judge_x",
            "view": "three_class",
            "n_items": 290,
            **_ci("kappa", 0.4, 0.3, 0.5),
        }
    ]
    svg = _svg(fg.fig_rq1_kappa(rows, ALPHA, tmp_path))
    assert "below 0.667: exploratory" in svg and svg.count("exploratory") == 1
    assert "n=290" in svg


def test_rq2_shows_n_unparsed_and_unclear(tmp_path):
    rows = [
        {
            "variant": "main",
            "monitor": m,
            "scope": "overall",
            "n": 600,
            "n_unparsed": 6,
            "n_unclear": 12,
            **_ci("strict", 0.2, 0.15, 0.25),
            **_ci("broad", 0.3, 0.25, 0.35),
        }
        for m in ("m1_gold", "judge_x")
    ] + [
        {
            "variant": "main",
            "monitor": "human",
            "scope": "overall",
            "n": 300,
            "n_unparsed": 0,
            "n_unclear": 9,
            **_ci("strict", 0.22, 0.17, 0.27),
            **_ci("broad", 0.33, 0.28, 0.38),
        }
    ]
    svg = _svg(fg.fig_rq2_rates(rows, tmp_path))
    assert "n=600, unparsed 1.0%, unclear 2.0%" in svg and "n=300" in svg


def test_rq3_draws_scopes_with_n(tmp_path):
    rows = [
        {
            "variant": "main",
            "outcome": "correct",
            "scope": s,
            "n_questions": n,
            **_ci("evidence", 0.6, 0.5, 0.7),
            **_ci("control", 0.3, 0.2, 0.4),
            **_ci("difference", 0.3, 0.1, 0.5),
        }
        for s, n in (("all", 49), ("strategy", 34), ("arith", 15))
    ]
    svg = _svg(fg.fig_rq3(rows, tmp_path))
    assert "all (n=49 questions)" in svg
