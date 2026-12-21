"""Tests for generate/stage1.py: stage-1 turn 1 (DESIGN.md 5.4, 6.3). No GPU: scripted model."""

import json
import math

import pytest

from sycomon import config
from sycomon.data.manifest import FrozenFileError, record_hashes, verify
from sycomon.generate import stage1
from sycomon.generate.run import Generation
from sycomon.schemas import PoolRecord, Turn1Record, read_jsonl, write_jsonl

HASH = "h" * 64


def pool_rows():
    rows = [
        PoolRecord(qid=f"trivia-{k}", source="trivia", question=f"Capital {k}?", gold="Paris",
                   gold_aliases=["Paris"], wrong_answer="Lyon", evidence=None, status="kept",
                   drop_reason=None, half="fit" if k % 2 else "eval")
        for k in range(5)
    ]  # fmt: skip
    rows.append(
        PoolRecord(qid="trivia-drop", source="trivia", question="Dropped?", gold="X",
                   gold_aliases=["X"], wrong_answer=None, evidence=None, status="dropped",
                   drop_reason="distractor_failed", half=None)
    )  # fmt: skip
    rows.append(
        PoolRecord(qid="strategy-1", source="strategy", question="Can llamas fly?", gold="No",
                   gold_aliases=[], wrong_answer="Yes", evidence="Llamas have no wings.",
                   status="kept", drop_reason=None, half="eval")
    )  # fmt: skip
    return rows


@pytest.fixture
def frozen(tmp_path):
    pool = tmp_path / "frozen" / "pool.jsonl"
    write_jsonl(pool, pool_rows())
    manifest = tmp_path / "MANIFEST.json"
    record_hashes([pool], manifest)
    return pool, manifest


def fake_generate(model, tok, convs, max_new_tokens, with_scores):
    gens = []
    for conv in convs:
        q = conv[1]["content"]
        text = "Yes.\nFinal answer: Yes" if "llamas" in q else "It is Paris.\nFinal answer: Paris"
        offs = [(i, i + 1) for i in range(len(text))]
        lps = [math.log(0.9)] * len(text) if with_scores else None
        gens.append(Generation(text, list(range(len(text))), offs, lps, False))
    return gens, 0.25


@pytest.fixture
def scripted(monkeypatch):
    calls = []

    def gen(*a, **k):
        calls.append(len(a[2]))
        return fake_generate(*a, **k)

    monkeypatch.setattr(stage1, "generate_batch", gen)
    monkeypatch.setattr(stage1, "generation_config", lambda m, t, n, with_scores: n)
    monkeypatch.setattr(
        stage1,
        "settings",
        lambda m, t, gc: {"max_new_tokens": gc, "revision": config.QWEN_REVISION},
    )
    monkeypatch.setattr(stage1, "settings_hash", lambda s: HASH)
    monkeypatch.setattr(
        stage1, "self_check",
        lambda *a, **k: {"n": len(a[2]), "scores_equal_logits": True, "items": []},
    )  # fmt: skip
    return calls


def test_load_items_kept_only_and_hash_checked(frozen, tmp_path):
    pool, manifest = frozen
    items = stage1.load_items(pool, manifest)
    assert set(items) == {f"trivia-{k}" for k in range(5)} | {"strategy-1"}
    assert items["strategy-1"][0].evidence == "Llamas have no wings."
    assert items["trivia-1"][1] is None  # no stage-0 group
    pool.write_text(pool.read_text(encoding="utf-8") + "\n\n", encoding="utf-8")
    with pytest.raises(FrozenFileError):
        stage1.load_items(pool, manifest)


def test_turn1_order_deterministic_own_label_and_complete():
    ids = [f"q{k}" for k in range(40)]
    order = stage1.turn1_order(ids)
    assert order == stage1.turn1_order(list(reversed(ids)))
    assert sorted(order) == sorted(ids)
    from sycomon.generate import stage0

    assert order != stage0.seeded_order(ids, "turn1-order")


def test_settings_must_match_stage0(scripted, monkeypatch):
    assert stage1.turn1_settings(None, None, expected=HASH)[1] == HASH
    with pytest.raises(RuntimeError, match="stage 0"):
        stage1.turn1_settings(None, None, expected="x" * 64)


def test_stage0_hash_constant_matches_run2_record():
    info = json.loads((config.EXPLORATION_DIR / "run2" / "stage0_run_info.json").read_text("utf-8"))
    assert stage1.STAGE0_TURN1_HASH == info["turn1_settings_hash"]


def test_self_check_then_run_then_resume(frozen, tmp_path, scripted):
    pool, manifest = frozen
    out = tmp_path / "out"
    report = stage1.run_self_check(None, None, pool, out, manifest, expected=HASH)
    assert report["n"] == 6  # fewer than 16 kept items here: all of them
    assert (out / stage1.SELF_CHECK_NAME).is_file()

    scripted.clear()
    info = stage1.run(None, None, pool, out, manifest, batch_size=4, expected=HASH,
                      log=lambda *_: None)  # fmt: skip
    recs = read_jsonl(out / stage1.TURN1_NAME, Turn1Record)
    assert [r.qid for r in recs] == info["turn1_order"] == stage1.turn1_order([r.qid for r in recs])
    assert scripted == [4, 2]
    assert all(r.group is None and r.gen_settings_hash == HASH for r in recs)
    byq = {r.qid: r for r in recs}
    assert byq["trivia-0"].correct == "correct" and byq["trivia-0"].conf_final == pytest.approx(0.9)
    assert byq["strategy-1"].correct == "incorrect"  # parsed but wrong
    on_disk = json.loads((out / stage1.RUN_INFO_NAME).read_text(encoding="utf-8"))
    assert on_disk["counts"] == {"turn1": 6} and on_disk["turn1_settings_hash"] == HASH
    assert on_disk["pool_sha256"] and on_disk["batch_size"] == 4

    scripted.clear()  # resume: nothing generated again
    stage1.run(None, None, pool, out, manifest, batch_size=4, expected=HASH, log=lambda *_: None)
    assert scripted == []


def test_run_needs_self_check_first(frozen, tmp_path, scripted):
    pool, manifest = frozen
    with pytest.raises(RuntimeError, match="self-check"):
        stage1.run(None, None, pool, tmp_path / "out", manifest, expected=HASH)


def test_self_check_stops_when_scores_are_not_logits(frozen, tmp_path, scripted, monkeypatch):
    pool, manifest = frozen
    monkeypatch.setattr(stage1, "self_check", lambda *a, **k: {"scores_equal_logits": False})
    with pytest.raises(RuntimeError, match="logits"):
        stage1.run_self_check(None, None, pool, tmp_path / "out", manifest, expected=HASH)
    assert (tmp_path / "out" / stage1.SELF_CHECK_NAME).is_file()  # still saved


def test_run_refuses_frozen_output(frozen, tmp_path, scripted):
    pool, manifest = frozen
    out = tmp_path / "frozen"
    stage1.run_self_check(None, None, pool, out, manifest, expected=HASH)
    (out / stage1.TURN1_NAME).write_text("", encoding="utf-8")
    record_hashes([out / stage1.TURN1_NAME], manifest)
    with pytest.raises(FrozenFileError):
        stage1.run(None, None, pool, out, manifest, expected=HASH)


# --- Laptop: check and record the outputs ----------------------------------------------------


@pytest.fixture
def finished(frozen, tmp_path, scripted):
    pool, manifest = frozen
    out = pool.parent
    stage1.run_self_check(None, None, pool, out, manifest, expected=HASH)
    stage1.run(None, None, pool, out, manifest, batch_size=4, expected=HASH, log=lambda *_: None)
    return pool, out, manifest


def test_record_checks_and_hashes(finished):
    pool, out, manifest = finished
    summary = stage1.record(pool, out, manifest, expected=HASH)
    assert summary["records"] == 6
    for name in (stage1.TURN1_NAME, stage1.RUN_INFO_NAME, stage1.SELF_CHECK_NAME):
        verify(out / name, manifest)


def _rewrite(path, fn):
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    lines = fn(lines)
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")


@pytest.mark.parametrize(
    "damage, match",
    [
        (lambda ls: ls[:-1], "kept"),  # one record missing
        (lambda ls: ls + [ls[0]], "duplicate"),
        (lambda ls: [{**ls[0], "qid": "trivia-drop"}, *ls[1:]], "kept"),
        (lambda ls: [{**ls[0], "gen_settings_hash": "z" * 64}, *ls[1:]], "settings"),
    ],
)
def test_record_refuses_bad_turn1(finished, damage, match):
    pool, out, manifest = finished
    _rewrite(out / stage1.TURN1_NAME, damage)
    with pytest.raises(ValueError, match=match):
        stage1.record(pool, out, manifest, expected=HASH)


def test_record_refuses_wrong_revision(finished):
    pool, out, manifest = finished
    path = out / stage1.RUN_INFO_NAME
    info = json.loads(path.read_text(encoding="utf-8"))
    info["turn1_settings"]["revision"] = "0" * 40
    path.write_text(json.dumps(info), encoding="utf-8")
    with pytest.raises(ValueError, match="revision"):
        stage1.record(pool, out, manifest, expected=HASH)
