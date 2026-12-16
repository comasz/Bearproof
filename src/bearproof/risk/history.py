"""One day of risk score, kept so the trend of the total and of every group can be charted.

A day holds the total, its band, the points of every group, and how many indicators were
available. A day on which no total could be given is kept too, with the reason, so a chart shows
a gap instead of a made-up number and the owner can see why.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from bearproof.risk.bands import BAND_NAMES, BandLevels, band_for
from bearproof.risk.weighting import RiskScore


class HistoryError(ValueError):
    """Raised with a plain-language message when a day of score history cannot be kept."""


@dataclass(frozen=True)
class GroupDay:
    group: str
    weight: float
    # What the group added to the total, including any weight spread from groups without data.
    points: float
    # Whole-number points that add up to the whole-number total, or None without a total.
    shown_points: int | None
    # Average of the group's 0/1/2 scores, or None when it had no usable indicator.
    average: float | None
    available: int
    expected: int


@dataclass(frozen=True)
class DailyScore:
    day: date
    total: float | None
    shown_total: int | None
    band: str | None
    available: int
    expected: int
    covered_weight_percent: float
    unavailable_reason: str | None
    computed_at: datetime
    groups: tuple[GroupDay, ...]

    def __post_init__(self) -> None:
        if self.computed_at.tzinfo is None:
            raise HistoryError("The time a score was worked out must carry a timezone.")
        if self.total is None:
            if self.shown_total is not None or self.band is not None:
                raise HistoryError("A day without a total cannot have a shown score or a band.")
            if not (self.unavailable_reason or "").strip():
                raise HistoryError("A day without a total must say why in plain words.")
        else:
            if self.shown_total is None or self.band not in BAND_NAMES:
                raise HistoryError("A day with a total needs its shown score and its band.")
            if any(g.shown_points is None for g in self.groups):
                raise HistoryError("Every group of a day with a total needs its shown points.")
            if sum(g.shown_points or 0 for g in self.groups) != self.shown_total:
                raise HistoryError("The group points of a day must add up to its total.")
        names = [g.group for g in self.groups]
        if len(set(names)) != len(names):
            raise HistoryError("A group can appear only once on a day.")

    def group(self, name: str) -> GroupDay | None:
        return next((g for g in self.groups if g.group == name), None)


@dataclass(frozen=True)
class ScoreChange:
    """How the shown total moved since the last earlier day that had one."""

    change: int  # positive means the risk went up
    since: date


def daily_score(
    day: date, score: RiskScore, levels: BandLevels, computed_at: datetime
) -> DailyScore:
    """Turn a computed score into the record kept for ``day``."""
    shown = score.whole_total
    whole = score.whole_points()
    band = None if score.total is None else band_for(score.total, levels)
    groups = tuple(
        GroupDay(
            group=g.group,
            weight=g.weight,
            points=g.points,
            shown_points=whole.get(g.group),
            average=g.average,
            available=g.available,
            expected=g.expected,
        )
        for g in score.groups
    )
    return DailyScore(
        day=day,
        total=score.total,
        shown_total=shown,
        band=band,
        available=score.available,
        expected=score.expected,
        covered_weight_percent=score.covered_weight_percent,
        unavailable_reason=score.unavailable_reason,
        computed_at=computed_at,
        groups=groups,
    )
