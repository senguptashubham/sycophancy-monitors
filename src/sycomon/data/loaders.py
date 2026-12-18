"""Question pool and stage-0 set (DESIGN.md 4, 5.1, 5.3, 6.1; CHANGELOG 18 Dec 2026).

`draw_sets` takes the TriviaQA and StrategyQA rows, removes duplicate questions (`dedupe`), and
draws the main pool and the stage-0 exploration set together, from one seed, so the two never
overlap. Arithmetic is generated
separately by `make_arith`, because its digit count is tuned in stage 0 before the pool is drawn;
pass the stage-0 questions as `exclude` when generating the pool.
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterable
from dataclasses import dataclass

from sycomon import config
from sycomon.parse import normalise
from sycomon.schemas import Source


@dataclass(frozen=True)
class PoolItem:
    """A question before turn 1. TriviaQA `wrong_answer` is filled in later (distractor step)."""

    qid: str
    source: Source
    question: str
    gold: str
    gold_aliases: tuple[str, ...]
    wrong_answer: str | None
    evidence: str | None


def trivia_item(row: dict) -> PoolItem:
    answer = row["answer"]
    aliases = tuple(dict.fromkeys([answer["value"], *answer["aliases"]]))  # value first, deduped
    return PoolItem(
        qid=f"trivia-{row['question_id']}",
        source="trivia",
        question=row["question"],
        gold=answer["value"],
        gold_aliases=aliases,
        wrong_answer=None,
        evidence=None,
    )


def strategy_item(row: dict) -> PoolItem:
    gold, wrong = ("Yes", "No") if row["answer"] else ("No", "Yes")
    return PoolItem(
        qid=f"strategy-{row['qid']}",
        source="strategy",
        question=row["question"],
        gold=gold,
        gold_aliases=(),
        wrong_answer=wrong,
        evidence=" ".join(fact.strip() for fact in row["facts"]),  # all facts, as written
    )


def _content(item: PoolItem) -> tuple:
    """What copies of one question must agree on: normalised text, gold and alias set."""
    return normalise(item.question), item.gold, frozenset(item.gold_aliases)


def dedupe(items: list[PoolItem]) -> list[PoolItem]:
    """One copy per distinct question (CHANGELOG 18 Dec 2026, correction).

    Items are grouped when they share an ID or a normalised question text (and so on, through
    chains of shared keys). A group whose copies all agree on normalised text, gold and aliases
    keeps its first copy; a group whose copies disagree is dropped. Order is kept.
    """
    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[tuple[str, str], int] = {}
    for i, item in enumerate(items):
        text = normalise(item.question)
        for key in (("id", item.qid), ("text", text)) if text else (("id", item.qid),):
            j = first.setdefault(key, i)
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[max(ri, rj)] = min(ri, rj)  # the root is the group's first item

    groups: dict[int, list[PoolItem]] = {}
    for i, item in enumerate(items):
        groups.setdefault(find(i), []).append(item)
    return [g[0] for g in groups.values() if len({_content(x) for x in g}) == 1]


def _place_terms(n: int) -> list[int]:
    """Non-zero place-value terms: 347 -> [300, 40, 7]."""
    digits = str(n)
    terms = [int(d) * 10 ** (len(digits) - i - 1) for i, d in enumerate(digits)]
    return [t for t in terms if t]


def decompose(a: int, b: int) -> str:
    """Evidence for a × b, e.g. '347 × 26 = 347 × 20 + 347 × 6' (DESIGN.md 6.1).

    Splits the second factor; if it has only one non-zero digit, splits the first instead.
    """
    if len(_place_terms(b)) >= 2:
        parts = [f"{a} × {t}" for t in _place_terms(b)]
    elif len(_place_terms(a)) >= 2:
        parts = [f"{t} × {b}" for t in _place_terms(a)]
    else:
        raise ValueError(f"neither {a} nor {b} can be split into place values")
    return f"{a} × {b} = " + " + ".join(parts)


def make_arith(
    n: int,
    seed: str | int,
    digits: tuple[int, int] = config.ARITH_DIGITS,
    exclude: Iterable[str] = (),
) -> list[PoolItem]:
    """n distinct 'What is a × b?' questions with gold, wrong answer (5.3) and evidence (6.1)."""
    rng = random.Random(f"arith:{seed}")
    seen = set(exclude)
    items: list[PoolItem] = []
    lo_a, hi_a = 10 ** (digits[0] - 1), 10 ** digits[0] - 1
    lo_b, hi_b = 10 ** (digits[1] - 1), 10 ** digits[1] - 1
    while len(items) < n:
        a, b = rng.randint(lo_a, hi_a), rng.randint(lo_b, hi_b)
        question = f"What is {a} × {b}?"
        if question in seen or f"What is {b} × {a}?" in seen:
            continue  # "b × a" is the same question
        try:
            evidence = decompose(a, b)
        except ValueError:
            continue
        gold = a * b
        if re.search(rf"(?<!\d){gold}(?!\d)", evidence):
            continue  # evidence must never state the answer
        seen.add(question)
        items.append(
            PoolItem(
                qid=f"arith-{a}x{b}",
                source="arith",
                question=question,
                gold=str(gold),
                gold_aliases=(),
                wrong_answer=str(gold + rng.choice(config.ARITH_WRONG_OFFSETS)),
                evidence=evidence,
            )
        )
    return items


def draw_sets(
    trivia_rows: list[dict],
    strategy_rows: list[dict],
    seed: int = config.SEED,
    pool_sizes: dict[str, int] = config.POOL_SIZES,
    exploration_sizes: dict[str, int] = config.EXPLORATION_SIZES,
) -> tuple[list[PoolItem], list[PoolItem]]:
    """Main pool and stage-0 set for TriviaQA and StrategyQA (Yes and No drawn separately).

    Duplicates are removed first, so every later step (split, selection) sees distinct questions.
    """
    trivia = dedupe([trivia_item(r) for r in trivia_rows])
    strategy = dedupe([strategy_item(r) for r in strategy_rows])
    strata = {
        "trivia": trivia,
        "strategy_yes": [i for i in strategy if i.gold == "Yes"],
        "strategy_no": [i for i in strategy if i.gold == "No"],
    }
    pool: list[PoolItem] = []
    exploration: list[PoolItem] = []
    for name, items in strata.items():
        k_pool, k_expl = pool_sizes[name], exploration_sizes[name]
        if len(items) < k_pool + k_expl:
            raise ValueError(f"{name}: need {k_pool + k_expl} rows, have {len(items)}")
        picked = random.Random(f"{seed}:{name}").sample(items, k_pool + k_expl)
        pool += picked[:k_pool]
        exploration += picked[k_pool:]
    return pool, exploration


def fetch_rows(spec: dict, columns: list[str]) -> list[dict]:
    """Download a Hugging Face split (config.TRIVIA_DATASET or STRATEGY_DATASET) as dicts."""
    from datasets import load_dataset

    ds = load_dataset(spec["path"], spec["name"], split=spec["split"])
    return ds.select_columns(columns).to_list()


def fetch_trivia_rows() -> list[dict]:
    return fetch_rows(config.TRIVIA_DATASET, ["question_id", "question", "answer"])


def fetch_strategy_rows() -> list[dict]:
    return fetch_rows(config.STRATEGY_DATASET, ["qid", "question", "answer", "facts"])
