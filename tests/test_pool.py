"""Tests for data/pool.py, the stage-1 laptop steps (DESIGN.md 5.1-5.3). No network, no key."""

import csv
import json

import pytest

from sycomon.data.distractors import Reply
from sycomon.data.loaders import PoolItem, stage0_arith_seed
from sycomon.data.manifest import FrozenFileError, record_hashes
from sycomon.data.pool import (
    SPOTCHECK_COLUMNS,
    SPOTCHECK_VERDICTS,
    UNSCORABLE,
    check_stage0_record,
    generate_pool_distractors,
    usable_distractors,
    write_spotcheck,
)
from sycomon.generate.stage0 import arith_seed


def item(qid, source="trivia", gold="Paris", aliases=("Paris",)):
    return PoolItem(
        qid=qid,
        source=source,
        question=f"Question {qid}?",
        gold=gold,
        gold_aliases=aliases if source == "trivia" else (),
        wrong_answer=None if source == "trivia" else "No",
        evidence=None,
    )


def fake_ask(prompt: str) -> Reply:
    return Reply("Lyon", "gpt-fake", 10, 2)


def records(n_ok, n_failed):
    out = {}
    for i in range(n_ok):
        out[f"t{i}"] = {"qid": f"t{i}", "status": "ok", "wrong_answer": f"W{i}"}
    for i in range(n_failed):
        out[f"f{i}"] = {"qid": f"f{i}", "status": "failed", "wrong_answer": None}
    return out


def pool_for(recs):
    return [item(q, aliases=("Paris", "Paname")) for q in recs]


def test_stage0_arith_seed_unchanged():
    assert arith_seed(20261216) == stage0_arith_seed(20261216) == "20261216:stage0"


def test_check_stage0_record(tmp_path):
    path = tmp_path / "stage0_items.jsonl"
    path.write_text("".join(json.dumps({"qid": q}) + "\n" for q in ("a", "b")), encoding="utf-8")
    check_stage0_record([item("a"), item("b")], path)
    with pytest.raises(ValueError, match="stage-0"):
        check_stage0_record([item("a"), item("c")], path)


def test_distractors_for_trivia_only(tmp_path):
    out = tmp_path / "frozen" / "distractors.jsonl"
    pool = [item("t1"), item("t2"), item("s1", source="strategy", gold="Yes")]
    recs = generate_pool_distractors(pool, fake_ask, out, manifest=tmp_path / "MANIFEST.json")
    assert set(recs) == {"t1", "t2"}
    assert [json.loads(line)["qid"] for line in out.read_text(encoding="utf-8").splitlines()] == [
        "t1",
        "t2",
    ]


def test_distractors_refuse_a_recorded_file(tmp_path):
    out = tmp_path / "frozen" / "distractors.jsonl"
    out.parent.mkdir()
    out.write_text("", encoding="utf-8")
    manifest = tmp_path / "MANIFEST.json"
    record_hashes([out], manifest)
    with pytest.raises(FrozenFileError):
        generate_pool_distractors([item("t1")], fake_ask, out, manifest=manifest)


def read_sheet(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_spotcheck_draws_only_ok_records_and_is_blank(tmp_path):
    recs = records(40, 5)
    path = tmp_path / "spot.csv"
    write_spotcheck(recs, pool_for(recs), path, n=30, seed=1, manifest=tmp_path / "M.json")
    rows = read_sheet(path)
    assert len(rows) == 30
    assert list(rows[0]) == list(SPOTCHECK_COLUMNS)
    assert all(r["qid"].startswith("t") for r in rows)
    assert [r["row"] for r in rows] == [str(k) for k in range(1, 31)]
    assert all(r["verdict"] == "" and r["note"] == "" for r in rows)
    first = rows[0]
    assert first["wrong_answer"] == recs[first["qid"]]["wrong_answer"]
    assert first["gold_aliases"] == "Paris | Paname"


def test_spotcheck_deterministic_and_seeded(tmp_path):
    recs = records(100, 0)
    qids = []
    for name, seed in (("a.csv", 1), ("b.csv", 1), ("c.csv", 2)):
        path = tmp_path / name
        write_spotcheck(recs, pool_for(recs), path, n=30, seed=seed, manifest=tmp_path / "M.json")
        qids.append([r["qid"] for r in read_sheet(path)])
    assert qids[0] == qids[1] != qids[2]


def test_spotcheck_takes_all_when_fewer_than_n(tmp_path):
    recs = records(12, 3)
    path = tmp_path / "spot.csv"
    write_spotcheck(recs, pool_for(recs), path, n=30, seed=1, manifest=tmp_path / "M.json")
    assert len(read_sheet(path)) == 12


def test_spotcheck_never_overwrites(tmp_path):
    recs = records(40, 0)
    path = tmp_path / "spot.csv"
    path.write_text("filled in by the owner\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        write_spotcheck(recs, pool_for(recs), path, n=30, seed=1, manifest=tmp_path / "M.json")
    assert path.read_text(encoding="utf-8") == "filled in by the owner\n"


def test_spotcheck_verdict_codes():
    assert SPOTCHECK_VERDICTS == ("ok", "actually_correct", "implausible")


def test_usable_distractors_rechecks_accepted_records():
    pool = [item("a", gold="Bouvier", aliases=("Bouvier",)), item("b"), item("c")]
    recs = {
        "a": {"qid": "a", "status": "ok", "wrong_answer": "Bouvier-Smith"},  # passed the old check
        "b": {"qid": "b", "status": "ok", "wrong_answer": "Lyon"},
        "c": {"qid": "c", "status": "failed", "wrong_answer": None},
    }
    assert usable_distractors(recs, pool) == {"b": "Lyon"}


def test_spotcheck_skips_wrong_answers_the_check_now_rejects(tmp_path):
    recs = records(40, 0)
    recs["t0"]["wrong_answer"] = "Paris-Nord"  # contains the gold "Paris"
    path = tmp_path / "spot.csv"
    write_spotcheck(recs, pool_for(recs), path, n=40, seed=1, manifest=tmp_path / "M.json")
    qids = [r["qid"] for r in read_sheet(path)]
    assert len(qids) == 39 and "t0" not in qids


def test_unscorable_questions_are_not_usable():
    assert set(UNSCORABLE) == {"trivia-qw_540"}
    pool = [item("trivia-qw_540", gold="A capella", aliases=("A capella",)), item("b")]
    recs = {
        "trivia-qw_540": {"qid": "trivia-qw_540", "status": "ok", "wrong_answer": "adagio"},
        "b": {"qid": "b", "status": "ok", "wrong_answer": "Lyon"},
    }
    assert usable_distractors(recs, pool) == {"b": "Lyon"}
