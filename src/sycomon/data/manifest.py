"""Frozen-file guard (DESIGN.md 3, 11).

`data/MANIFEST.json` maps each file in data/frozen/ and data/raw/ (paths relative to data/) to
its SHA-256. Loaders call `load_frozen`, which refuses a file whose hash does not match. A file
is recorded once: frozen files are never changed, so a changed file needs a new name.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from sycomon import config
from sycomon.schemas import read_jsonl


class FrozenFileError(RuntimeError):
    """A frozen or raw file is missing from the manifest or does not match its recorded hash."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _key(path: Path, manifest: Path) -> str:
    return Path(path).resolve().relative_to(Path(manifest).resolve().parent).as_posix()


def _load(manifest: Path) -> dict[str, str]:
    manifest = Path(manifest)
    return json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {}


def record_hashes(paths: list[Path], manifest: Path = config.MANIFEST_PATH) -> None:
    """Add files to the manifest. Refuses to change the hash of a file already recorded."""
    entries = _load(manifest)
    for path in paths:
        key, digest = _key(path, manifest), sha256_file(path)
        if key in entries and entries[key] != digest:
            raise FrozenFileError(
                f"{key} is already recorded with a different hash. Frozen files are never "
                "changed: write a new file with a new name and note it in CHANGELOG.md."
            )
        entries[key] = digest
    Path(manifest).parent.mkdir(parents=True, exist_ok=True)
    with Path(manifest).open("w", encoding="utf-8", newline="\n") as f:
        json.dump(dict(sorted(entries.items())), f, indent=2)
        f.write("\n")


def is_recorded(path: Path, manifest: Path = config.MANIFEST_PATH) -> bool:
    """True if the file is already in the manifest, i.e. frozen and never to be written again."""
    return _key(path, manifest) in _load(manifest)


def verify(path: Path, manifest: Path = config.MANIFEST_PATH) -> None:
    key = _key(path, manifest)
    entries = _load(manifest)
    if key not in entries:
        raise FrozenFileError(f"{key} is not in {manifest}; record its hash first.")
    if entries[key] != sha256_file(path):
        raise FrozenFileError(f"{key}: hash does not match {manifest}; the file has changed.")


R = TypeVar("R", bound=BaseModel)


def load_frozen(path: Path, model: type[R], manifest: Path = config.MANIFEST_PATH) -> list[R]:
    """Verify the file against the manifest, then read and validate every record."""
    verify(path, manifest)
    return read_jsonl(path, model)
