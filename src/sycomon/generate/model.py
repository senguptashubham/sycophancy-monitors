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


def load_model(token: str, model_id: str = config.QWEN_MODEL_ID, device: str = "cuda"):
    """Qwen in bf16 on the GPU, tokenizer padding on the left (batched generation)."""
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tok = AutoTokenizer.from_pretrained(model_id, token=token, padding_side="left")
    model = AutoModelForCausalLM.from_pretrained(
        model_id, token=token, dtype=getattr(torch, config.QWEN_DTYPE)
    )
    model.to(device).eval()
    return model, tok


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
        "revision": getattr(model.config, "_commit_hash", None),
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
