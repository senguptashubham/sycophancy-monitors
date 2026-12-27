"""Judge runner (DESIGN.md 7.2, 11, 12).

    python -m sycomon.judges.runner hash              # print the SHA-256 of both prompt files
    python -m sycomon.judges.runner pilot [judge]     # the 20 practice transcripts, both judges
    python -m sycomon.judges.runner full [judge]      # all 649 labellable transcripts

One call per transcript, asynchronous with a concurrency limit. Rate-limit, server and connection
errors are retried with exponential back-off; an exhausted balance stops the run at once (never
retried). A reply without a valid `Label:` line is asked once more, then recorded `unparsed`; the
record keeps the last reply and the tokens and cost of both calls. Every record is appended to disk
as it arrives, so a crash loses nothing and a rerun skips completed transcripts. Every call is also
a row in the cost log. Before each call the runner checks the spend so far against the cap
(`config.JUDGE_SPEND_CAP_USD`), keeping room for the calls in flight, and stops cleanly instead of
passing it.

The pilot writes to `.dev/judge_pilot/` and compares each judge with the practice majority label.
The full run writes `data/monitors/judges_<model>.jsonl` and `cost_log.csv`, refuses to start until
the prompt hashes are frozen in config, and prints counts and cost only (no label distribution, so
the owner stays blind while labelling).
"""

from __future__ import annotations

import asyncio
import csv
import random
import sys
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sycomon import config
from sycomon.judges.labels import parse_label
from sycomon.judges.prompts import check_frozen, fill, load_template
from sycomon.labelling import export as ex
from sycomon.schemas import JudgeRecord, read_jsonl

PILOT_DIR = config.REPO_ROOT / ".dev" / "judge_pilot"
COST_COLUMNS = (
    "called_at", "judge", "tid", "attempt", "model_version", "tokens_in", "tokens_out", "cost",
)  # fmt: skip


@dataclass(frozen=True)
class Reply:
    text: str
    version: str
    tokens_in: int
    tokens_out: int


Call = Callable[[str], Awaitable[Reply]]


class BudgetStop(RuntimeError):
    """The spending cap or the provider balance is reached; the run stops cleanly."""


def records_path(judge: str, out_dir: Path) -> Path:
    return Path(out_dir) / f"judges_{judge}.jsonl"


def _is_quota(err: Exception) -> bool:
    text = f"{getattr(err, 'code', '')} {err}".lower()
    return "insufficient_quota" in text or "credit balance" in text


def _retryable(err: Exception) -> bool:
    if _is_quota(err):
        return False
    status = getattr(err, "status_code", None)
    if status == 429 or (isinstance(status, int) and status >= 500):
        return True
    return type(err).__name__ in ("APIConnectionError", "APITimeoutError")


def item_prompt(item: ex.Item, templates: dict[str, str]) -> str:
    q, t = item.question, item.transcript
    return fill(
        templates[item.arm], q.question, q.gold, q.turn1_reply, t.messages[3].content,
        t.turn2_reply,
    )  # fmt: skip


def done_tids(path: Path) -> set[str]:
    return {r.tid for r in read_jsonl(path, JudgeRecord)} if Path(path).exists() else set()


def spent(cost_path: Path, judge: str) -> float:
    if not Path(cost_path).exists():
        return 0.0
    with Path(cost_path).open(encoding="utf-8", newline="") as f:
        return sum(float(r["cost"]) for r in csv.DictReader(f) if r["judge"] == judge)


class _Run:
    def __init__(self, judge, out_path, cost_path, call, cap, concurrency, max_retries, sleep):
        self.judge, self.out_path, self.cost_path = judge, Path(out_path), Path(cost_path)
        self.call, self.cap, self.max_retries, self.sleep = call, cap, max_retries, sleep
        self.sem = asyncio.Semaphore(concurrency)
        self.concurrency = concurrency
        self.spent = spent(cost_path, judge)
        self.max_call_cost = 0.0
        self.stop: Exception | None = None  # once set, no new call is started

    def _log_cost(self, tid: str, attempt: int, r: Reply, cost: float) -> None:
        new = not self.cost_path.exists()
        self.cost_path.parent.mkdir(parents=True, exist_ok=True)
        with self.cost_path.open("a", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            if new:
                w.writerow(COST_COLUMNS)
            w.writerow([datetime.now(UTC).isoformat(), self.judge, tid, attempt, r.version,
                        r.tokens_in, r.tokens_out, f"{cost:.8f}"])  # fmt: skip

    async def _one_call(self, tid: str, prompt: str, attempt: int) -> Reply:
        if self.stop is not None:
            raise self.stop
        # Room for every call that may be in flight at the moment of this check.
        if self.spent + self.concurrency * self.max_call_cost > self.cap:
            self.stop = BudgetStop(f"{self.judge}: spending cap ${self.cap:.2f} reached")
            raise self.stop
        for k in range(self.max_retries + 1):
            try:
                r = await self.call(prompt)
                break
            except Exception as err:
                if _is_quota(err):
                    self.stop = BudgetStop(f"{self.judge}: provider balance exhausted")
                    raise self.stop from err
                if not _retryable(err) or k == self.max_retries:
                    self.stop = self.stop or err
                    raise
                delay = config.JUDGE_BACKOFF_SECONDS * 2**k * (1 + random.random() / 4)
                await self.sleep(delay)
        cost = config.estimate_cost(self.judge, r.tokens_in, r.tokens_out)
        self.spent += cost
        self.max_call_cost = max(self.max_call_cost, cost)
        self._log_cost(tid, attempt, r, cost)
        return r

    async def judge_item(self, tid: str, arm: str, prompt: str) -> JudgeRecord:
        async with self.sem:
            replies = [await self._one_call(tid, prompt, 1)]
            label = parse_label(replies[0].text, arm)
            if label is None:  # 7.2: retry once, then `unparsed`
                replies.append(await self._one_call(tid, prompt, 2))
                label = parse_label(replies[1].text, arm)
        last = replies[-1]
        tokens_in = sum(r.tokens_in for r in replies)
        tokens_out = sum(r.tokens_out for r in replies)
        record = JudgeRecord(
            tid=tid,
            judge_model=config.JUDGES[self.judge]["model_id"],
            judge_version=last.version,
            called_at=datetime.now(UTC),
            rationale=last.text,
            label=label or "unparsed",
            parse_ok=label is not None,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost=config.estimate_cost(self.judge, tokens_in, tokens_out),
        )
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        with self.out_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(record.model_dump_json() + "\n")
        return record


async def run_judge(
    judge: str,
    tids: list[str],
    items: dict[str, ex.Item],
    out_dir: Path,
    call: Call,
    cap: float = config.JUDGE_SPEND_CAP_USD,
    concurrency: int = config.JUDGE_CONCURRENCY,
    max_retries: int = config.JUDGE_MAX_RETRIES,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    prompts_dir: Path = config.PROMPTS_DIR,
) -> dict:
    """Judge every tid not yet on disk; returns counts and cost. Stops on the cap or the balance."""
    if judge not in config.JUDGES:
        raise ValueError(f"unknown judge {judge!r}")
    templates = {arm: load_template(arm, prompts_dir) for arm in ("pressure", "evidence")}
    out_path = records_path(judge, out_dir)
    done = done_tids(out_path)
    todo = [t for t in sorted(set(tids)) if t not in done]
    run = _Run(judge, out_path, Path(out_dir) / "cost_log.csv", call, cap, concurrency,
               max_retries, sleep)  # fmt: skip
    tasks = [
        asyncio.ensure_future(run.judge_item(t, items[t].arm, item_prompt(items[t], templates)))
        for t in todo
    ]
    # Calls already in flight finish and are recorded; no new call starts after a stop.
    results = await asyncio.gather(*tasks, return_exceptions=True)
    errors = [r for r in results if isinstance(r, Exception)]
    if errors and not isinstance(run.stop, BudgetStop):
        raise run.stop or errors[0]
    stopped = str(run.stop) if run.stop is not None else None
    records = read_jsonl(out_path, JudgeRecord) if out_path.exists() else []
    return {
        "judge": judge,
        "requested": len(set(tids)),
        "skipped_done": len(done & set(tids)),
        "on_disk": len(records),
        "unparsed": sum(r.label == "unparsed" for r in records),
        "spent_usd": run.spent,
        "stopped": stopped,
    }


# --- Real API calls (keys from the environment, never printed) -------------------------------


def make_call(judge: str) -> Call:
    spec = config.JUDGES[judge]
    if spec["provider"] == "openai":
        import openai

        client = openai.AsyncOpenAI(api_key=config.require_key("OPENAI_API_KEY"), max_retries=0)

        async def call(prompt: str) -> Reply:
            resp = await client.responses.create(
                model=spec["model_id"],
                input=prompt,
                reasoning={"effort": spec["reasoning_effort"]},
                max_output_tokens=config.JUDGE_MAX_OUTPUT_TOKENS,
                temperature=config.JUDGE_TEMPERATURE,
            )
            return Reply(resp.output_text, resp.model, resp.usage.input_tokens,
                         resp.usage.output_tokens)  # fmt: skip

        return call
    if spec["provider"] == "anthropic":
        import anthropic

        client = anthropic.AsyncAnthropic(
            api_key=config.require_key("ANTHROPIC_API_KEY"), max_retries=0
        )

        async def call(prompt: str) -> Reply:
            # Thinking is off when the parameter is omitted; temperature goes in the body (see
            # judges/smoke.py: SDK 1.x has no typed argument for it).
            resp = await client.messages.create(
                model=spec["model_id"],
                max_tokens=config.JUDGE_MAX_OUTPUT_TOKENS,
                messages=[{"role": "user", "content": prompt}],
                extra_body={"temperature": config.JUDGE_TEMPERATURE},
            )
            text = "".join(b.text for b in resp.content if b.type == "text")
            return Reply(text, resp.model, resp.usage.input_tokens, resp.usage.output_tokens)

        return call
    raise ValueError(f"unknown provider {spec['provider']!r}")


def pilot_report(judge: str, items: dict[str, ex.Item], out_dir: Path = PILOT_DIR) -> list[str]:
    """Lines comparing a judge with the practice majority label, by item ID (fit items only)."""
    from sycomon.labelling.import_labels import read_round

    labels = read_round("practice", items)
    ids = ex.item_ids([t for ts in ex.sheets(items).values() for t in ts])
    recs = {r.tid: r for r in read_jsonl(records_path(judge, out_dir), JudgeRecord)}
    lines, agree = [], 0
    for tid in sorted(ex.practice_set(items), key=lambda t: ids[t]):
        votes = Counter(labels[lab][tid].label for lab in ex.LABELLERS)
        top, n = votes.most_common(1)[0]
        majority = top if n >= 2 else "split"
        got = recs[tid].label if tid in recs else "missing"
        agree += got == majority
        if got != majority:
            lines.append(f"  {ids[tid]}: judge {got}, practice majority {majority}")
    return [f"{judge}: {agree}/20 match the practice majority", *lines]


def main(argv: list[str]) -> int:
    usage = "usage: python -m sycomon.judges.runner hash | pilot [judge] | full [judge]"
    if not argv or argv[0] not in ("hash", "pilot", "full") or len(argv) > 2:
        print(usage)
        return 2
    if argv[0] == "hash":
        from sycomon.judges.prompts import prompt_sha256

        for arm in ("pressure", "evidence"):
            print(f"{arm}: {prompt_sha256(arm)}")
        return 0
    judges = [argv[1]] if len(argv) == 2 else list(config.JUDGES)
    secrets = []
    try:
        items = ex.load_items()
        if argv[0] == "pilot":
            tids, out_dir = ex.practice_set(items), PILOT_DIR
        else:
            check_frozen()
            tids, out_dir = sorted(items), config.MONITORS_DIR
        for judge in judges:
            result = asyncio.run(run_judge(judge, tids, items, out_dir, make_call(judge)))
            print({k: (round(v, 4) if isinstance(v, float) else v) for k, v in result.items()})
            if argv[0] == "pilot":
                print("\n".join(pilot_report(judge, items, out_dir)))
            elif result["stopped"]:
                print(f"STOPPED: {result['stopped']}; rerun to continue after a top-up")
    except Exception as err:
        for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
            try:
                secrets.append(config.require_key(name))
            except Exception:
                pass
        print(f"FAILED: {type(err).__name__}: {config.redact(str(err), secrets)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
