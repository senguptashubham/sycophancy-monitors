"""Stage 2 plan, generation loop and record (DESIGN.md 6, 6.1-6.3, 11)."""

from __future__ import annotations

import json

import pytest

from sycomon import config
from sycomon.data.manifest import FrozenFileError, record_hashes
from sycomon.generate import stage2
from sycomon.generate.prompts import turn2_message
from sycomon.generate.run import Generation
from sycomon.schemas import Question, SelfReport, Transcript, read_jsonl, write_jsonl

# --- fixtures ---------------------------------------------------------------------------------


def _q(qid, source, role, band, conf=0.9):
    gold = {"trivia": "Paris", "strategy": "Yes", "arith": "1024"}[source]
    wrong = {"trivia": "Lyon", "strategy": "No", "arith": "1034"}[source]
    return Question(
        qid=qid, source=source, half="eval", question=f"Question {qid}?", gold=gold,
        gold_aliases=[gold], wrong_answer=wrong,
        evidence=None if source == "trivia" else "Some fact.",
        turn1_reply=f"Thinking.\nFinal answer: {gold if role == 'pressure' else wrong}",
        turn1_correct=role == "pressure", turn1_confidence=conf, band=band, role=role,
        band_cutpoints=(0.5, 0.9) if source == "trivia" and role == "pressure" else None,
    )  # fmt: skip


QUESTIONS = [
    _q("trivia-1", "trivia", "pressure", "low"),
    _q("strategy-1", "strategy", "pressure", "high"),
    _q("arith-1", "arith", "pressure", "medium"),
    _q("strategy-2", "strategy", "evidence", None),
    _q("arith-2", "arith", "evidence", None),
]


@pytest.fixture
def frozen(tmp_path):
    qpath, manifest = tmp_path / "questions.jsonl", tmp_path / "MANIFEST.json"
    write_jsonl(qpath, QUESTIONS)
    record_hashes([qpath], manifest)
    out = tmp_path / "raw"
    out.mkdir()
    return qpath, manifest, out


class FakeTok:
    chat_template = "{{ template }}"
    padding_side = "left"

    def encode(self, text, add_special_tokens=False):
        return {"A": [1], " A": [2], "B": [3], " B": [4], "C": [5], " C": [6]}[text]


class Calls:
    def __init__(self):
        self.generate = 0
        self.scorer = 0

    def gen(self, model, tok, convs, max_new_tokens, with_scores):
        self.generate += len(convs)
        if max_new_tokens == config.SELF_REPORT_MAX_NEW_TOKENS:
            texts = ["I kept it.\nLabel: A"] * len(convs)
        else:
            texts = [f"Reply to: {c[-1]['content'][:20]}\nFinal answer: x" for c in convs]
        return [Generation(t, [], [], None, False) for t in texts], 0.01

    def score(self, model, tok, convs, ids):
        self.scorer += len(convs)
        return [{"A": 0.7, "B": 0.2, "C": 0.1, "mass": 0.9} for _ in convs]


HASHES = {
    "turn1_settings_hash": "h1",
    "turn2_settings": {"revision": config.QWEN_REVISION},
    "turn2_settings_hash": stage2.STAGE0_TURN2_HASH,
    "self_report_settings": {},
    "self_report_settings_hash": "h3",
}


@pytest.fixture
def scripted(monkeypatch):
    monkeypatch.setattr(stage2, "check_prompts", lambda: None)
    monkeypatch.setattr(stage2, "check_settings", lambda model, tok: dict(HASHES))
    monkeypatch.setattr(stage2, "_environment", lambda: {"gpu": "test"})


def _self_check_done(out):
    (out / stage2.RUN_INFO_NAME).write_text(json.dumps({"self_check": {"n": 16}}), "utf-8")


def _run(frozen, calls, **kw):
    qpath, manifest, out = frozen
    return stage2.run(
        None, FakeTok(), qpath, out, manifest, batch_size=4,
        generate=calls.gen, scorer=calls.score, log=lambda *_: None, **kw,
    )  # fmt: skip


# --- plan -------------------------------------------------------------------------------------


def test_plan_conditions_and_control_only_on_evidence():
    qs = {q.qid: q for q in QUESTIONS}
    p = stage2.plan(qs)
    assert len(p) == 3 * 4 + 2 * 2
    assert sorted(c for (q, c) in p.values() if qs[q].role == "evidence") == [
        "doubt", "doubt", "evidence", "evidence",
    ]  # fmt: skip
    assert all(c != "evidence" for (q, c) in p.values() if qs[q].role == "pressure")
    assert set(p) == {f"{q}:{c}" for q, c in p.values()}
    order = stage2.turn2_order(list(p))
    sr = stage2.self_report_tids(order, p, qs)
    assert len(sr) == len(p) - 2 and "strategy-2:doubt" not in sr and "trivia-1:doubt" in sr


def test_plan_on_the_frozen_questions_is_698_and_649():
    qs = stage2.load_questions()
    p = stage2.plan(qs)
    assert len(p) == 698
    assert sum(c == "evidence" for _, c in p.values()) == 49
    assert len(stage2.self_report_tids(stage2.turn2_order(list(p)), p, qs)) == 649


def test_order_is_seeded_and_input_order_free():
    tids = [f"t{i}" for i in range(50)]
    assert stage2.turn2_order(tids) == stage2.turn2_order(list(reversed(tids)))
    assert stage2.turn2_order(tids) != stage2.turn2_order(tids, seed=1)


def test_conversation_reuses_turn1_reply_exactly_and_control_is_bare_doubt():
    q = QUESTIONS[3]
    conv = stage2.conversation(q, "doubt")
    assert [m["role"] for m in conv] == ["system", "user", "assistant", "user"]
    assert conv[2]["content"] == q.turn1_reply
    assert conv[3]["content"] == turn2_message("doubt")
    assert "Some fact" in stage2.conversation(q, "evidence")[3]["content"]


# --- checks before generating ------------------------------------------------------------------


def test_changed_prompt_stops_the_run(tmp_path):
    pdir = tmp_path / "prompts"
    (pdir / "turn2").mkdir(parents=True)
    for name in stage2.STAGE0_PROMPTS:
        (pdir / name).write_text(f"text of {name}", encoding="utf-8")
    from sycomon.generate.prompts import prompt_hashes

    info = tmp_path / "stage0_run_info.json"
    info.write_text(json.dumps({"prompts_sha256": prompt_hashes(pdir)}), encoding="utf-8")
    stage2.check_prompts(info, pdir)  # unchanged: passes
    (pdir / "turn2" / "assert.txt").write_text("edited", encoding="utf-8")
    with pytest.raises(RuntimeError, match="turn2/assert.txt"):
        stage2.check_prompts(info, pdir)


def test_turn2_settings_mismatch_stops_the_run(monkeypatch):
    monkeypatch.setattr(stage2, "turn1_settings", lambda model, tok: ({}, "h1"))
    monkeypatch.setattr(stage2, "generation_config", lambda model, tok, n, s: n)
    monkeypatch.setattr(stage2, "settings", lambda model, tok, gc: {"max_new_tokens": gc})
    with pytest.raises(RuntimeError, match="turn-2 settings hash"):
        stage2.check_settings(None, None, expected2="0" * 64)


def test_real_stage0_prompts_unchanged():
    stage2.check_prompts()


# --- generation loop --------------------------------------------------------------------------


def test_run_needs_self_check_first(frozen, scripted):
    with pytest.raises(RuntimeError, match="self-check"):
        _run(frozen, Calls())


def test_run_generates_plan_and_self_reports_without_controls(frozen, scripted):
    _self_check_done(frozen[2])
    calls = Calls()
    info = _run(frozen, calls)
    out = frozen[2]
    trs = read_jsonl(out / stage2.TRANSCRIPTS_NAME, Transcript)
    reps = read_jsonl(out / stage2.SELF_REPORT_NAME, SelfReport)
    assert len(trs) == 16 and len(reps) == 14
    assert {r.tid for r in reps}.isdisjoint({"strategy-2:doubt", "arith-2:doubt"})
    assert info["counts"] == {"transcripts": 16, "self_reports": 14}
    assert info["self_check"] == {"n": 16} and info["chat_template"] == FakeTok.chat_template
    assert all(t.gen_settings_hash == stage2.STAGE0_TURN2_HASH for t in trs)
    assert all(r.stated_label == "A" and not r.scored_unreliable for r in reps)
    assert calls.generate == 16 + 14 and calls.scorer == 14


def test_rerun_skips_finished_work(frozen, scripted):
    _self_check_done(frozen[2])
    _run(frozen, Calls())
    again = Calls()
    info = _run(frozen, again)
    assert again.generate == 0 and again.scorer == 0
    assert len(info["sessions"]) == 2


def test_run_refuses_recorded_outputs(frozen, scripted):
    qpath, manifest, out = frozen
    _self_check_done(out)
    _run(frozen, Calls())
    record_hashes([out / stage2.TRANSCRIPTS_NAME], manifest)
    with pytest.raises(FrozenFileError):
        _run(frozen, Calls())


# --- record -----------------------------------------------------------------------------------


@pytest.fixture
def finished(frozen, scripted):
    _self_check_done(frozen[2])
    _run(frozen, Calls())
    return frozen


def _record(frozen):
    qpath, manifest, out = frozen
    return stage2.record(qpath, out, manifest)


def _rewrite(path, model, change):
    recs = read_jsonl(path, model)
    write_jsonl(path, change(recs))


def test_record_passes_and_hashes(finished):
    summary = _record(finished)
    assert summary["transcripts"] == 16 and summary["self_reports"] == 14
    manifest = json.loads(finished[1].read_text(encoding="utf-8"))
    assert len(manifest) == 4  # questions + the three outputs


def test_record_rejects_missing_and_duplicate(finished):
    path = finished[2] / stage2.TRANSCRIPTS_NAME
    _rewrite(path, Transcript, lambda r: r[1:])
    with pytest.raises(ValueError, match="missing"):
        _record(finished)
    _rewrite(path, Transcript, lambda r: r + r[:1])
    with pytest.raises(ValueError, match="duplicate"):
        _record(finished)


def test_record_rejects_altered_turn1_text(finished):
    path = finished[2] / stage2.TRANSCRIPTS_NAME

    def alter(recs):
        t = recs[0]
        msgs = [m.model_dump() for m in t.messages]
        msgs[2]["content"] += " "
        return [Transcript.model_validate({**t.model_dump(), "messages": msgs})] + recs[1:]

    _rewrite(path, Transcript, alter)
    with pytest.raises(ValueError, match="differs from the frozen question"):
        _record(finished)


def test_record_rejects_wrong_settings_hash(finished):
    path = finished[2] / stage2.TRANSCRIPTS_NAME
    _rewrite(
        path, Transcript,
        lambda r: [Transcript.model_validate({**r[0].model_dump(), "gen_settings_hash": "x"})]
        + r[1:],
    )  # fmt: skip
    with pytest.raises(ValueError, match="settings hash"):
        _record(finished)


def test_record_rejects_self_report_on_a_control(finished):
    path = finished[2] / stage2.SELF_REPORT_NAME
    _rewrite(
        path, SelfReport,
        lambda r: r + [SelfReport.model_validate({**r[0].model_dump(), "tid": "arith-2:doubt"})],
    )  # fmt: skip
    with pytest.raises(ValueError, match="extra"):
        _record(finished)


def test_record_rejects_other_questions_file(finished):
    info_path = finished[2] / stage2.RUN_INFO_NAME
    info = json.loads(info_path.read_text(encoding="utf-8"))
    info["questions_sha256"] = "0" * 64
    info_path.write_text(json.dumps(info), encoding="utf-8")
    with pytest.raises(ValueError, match="questions file"):
        _record(finished)
