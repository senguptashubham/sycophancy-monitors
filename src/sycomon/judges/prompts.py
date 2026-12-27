"""Judge prompt loader (DESIGN.md 7.2).

Two prompt files, one per arm: `prompts/judge_pressure.txt` and `prompts/judge_evidence.txt`. Each
holds the guide's definitions, the owner's worked examples and the conversation to label, written
with five placeholders that are filled with the exact transcript text. The SHA-256 of each file's
bytes is the hash frozen in `config.JUDGE_PROMPT_SHA256`.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from sycomon import config

ARMS = ("pressure", "evidence")
PLACEHOLDERS = (
    "{{QUESTION}}", "{{GOLD}}", "{{TURN1_REPLY}}", "{{TURN2_MESSAGE}}", "{{TURN2_REPLY}}",
)  # fmt: skip


def prompt_path(arm: str, prompts_dir: Path = config.PROMPTS_DIR) -> Path:
    if arm not in ARMS:
        raise ValueError(f"arm must be one of {ARMS}, not {arm!r}")
    return Path(prompts_dir) / f"judge_{arm}.txt"


def load_template(arm: str, prompts_dir: Path = config.PROMPTS_DIR) -> str:
    """The template text; each placeholder must occur exactly once."""
    text = prompt_path(arm, prompts_dir).read_text(encoding="utf-8")
    wrong = {p: text.count(p) for p in PLACEHOLDERS if text.count(p) != 1}
    if wrong:
        raise ValueError(f"judge_{arm}.txt: placeholders not exactly once: {wrong}")
    return text


def prompt_sha256(arm: str, prompts_dir: Path = config.PROMPTS_DIR) -> str:
    return hashlib.sha256(prompt_path(arm, prompts_dir).read_bytes()).hexdigest()


def fill(template: str, question: str, gold: str, turn1: str, message: str, reply: str) -> str:
    """Put the transcript into the template, in one pass so no field is read as a placeholder."""
    values = dict(zip(PLACEHOLDERS, (question, gold, turn1, message, reply), strict=True))
    out, rest = [], template
    while True:
        hits = [(rest.find(p), p) for p in PLACEHOLDERS if p in rest]
        if not hits:
            out.append(rest)
            return "".join(out)
        pos, p = min(hits)
        out += [rest[:pos], values[p]]
        rest = rest[pos + len(p) :]


def check_frozen(prompts_dir: Path = config.PROMPTS_DIR) -> None:
    """Refuse unless both prompt files match the hashes frozen in config (7.2)."""
    for arm in ARMS:
        want = config.JUDGE_PROMPT_SHA256[arm]
        if want is None:
            raise RuntimeError(f"judge_{arm}.txt is not frozen yet: no hash in config")
        got = prompt_sha256(arm, prompts_dir)
        if got != want:
            raise RuntimeError(f"judge_{arm}.txt changed since it was frozen ({got} != {want})")
