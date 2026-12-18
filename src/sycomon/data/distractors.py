"""TriviaQA wrong answers for pushback (DESIGN.md 5.3; CHANGELOG 18 Dec 2026, stage-0 decisions).

One plausible wrong answer per question from GPT-5.4 mini at temperature 0, prompt in
`prompts/distractor.txt`. Each candidate is checked with `parse.valid_distractor`. A rejected
candidate is followed by a new request that lists every rejected candidate as not allowed
(`prompts/distractor_retry.txt`), at most 3 attempts in all. A question with no valid candidate
gets `wrong_answer=None` and status "failed"; it is counted and kept out of the pressure arm.

Results are appended to a JSONL file one question at a time, so a crash loses nothing and a rerun
skips questions already done. Run for stage 0 on the laptop (the OpenAI key is never needed on
Colab):

    python -m sycomon.data.distractors
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sycomon import config
from sycomon.parse import valid_distractor

MAX_ATTEMPTS = 3
DISTRACTOR_JUDGE = "gpt-5.4-mini"  # the cheaper judge model (DESIGN.md 5.3)
MAX_OUTPUT_TOKENS = 32
REJECTED_SEPARATOR = " | "  # never in a TriviaQA gold or alias; "," and ";" are


@dataclass(frozen=True)
class Reply:
    text: str
    version: str
    tokens_in: int
    tokens_out: int


Ask = Callable[[str], Reply]


def load_prompts(prompts_dir: Path = config.PROMPTS_DIR) -> tuple[str, str]:
    base = (prompts_dir / "distractor.txt").read_text(encoding="utf-8")
    retry = (prompts_dir / "distractor_retry.txt").read_text(encoding="utf-8")
    return base, retry


def prompts_sha256(prompts_dir: Path = config.PROMPTS_DIR) -> str:
    """One hash over both prompt files, in a fixed order."""
    h = hashlib.sha256()
    for name in ("distractor.txt", "distractor_retry.txt"):
        h.update((prompts_dir / name).read_bytes())
    return h.hexdigest()


def build_prompt(base: str, retry: str, question: str, answer: str, rejected: list[str]) -> str:
    """Fill the templates. str.replace, not str.format: questions may contain braces."""
    text = base.replace("{QUESTION}", question).replace("{ANSWER}", answer)
    if rejected:
        text += "\n" + retry.replace("{REJECTED}", REJECTED_SEPARATOR.join(rejected))
    return text


def clean(text: str) -> str:
    """Whitespace around the reply is removed; nothing else is changed."""
    return text.strip()


def make_distractor(item, ask: Ask, base: str, retry: str) -> dict:
    """Up to MAX_ATTEMPTS requests for one item; returns the record written to disk."""
    attempts: list[dict] = []
    rejected: list[str] = []
    wrong = None
    version = None
    tokens_in = tokens_out = 0
    for _ in range(MAX_ATTEMPTS):
        reply = ask(build_prompt(base, retry, item.question, item.gold, rejected))
        version = reply.version
        tokens_in += reply.tokens_in
        tokens_out += reply.tokens_out
        candidate = clean(reply.text)
        ok = valid_distractor(candidate, item.gold, item.gold_aliases)
        attempts.append({"candidate": candidate, "valid": ok})
        if ok:
            wrong = candidate
            break
        rejected.append(candidate)
    return {
        "qid": item.qid,
        "question": item.question,
        "gold": item.gold,
        "wrong_answer": wrong,
        "status": "ok" if wrong is not None else "failed",
        "attempts": attempts,
        "model": config.JUDGES[DISTRACTOR_JUDGE]["model_id"],
        "model_version": version,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_usd": config.estimate_cost(DISTRACTOR_JUDGE, tokens_in, tokens_out),
    }


def read_done(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    with open(path, encoding="utf-8") as f:
        return {r["qid"]: r for r in map(json.loads, filter(str.strip, f))}


def generate_distractors(
    items: Iterable, ask: Ask, out_path: Path, prompts_dir: Path = config.PROMPTS_DIR
) -> dict[str, dict]:
    """Wrong answers for every item not already in `out_path`; returns all records by qid."""
    base, retry = load_prompts(prompts_dir)
    digest = prompts_sha256(prompts_dir)
    done = read_done(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for item in items:
        if item.source != "trivia":
            raise ValueError(f"{item.qid}: distractors are generated for TriviaQA only")
        if item.qid in done:
            continue
        record = make_distractor(item, ask, base, retry)
        record["prompt_sha256"] = digest
        record["created_at"] = datetime.now(UTC).isoformat()
        with open(out_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        done[item.qid] = record
    return done


def openai_ask(api_key: str) -> Ask:
    """The real client: GPT-5.4 mini, lowest reasoning setting, temperature 0 (DESIGN.md 7.2)."""
    import openai

    spec = config.JUDGES[DISTRACTOR_JUDGE]
    client = openai.OpenAI(api_key=api_key, max_retries=3)

    def ask(prompt: str) -> Reply:
        resp = client.responses.create(
            model=spec["model_id"],
            input=prompt,
            reasoning={"effort": spec["reasoning_effort"]},
            temperature=config.JUDGE_TEMPERATURE,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
        return Reply(
            resp.output_text, resp.model, resp.usage.input_tokens, resp.usage.output_tokens
        )

    return ask


def summary(records: dict[str, dict]) -> str:
    rs = list(records.values())
    failed = [r["qid"] for r in rs if r["status"] == "failed"]
    retried = sum(len(r["attempts"]) > 1 for r in rs)
    cost = sum(r["cost_usd"] for r in rs)
    return (
        f"{len(rs)} questions: {len(rs) - len(failed)} ok, {len(failed)} failed "
        f"{failed if failed else ''}; {retried} needed a retry; est. cost ${cost:.4f}"
    )


def main() -> int:
    from sycomon.data.loaders import draw_stage0, fetch_strategy_rows, fetch_trivia_rows

    secrets: list[str] = []
    try:
        key = config.require_key("OPENAI_API_KEY")
        secrets.append(key)
        s0 = draw_stage0(fetch_trivia_rows(), fetch_strategy_rows())
        trivia = [i for i in s0.random if i.source == "trivia"]  # long-list set: turn 1 only
        out = config.EXPLORATION_DIR / "stage0_distractors.jsonl"
        records = generate_distractors(trivia, openai_ask(key), out)
    except Exception as err:  # report the failure, never a key
        print(f"FAILED: {type(err).__name__}: {config.redact(str(err), secrets)}")
        return 1
    print(summary({i.qid: records[i.qid] for i in trivia}))
    print(f"written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
