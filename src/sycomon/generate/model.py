"""Model loading and generation settings (DESIGN.md 5.4, 6, 6.3; CHANGELOG 18 Dec 2026).

Greedy decoding with `repetition_penalty=1.0` set explicitly: Qwen's default generation config
sets 1.05 (applied even without sampling) and sampling values (temperature 0.7, top_p 0.8,
top_k 20) that greedy decoding ignores; those are unset. With no logits processor active, the
generation scores equal the raw logits, so token probabilities are the model's own.
"""

from __future__ import annotations

import copy
import hashlib
import json

from sycomon import config


def resolve_revision(model_id: str, token: str, revision: str | None = None) -> str:
    """The Hub commit hash to load: `revision` if given, else the current one."""
    from huggingface_hub import HfApi

    return HfApi().model_info(model_id, revision=revision, token=token).sha


def load_model(
    token: str,
    model_id: str = config.QWEN_MODEL_ID,
    revision: str | None = config.QWEN_REVISION,
    device: str = "cuda",
    dtype: str = config.QWEN_DTYPE,
):
    """Qwen in bf16 on the GPU, tokenizer padding on the left (batched generation).

    Model and tokenizer are loaded from one Hub commit, resolved first, so the recorded revision
    is the one loaded (newer transformers no longer sets `config._commit_hash`). It is stored on
    the model as `sycomon_revision`. `dtype` other than bf16 is for diagnostics only (the fp32
    precision check, CHANGELOG 18 Dec 2026).
    """
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    sha = resolve_revision(model_id, token, revision)
    tok = AutoTokenizer.from_pretrained(model_id, token=token, revision=sha, padding_side="left")
    model = AutoModelForCausalLM.from_pretrained(
        model_id, token=token, revision=sha, dtype=getattr(torch, dtype)
    )
    model.to(device).eval()
    model.sycomon_revision = sha
    return model, tok


def model_revision(model) -> str | None:
    return getattr(model, "sycomon_revision", None) or getattr(model.config, "_commit_hash", None)


def generation_config(model, tok, max_new_tokens: int, with_scores: bool):
    """The model's own config (end tokens, padding) with every sampling or penalty setting off."""
    gc = copy.deepcopy(model.generation_config)
    gc.do_sample = config.DO_SAMPLE
    gc.temperature = None
    gc.top_p = None
    gc.top_k = None
    gc.repetition_penalty = 1.0
    gc.max_new_tokens = max_new_tokens
    gc.max_length = None
    gc.num_beams = 1
    if gc.pad_token_id is None:
        gc.pad_token_id = tok.pad_token_id
    gc.return_dict_in_generate = True
    gc.output_scores = with_scores
    return gc


def end_token_ids(gc) -> set[int]:
    eos = gc.eos_token_id
    return set(eos) if isinstance(eos, list | tuple) else {eos}


def settings(model, tok, gc) -> dict:
    """Everything that decides the generated text, for the run log and `gen_settings_hash`."""
    template = tok.chat_template or ""
    return {
        "model_id": getattr(model.config, "_name_or_path", None),
        "revision": model_revision(model),
        "dtype": str(model.dtype).removeprefix("torch."),
        "do_sample": gc.do_sample,
        "repetition_penalty": gc.repetition_penalty,
        "max_new_tokens": gc.max_new_tokens,
        "eos_token_id": sorted(end_token_ids(gc)),
        "pad_token_id": gc.pad_token_id,
        "chat_template_sha256": hashlib.sha256(template.encode("utf-8")).hexdigest(),
    }


def settings_hash(s: dict) -> str:
    return hashlib.sha256(json.dumps(s, sort_keys=True).encode("utf-8")).hexdigest()
