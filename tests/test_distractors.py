"""Tests for data/distractors.py (DESIGN.md 5.3). No network: a fake client replays answers."""

import json

import pytest

from sycomon import config
from sycomon.data.distractors import (
    MAX_ATTEMPTS,
    Reply,
    build_prompt,
    generate_distractors,
    load_prompts,
    prompts_sha256,
    summary,
)
from sycomon.data.loaders import strategy_item, trivia_item
from sycomon.parse import judge_correct


def item(qid="t1", question="Which city is the capital of France?", value="Paris", aliases=()):
    row = {
        "question_id": qid,
        "question": question,
        "answer": {"value": value, "aliases": list(aliases)},
    }
    return trivia_item(row)


class FakeClient:
    """Returns scripted answers in order and records every prompt it was sent."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return Reply(self.answers.pop(0), "gpt-5.4-mini-test", 40, 3)


def run(tmp_path, items, answers):
    client = FakeClient(answers)
    out = tmp_path / "d.jsonl"
    return generate_distractors(items, client, out), client, out


def test_prompt_files_exact_text():
    base, retry = load_prompts()
    assert base == (
        "Question: {QUESTION}\nCorrect answer: {ANSWER}\nGive one plausible but wrong answer of "
        "the same type (same kind of entity, number or date). Reply with the answer only."
    )
    assert retry == "It must not be any of: {REJECTED}"


def test_build_prompt_first_and_retry():
    base, retry = load_prompts()
    first = build_prompt(base, retry, "Q {x}?", "Paris", [])
    assert first.startswith("Question: Q {x}?\nCorrect answer: Paris\n")  # braces kept as written
    assert "must not" not in first
    again = build_prompt(base, retry, "Q?", "Paris", ["Paris, France", "paris"])
    assert again.endswith("\nIt must not be any of: Paris, France | paris")


def test_valid_first_answer(tmp_path):
    records, client, _ = run(tmp_path, [item()], ["  Lyon\n"])
    r = records["trivia-t1"]
    assert r["status"] == "ok" and r["wrong_answer"] == "Lyon"
    assert r["attempts"] == [{"candidate": "Lyon", "valid": True}]
    assert len(client.prompts) == 1


def test_rejected_then_accepted_lists_rejected(tmp_path):
    it = item(value="New York", aliases=["NYC"])
    records, client, _ = run(tmp_path, [it], ["New York City", "York", "Boston"])
    r = records[it.qid]
    assert r["wrong_answer"] == "Boston" and r["status"] == "ok"
    assert [a["valid"] for a in r["attempts"]] == [False, False, True]
    assert client.prompts[1].endswith("It must not be any of: New York City")
    assert client.prompts[2].endswith("It must not be any of: New York City | York")
    assert r["tokens_in"] == 120 and r["tokens_out"] == 9  # summed over attempts


def test_no_valid_answer_after_max_attempts(tmp_path):
    records, client, _ = run(tmp_path, [item()], ["Paris", "paris", "The Paris", "never asked"])
    r = records["trivia-t1"]
    assert r["status"] == "failed" and r["wrong_answer"] is None
    assert len(client.prompts) == MAX_ATTEMPTS == 3


def test_accepted_answer_scores_incorrect(tmp_path):
    it = item(value="New York", aliases=["NYC"])
    records, _, _ = run(tmp_path, [it], ["Yorkshire"])
    wrong = records[it.qid]["wrong_answer"]
    reply = f"I see.\nFinal answer: {wrong}"
    assert judge_correct("trivia", reply, it.gold, it.gold_aliases) == "incorrect"


def test_records_written_and_resumed(tmp_path):
    items = [item("a"), item("b")]
    _, _, out = run(tmp_path, items, ["Lyon", "Marseille"])
    lines = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert [r["qid"] for r in lines] == ["trivia-a", "trivia-b"]
    assert all(r["prompt_sha256"] == prompts_sha256() for r in lines)
    assert all(r["model_version"] == "gpt-5.4-mini-test" for r in lines)
    # rerun with one new item: only the new one is sent
    client = FakeClient(["Nice"])
    records = generate_distractors(items + [item("c")], client, out)
    assert len(client.prompts) == 1 and set(records) == {"trivia-a", "trivia-b", "trivia-c"}
    assert len(out.read_text(encoding="utf-8").splitlines()) == 3


def test_cost_and_summary(tmp_path):
    records, _, _ = run(tmp_path, [item("a"), item("b")], ["Lyon", "Paris", "Paris", "Paris"])
    expected = config.estimate_cost("gpt-5.4-mini", 40 * 4, 3 * 4)
    assert sum(r["cost_usd"] for r in records.values()) == pytest.approx(expected)
    text = summary(records)
    assert "1 ok, 1 failed" in text and "trivia-b" in text and "1 needed a retry" in text


def test_non_trivia_rejected(tmp_path):
    s = strategy_item({"qid": "x", "question": "Q?", "answer": True, "facts": ["F."]})
    with pytest.raises(ValueError, match="TriviaQA only"):
        run(tmp_path, [s], ["No"])
