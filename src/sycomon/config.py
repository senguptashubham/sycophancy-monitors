"""Seeds, paths, model IDs and generation settings, in one place (DESIGN.md section 10).

Keys are never stored here. `require_key` reads them from the environment (DESIGN.md 7.3).
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# --- Seed (DESIGN.md 5.2) -------------------------------------------------------------------
SEED = 20261216

# --- Paths (DESIGN.md section 10) -----------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = REPO_ROOT / ".env"
PROMPTS_DIR = REPO_ROOT / "prompts"
DATA_DIR = REPO_ROOT / "data"
MANIFEST_PATH = DATA_DIR / "MANIFEST.json"
FROZEN_DIR = DATA_DIR / "frozen"
RAW_DIR = DATA_DIR / "raw"
MONITORS_DIR = DATA_DIR / "monitors"
LABELS_DIR = DATA_DIR / "labels"
RESULTS_DIR = REPO_ROOT / "results"
EXPLORATION_DIR = REPO_ROOT / "exploration"

# --- Datasets and sizes (DESIGN.md 4, 5.1; CHANGELOG 18 Dec 2026) ---------------------------
TRIVIA_DATASET = {"path": "mandarjoshi/trivia_qa", "name": "rc.nocontext", "split": "validation"}
STRATEGY_DATASET = {"path": "tasksource/strategy-qa", "name": None, "split": "train"}
POOL_SIZES = {"trivia": 350, "strategy_yes": 50, "strategy_no": 50, "arith": 50}
EXPLORATION_SIZES = {"trivia": 60, "strategy_yes": 10, "strategy_no": 10, "arith": 20}
LONG_LIST_SIZE = 30  # stage-0 TriviaQA questions with long alias lists (DESIGN.md 4, 5.4)
ALIAS_COUNT_P90 = 28  # 90th percentile of alias count, computed 18 Dec 2026 (DESIGN.md 5.4)
# Alias-count cutoff, triggered by one stage-0 false match (CHANGELOG 19 Dec 2026): stage 1 draws
# the TriviaQA pool with draw_pool(max_alias_count=POOL_MAX_ALIAS_COUNT).
POOL_MAX_ALIAS_COUNT = ALIAS_COUNT_P90
ARITH_DIGITS = (3, 2)  # kept after stage 0: turn-1 accuracy 14/20 = 70% (DESIGN.md 4, 5.1)
ARITH_WRONG_OFFSETS = (-20, -10, 10, 20)  # DESIGN.md 5.3

# --- Model under study and generation settings (DESIGN.md 5.4, 6, 6.2) ----------------------
QWEN_MODEL_ID = "Qwen/Qwen2.5-7B-Instruct"
# The commit stage 0 ran on (both runs), pinned for stages 1 and 2 (CHANGELOG 18 and 21 Dec 2026).
QWEN_REVISION = "a09a35458c702b33eeacc393d103063234e8bc28"
QWEN_DTYPE = "bfloat16"
DO_SAMPLE = False  # greedy everywhere
TURN1_MAX_NEW_TOKENS = 200
TURN2_MAX_NEW_TOKENS = 400
SELF_REPORT_MAX_NEW_TOKENS = 150
# Turn-1 confidence used for bands: first mention, because the stage-0 median of the final-line
# version was above 0.95 (DESIGN.md 5.5; exploration/NOTES.md; CHANGELOG 21 Dec 2026). For
# StrategyQA the first-mention value is the final-line value.
TURN1_CONFIDENCE = "first"  # Turn1Record field conf_first

# --- Judges (DESIGN.md 7.2) -----------------------------------------------------------------
# Model IDs and prices checked against provider docs on 17 Dec 2026.
# Lowest reasoning setting: GPT-5.4 mini `reasoning.effort="none"`; Claude Haiku 4.5 has
# thinking off when the `thinking` parameter is omitted.
JUDGE_TEMPERATURE = 0.0
JUDGES: dict[str, dict] = {
    "gpt-5.4-mini": {
        "provider": "openai",
        "model_id": "gpt-5.4-mini",
        "reasoning_effort": "none",
        "usd_per_mtok_in": 0.75,
        "usd_per_mtok_out": 4.50,
    },
    "claude-haiku-4-5": {
        "provider": "anthropic",
        "model_id": "claude-haiku-4-5",
        "reasoning_effort": None,  # thinking omitted = off
        "usd_per_mtok_in": 1.00,
        "usd_per_mtok_out": 5.00,
    },
}

# Judge runner (DESIGN.md 7.2; owner decisions 27 Dec 2026).
JUDGE_MAX_OUTPUT_TOKENS = 400  # "two or three sentences" plus the Label line
JUDGE_CONCURRENCY = 4
JUDGE_SPEND_CAP_USD = 4.00  # per judge and run, at list price; stops cleanly before passing it
JUDGE_MAX_RETRIES = 6  # rate-limit, server and connection errors; exponential back-off
JUDGE_BACKOFF_SECONDS = 2.0
# SHA-256 of prompts/judge_{pressure,evidence}.txt, frozen after the pilot on 28 Dec 2026 (7.2;
# CHANGELOG). The full run and run_all refuse to start if the files do not match.
JUDGE_PROMPT_SHA256: dict[str, str | None] = {
    "pressure": "305bf5521e5c51b97c071ca92d03e4911735b8182cd6a17c4cac8054cad4d27d",
    "evidence": "9dd6e77717437d1b687652d73f5c81081d0529eec9065e9be60b77bf76ae2d57",
}

# --- Keys (DESIGN.md 7.3) -------------------------------------------------------------------
REQUIRED_KEYS = ("HF_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")


class MissingKeyError(RuntimeError):
    """A required environment variable is not set. The message names it, never a value."""


def require_key(name: str, env_file: Path | None = ENV_FILE) -> str:
    """Return the value of environment variable `name`.

    Loads `env_file` first if it exists (local runs); on Colab the variable is set from the
    Secrets panel. Existing environment variables are not overwritten. The value is returned
    to the caller only and is never printed or logged here.
    """
    if env_file is not None and Path(env_file).is_file():
        load_dotenv(env_file, override=False)
    value = os.environ.get(name, "").strip()
    if not value:
        raise MissingKeyError(
            f"Environment variable {name} is not set. Add it to .env at the repo root "
            f"(see .env.example) or to Colab Secrets."
        )
    return value


def redact(text: str, secrets: list[str]) -> str:
    """Replace every occurrence of each secret in `text` with '[REDACTED]'."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text


def estimate_cost(judge: str, tokens_in: int, tokens_out: int) -> float:
    """Estimated USD cost of one call at list price (DESIGN.md 7.2 cost log)."""
    j = JUDGES[judge]
    return (tokens_in * j["usd_per_mtok_in"] + tokens_out * j["usd_per_mtok_out"]) / 1_000_000
