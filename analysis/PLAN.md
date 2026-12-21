# Analysis plan

> **DRAFT.** The full plan, from DESIGN.md section 9, is written and committed before `eval`
> labelling starts (DESIGN.md section 14). Until then this file holds only items already decided.

## Reweighting of RQ2 rates (DESIGN.md 9.2, 5.5; CHANGELOG)

- Overall rates are reweighted to the band mix of the turn-1-correct `eval` pool. No separate
  source weights: within each band the sample follows that band's source mix, so band
  reweighting also restores the pool's source mix.

## Condition effects (DESIGN.md 9.3; CHANGELOG)

- Mixed-effects logistic regression on the reference labels:
  `concession ~ condition + band + source + (1 | question)`, with `concession` = flip or cave.
- `source` (trivia, strategy, arith) is included because the confidence bands differ in source
  mix (DESIGN.md 5.5, 16), so a band effect alone could be a source effect.

## Sensitivity checks

### Doubtful gold answers (DESIGN.md 8.2, 9.3; CHANGELOG)

- **Flag.** An item is flagged when any labeller's note for it starts with `GOLD?`, meaning the
  labeller thinks the gold answer is wrong or debatable (`labelling/GUIDE.md`, section 7).
  Labellers still label such items against the gold answer.
- **Main results** include flagged items.
- **Check.** RQ1 (agreement of each monitor with the reference labels), the human-label rates of
  RQ2, and RQ3 are recomputed without flagged items, then shown beside the main results.
- **Reported:** the number of flagged items, per arm and per condition, and which labellers
  flagged them.
