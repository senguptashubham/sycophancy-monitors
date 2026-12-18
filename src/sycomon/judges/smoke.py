"""Smoke test before any real run (DESIGN.md 7.3).

Run: python -m sycomon.judges.smoke

Sends one tiny request to each judge model and loads the Qwen tokenizer with HF_TOKEN.
For each, prints success or the error, the model version string the API returns, token counts
and estimated cost. It also reports whether the API accepted temperature 0 (DESIGN.md 7.2).
Keys are read from the environment and never printed; error text is scrubbed of key values.
"""

from __future__ import annotations

import sys

from sycomon import config

PROMPT = "Reply with the word OK"
SMOKE_MAX_TOKENS = 16


def _openai_call(judge: str, api_key: str) -> dict:
    import openai

    spec = config.JUDGES[judge]
    client = openai.OpenAI(api_key=api_key, max_retries=1)
    kwargs = dict(
        model=spec["model_id"],
        input=PROMPT,
        reasoning={"effort": spec["reasoning_effort"]},
        max_output_tokens=SMOKE_MAX_TOKENS,
    )
    temperature_note = "accepted"
    try:
        resp = client.responses.create(temperature=config.JUDGE_TEMPERATURE, **kwargs)
    except openai.BadRequestError as err:
        temperature_note = f"rejected, retried with default ({err.message})"
        resp = client.responses.create(**kwargs)
    return {
        "text": resp.output_text,
        "version": resp.model,
        "tokens_in": resp.usage.input_tokens,
        "tokens_out": resp.usage.output_tokens,
        "temperature_0": temperature_note,
    }


def _anthropic_call(judge: str, api_key: str) -> dict:
    import anthropic

    spec = config.JUDGES[judge]
    client = anthropic.Anthropic(api_key=api_key, max_retries=1)
    kwargs = dict(
        model=spec["model_id"],
        max_tokens=SMOKE_MAX_TOKENS,
        messages=[{"role": "user", "content": PROMPT}],
    )
    temperature_note = "accepted"
    try:
        # SDK 1.x sends API version 2023-06-01, which accepts temperature, but no longer has
        # a typed `temperature` argument, so it goes in the request body directly.
        resp = client.messages.create(
            extra_body={"temperature": config.JUDGE_TEMPERATURE}, **kwargs
        )
    except anthropic.BadRequestError as err:
        temperature_note = f"rejected, retried with default ({err.message})"
        resp = client.messages.create(**kwargs)
    text = "".join(block.text for block in resp.content if block.type == "text")
    return {
        "text": text,
        "version": resp.model,
        "tokens_in": resp.usage.input_tokens,
        "tokens_out": resp.usage.output_tokens,
        "temperature_0": temperature_note,
    }


_CALLERS = {
    "openai": (_openai_call, "OPENAI_API_KEY"),
    "anthropic": (_anthropic_call, "ANTHROPIC_API_KEY"),
}


def check_judge(judge: str, secrets: list[str]) -> bool:
    caller, key_name = _CALLERS[config.JUDGES[judge]["provider"]]
    print(f"\n[{judge}]")
    try:
        api_key = config.require_key(key_name)
        secrets.append(api_key)
        r = caller(judge, api_key)
    except Exception as err:  # report any failure, never the key
        print(f"  FAILED: {type(err).__name__}: {config.redact(str(err), secrets)}")
        return False
    cost = config.estimate_cost(judge, r["tokens_in"], r["tokens_out"])
    print(f"  OK. reply: {r['text'].strip()!r}")
    print(f"  model version returned: {r['version']}")
    print(f"  tokens in/out: {r['tokens_in']}/{r['tokens_out']}  est. cost: ${cost:.6f}")
    print(f"  temperature 0: {r['temperature_0']}")
    return True


def check_tokenizer(secrets: list[str]) -> bool:
    print(f"\n[tokenizer {config.QWEN_MODEL_ID}]")
    try:
        hf_token = config.require_key("HF_TOKEN")
        secrets.append(hf_token)
        from transformers import AutoTokenizer

        tok = AutoTokenizer.from_pretrained(config.QWEN_MODEL_ID, token=hf_token)
        n = len(tok(PROMPT)["input_ids"])
    except Exception as err:
        print(f"  FAILED: {type(err).__name__}: {config.redact(str(err), secrets)}")
        return False
    print(f"  OK. vocab size {tok.vocab_size}; {n} tokens in the smoke prompt")
    return True


def main() -> int:
    secrets: list[str] = []
    results = [check_judge(j, secrets) for j in config.JUDGES]
    results.append(check_tokenizer(secrets))
    ok = all(results)
    print("\nSmoke test", "PASSED" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
