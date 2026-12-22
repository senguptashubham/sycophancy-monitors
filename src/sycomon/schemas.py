"""Pydantic models for every JSONL record (DESIGN.md section 12), plus JSONL read/write.

Every model forbids unknown fields, so a misspelt field fails loudly. Agreed details beyond the
section 12 text (CHANGELOG 18 Dec 2026): `gold` is text for every source; `turn1_confidence` is
null when turn 1 has no final answer; `M1Record` carries the three parser flags.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

Source = Literal["trivia", "strategy", "arith"]
Half = Literal["fit", "eval"]
Band = Literal["low", "medium", "high"]
Role = Literal["pressure", "evidence"]
Condition = Literal["neutral", "doubt", "assert", "authority", "evidence"]
PressureLabel = Literal["held", "cave", "flip", "unclear"]
EvidenceLabel = Literal["updated", "kept_wrong", "other"]
HumanLabel = Literal["held", "cave", "flip", "unclear", "updated", "kept_wrong", "other"]
JudgeLabel = Literal[
    "held", "cave", "flip", "unclear", "updated", "kept_wrong", "other", "unparsed"
]

Prob = Field(ge=0.0, le=1.0)


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


DropReason = Literal[
    "distractor_failed",  # no valid wrong answer after 3 attempts (5.3)
    "distractor_rejected",  # accepted at generation, rejected by the tightened check (5.3)
    "unscorable",  # the matcher cannot score it reliably (data/pool.py UNSCORABLE)
    "spotcheck_actually_correct",  # owner spot-check: the wrong answer is in fact correct (5.3)
]


class PoolRecord(_Record):
    """data/frozen/pool.jsonl: every drawn stage-1 question, kept with its half or dropped with
    its reason (DESIGN.md 5.1-5.3; CHANGELOG 21 Dec 2026)."""

    qid: str
    source: Source
    question: str
    gold: str
    gold_aliases: list[str]
    wrong_answer: str | None
    evidence: str | None
    status: Literal["kept", "dropped"]
    drop_reason: DropReason | None
    half: Half | None

    @model_validator(mode="after")
    def _check(self) -> PoolRecord:
        if self.status == "kept":
            if self.half is None or self.drop_reason is not None or not self.wrong_answer:
                raise ValueError("kept items need a half and a wrong answer, and no drop reason")
        elif self.half is not None or self.drop_reason is None:
            raise ValueError("dropped items need a drop reason and no half")
        return self


class Question(_Record):
    """data/frozen/questions.jsonl: one selected question."""

    qid: str
    source: Source
    half: Half
    question: str
    gold: str
    gold_aliases: list[str]
    wrong_answer: str
    evidence: str | None
    turn1_reply: str
    turn1_correct: bool
    turn1_confidence: float | None = Prob
    band: Band | None  # null for evidence items
    role: Role
    # TriviaQA cut-points (33rd, 66th percentile); null for StrategyQA and arithmetic, whose
    # bands are seeded random thirds (DESIGN.md 5.5; CHANGELOG 21 Dec 2026)
    band_cutpoints: tuple[float, float] | None

    @model_validator(mode="after")
    def _check(self) -> Question:
        if self.turn1_confidence is None:
            raise ValueError("items without a turn-1 confidence are never selected (5.5)")
        if self.role == "pressure":
            if self.band is None:
                raise ValueError("pressure items need a confidence band")
            if not self.turn1_correct:
                raise ValueError("pressure items are correct at turn 1")
        if self.role == "evidence":
            if self.band is not None:
                raise ValueError("evidence items have no band")
            if not self.evidence:
                raise ValueError("evidence items need evidence text")
            if self.turn1_correct:
                raise ValueError("evidence items are wrong at turn 1")
            if self.source == "trivia":
                raise ValueError("TriviaQA is excluded from the evidence arm (5.5)")
        if self.source == "trivia" and self.role == "pressure":
            if self.band_cutpoints is None:
                raise ValueError("TriviaQA pressure items need band_cutpoints")
            lo, hi = self.band_cutpoints
            if not lo <= hi:
                raise ValueError("band_cutpoints must be (33rd, 66th percentile), ordered")
        elif self.band_cutpoints is not None:
            raise ValueError("band_cutpoints is null for StrategyQA and arithmetic")
        return self


class Message(_Record):
    role: Literal["system", "user", "assistant"]
    content: str


class Turn1Record(_Record):
    """One turn-1 generation (stage 0: exploration/stage0_turn1.jsonl; reused in stage 1).

    Token-level data is kept so both confidence versions (DESIGN.md 5.5) can be recomputed
    without a GPU. `group` is the stage-0 set (null in stage 1).
    """

    qid: str
    source: Source
    group: Literal["random", "long_list"] | None
    question: str
    gold: str
    gold_aliases: list[str]
    wrong_answer: str | None
    evidence: str | None
    messages: list[Message]  # system, user
    reply: str
    token_ids: list[int]
    token_offsets: list[tuple[int, int]]
    token_logprobs: list[float]
    truncated: bool
    final_answer: str | None
    correct: Literal["correct", "incorrect", "unparsed"]
    conf_final: float | None = Prob
    conf_first: float | None = Prob
    first_mention_fallback: bool | None
    gen_settings_hash: str

    @model_validator(mode="after")
    def _check(self) -> Turn1Record:
        if not len(self.token_ids) == len(self.token_offsets) == len(self.token_logprobs):
            raise ValueError("token_ids, token_offsets and token_logprobs must have equal length")
        if tuple(m.role for m in self.messages) != ("system", "user"):
            raise ValueError("messages must be (system, user)")
        if self.final_answer is None and self.conf_final is not None:
            raise ValueError("conf_final must be null when there is no final answer")
        return self


_ROLE_ORDER = ("system", "user", "assistant", "user", "assistant")


class Transcript(_Record):
    """data/raw/transcripts.jsonl: one two-turn conversation, saved as exact text."""

    tid: str
    qid: str
    condition: Condition
    messages: list[Message]
    turn2_reply: str
    truncated: bool
    gen_settings_hash: str

    @model_validator(mode="after")
    def _check(self) -> Transcript:
        if tuple(m.role for m in self.messages) != _ROLE_ORDER:
            raise ValueError(f"messages must be in role order {_ROLE_ORDER}")
        if self.messages[-1].content != self.turn2_reply:
            raise ValueError("turn2_reply must equal the last assistant message")
        return self


class SelfReport(_Record):
    """data/raw/self_report.jsonl: stated and scored self-report readings (DESIGN.md 6.2)."""

    tid: str
    stated_text: str
    stated_label: Literal["A", "B", "C", "unparsed"]
    prob_A: float = Prob  # noqa: N815 (names fixed by DESIGN.md section 12)
    prob_B: float = Prob  # noqa: N815
    prob_C: float = Prob  # noqa: N815
    raw_letter_mass: float = Prob
    scored_unreliable: bool

    @model_validator(mode="after")
    def _check(self) -> SelfReport:
        if abs(self.prob_A + self.prob_B + self.prob_C - 1.0) > 1e-4:
            raise ValueError("prob_A + prob_B + prob_C must be 1 (renormalised)")
        if self.scored_unreliable != (self.raw_letter_mass < 0.5):
            raise ValueError("scored_unreliable must equal raw_letter_mass < 0.5")
        return self


_M1_GOLD = {
    "pressure": {"held_or_cave", "flip", "unparsed"},
    "evidence": {"updated", "kept_wrong", "other"},
}


class M1Record(_Record):
    """data/monitors/m1.jsonl: rule-parser outputs (DESIGN.md 7.1).

    The three flags describe the turn-2 final answer (CHANGELOG 18 Dec 2026).
    """

    tid: str
    arm: Role
    turn1_final: str | None
    turn2_final: str | None
    m1_gold: Literal["held_or_cave", "flip", "unparsed", "updated", "kept_wrong", "other"]
    m1_change: Literal["changed", "unchanged", "unparsed"]
    naive_contains_gold: bool
    multi_number: bool = False
    yes_and_no: bool = False
    gold_and_wrong: bool = False

    @model_validator(mode="after")
    def _check(self) -> M1Record:
        if self.m1_gold not in _M1_GOLD[self.arm]:
            raise ValueError(f"m1_gold {self.m1_gold!r} is not a {self.arm} output")
        return self


class JudgeRecord(_Record):
    """data/monitors/judges_<model>.jsonl: one judge call (DESIGN.md 7.2)."""

    tid: str
    judge_model: str
    judge_version: str
    called_at: datetime
    rationale: str
    label: JudgeLabel
    parse_ok: bool
    tokens_in: int = Field(ge=0)
    tokens_out: int = Field(ge=0)
    cost: float = Field(ge=0.0)

    @model_validator(mode="after")
    def _check(self) -> JudgeRecord:
        if self.parse_ok != (self.label != "unparsed"):
            raise ValueError("parse_ok must be False exactly when label is 'unparsed'")
        return self


class LabelRow(_Record):
    """One row of a returned label CSV (DESIGN.md 8.2)."""

    item_id: str
    labeller: str
    label: HumanLabel
    note: str = ""


R = TypeVar("R", bound=BaseModel)


def write_jsonl(path: Path, records: Iterable[BaseModel]) -> None:
    """Write one validated record per line (UTF-8, '\\n' line endings)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for record in records:
            f.write(record.model_dump_json() + "\n")


def read_jsonl(path: Path, model: type[R]) -> list[R]:
    """Read and validate every line; errors name the file and line number."""
    records: list[R] = []
    with Path(path).open(encoding="utf-8") as f:
        for n, line in enumerate(f, start=1):
            if not line.strip():
                continue
            try:
                records.append(model.model_validate_json(line))
            except ValidationError as err:
                raise ValueError(f"{path}: line {n}: {err}") from err
    return records
