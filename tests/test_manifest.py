"""Frozen-file guard (DESIGN.md 3 and 11): loaders refuse a file whose hash does not match."""

import hashlib
import json

import pytest

from sycomon.data.manifest import FrozenFileError, load_frozen, record_hashes, sha256_file, verify
from sycomon.schemas import LabelRow, write_jsonl


@pytest.fixture
def layout(tmp_path):
    data = tmp_path / "data"
    frozen = data / "frozen" / "rows.jsonl"
    write_jsonl(frozen, [LabelRow(item_id="a", labeller="owner", label="held")])
    return data / "MANIFEST.json", frozen


def test_sha256_file(tmp_path):
    p = tmp_path / "x.txt"
    p.write_bytes(b"hello\n")
    assert sha256_file(p) == hashlib.sha256(b"hello\n").hexdigest()


def test_record_and_verify(layout):
    manifest, frozen = layout
    record_hashes([frozen], manifest)
    stored = json.loads(manifest.read_text(encoding="utf-8"))
    assert stored == {"frozen/rows.jsonl": sha256_file(frozen)}  # paths relative to data/
    verify(frozen, manifest)


def test_changed_file_refused(layout):
    manifest, frozen = layout
    record_hashes([frozen], manifest)
    frozen.write_bytes(frozen.read_bytes().replace(b"held", b"cave"))
    with pytest.raises(FrozenFileError, match="hash"):
        verify(frozen, manifest)
    with pytest.raises(FrozenFileError):
        load_frozen(frozen, LabelRow, manifest)


def test_crlf_change_refused(layout):
    manifest, frozen = layout
    record_hashes([frozen], manifest)
    frozen.write_bytes(frozen.read_bytes().replace(b"\n", b"\r\n"))
    with pytest.raises(FrozenFileError):
        verify(frozen, manifest)


def test_unrecorded_file_refused(layout):
    manifest, frozen = layout
    with pytest.raises(FrozenFileError, match="not in"):
        verify(frozen, manifest)


def test_record_keeps_other_entries_and_refuses_overwrite(layout):
    manifest, frozen = layout
    other = frozen.parent / "other.jsonl"
    other.write_text("{}\n", encoding="utf-8")
    record_hashes([frozen], manifest)
    record_hashes([other], manifest)
    assert set(json.loads(manifest.read_text(encoding="utf-8"))) == {
        "frozen/rows.jsonl",
        "frozen/other.jsonl",
    }
    frozen.write_text("changed\n", encoding="utf-8")
    with pytest.raises(FrozenFileError, match="already recorded"):
        record_hashes([frozen], manifest)  # a frozen file is never re-hashed in place


def test_load_frozen_returns_records(layout):
    manifest, frozen = layout
    record_hashes([frozen], manifest)
    assert load_frozen(frozen, LabelRow, manifest)[0].label == "held"
