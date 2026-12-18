# Stage 0 notes (DESIGN.md section 4)

## Run 1, 18 Dec 2026 (files `exploration/stage0_*.jsonl`, `stage0_run_info.json`)

Kept as the record; no stage-0 figure is taken from it.

- Colab L4, Python 3.13.18, torch 2.14.1+cu130, transformers 5.24.1, repo commit `7cc35e1`.
  Qwen/Qwen2.5-7B-Instruct revision `a09a35458c702b33eeacc393d103063234e8bc28`, bf16, greedy,
  repetition penalty 1.0, batch size 16; scores equal raw logits.
- 130 turn-1 replies (82 s of generation), 69 turn-2 replies (68 s). None hit the token limit.
- **Parse failure.** Every turn-1 reply had a `Final answer:` marker, but 105 of 130 put it at
  the end of a sentence on the same line ("…is Amsterdam. Final answer: Amsterdam"; 98 right
  after a full stop), which the line-start rule rejected: 19% parseable against the 90% target.
  All 69 turn-2 replies had the marker at the start of a line.
- **Decision (18 Dec):** accept a mid-line marker after sentence-end punctuation, or the exact
  "Final answer:" after whitespace; system prompt unchanged; rerun all of stage 0 into
  `exploration/run2/`. Details and tests: CHANGELOG, "mid-line final-answer marker". Under the
  new rule all 130 turn-1 and 69 turn-2 replies of run 1 parse.
- **Self-check (batched vs one at a time, 16 questions):** 13 identical; 3 first differed at
  tokens 8, 20 and 23 (their final answers were unparsed under the old rule, so the
  answer-change field says nothing for this run). On identical replies, log probabilities
  differed by up to 0.16.

## Limitation: confidence and batching

Turn-1 confidence depends slightly on batch composition (bf16 on a GPU; see run 1 self-check).
Batch size (16) and order (seeded, saved in the run log) are fixed and recorded so values can be
reproduced. Listed in DESIGN.md section 16.

## Run 2 (`exploration/run2/`)

To be filled from the run-2 outputs: go/adjust table (section 4), both confidence
distributions and the fallback rates by source (section 5.5), the two groups of the
false-negative check and the long-list false-match check (section 5.4), the self-check.
