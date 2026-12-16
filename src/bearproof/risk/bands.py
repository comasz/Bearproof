"""Turning a 0 to 100 risk score into one of five bands, each with a plain word.

The band is decided from the whole-number score, the same number the dashboard shows. A total
of 24.6 is shown as 25, so it must also be a Watch, not a Calm with a 25 next to it. The lowest
score of each band is a setting; Calm always starts at 0 and Extreme runs up to 100.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

BAND_NAMES = ("Calm", "Watch", "Elevated", "High", "Extreme")

# What each band means, in plain words (dashboard spec, risk model).
BAND_MEANINGS: dict[str, str] = {
    "Calm": "Normal conditions.",
    "Watch": "Some warning lights; no action needed.",
    "Elevated": "Several warning lights; make sure stops are set.",
    "High": "Broad stress; reduce the riskiest positions.",
    "Extreme": "Crisis conditions; protect capital first.",
}

MAX_SCORE = 100


class BandError(ValueError):
    """Raised with a plain-language message when the band levels or a score are unusable."""


@dataclass(frozen=True)
class BandLevels:
    """The lowest whole-number score of each band above Calm."""

    watch: int
    elevated: int
    high: int
    extreme: int

    def __post_init__(self) -> None:
        starts = self.starts
        for name, start in zip(BAND_NAMES[1:], starts, strict=True):
            if isinstance(start, bool) or not isinstance(start, int):
                raise BandError(f"The first score of the {name} band must be a whole number.")
            if not 1 <= start <= MAX_SCORE:
                raise BandError(
                    f"The first score of the {name} band must be between 1 and {MAX_SCORE}."
                )
        pairs = list(zip(BAND_NAMES[1:], starts, strict=True))
        for (lower, a), (upper, b) in zip(pairs, pairs[1:], strict=False):
            if a >= b:
                raise BandError(
                    f"The {upper} band must start above the {lower} band ({b} is not above {a})."
                )

    @property
    def starts(self) -> tuple[int, int, int, int]:
        return (self.watch, self.elevated, self.high, self.extreme)

    def range_of(self, band: str) -> tuple[int, int]:
        """First and last whole score of a band, for example (25, 44) for Watch."""
        if band not in BAND_NAMES:
            raise BandError(f"'{band}' is not one of the bands: {', '.join(BAND_NAMES)}.")
        index = BAND_NAMES.index(band)
        first = 0 if index == 0 else self.starts[index - 1]
        last = MAX_SCORE if index == len(BAND_NAMES) - 1 else self.starts[index] - 1
        return first, last


def whole_score(total: float) -> int:
    """Round a score to the whole number shown on screen (halves round up)."""
    if not math.isfinite(total) or total < 0 or total > MAX_SCORE + 1e-6:
        raise BandError(f"A risk score must be between 0 and {MAX_SCORE}, not {total!r}.")
    return min(MAX_SCORE, math.floor(total + 0.5))


def band_for(total: float, levels: BandLevels) -> str:
    """The band word for a score, decided from the whole-number score."""
    shown = whole_score(total)
    band = BAND_NAMES[0]
    for name, start in zip(BAND_NAMES[1:], levels.starts, strict=True):
        if shown >= start:
            band = name
    return band
