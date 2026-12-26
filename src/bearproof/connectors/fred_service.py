"""Refresh the FRED-based risk indicators and keep the last good reading when a fetch fails.

Only indicators the owner's profile expects are fetched, and each series is requested once even
when two indicators share it (the high-yield spread and its 20-day change). A failed fetch
never removes anything: earlier readings stay stored, and the weighting step marks them stale
when they get too old. A failure that will repeat (bad key, limit reached) stops further
requests for the run and is reported once.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from bearproof.connectors.fred import MAX_OBSERVATIONS, FredClient, FredSeries
from bearproof.connectors.fred_indicators import (
    FRED_INDICATORS,
    SOURCE_NAME,
    reading_from_series,
    series_needed,
)
from bearproof.connectors.http import ConnectorError
from bearproof.db.bars import BarStore
from bearproof.db.readings import ReadingStore
from bearproof.messages import Message
from bearproof.risk.readings import IndicatorReading, ReadingError
from bearproof.risk.scoring import Threshold

# Series that are a market index: their closes are also kept as daily history, which is what a
# holding's beta is measured against.
MARKET_CLOSE_SERIES = frozenset({"SP500"})

_RETRY = "Nothing, unless this lasts more than a day. The check will retry by itself."


@dataclass(frozen=True)
class FredResult:
    indicator_id: str
    # The reading saved by this run, or ``None`` when it could not be updated.
    reading: IndicatorReading | None
    problem: Message | None = None


@dataclass(frozen=True)
class FredReport:
    results: tuple[FredResult, ...]
    # The reason FRED was switched off for the rest of the run, stated once.
    provider_problem: str | None = None

    @property
    def updated(self) -> int:
        return sum(1 for r in self.results if r.reading is not None)


class FredService:
    def __init__(
        self,
        client: FredClient,
        store: ReadingStore,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        *,
        bars: BarStore | None = None,
        market_days: int = 0,
    ) -> None:
        """``bars`` keeps the index closes; ``market_days`` is how many closes to ask for."""
        self._client = client
        self._store = store
        self._clock = clock
        self._bars = bars
        self._market_days = market_days

    def refresh(
        self, expected: Mapping[str, str], thresholds: Mapping[str, Threshold]
    ) -> FredReport:
        """Update every FRED indicator in ``expected`` (indicator id -> group).

        Indicators of other sources are ignored. One without watch and danger levels in
        ``thresholds`` is reported, not guessed.
        """
        wanted = {i: g for i, g in expected.items() if i in FRED_INDICATORS}
        results: dict[str, FredResult] = {}
        for indicator_id in sorted(wanted):
            if indicator_id not in thresholds:
                results[indicator_id] = FredResult(
                    indicator_id, None, self._no_levels(indicator_id)
                )
        ready = [i for i in sorted(wanted) if i not in results]
        counts = series_needed(ready)
        stopped: str | None = None
        for series_id in sorted(counts):
            members = [i for i in ready if FRED_INDICATORS[i].series_id == series_id]
            if stopped is not None:
                for indicator_id in members:
                    results[indicator_id] = self._failed(indicator_id, stopped)
                continue
            now = self._clock()
            try:
                series = self._client.fetch_series(
                    series_id, now, count=self._count(series_id, counts)
                )
            except ConnectorError as exc:
                if exc.systemic:
                    stopped = exc.plain
                for indicator_id in members:
                    results[indicator_id] = self._failed(indicator_id, exc.plain)
                continue
            self._keep_closes(series, now)
            for indicator_id in members:
                results[indicator_id] = self._save(
                    indicator_id, series, thresholds[indicator_id], wanted[indicator_id], now
                )
        return FredReport(tuple(results[i] for i in sorted(results)), stopped)

    def _count(self, series_id: str, counts: Mapping[str, int]) -> int:
        count = counts[series_id]
        if self._bars is not None and series_id in MARKET_CLOSE_SERIES:
            count = max(count, self._market_days)
        return min(count, MAX_OBSERVATIONS)

    def _keep_closes(self, series: FredSeries, now: datetime) -> None:
        """Keep an index series' closes as daily history. Unusable values are left out."""
        if self._bars is None or series.series_id not in MARKET_CLOSE_SERIES:
            return
        closes = {o.day: o.value for o in series.observations if o.value > 0}
        self._bars.save_closes(series.series_id, closes, SOURCE_NAME, now)

    def _save(
        self, indicator_id: str, series: FredSeries, threshold: Threshold, group: str, now: datetime
    ) -> FredResult:
        try:
            reading = reading_from_series(FRED_INDICATORS[indicator_id], series, threshold, group)
        except (ConnectorError, ReadingError) as exc:
            reason = exc.plain if isinstance(exc, ConnectorError) else str(exc)
            return self._failed(indicator_id, reason)
        self._store.record(reading, now)
        return FredResult(indicator_id, reading)

    def _failed(self, indicator_id: str, reason: str) -> FredResult:
        name = FRED_INDICATORS[indicator_id].name
        last = self._store.latest(indicator_id)
        if last is None:
            effect = "No earlier figure is saved, so this indicator is left out of the score."
        else:
            effect = (
                f"The last saved figure is from {last.as_of.day} {last.as_of:%b %Y}. "
                "It stays in use and is left out of the score once it gets too old."
            )
        what = f"{name} could not be updated. {reason}"
        return FredResult(indicator_id, None, Message(what, effect, _RETRY))

    @staticmethod
    def _no_levels(indicator_id: str) -> Message:
        return Message(
            f"No watch and danger levels are set for '{indicator_id}', so it was not updated.",
            "It is left out of the risk score.",
            f"Add a [risk.thresholds.{indicator_id}] section to your settings file.",
        )
