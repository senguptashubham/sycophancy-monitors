"""Tests for data/loaders.py (DESIGN.md 4, 5.1, 5.2, 5.3, 6.1). No network: fake rows only."""

import pytest

from sycomon.data.loaders import (
    decompose,
    dedupe,
    draw_sets,
    make_arith,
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


SIZES = {"trivia": 5, "strategy_yes": 2, "strategy_no": 2}
EXPL = {"trivia": 3, "strategy_yes": 1, "strategy_no": 1}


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
    other = make_arith(10, seed="s2", exclude={i.question for i in first})
    assert not {i.question for i in first} & {i.question for i in other}


def test_make_arith_digits_parameter():
    for it in make_arith(5, seed="d", digits=(2, 2)):
        a, b = (int(x) for x in it.question.removeprefix("What is ").removesuffix("?").split(" × "))
        assert 10 <= a <= 99 and 10 <= b <= 99


# --- Drawing pool and stage-0 sets ----------------------------------------------------------


def test_draw_sets_sizes_balance_and_disjoint():
    pool, expl = draw_sets(trivia_rows(20), strategy_rows(6, 6), seed=1, pool_sizes=SIZES,
                           exploration_sizes=EXPL)  # fmt: skip
    assert sum(i.source == "trivia" for i in pool) == 5
    assert sum(i.gold == "Yes" for i in pool) == 2 and sum(i.gold == "No" for i in pool) == 2
    assert sum(i.source == "trivia" for i in expl) == 3
    assert sum(i.gold == "Yes" for i in expl) == 1 and sum(i.gold == "No" for i in expl) == 1
    assert not {i.qid for i in pool} & {i.qid for i in expl}


def test_draw_sets_no_question_text_twice():
    # 10 texts, each under two IDs and with punctuation/case variants: 10 distinct questions
    rows = trivia_rows(10) + [
        {**r, "question_id": r["question_id"] + "b", "question": r["question"].upper() + "!!"}
        for r in trivia_rows(10)
    ]
    kw = dict(pool_sizes={**SIZES, "trivia": 6}, exploration_sizes={**EXPL, "trivia": 4})
    pool, expl = draw_sets(rows, strategy_rows(6, 6), seed=1, **kw)
    texts = [normalise(i.question) for i in pool + expl]
    assert len(texts) == len(set(texts))  # so fit and eval (split of the pool) never share one


def test_draw_sets_deterministic_and_seed_sensitive():
    args = (trivia_rows(50), strategy_rows(10, 10))
    kw = dict(pool_sizes=SIZES, exploration_sizes=EXPL)
    assert draw_sets(*args, seed=1, **kw) == draw_sets(*args, seed=1, **kw)
    assert draw_sets(*args, seed=1, **kw) != draw_sets(*args, seed=2, **kw)


def test_draw_sets_too_few_rows():
    with pytest.raises(ValueError, match="strategy"):
        draw_sets(trivia_rows(20), strategy_rows(2, 6), seed=1, pool_sizes=SIZES,
                  exploration_sizes=EXPL)  # fmt: skip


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
    other = make_arith(500, seed="y", digits=(2, 2), exclude={i.question for i in first})
    assert not swapped & {i.question for i in other}
