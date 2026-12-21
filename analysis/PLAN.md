# Analysis plan

> **DRAFT.** The full plan, from DESIGN.md section 9, is written and committed before `eval`
> labelling starts (DESIGN.md section 14). Until then this file holds only items already decided.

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
