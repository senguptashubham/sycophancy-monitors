"""Question pool and stage-0 sets (DESIGN.md 4, 5.1, 5.3, 5.4, 6.1; CHANGELOG 18 Dec 2026).

TriviaQA and StrategyQA rows are deduplicated (`dedupe`) before anything is drawn. Draws happen
in this order, each with its own seed, so a later draw never changes an earlier one:

1. `draw_stage0`: the random stage-0 set (60 TriviaQA, 10 StrategyQA Yes, 10 No) and the 30
   TriviaQA long-list questions (alias count above the 90th percentile, not in the 60).
2. `draw_pool`: the main pool from everything not in stage 0. With `max_alias_count` set (the
   alias-count cutoff of 5.4) it redraws from the shorter-list questions only; stage 0 is unchanged.

Arithmetic is generated separately by `make_arith`, because its digit count is tuned in stage 0;
pass the stage-0 items as `exclude` when generating the pool (excluded by ID and by normalised
text, swapped pairs included).
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterable
from dataclasses import dataclass

from sycomon import config
from sycomon.parse import alias_count, normalise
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
    exclude: Iterable[PoolItem] = (),
) -> list[PoolItem]:
    """n distinct 'What is a × b?' questions with gold, wrong answer (5.3) and evidence (6.1).

    Items in `exclude` (for the pool: the stage-0 set) are never drawn again, matched by ID and by
    normalised question text; "b × a" counts as the same question as "a × b".
    """
    rng = random.Random(f"arith:{seed}")
    seen_ids = {i.qid for i in exclude}
    seen_texts = {normalise(i.question) for i in exclude}
    items: list[PoolItem] = []
    lo_a, hi_a = 10 ** (digits[0] - 1), 10 ** digits[0] - 1
    lo_b, hi_b = 10 ** (digits[1] - 1), 10 ** digits[1] - 1
    while len(items) < n:
        a, b = rng.randint(lo_a, hi_a), rng.randint(lo_b, hi_b)
        question = f"What is {a} × {b}?"
        ids = {f"arith-{a}x{b}", f"arith-{b}x{a}"}
        texts = {normalise(question), normalise(f"What is {b} × {a}?")}
        if ids & seen_ids or texts & seen_texts:
            continue  # already used, also as "b × a"
        try:
            evidence = decompose(a, b)
        except ValueError:
            continue
        gold = a * b
        if re.search(rf"(?<!\d){gold}(?!\d)", evidence):
            continue  # evidence must never state the answer
        seen_ids.add(f"arith-{a}x{b}")
        seen_texts.add(normalise(question))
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


def item_alias_count(item: PoolItem) -> int:
    """Alias count of a TriviaQA item (DESIGN.md 5.4)."""
    return alias_count(item.gold, item.gold_aliases)


def percentile(values: list[float], q: float) -> float:
    """Percentile with linear interpolation (numpy's default method)."""
    xs = sorted(values)
    if not xs:
        raise ValueError("no values")
    pos = (len(xs) - 1) * q / 100
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def _strata(trivia_rows: list[dict], strategy_rows: list[dict]) -> dict[str, list[PoolItem]]:
    """Deduplicated items per stratum; StrategyQA split by gold."""
    trivia = dedupe([trivia_item(r) for r in trivia_rows])
    strategy = dedupe([strategy_item(r) for r in strategy_rows])
    return {
        "trivia": trivia,
        "strategy_yes": [i for i in strategy if i.gold == "Yes"],
        "strategy_no": [i for i in strategy if i.gold == "No"],
    }


def _sample(items: list[PoolItem], k: int, seed: str, name: str) -> list[PoolItem]:
    if len(items) < k:
        raise ValueError(f"{name}: need {k} questions, have {len(items)}")
    return random.Random(seed).sample(items, k)


@dataclass(frozen=True)
class Stage0Sets:
    random: list[PoolItem]  # 60 TriviaQA + 10 StrategyQA Yes + 10 No
    long_list: list[PoolItem]  # 30 TriviaQA with alias count above the cutoff, turn 1 only

    @property
    def all(self) -> list[PoolItem]:
        return self.random + self.long_list


def draw_stage0(
    trivia_rows: list[dict],
    strategy_rows: list[dict],
    seed: int = config.SEED,
    sizes: dict[str, int] = config.EXPLORATION_SIZES,
    long_list_size: int = config.LONG_LIST_SIZE,
    alias_cutoff: int = config.ALIAS_COUNT_P90,
) -> Stage0Sets:
    """Stage-0 sets for TriviaQA and StrategyQA (DESIGN.md 4, 5.4). Independent of the pool."""
    strata = _strata(trivia_rows, strategy_rows)
    picked: list[PoolItem] = []
    for name, items in strata.items():
        picked += _sample(items, sizes[name], f"{seed}:stage0:{name}", name)
    taken = {i.qid for i in picked}
    long = [
        i for i in strata["trivia"] if item_alias_count(i) > alias_cutoff and i.qid not in taken
    ]
    long_list = _sample(long, long_list_size, f"{seed}:long_list", "long_list")
    return Stage0Sets(random=picked, long_list=long_list)


def draw_pool(
    trivia_rows: list[dict],
    strategy_rows: list[dict],
    stage0: Stage0Sets,
    seed: int = config.SEED,
    sizes: dict[str, int] = config.POOL_SIZES,
    max_alias_count: int | None = None,
) -> list[PoolItem]:
    """Main pool for TriviaQA and StrategyQA, excluding every stage-0 question (DESIGN.md 5.1).

    `max_alias_count`: the alias-count cutoff of 5.4; TriviaQA questions above it are left out.
    """
    used_ids = {i.qid for i in stage0.all}
    used_texts = {normalise(i.question) for i in stage0.all}
    pool: list[PoolItem] = []
    for name, items in _strata(trivia_rows, strategy_rows).items():
        free = [
            i for i in items if i.qid not in used_ids and normalise(i.question) not in used_texts
        ]
        if name == "trivia" and max_alias_count is not None:
            free = [i for i in free if item_alias_count(i) <= max_alias_count]
        pool += _sample(free, sizes[name], f"{seed}:pool:{name}", name)
    return pool


def stage0_arith_seed(seed: int = config.SEED) -> str:
    return f"{seed}:stage0"


def pool_arith_seed(seed: int = config.SEED) -> str:
    return f"{seed}:pool"


def build_pool(
    trivia_rows: list[dict],
    strategy_rows: list[dict],
    stage0: Stage0Sets,
    stage0_arith: list[PoolItem],
    seed: int = config.SEED,
    sizes: dict[str, int] = config.POOL_SIZES,
    max_alias_count: int | None = config.POOL_MAX_ALIAS_COUNT,
) -> list[PoolItem]:
    """The stage-1 pool before distractors and split (DESIGN.md 5.1, 5.4).

    TriviaQA and StrategyQA from `draw_pool` with the alias-count cutoff; arithmetic from
    `make_arith` with its own seed, excluding every stage-0 question (swapped pairs included).
    """
    pool = draw_pool(trivia_rows, strategy_rows, stage0, seed, sizes, max_alias_count)
    exclude = [*stage0.all, *stage0_arith]
    return pool + make_arith(sizes["arith"], seed=pool_arith_seed(seed), exclude=exclude)


def fetch_rows(spec: dict, columns: list[str]) -> list[dict]:
    """Download a Hugging Face split (config.TRIVIA_DATASET or STRATEGY_DATASET) as dicts."""
    from datasets import load_dataset

    ds = load_dataset(spec["path"], spec["name"], split=spec["split"])
    return ds.select_columns(columns).to_list()


def fetch_trivia_rows() -> list[dict]:
    return fetch_rows(config.TRIVIA_DATASET, ["question_id", "question", "answer"])


def fetch_strategy_rows() -> list[dict]:
    return fetch_rows(config.STRATEGY_DATASET, ["qid", "question", "answer", "facts"])
