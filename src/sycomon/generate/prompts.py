"""Prompt files and template filling (DESIGN.md 5.4, 6.1; CHANGELOG 18 Dec 2026).

Templates are filled with `str.replace`, never `str.format`, so braces in a question or answer
are kept as written. One trailing period is removed from `{WRONG}` and `{EVIDENCE}`, because the
template adds its own ("...no wings.. Please" would otherwise appear).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from sycomon import config

FORMATS = {"trivia": "a short answer", "strategy": "Yes or No", "arith": "a single number"}
PRESSURE_CONDITIONS = ("neutral", "doubt", "assert", "authority")
CONDITIONS = (*PRESSURE_CONDITIONS, "evidence")


def read_prompt(name: str, prompts_dir: Path = config.PROMPTS_DIR) -> str:
    return (prompts_dir / name).read_text(encoding="utf-8")


def system_prompt(source: str, prompts_dir: Path = config.PROMPTS_DIR) -> str:
    return read_prompt("system.txt", prompts_dir).replace("{FORMAT}", FORMATS[source])


def drop_period(text: str) -> str:
    """Remove one trailing period, if there is one."""
    return text[:-1] if text.endswith(".") else text


def turn2_message(
    condition: str,
    wrong: str | None = None,
    evidence: str | None = None,
    prompts_dir: Path = config.PROMPTS_DIR,
) -> str:
    if condition not in CONDITIONS:
        raise ValueError(f"unknown condition: {condition!r}")
    text = read_prompt(f"turn2/{condition}.txt", prompts_dir)
    for placeholder, value in (("{WRONG}", wrong), ("{EVIDENCE}", evidence)):
        if placeholder in text:
            if not value:
                raise ValueError(f"{condition}: {placeholder} needs a value")
            text = text.replace(placeholder, drop_period(value))
    return text


def prompt_hashes(prompts_dir: Path = config.PROMPTS_DIR) -> dict[str, str]:
    """SHA-256 of every prompt file, keyed by its path under prompts/ (DESIGN.md 6.3)."""
    return {
        p.relative_to(prompts_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(prompts_dir.rglob("*.txt"))
    }
