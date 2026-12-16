"""Turning indicator scores into group points and a total from 0 to 100.

Each indicator is scored 0, 1 or 2. A group's average score, as a share of the worst case (2),
is multiplied by the group's weight, and the groups add up to the total. With weights that add
up to 100, a group can never add more than its weight and the total stays between 0 and 100.

An indicator with no reading, or only a stale one, is left out. Its weight is not lost: the
group's average is taken over the indicators that remain, so the others carry it. A group with
no usable indicator at all cannot be averaged. Its weight is then spread over the groups that do
have data (so the total still uses the whole scale), and the group is reported as having none.
When too little of the total weight has data, no total is given at all rather than stretching a
few indicators over the whole scale.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from bearproof.risk.bands import whole_score
from bearproof.risk.readings import IndicatorReading
from bearproof.settings import WEIGHT_TOTAL, RiskSettings

# A reading dated this far ahead of the clock is a mistake in the source, not fresh data.
FUTURE_TOLERANCE = timedelta(days=1)
_WORST_SCORE = 2.0


class WeightingError(ValueError):
    """Raised with a plain-language message when the score cannot be set up."""


@dataclass(frozen=True)
class LeftOut:
    indicator_id: str
    # Plain words, for example "no reading yet" or "its last reading is 9 days old".
    reason: str


@dataclass(frozen=True)
class GroupScore:
    group: str
    weight: float
    expected: int
    available: int
    # Average of the available 0/1/2 scores, or None when the group has no usable indicator.
    average: float | None
    # What the group adds to the total, after any weight spread from groups without data.
    points: float
    left_out: tuple[LeftOut, ...]

    @property
    def has_data(self) -> bool:
        return self.available > 0


@dataclass(frozen=True)
class RiskScore:
    # None when too little of the weight has data. ``unavailable_reason`` then says why.
    total: float | None
    groups: tuple[GroupScore, ...]
    expected: int
    available: int
    # Share of the total weight (percent) held by groups that have data.
    covered_weight_percent: float
    unavailable_reason: str | None

    @property
    def availability_label(self) -> str:
        return f"{self.available} of {self.expected} indicators available"

    @property
    def whole_total(self) -> int | None:
        """The total as the whole number shown on screen, or None when there is no total."""
        return None if self.total is None else whole_score(self.total)

    def whole_points(self) -> dict[str, int]:
        """Group points as whole numbers that add up to the whole-number total.

        Rounding each group on its own can leave the groups one or two points away from the
        total. The largest remainders are rounded up instead, so what is shown always adds up.
        """
        shown = self.whole_total
        if shown is None:
            return {}
        return _round_to_total({g.group: g.points for g in self.groups}, shown)


def _round_to_total(values: Mapping[str, float], target: int) -> dict[str, int]:
    floors = {name: int(value) for name, value in values.items()}
    missing = target - sum(floors.values())
    by_remainder = sorted(values, key=lambda name: values[name] - floors[name], reverse=True)
    for name in by_remainder[: max(missing, 0)]:
        floors[name] += 1
    return floors


def _newest(readings: Iterable[IndicatorReading]) -> dict[str, IndicatorReading]:
    newest: dict[str, IndicatorReading] = {}
    for reading in readings:
        current = newest.get(reading.indicator_id)
        if current is None or reading.as_of > current.as_of:
            newest[reading.indicator_id] = reading
    return newest


def _days(span: timedelta) -> str:
    whole = span.days
    return "1 day" if whole == 1 else f"{whole} days"


def _why_unusable(reading: IndicatorReading | None, now: datetime, limit_days: int) -> str | None:
    """Why a reading cannot be used, or None when it can."""
    if reading is None:
        return "no reading yet"
    age = now - reading.as_of
    if age < -FUTURE_TOLERANCE:
        return "its latest reading is dated in the future"
    if age > timedelta(days=limit_days):
        return (
            f"its latest reading is {_days(age)} old, and the limit is "
            f"{limit_days} {'day' if limit_days == 1 else 'days'}"
        )
    return None


def compute_score(
    expected: Mapping[str, str],
    readings: Iterable[IndicatorReading],
    settings: RiskSettings,
    now: datetime,
) -> RiskScore:
    """Build the group points and the total.

    ``expected`` maps every configured indicator to its group. ``readings`` may hold history;
    only the newest reading of each expected indicator counts. Groups with a weight of 0 are
    switched off and are not counted at all.
    """
    if now.tzinfo is None:
        raise WeightingError("The time used for scoring must carry a timezone.")
    unweighted = sorted({g for g in expected.values() if g not in settings.weights})
    if unweighted:
        raise WeightingError(
            f"An indicator belongs to the group '{unweighted[0]}', which has no weight. "
            f"Add it under [risk.weights] in your settings file."
        )
    newest = _newest(readings)

    raw: list[GroupScore] = []
    for group, weight in settings.weights.items():
        if weight <= 0:
            continue
        members = sorted(i for i, g in expected.items() if g == group)
        limit = settings.stale_after_days_by_group.get(group, settings.stale_after_days)
        scores: list[int] = []
        left_out: list[LeftOut] = []
        for indicator_id in members:
            reading = newest.get(indicator_id)
            problem = _why_unusable(reading, now, limit)
            if problem is None and reading is not None:
                scores.append(reading.score)
            else:
                left_out.append(LeftOut(indicator_id, problem or "no reading yet"))
        average = sum(scores) / len(scores) if scores else None
        raw.append(
            GroupScore(group, weight, len(members), len(scores), average, 0.0, tuple(left_out))
        )

    expected_count = sum(g.expected for g in raw)
    available_count = sum(g.available for g in raw)
    covered = sum(g.weight for g in raw if g.has_data)
    covered_percent = covered / WEIGHT_TOTAL * 100.0 if raw else 0.0

    # Spread the weight of groups without data over the groups that have some.
    factor = WEIGHT_TOTAL / covered if covered > 0 else 0.0
    groups = tuple(
        GroupScore(
            g.group,
            g.weight,
            g.expected,
            g.available,
            g.average,
            0.0 if g.average is None else g.average / _WORST_SCORE * g.weight * factor,
            g.left_out,
        )
        for g in raw
    )

    total: float | None = None
    reason: str | None = None
    if covered_percent < settings.min_available_weight_percent or covered <= 0:
        reason = (
            f"The score is not available yet: only {covered_percent:.0f}% of the weight has "
            f"current data, and at least {settings.min_available_weight_percent:g}% is needed."
        )
    else:
        total = min(WEIGHT_TOTAL, sum(g.points for g in groups))  # float dust, not real
    return RiskScore(total, groups, expected_count, available_count, covered_percent, reason)
