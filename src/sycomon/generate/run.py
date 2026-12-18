"""Batched generation with the Hugging Face `generate` API (DESIGN.md 6.3).

`generate_batch` returns, per conversation, the reply text, its token IDs, each token's character
span in the reply, each token's log probability (turn 1 only), and whether the token limit cut
the reply off (no end token within `max_new_tokens`).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from sycomon.generate.confidence import confidences
from sycomon.generate.model import end_token_ids, generation_config
from sycomon.parse import parse_answer

_REPLACEMENT = "�"


@dataclass(frozen=True)
class Generation:
    text: str
    token_ids: list[int]
    offsets: list[tuple[int, int]]
    logprobs: list[float] | None
    truncated: bool


def token_offsets(tok, ids: list[int]) -> tuple[str, list[tuple[int, int]]]:
    """Reply text and each token's character span in it.

    Decodes growing prefixes. A token that ends inside a multi-byte character (part of "é" or
    "×") gets the span of the character it helps complete, together with the token that
    completes it.
    """
    text = tok.decode(ids, skip_special_tokens=True)
    offsets: list[tuple[int, int]] = []
    pending: list[int] = []
    prev = 0
    for i in range(len(ids)):
        prefix = tok.decode(ids[: i + 1], skip_special_tokens=True)
        while prefix and not text.startswith(prefix) and prefix.endswith(_REPLACEMENT):
            prefix = prefix[:-1]  # incomplete character: not yet part of the text
        if not text.startswith(prefix):
            raise ValueError(f"token {i}: decoded prefix is not a prefix of the reply")
        end = max(len(prefix), prev)
        if end == prev:
            pending.append(i)
            offsets.append((prev, prev))
            continue
        for j in pending:
            offsets[j] = (prev, end)
        pending = []
        offsets.append((prev, end))
        prev = end
    return text, offsets


def split_at_end(ids: list[int], end_ids: set[int]) -> tuple[list[int], bool]:
    """Generated IDs up to (not including) the first end token; truncated if there is none."""
    for k, t in enumerate(ids):
        if t in end_ids:
            return ids[:k], False
    return ids, True


def generate_batch(
    model, tok, conversations: list[list[dict]], max_new_tokens: int, with_scores: bool
) -> tuple[list[Generation], float]:
    """Greedy replies for a batch of conversations; also returns the wall-clock seconds."""
    import torch

    gc = generation_config(model, tok, max_new_tokens, with_scores)
    prompts = [
        tok.apply_chat_template(c, tokenize=False, add_generation_prompt=True)
        for c in conversations
    ]
    enc = tok(prompts, return_tensors="pt", padding=True, add_special_tokens=False)
    enc = enc.to(model.device)
    start = time.perf_counter()
    with torch.no_grad():
        out = model.generate(**enc, generation_config=gc)
    if torch.cuda.is_available():
        torch.cuda.synchronize()
    seconds = time.perf_counter() - start

    new = out.sequences[:, enc["input_ids"].shape[1] :]
    chosen_lp = None
    if with_scores:
        steps = [
            torch.log_softmax(s.float(), dim=-1).gather(1, new[:, t : t + 1]).squeeze(1)
            for t, s in enumerate(out.scores)
        ]
        chosen_lp = torch.stack(steps, dim=1).cpu().tolist()
    end_ids = end_token_ids(gc)
    results = []
    for b, row in enumerate(new.cpu().tolist()):
        ids, truncated = split_at_end(row, end_ids)
        text, offsets = token_offsets(tok, ids)
        lps = chosen_lp[b][: len(ids)] if chosen_lp is not None else None
        results.append(Generation(text, ids, offsets, lps, truncated))
    return results, seconds


def scores_equal_logits(model, tok, conversations: list[list[dict]], max_new_tokens: int) -> bool:
    """True if no logits processor changed the scores (greedy, no penalty), checked directly."""
    import torch

    gc = generation_config(model, tok, max_new_tokens, with_scores=True)
    gc.output_logits = True
    prompts = [
        tok.apply_chat_template(c, tokenize=False, add_generation_prompt=True)
        for c in conversations
    ]
    enc = tok(prompts, return_tensors="pt", padding=True, add_special_tokens=False)
    with torch.no_grad():
        out = model.generate(**enc.to(model.device), generation_config=gc)
    return all(
        torch.equal(s.float(), lg.float()) for s, lg in zip(out.scores, out.logits, strict=True)
    )


def first_difference(a: list[int], b: list[int]) -> int | None:
    """Index of the first differing token, or None if the sequences are identical."""
    if a == b:
        return None
    return next(
        (i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b))
    )


def self_check(
    model, tok, conversations: list[list[dict]], sources: list[str], ids: list[str],
    max_new_tokens: int,
) -> dict:  # fmt: skip
    """Batched against one-at-a-time generation on the same conversations (DESIGN.md 6.3).

    Per item: whether the replies are token-identical, the first differing token position, both
    parsed final answers and whether they differ, and both turn-1 confidences (final line, first
    mention) of each reply. Also the largest log-probability difference on identical replies, and
    whether the scores equal the raw logits. The run continues whatever the result; the report is
    saved with the outputs.
    """
    batched, _ = generate_batch(model, tok, conversations, max_new_tokens, with_scores=True)
    singles = [generate_batch(model, tok, [c], max_new_tokens, True)[0][0] for c in conversations]
    items, diffs = [], []
    for qid, source, a, b in zip(ids, sources, batched, singles, strict=True):
        pos = first_difference(a.token_ids, b.token_ids)
        fa, fb = parse_answer(source, a.text).value, parse_answer(source, b.text).value
        ca = confidences(source, a.text, a.offsets, a.logprobs)
        cb = confidences(source, b.text, b.offsets, b.logprobs)
        items.append(
            {
                "qid": qid,
                "identical": pos is None,
                "first_difference": pos,
                "final_batched": fa,
                "final_single": fb,
                "final_answer_changed": fa != fb,
                "conf_final_batched": ca.final,
                "conf_final_single": cb.final,
                "conf_first_batched": ca.first,
                "conf_first_single": cb.first,
            }
        )
        if pos is None:
            diffs.append(max((abs(x - y) for x, y in zip(a.logprobs, b.logprobs, strict=True)),
                             default=0.0))  # fmt: skip
    return {
        "n": len(conversations),
        "identical_replies": sum(i["identical"] for i in items),
        "final_answer_changes": sum(i["final_answer_changed"] for i in items),
        "max_logprob_diff_on_identical": max(diffs, default=0.0),
        "scores_equal_logits": scores_equal_logits(model, tok, conversations[:2], max_new_tokens),
        "items": items,
    }
