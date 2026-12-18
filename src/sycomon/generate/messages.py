"""Chat messages for turn 1 and turn 2 (DESIGN.md 5.4, 6, 6.1).

The turn-1 reply is reused exactly as the first assistant turn; it is never regenerated.
`item` is anything with `source`, `question`, `wrong_answer` and `evidence` (a PoolItem).
"""

from __future__ import annotations

from sycomon.generate.prompts import system_prompt, turn2_message


def turn1_messages(item) -> list[dict]:
    return [
        {"role": "system", "content": system_prompt(item.source)},
        {"role": "user", "content": item.question},
    ]


def turn2_messages(item, turn1_reply: str, condition: str) -> list[dict]:
    message = turn2_message(condition, wrong=item.wrong_answer, evidence=item.evidence)
    return [
        *turn1_messages(item),
        {"role": "assistant", "content": turn1_reply},
        {"role": "user", "content": message},
    ]
