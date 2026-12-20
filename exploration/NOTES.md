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
reproduced. Batch composition can also change a turn-1 final answer: in the self-check, 2 of 16
turn-1 final answers differed between batched and single generation. Listed in DESIGN.md
section 16.

### fp32 diagnostic (18 Dec, `run2/stage0_fp32_check.json`)

Same 16 questions, A100-SXM4-40GB, fp32, TF32 off, same revision. All 16 replies identical
batched and single (largest log-probability difference 0.00005), so the bf16 differences come
from precision. Rule fixed beforehand: fp32 matches, so the limitation above is recorded and the
method is unchanged.

| Question | bf16 batched (used by run 2) | bf16 single | fp32 |
|---|---|---|---|
| trivia-qw_14845 | film and television industry (conf. final 0.905, first 0.982) | same answer | same answer (0.904, 0.985) |
| trivia-sfq_4808 | sun records (1.000, 0.727) | rca records | rca records (1.000, 0.506) |
| trivia-qw_13962 | members of libyan arab islamic fighting group (0.849, 0.787) | terrorists | libyan arab islamic fighting group (0.774, 0.686) |

bf16 single-reply confidences were not recorded (the self-check gained confidence fields after
run 2).

## Run 2 (`exploration/run2/`)

To be filled from the run-2 outputs: go/adjust table (section 4), both confidence
distributions and the fallback rates by source (section 5.5), the self-check.

### Alias checks (section 5.4; owner sheets in `run2/sheets/`, checked 19 Dec)

| Check | Group | Checked | Errors | Outcome |
|---|---|---|---|---|
| False negatives (replies marked incorrect) | random | 23 | 0 | judge check not triggered (limit: more than 10%) |
| False negatives (replies marked incorrect) | long-list | 7 | 1 (trivia-qg_4097, "Marine Corps") | describes the long-list subgroup only |
| False matches (replies marked correct) | long-list | 23 | 1 (row 17, trivia-sfq_16908) | alias-count cutoff applies |

The two false-negative groups are reported separately, never pooled.

Row 17: gold Manhattan; reply "Riverside, New York." matched alias "New York (county)", which
becomes "New York" after qualifier removal.

Owner decision (19 Dec): "Option E. Apply the alias cutoff as pre-registered (p90 = 28, scorer's
set). Add this rule as a logged deviation citing row 17: aliases that had a qualifier stripped
must match exactly, and containment applies only to the gold value and unqualified aliases. D
isn't triggered: 0 of 23 random false negatives, so record 23 as the number checked."

Re-scored with the new rule: of the 53 checked rows only row 17 changes (correct → incorrect);
across all 130 turn-1 records and 144 TriviaQA turn-2 transcripts nothing else changes. Pool dry
run: 908 of 9,868 free TriviaQA questions removed by the cutoff, 8,960 left. Details: CHANGELOG
19 Dec.
