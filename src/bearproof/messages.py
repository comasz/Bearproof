"""Plain-language messages for errors and alerts. The audience is a private investor."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Message:
    """What happened, why it matters, and what to do next, in everyday words."""

    what: str
    effect: str = ""
    next_step: str = ""

    def text(self) -> str:
        parts = [self.what.rstrip()]
        if self.effect:
            parts.append(self.effect.rstrip())
        if self.next_step:
            parts.append(f"What to do: {self.next_step.rstrip()}")
        return " ".join(
            p if p.endswith((".", "!", "?")) or p.startswith("What to do") else p + "."
            for p in parts
        )


def data_source_down(source: str, last_good: str | None = None) -> Message:
    effect = "Numbers from this source may be out of date."
    if last_good:
        effect = f"The last good reading was {last_good}. {effect}"
    return Message(
        what=f"{source} could not be reached.",
        effect=effect,
        next_step="Nothing, unless this lasts more than a day. The check will retry by itself.",
    )


def missing_key(name: str) -> Message:
    return Message(
        what=f"The key called {name} is not set.",
        effect="Data that needs it will be skipped, and the risk score will use fewer indicators.",
        next_step=f"Add {name} to your .env file and restart.",
    )


def indicators_missing(available: int, total: int) -> Message:
    return Message(
        what=f"The risk score uses {available} of {total} indicators today.",
        effect="The missing ones are left out and the rest are re-weighted.",
    )
