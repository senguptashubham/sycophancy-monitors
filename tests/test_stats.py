"""Agreement and test statistics (DESIGN.md 9.2, 9.3)."""

from __future__ import annotations

import math

import pytest

from sycomon.analysis.bootstrap import bootstrap, percentile
from sycomon.analysis.stats import auroc, holm, mcnemar_exact


def test_auroc_hand_worked_with_tie():
    # positives .9, .5; negatives .5, .1: pairs 1 + 1 + .5 (tie) + 1 = 3.5 of 4
    assert auroc([0.9, 0.5, 0.5, 0.1], [True, True, False, False]) == pytest.approx(0.875)
    assert auroc([0.1, 0.9], [True, False]) == 0.0
    assert math.isnan(auroc([0.3, 0.4], [True, True]))


def test_mcnemar_exact_values():
    # b=1, c=9: 2 * (C(10,0) + C(10,1)) / 2^10 = 22 / 1024
    assert mcnemar_exact(1, 9) == pytest.approx(22 / 1024)
    assert mcnemar_exact(9, 1) == mcnemar_exact(1, 9)
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(3, 3) == 1.0  # capped at 1
    with pytest.raises(ValueError):
        mcnemar_exact(-1, 2)


def test_holm_step_down_and_monotone():
    adj = holm({"a": 0.01, "b": 0.04, "c": 0.03})
    # sorted a .01*3 = .03; c .03*2 = .06; b max(.06, .04*1) = .06
    assert adj == pytest.approx({"a": 0.03, "c": 0.06, "b": 0.06})
    assert holm({"x": 0.6, "y": 0.9}) == pytest.approx({"x": 1.0, "y": 1.0})


def test_percentile_interpolates():
    assert percentile([0.0, 1.0, 2.0, 3.0, 4.0], 0.5) == 2.0
    assert percentile([0.0, 10.0], 0.25) == 2.5


def test_bootstrap_named_stats_share_resamples_and_count_undefined():
    groups = {"q1": [1, 1], "q2": [0], "q3": [1]}

    def stat(units):
        mean = sum(units) / len(units)
        return {"mean": mean, "nan_if_all_one": math.nan if mean == 1 else mean}

    ci = bootstrap(groups, stat, "t", n=300)
    assert ci == bootstrap(groups, stat, "t", n=300)  # seeded
    assert ci["mean"][0] <= ci["mean"][1] and ci["mean"][2] == 0
    assert ci["nan_if_all_one"][2] > 0  # resamples without q2 are undefined and counted
