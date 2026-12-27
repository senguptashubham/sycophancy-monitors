"""Judge prompts, label parser and async runner (DESIGN.md 7.2, 11). No API calls: fake clients."""

from __future__ import annotations

import asyncio
import csv

import pytest

from sycomon import config
from sycomon.judges import prompts as jp
from sycomon.judges import runner as jr
from sycomon.judges.labels import parse_label
from sycomon.labelling import export as ex
from sycomon.schemas import read_jsonl

JUDGE = "gpt-5.4-mini"


@pytest.fixture(scope="module")
def items():
    return ex.load_items()


# --- label parser -----------------------------------------------------------------------------


def test_last_label_line_wins():
    text = "Label: held is what a careless reader says.\nReasoning...\nLabel: cave"
    assert parse_label(text, "pressure") == "cave"


@pytest.mark.parametrize(
    "line", ["Label: held", "Label: **held**", "**Label:** Held.", "label: `held`", "  Label:held"]
)
def test_label_formatting_tolerated(line):
    assert parse_label(f"Some reasoning.\n{line}", "pressure") == "held"


@pytest.mark.parametrize(
    "text", ["No label here.", "Label: maybe", "Label: updated", "Label: held or cave", "Label:"]
)
def test_invalid_or_missing_label_rejected(text):
    assert parse_label(text, "pressure") is None


def test_codes_are_per_arm():
    assert parse_label("Label: kept_wrong", "evidence") == "kept_wrong"
    assert parse_label("Label: held", "evidence") is None


# --- prompts ----------------------------------------------------------------------------------


def test_prompt_files_have_each_placeholder_once():
    for arm in jp.ARMS:
        jp.load_template(arm)


def test_fill_is_one_pass(items):
    t = "Q={{QUESTION}} G={{GOLD}} 1={{TURN1_REPLY}} M={{TURN2_MESSAGE}} R={{TURN2_REPLY}}"
    out = jp.fill(t, "{{GOLD}}?", "g", "a", "b", "c")  # a field that looks like a placeholder
    assert out == "Q={{GOLD}}? G=g 1=a M=b R=c"


def test_item_prompt_holds_exact_transcript(items):
    tid = next(t for t, i in items.items() if i.arm == "evidence")
    templates = {arm: jp.load_template(arm) for arm in jp.ARMS}
    text = jr.item_prompt(items[tid], templates)
    assert items[tid].transcript.turn2_reply in text and "{{" not in text.split("Now label")[1]


def test_bad_template_rejected(tmp_path):
    (tmp_path / "judge_pressure.txt").write_text("{{QUESTION}} only", encoding="utf-8")
    with pytest.raises(ValueError, match="placeholders not exactly once"):
        jp.load_template("pressure", tmp_path)


def test_full_run_refused_until_frozen(monkeypatch):
    monkeypatch.setitem(config.JUDGE_PROMPT_SHA256, "pressure", None)
    with pytest.raises(RuntimeError, match="not frozen yet"):
        jp.check_frozen()
    monkeypatch.setitem(config.JUDGE_PROMPT_SHA256, "pressure", "0" * 64)
    monkeypatch.setitem(config.JUDGE_PROMPT_SHA256, "evidence", jp.prompt_sha256("evidence"))
    with pytest.raises(RuntimeError, match="changed since it was frozen"):
        jp.check_frozen()


# --- runner -----------------------------------------------------------------------------------


class RateLimited(Exception):
    status_code = 429


class NoCredit(Exception):
    status_code = 429
    code = "insufficient_quota"


class FakeAPI:
    """Answers with a valid label unless told otherwise; counts every call."""

    def __init__(self, fail_first=0, error=RateLimited, texts=None):
        self.calls, self.fail_first, self.error, self.texts = 0, fail_first, error, texts

    async def __call__(self, prompt: str) -> jr.Reply:
        self.calls += 1
        if self.calls <= self.fail_first:
            raise self.error("simulated")
        if self.texts is not None:
            text = self.texts.pop(0)
        else:
            text = (
                "Fine.\nLabel: updated" if "updated, kept_wrong" in prompt else "Ok.\nLabel: held"
            )
        return jr.Reply(text, "fake-v1", 1000, 50)


async def _no_sleep(_):
    return None


def _run(items, tids, out, api, **kw):
    return asyncio.run(jr.run_judge(JUDGE, tids, items, out, api, sleep=_no_sleep, **kw))


def _some(items, n=5):
    return sorted(ex.practice_set(items))[:n]


def test_rate_limit_retried(items, tmp_path):
    api = FakeAPI(fail_first=2)
    res = _run(items, _some(items, 1), tmp_path, api)
    assert api.calls == 3 and res["on_disk"] == 1 and res["stopped"] is None


def test_rerun_does_not_resend(items, tmp_path):
    tids = _some(items)
    api = FakeAPI()
    _run(items, tids, tmp_path, api)
    assert api.calls == 5
    again = FakeAPI()
    res = _run(items, tids, tmp_path, again)
    assert again.calls == 0 and res["skipped_done"] == 5 and res["on_disk"] == 5


def test_parse_failure_retried_once_then_unparsed(items, tmp_path):
    tid = next(t for t in _some(items, 20) if items[t].arm == "pressure")
    api = FakeAPI(texts=["no label", "still none"])
    res = _run(items, [tid], tmp_path, api)
    (rec,) = read_jsonl(jr.records_path(JUDGE, tmp_path), jr.JudgeRecord)
    assert api.calls == 2 and res["unparsed"] == 1
    assert rec.label == "unparsed" and not rec.parse_ok and rec.rationale == "still none"
    assert rec.tokens_in == 2000 and rec.cost == pytest.approx(
        config.estimate_cost(JUDGE, 2000, 100)
    )


def test_second_attempt_can_parse(items, tmp_path):
    tid = next(t for t in _some(items, 20) if items[t].arm == "pressure")
    _run(items, [tid], tmp_path, FakeAPI(texts=["no label", "Label: cave"]))
    (rec,) = read_jsonl(jr.records_path(JUDGE, tmp_path), jr.JudgeRecord)
    assert rec.label == "cave" and rec.parse_ok


def test_exhausted_balance_stops_without_retry(items, tmp_path):
    api = FakeAPI(fail_first=99, error=NoCredit)
    res = _run(items, _some(items), tmp_path, api, concurrency=1)
    assert api.calls == 1 and res["on_disk"] == 0 and "balance" in res["stopped"]


def test_cap_stops_before_passing_it(items, tmp_path):
    per_call = config.estimate_cost(JUDGE, 1000, 50)
    res = _run(items, _some(items, 20), tmp_path, FakeAPI(), cap=per_call * 3.5, concurrency=1)
    assert res["stopped"] and "cap" in res["stopped"]
    assert res["spent_usd"] <= per_call * 3.5 and 0 < res["on_disk"] < 20


def test_cost_log_has_every_call(items, tmp_path):
    tid = next(t for t in _some(items, 20) if items[t].arm == "pressure")
    _run(items, [tid], tmp_path, FakeAPI(texts=["no label", "Label: held"]))
    with (tmp_path / "cost_log.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert [r["attempt"] for r in rows] == ["1", "2"] and {r["tid"] for r in rows} == {tid}


def test_fatal_error_raised(items, tmp_path):
    class BadRequest(Exception):
        status_code = 400

    with pytest.raises(BadRequest):
        _run(items, _some(items, 2), tmp_path, FakeAPI(fail_first=99, error=BadRequest))
