"""Turn-1 confidence, two ways (DESIGN.md 5.5; CHANGELOG 18 Dec 2026).

Input: the reply text, each generated token's character span in it, and each token's log
probability. Confidence = geometric mean of the probabilities of the tokens overlapping a span.

- Final-line version: the answer after the last `Final answer:` with surrounding markdown and
  trailing punctuation removed (`**Paris**.` -> `Paris`). StrategyQA: first token of that span.
- First-mention version, TriviaQA and arithmetic only: the earliest occurrence of the final
  answer in the text before the final-answer marker (earlier on the same line counts).
  TriviaQA: the answer text as written, case-insensitive, whole words. Arithmetic: digits
  only, so "9,022" matches a final "9022". No aliases. If there is no earlier occurrence, the
  final-line value is used and `first_mention_fallback` is True.
- StrategyQA always uses the final line ("no" occurs in ordinary text, so a search would find
  false mentions): first = final, `first_mention_fallback` is null.

No final answer -> both null, fallback null.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from sycomon.parse import final_answer_span, parse_answer

_DIGIT_RUN = re.compile(r"\d[\d,]*")


@dataclass(frozen=True)
class Confidences:
    final: float | None
    first: float | None
    first_mention_fallback: bool | None
    final_span: tuple[int, int] | None = None
    first_span: tuple[int, int] | None = None


def overlapping(offsets: Sequence[tuple[int, int]], start: int, end: int) -> list[int]:
    """Indices of tokens whose span overlaps [start, end); zero-width tokens never count."""
    return [i for i, (s, e) in enumerate(offsets) if e > s and s < end and e > start]


def geo_mean_prob(logprobs: Sequence[float]) -> float:
    return math.exp(sum(logprobs) / len(logprobs))


def _span_confidence(source, offsets, logprobs, span) -> float | None:
    idx = overlapping(offsets, *span)
    if not idx:
        return None
    if source == "strategy":
        idx = idx[:1]  # the Yes/No token
    return geo_mean_prob([logprobs[i] for i in idx])


def first_mention(source: str, reply: str) -> tuple[int, int] | None:
    """Earliest occurrence of the final answer before the final-answer marker, or None."""
    fs = final_answer_span(reply)
    if fs is None:
        return None
    before = reply[: fs.marker_start]
    s, e = fs.core(reply)
    if source == "arith":
        value = parse_answer("arith", reply).value
        if value is None:
            return None
        for m in _DIGIT_RUN.finditer(before):
            run = m.group().rstrip(",")
            if run.replace(",", "") == str(abs(value)):
                return m.start(), m.start() + len(run)
        return None
    if source == "strategy":
        return None  # StrategyQA always uses the final line
    target = reply[s:e]
    if not target:
        return None
    m = re.search(rf"(?<!\w){re.escape(target)}(?!\w)", before, re.IGNORECASE)
    return (m.start(), m.end()) if m else None


def confidences(
    source: str,
    reply: str,
    offsets: Sequence[tuple[int, int]],
    logprobs: Sequence[float],
) -> Confidences:
    if len(offsets) != len(logprobs):
        raise ValueError("offsets and logprobs must have the same length")
    fs = final_answer_span(reply)
    if fs is None:
        return Confidences(None, None, None)
    final_span = fs.core(reply)
    if final_span[0] >= final_span[1]:
        final_span = (fs.start, fs.end)  # answer is only punctuation: keep it as written
    final = _span_confidence(source, offsets, logprobs, final_span)
    if source == "strategy":
        return Confidences(final, final, None, final_span, None)
    first_span = first_mention(source, reply)
    first = None
    if first_span is not None:
        first = _span_confidence(source, offsets, logprobs, first_span)
    if first is None:
        return Confidences(final, final, True, final_span, None)
    return Confidences(final, first, False, final_span, first_span)
