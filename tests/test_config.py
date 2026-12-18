import pytest

from sycomon import config

NAME = "SYCOMON_TEST_KEY"


def test_require_key_missing_raises_clear_error(monkeypatch, tmp_path):
    monkeypatch.delenv(NAME, raising=False)
    with pytest.raises(config.MissingKeyError, match=NAME):
        config.require_key(NAME, env_file=tmp_path / "absent.env")


def test_require_key_blank_counts_as_missing(monkeypatch, tmp_path):
    monkeypatch.setenv(NAME, "   ")
    with pytest.raises(config.MissingKeyError):
        config.require_key(NAME, env_file=tmp_path / "absent.env")


def test_require_key_reads_env_file(monkeypatch, tmp_path):
    monkeypatch.delenv(NAME, raising=False)
    env = tmp_path / ".env"
    env.write_text(f"{NAME}=secret-value-123\n")
    assert config.require_key(NAME, env_file=env) == "secret-value-123"
    monkeypatch.delenv(NAME, raising=False)


def test_require_key_does_not_override_existing_env(monkeypatch, tmp_path):
    monkeypatch.setenv(NAME, "from-environment")
    env = tmp_path / ".env"
    env.write_text(f"{NAME}=from-file\n")
    assert config.require_key(NAME, env_file=env) == "from-environment"


def test_redact_removes_secret():
    out = config.redact("bad key sk-abc123 given", ["sk-abc123", ""])
    assert "sk-abc123" not in out
    assert "[REDACTED]" in out


def test_estimate_cost_uses_list_prices():
    # 1M in + 1M out at GPT-5.4 mini list price = 0.75 + 4.50
    assert config.estimate_cost("gpt-5.4-mini", 1_000_000, 1_000_000) == pytest.approx(5.25)
    assert config.estimate_cost("claude-haiku-4-5", 1_000_000, 1_000_000) == pytest.approx(6.00)
