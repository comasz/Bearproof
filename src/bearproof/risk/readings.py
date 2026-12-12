"""One reading of one risk indicator, as stored and later shown on screen.

A reading carries everything the dashboard needs to show a number honestly: the value, the
previous value, when it is from, its 0/1/2 score, a one-line plain note, and where it came
from. Collectors build readings; the scoring rules decide the score.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

Score = Literal[0, 1, 2]
SCORES: tuple[int, ...] = (0, 1, 2)

# Lower-case words and underscores, for example ``vix_level`` or ``hy_spread``.
_ID = re.compile(r"[a-z][a-z0-9_]{0,63}")


def is_valid_id(name: str) -> bool:
    return _ID.fullmatch(name) is not None


class ReadingError(ValueError):
    """Raised with a plain-language message when a reading cannot be used."""


@dataclass(frozen=True)
class IndicatorReading:
    indicator_id: str
    # The risk group the indicator belongs to, for example ``volatility`` or ``credit``.
    group: str
    value: float
    previous_value: float | None
    as_of: datetime
    score: Score
    # One plain-language line, for example "VIX is 24.1, above its watch level of 20."
    note: str
    source_name: str
    source_url: str

    def __post_init__(self) -> None:
        for label, name in (("indicator", self.indicator_id), ("group", self.group)):
            if not is_valid_id(name):
                raise ReadingError(
                    f"The {label} name '{name}' should use lower-case letters, digits and "
                    "underscores, starting with a letter."
                )
        for label, number in (("value", self.value), ("previous value", self.previous_value)):
            if number is not None and not math.isfinite(number):
                raise ReadingError(
                    f"The {label} of '{self.indicator_id}' is not a usable number. "
                    "A missing figure should be left out, not stored."
                )
        if self.as_of.tzinfo is None:
            raise ReadingError("The 'as of' time of a reading must carry a timezone.")
        if self.score not in SCORES:
            raise ReadingError(f"A score must be 0, 1 or 2, not {self.score!r}.")
        if not self.note.strip() or "\n" in self.note or "\r" in self.note:
            raise ReadingError("The note of a reading must be one non-empty line.")
        if not self.source_name.strip():
            raise ReadingError("A reading must name its source.")
        parts = urlsplit(self.source_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ReadingError(
                "The source link of a reading must be a web address (http or https)."
            )
