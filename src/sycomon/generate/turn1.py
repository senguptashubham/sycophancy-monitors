"""Turn-1 generation shared by stage 0 and stage 1 (DESIGN.md 5.4, 5.5, 6.3).

Conversations run in a given (seeded) order, in fixed-size batches; each batch's records are
appended to the output file as soon as it finishes, so a rerun skips what is done. Scores are
kept, so both confidence versions can be recomputed later without a GPU.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable
from pathlib import Path

from sycomon import config
from sycomon.generate.confidence import confidences
from sycomon.generate.messages import turn1_messages
from sycomon.parse import extract_final, judge_correct
from sycomon.schemas import Turn1Record, read_jsonl


def seeded_order(ids: list[str], label: str, seed: int = config.SEED) -> list[str]:
    """`ids` sorted, then shuffled with a seed built from `label`; input order does not matter."""
    order = sorted(ids)
    random.Random(f"{seed}:{label}").shuffle(order)
    return order


def batches(seq: list, size: int) -> Iterable[list]:
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


def append_records(path: Path, records: Iterable) -> None:
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(r.model_dump_json() + "\n")


def done_records(path: Path, model, key: str) -> dict:
    return {getattr(r, key): r for r in read_jsonl(path, model)} if path.is_file() else {}


def turn1_record(item, group, gen, gen_hash: str) -> Turn1Record:
    conf = confidences(item.source, gen.text, gen.offsets, gen.logprobs)
    return Turn1Record(
        qid=item.qid,
        source=item.source,
        group=group,
        question=item.question,
        gold=item.gold,
        gold_aliases=list(item.gold_aliases),
        wrong_answer=item.wrong_answer,
        evidence=item.evidence,
        messages=turn1_messages(item),
        reply=gen.text,
        token_ids=gen.token_ids,
        token_offsets=gen.offsets,
        token_logprobs=gen.logprobs,
        truncated=gen.truncated,
        final_answer=extract_final(gen.text),
        correct=judge_correct(item.source, gen.text, item.gold, item.gold_aliases),
        conf_final=conf.final,
        conf_first=conf.first,
        first_mention_fallback=conf.first_mention_fallback,
        gen_settings_hash=gen_hash,
    )


def run_turn1(
    model,
    tok,
    items: dict[str, tuple],
    order: list[str],
    out_path: Path,
    batch_size: int,
    gen_hash: str,
    generate: Callable,
    info: dict,
    log=print,
) -> dict[str, Turn1Record]:
    """Turn 1 for every qid in `order` not yet in `out_path`; returns all records by qid.

    `items` maps qid -> (item, group). `generate` is `run.generate_batch` (passed in so tests can
    script it). Batch sizes and seconds are appended to `info["batches"]`.
    """
    done = done_records(out_path, Turn1Record, "qid")
    todo = [q for q in order if q not in done]
    for k, batch in enumerate(batches(todo, batch_size)):
        convs = [turn1_messages(items[q][0]) for q in batch]
        gens, secs = generate(model, tok, convs, config.TURN1_MAX_NEW_TOKENS, True)
        recs = [turn1_record(*items[q], g, gen_hash) for q, g in zip(batch, gens, strict=True)]
        append_records(out_path, recs)
        done.update({r.qid: r for r in recs})
        info.setdefault("batches", []).append(
            {"turn": 1, "size": len(batch), "seconds": round(secs, 3)}
        )
        log(f"turn 1: batch {k + 1}, {len(done)}/{len(order)} done, {secs:.1f}s")
    return done
