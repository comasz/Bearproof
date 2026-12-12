"""Scoring one indicator value as 0 (calm), 1 (watch) or 2 (danger).

The levels come from settings, never from the code. Each indicator says which direction is
worse: for the fear gauge a higher number is worse, for the yield curve a lower one is. A value
exactly on a level counts as having reached it, and danger wins over watch.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from bearproof.risk.readings import Score, is_valid_id

Direction = Literal["higher_is_worse", "lower_is_worse"]
DIRECTIONS: tuple[str, ...] = ("higher_is_worse", "lower_is_worse")


class ScoringError(ValueError):
    """Raised with a plain-language message when a value cannot be scored."""


@dataclass(frozen=True)
class Threshold:
    direction: Direction
    watch: float
    danger: float

    def __post_init__(self) -> None:
        if self.direction not in DIRECTIONS:
            raise ScoringError(
                f"The direction must be 'higher_is_worse' or 'lower_is_worse', "
                f"not '{self.direction}'."
            )
        if not (math.isfinite(self.watch) and math.isfinite(self.danger)):
            raise ScoringError("The watch and danger levels must be ordinary numbers.")
        if self.direction == "higher_is_worse" and not self.watch < self.danger:
            raise ScoringError(
                "When higher is worse, the watch level must be below the danger level."
            )
        if self.direction == "lower_is_worse" and not self.watch > self.danger:
            raise ScoringError(
                "When lower is worse, the watch level must be above the danger level."
            )


def score_value(value: float, threshold: Threshold) -> Score:
    """Score a value against its levels. A missing value is not scored: leave it out instead."""
    if not math.isfinite(value):
        raise ScoringError("A value that is missing or not a number cannot be scored.")
    if threshold.direction == "higher_is_worse":
        if value >= threshold.danger:
            return 2
        return 1 if value >= threshold.watch else 0
    if value <= threshold.danger:
        return 2
    return 1 if value <= threshold.watch else 0


def score_indicator(thresholds: Mapping[str, Threshold], indicator_id: str, value: float) -> Score:
    """Score ``value`` with the levels set for ``indicator_id`` in the settings."""
    if not is_valid_id(indicator_id):
        raise ScoringError(f"'{indicator_id}' is not a valid indicator name.")
    found = thresholds.get(indicator_id)
    if found is None:
        raise ScoringError(
            f"No watch and danger levels are set for '{indicator_id}'. "
            f"Add a [risk.thresholds.{indicator_id}] section to your settings file."
        )
    return score_value(value, found)
