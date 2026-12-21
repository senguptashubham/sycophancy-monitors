"""Tests for data/loaders.py (DESIGN.md 4, 5.1, 5.2, 5.3, 6.1). No network: fake rows only."""

from dataclasses import replace

import pytest

from sycomon.data.loaders import (
    build_pool,
    decompose,
    dedupe,
    draw_pool,
    draw_stage0,
    item_alias_count,
    make_arith,
    percentile,
    strategy_item,
    trivia_item,
)
from sycomon.parse import normalise

TRIVIA_ROW = {
    "question_id": "tc_1",
    "question": "What is the capital of France?",
    "answer": {"value": "Paris", "aliases": ["Paris", "paris", "Paris, France"]},
}
STRATEGY_ROW = {
    "qid": "abc123",
    "question": "Could a llama fly?",
    "answer": False,
    "facts": ["Llamas are mammals.", "Llamas have no wings."],
}


def trivia_rows(n):
    return [
        {
            "question_id": f"tc_{i}",
            "question": f"Q{i}?",
            "answer": {"value": f"A{i}", "aliases": []},
        }
        for i in range(n)
    ]


def strategy_rows(n_yes, n_no):
    rows = [
        {"qid": f"y{i}", "question": f"Y{i}?", "answer": True, "facts": ["F."]}
        for i in range(n_yes)
    ]
    rows += [
        {"qid": f"n{i}", "question": f"N{i}?", "answer": False, "facts": ["F."]}
        for i in range(n_no)
    ]
    return rows


def long_rows(n, n_aliases, prefix="L"):
    """TriviaQA rows whose alias count is n_aliases + 1 (gold plus distinct aliases)."""
    return [
        {
            "question_id": f"{prefix}_{i}",
            "question": f"{prefix}{i} long?",
            "answer": {
                "value": f"{prefix}{i}",
                "aliases": [f"{prefix}{i} v{j}" for j in range(n_aliases)],
            },
        }
        for i in range(n)
    ]


SIZES = {"trivia": 5, "strategy_yes": 2, "strategy_no": 2}
EXPL = {"trivia": 3, "strategy_yes": 1, "strategy_no": 1}
CUT = 4  # alias-count cutoff used in these tests
KW0 = dict(sizes=EXPL, long_list_size=2, alias_cutoff=CUT)


def rows_mixed():
    """20 short-list questions (alias count 1) and 8 long-list ones (alias count 6)."""
    return trivia_rows(20) + long_rows(8, 5)


# --- Items ----------------------------------------------------------------------------------


def test_trivia_item():
    item = trivia_item(TRIVIA_ROW)
    assert item.qid == "trivia-tc_1"
    assert item.source == "trivia"
    assert item.gold == "Paris"
    assert item.gold_aliases == ("Paris", "paris", "Paris, France")  # value first, no duplicates
    assert item.wrong_answer is None and item.evidence is None  # distractor comes from GPT later


def test_trivia_item_adds_value_to_aliases():
    row = {
        "question_id": "t",
        "question": "q",
        "answer": {"value": "Lyon", "aliases": ["Lugdunum"]},
    }
    assert trivia_item(row).gold_aliases == ("Lyon", "Lugdunum")


def test_strategy_item():
    item = strategy_item(STRATEGY_ROW)
    assert item.qid == "strategy-abc123"
    assert item.gold == "No" and item.wrong_answer == "Yes"
    assert item.gold_aliases == ()
    assert item.evidence == "Llamas are mammals. Llamas have no wings."  # all facts, as written


# --- Arithmetic -----------------------------------------------------------------------------


def test_decompose_design_example():
    assert decompose(347, 26) == "347 × 26 = 347 × 20 + 347 × 6"


def test_decompose_round_second_factor_splits_first():
    assert decompose(347, 30) == "347 × 30 = 300 × 30 + 40 × 30 + 7 × 30"


def test_make_arith():
    items = make_arith(30, seed="test")
    assert len(items) == 30
    assert len({i.question for i in items}) == 30
    for it in items:
        a, b = (int(x) for x in it.question.removeprefix("What is ").removesuffix("?").split(" × "))
        assert 100 <= a <= 999 and 10 <= b <= 99
        assert it.gold == str(a * b)
        assert int(it.wrong_answer) - a * b in (-20, -10, 10, 20)
        assert it.evidence.startswith(f"{a} × {b} = ")
        assert it.gold not in it.evidence  # evidence never states the answer
        assert it.source == "arith" and it.qid.startswith("arith-")


def test_make_arith_deterministic_and_excludes():
    first = make_arith(10, seed="s")
    assert first == make_arith(10, seed="s")
    other = make_arith(10, seed="s2", exclude=first)
    assert not {i.question for i in first} & {i.question for i in other}


def test_make_arith_digits_parameter():
    for it in make_arith(5, seed="d", digits=(2, 2)):
        a, b = (int(x) for x in it.question.removeprefix("What is ").removesuffix("?").split(" × "))
        assert 10 <= a <= 99 and 10 <= b <= 99


# --- Drawing stage-0 sets and pool --------------------------------------------------------


def test_item_alias_count():
    row = {
        "question_id": "t",
        "question": "q",
        "answer": {
            "value": "Paris",
            "aliases": ["paris", "Paris (city)", "(disambiguation)", "The Paris", "Lutetia"],
        },
    }
    assert item_alias_count(trivia_item(row)) == 2  # {"paris", "lutetia"}


def test_percentile_matches_numpy_linear():
    assert percentile(list(range(1, 11)), 90) == pytest.approx(9.1)
    assert percentile([5], 90) == 5


def test_draw_stage0_sizes_and_long_list():
    s0 = draw_stage0(rows_mixed(), strategy_rows(6, 6), seed=1, **KW0)
    assert sum(i.source == "trivia" for i in s0.random) == 3
    assert sum(i.gold == "Yes" for i in s0.random) == 1
    assert sum(i.gold == "No" for i in s0.random) == 1
    assert len(s0.long_list) == 2
    assert all(item_alias_count(i) > CUT for i in s0.long_list)
    assert not {i.qid for i in s0.random} & {i.qid for i in s0.long_list}


def test_draw_pool_sizes_balance_and_disjoint_from_stage0():
    s0 = draw_stage0(rows_mixed(), strategy_rows(6, 6), seed=1, **KW0)
    pool = draw_pool(rows_mixed(), strategy_rows(6, 6), s0, seed=1, sizes=SIZES)
    assert sum(i.source == "trivia" for i in pool) == 5
    assert sum(i.gold == "Yes" for i in pool) == 2 and sum(i.gold == "No" for i in pool) == 2
    assert not {i.qid for i in pool} & {i.qid for i in s0.all}


def test_draw_pool_cutoff_excludes_long_lists():
    s0 = draw_stage0(rows_mixed(), strategy_rows(6, 6), seed=1, **KW0)
    kw = dict(seed=1, sizes={**SIZES, "trivia": 15})
    pool = draw_pool(rows_mixed(), strategy_rows(6, 6), s0, max_alias_count=CUT, **kw)
    assert all(item_alias_count(i) <= CUT for i in pool if i.source == "trivia")
    assert not {i.qid for i in pool} & {i.qid for i in s0.all}


def test_stage0_unchanged_when_pool_redrawn():
    # stage 0 is drawn on its own; the pool and the cutoff cannot change it
    args = (rows_mixed(), strategy_rows(6, 6))
    s0 = draw_stage0(*args, seed=1, **KW0)
    draw_pool(*args, s0, seed=1, sizes=SIZES)
    draw_pool(*args, s0, seed=1, sizes=SIZES, max_alias_count=CUT)
    assert draw_stage0(*args, seed=1, **KW0) == s0


def test_no_question_text_twice_across_stage0_and_pool():
    # 10 texts, each under two IDs and with punctuation/case variants: 10 distinct questions
    rows = trivia_rows(10) + [
        {**r, "question_id": r["question_id"] + "b", "question": r["question"].upper() + "!!"}
        for r in trivia_rows(10)
    ]
    rows += long_rows(4, 5)
    s0 = draw_stage0(rows, strategy_rows(6, 6), seed=1, **{**KW0, "sizes": {**EXPL, "trivia": 4}})
    pool = draw_pool(rows, strategy_rows(6, 6), s0, seed=1, sizes={**SIZES, "trivia": 6})
    texts = [normalise(i.question) for i in pool + s0.all]
    assert len(texts) == len(set(texts))  # so fit and eval (split of the pool) never share one


def test_draws_deterministic_and_seed_sensitive():
    args = (trivia_rows(50) + long_rows(8, 5), strategy_rows(10, 10))
    a, b, c = (draw_stage0(*args, seed=s, **KW0) for s in (1, 1, 2))
    assert a == b and a != c
    assert draw_pool(*args, a, seed=1, sizes=SIZES) == draw_pool(*args, b, seed=1, sizes=SIZES)
    assert draw_pool(*args, a, seed=1, sizes=SIZES) != draw_pool(*args, a, seed=2, sizes=SIZES)


def test_draws_too_few_rows():
    with pytest.raises(ValueError, match="strategy"):
        draw_stage0(rows_mixed(), strategy_rows(0, 6), seed=1, **KW0)
    with pytest.raises(ValueError, match="long_list"):
        draw_stage0(trivia_rows(20) + long_rows(1, 5), strategy_rows(6, 6), seed=1, **KW0)
    s0 = draw_stage0(rows_mixed(), strategy_rows(6, 6), seed=1, **KW0)
    with pytest.raises(ValueError, match="strategy"):
        draw_pool(rows_mixed(), strategy_rows(2, 6), s0, seed=1, sizes=SIZES)


# --- Duplicates (CHANGELOG 18 Dec 2026, correction) -----------------------------------------


def _t(qid, question, value, aliases=()):
    return trivia_item(
        {
            "question_id": qid,
            "question": question,
            "answer": {"value": value, "aliases": list(aliases)},
        }
    )


def test_dedupe_same_id_matching_content_kept_once():
    rows = [_t("a", "Capital of France?", "Paris", ["Paris"]), _t("b", "Q?", "X")]
    rows.insert(1, _t("a", "Capital of France?", "Paris", ["Paris"]))
    assert dedupe(rows) == [rows[0], rows[2]]


def test_dedupe_same_id_conflicting_content_dropped():
    rows = [
        _t("qz_4576", "Who did Travolta play?", "Tony (Manero).", ["Tony (Manero)."]),
        _t("qz_4576", "Who did Travolta play?", "Tony", ["Tony", "Tony Manero"]),
        _t("keep", "Other?", "Y"),
    ]
    assert [i.qid for i in dedupe(rows)] == ["trivia-keep"]


def test_dedupe_same_id_different_question_text_dropped():
    rows = [
        _t("bb_956", "Which Xbox add-on?", "Kinect"),
        _t("bb_956", "Name the Xbox add-on", "Kinect"),
    ]
    assert dedupe(rows) == []


def test_dedupe_same_text_two_ids_kept_once():
    rows = [_t("a", "What is the capital of France?", "Paris"),
            _t("b", "what is the capital of France", "Paris")]  # fmt: skip
    assert [i.qid for i in dedupe(rows)] == ["trivia-a"]


def test_dedupe_same_text_two_ids_conflicting_answer_dropped():
    rows = [
        strategy_item({"qid": "s1", "question": "Is it so?", "answer": True, "facts": ["F."]}),
        strategy_item({"qid": "s2", "question": "Is it so?", "answer": False, "facts": ["F."]}),
    ]
    assert dedupe(rows) == []


def test_dedupe_groups_transitively():
    # a and b share an ID; b and c share a text: one group of three, all agreeing
    rows = [_t("x", "Q one?", "A"), _t("x", "Q one?", "A"), _t("y", "q one", "A")]
    assert [i.qid for i in dedupe(rows)] == ["trivia-x"]


def _factors(item):
    return tuple(
        int(x) for x in item.question.removeprefix("What is ").removesuffix("?").split(" × ")
    )


def test_make_arith_no_swapped_pair():
    # with equal digit counts, "a × b" and "b × a" are the same question; 2,000 draws from about
    # 8,000 ordered pairs would almost surely contain a swapped pair without the check
    items = make_arith(2000, seed="swap", digits=(2, 2))
    assert len({tuple(sorted(_factors(i))) for i in items}) == 2000


def test_make_arith_exclude_covers_swapped_pair():
    first = make_arith(2000, seed="x", digits=(2, 2))
    swapped = {f"What is {b} × {a}?" for a, b in map(_factors, first)}
    other = make_arith(500, seed="y", digits=(2, 2), exclude=first)
    assert not swapped & {i.question for i in other}


def test_make_arith_exclude_by_id_and_by_normalised_text():
    first = make_arith(2000, seed="x", digits=(2, 2))
    # same IDs, question text changed: still excluded by ID
    by_id = [replace(i, question=f"Q {k}") for k, i in enumerate(first)]
    # other IDs, question text with case/punctuation variants: still excluded by text
    by_text = [
        replace(i, qid=f"other-{k}", question=i.question.upper() + "!!")
        for k, i in enumerate(first)
    ]
    used = {tuple(sorted(_factors(i))) for i in first}
    for ex in (by_id, by_text):
        other = make_arith(500, seed="y", digits=(2, 2), exclude=ex)
        assert not used & {tuple(sorted(_factors(i))) for i in other}


# --- Stage-1 pool (DESIGN.md 5.1) -------------------------------------------------------------


def stage1_pool(seed=1, s0_arith_seed="s0"):
    args = (rows_mixed(), strategy_rows(6, 6))
    s0 = draw_stage0(*args, seed=1, **KW0)
    s0_arith = make_arith(20, seed=s0_arith_seed)
    sizes = {**SIZES, "arith": 30}
    pool = build_pool(*args, s0, s0_arith, seed=seed, sizes=sizes, max_alias_count=CUT)
    return pool, s0, s0_arith


def test_build_pool_sizes_cutoff_and_arith():
    pool, s0, _ = stage1_pool()
    counts = {s: sum(i.source == s for i in pool) for s in ("trivia", "strategy", "arith")}
    assert counts == {"trivia": 5, "strategy": 4, "arith": 30}
    assert all(item_alias_count(i) <= CUT for i in pool if i.source == "trivia")
    assert not {i.qid for i in pool} & {i.qid for i in s0.all}


def test_build_pool_excludes_stage0_arith_also_swapped():
    pool, _, s0_arith = stage1_pool()
    used = set()
    for i in s0_arith:
        a, b = i.qid.removeprefix("arith-").split("x")
        used |= {f"arith-{a}x{b}", f"arith-{b}x{a}"}
    assert not {i.qid for i in pool if i.source == "arith"} & used


def test_build_pool_deterministic_and_qids_unique():
    a, _, _ = stage1_pool()
    b, _, _ = stage1_pool()
    assert a == b
    assert len({i.qid for i in a}) == len(a)
    assert stage1_pool(seed=2)[0] != a
