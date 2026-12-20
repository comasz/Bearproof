"""Refresh the Cboe-based risk indicators and keep the last good reading when a fetch fails.

Only indicators the owner's profile expects are fetched, and each Cboe file is requested once
even when two indicators use it (the VIX feeds both the level and the ratio). A failed fetch
never removes anything: earlier readings stay stored, and the weighting step marks them stale
when they get too old. A failure that will repeat (a block, a browser check, a limit) stops
further requests for the run and is reported once.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from bearproof.connectors.cboe import CboeClient, CboeSeries
from bearproof.connectors.cboe_indicators import (
    CBOE_INDICATORS,
    reading_from_closes,
    symbols_needed,
)
from bearproof.connectors.http import ConnectorError
from bearproof.db.readings import ReadingStore
from bearproof.messages import Message
from bearproof.risk.readings import IndicatorReading, ReadingError
from bearproof.risk.scoring import Threshold

_RETRY = "Nothing, unless this lasts more than a day. The check will retry by itself."


@dataclass(frozen=True)
class CboeResult:
    indicator_id: str
    # The reading saved by this run, or ``None`` when it could not be updated.
    reading: IndicatorReading | None
    problem: Message | None = None


@dataclass(frozen=True)
class CboeReport:
    results: tuple[CboeResult, ...]
    # The reason Cboe was switched off for the rest of the run, stated once.
    provider_problem: str | None = None

    @property
    def updated(self) -> int:
        return sum(1 for r in self.results if r.reading is not None)


class CboeService:
    def __init__(
        self,
        client: CboeClient,
        store: ReadingStore,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client
        self._store = store
        self._clock = clock

    def refresh(
        self, expected: Mapping[str, str], thresholds: Mapping[str, Threshold]
    ) -> CboeReport:
        """Update every Cboe indicator in ``expected`` (indicator id -> group).

        Indicators of other sources are ignored. One without watch and danger levels in
        ``thresholds`` is reported, not guessed.
        """
        wanted = {i: g for i, g in expected.items() if i in CBOE_INDICATORS}
        results: dict[str, CboeResult] = {}
        for indicator_id in sorted(wanted):
            if indicator_id not in thresholds:
                results[indicator_id] = CboeResult(
                    indicator_id, None, self._no_levels(indicator_id)
                )
        ready = [i for i in sorted(wanted) if i not in results]
        counts = symbols_needed(ready)
        fetched: dict[str, CboeSeries] = {}
        errors: dict[str, str] = {}
        stopped: str | None = None
        now = self._clock()
        for symbol in sorted(counts):
            if stopped is not None:
                errors[symbol] = stopped
                continue
            try:
                fetched[symbol] = self._client.fetch_closes(symbol, now, count=counts[symbol])
            except ConnectorError as exc:
                errors[symbol] = exc.plain
                if exc.systemic:
                    stopped = exc.plain
        for indicator_id in ready:
            spec = CBOE_INDICATORS[indicator_id]
            failed = [errors[s] for s in spec.symbols if s in errors]
            if failed:
                results[indicator_id] = self._failed(indicator_id, failed[0])
                continue
            results[indicator_id] = self._save(
                indicator_id,
                {s: fetched[s] for s in spec.symbols},
                thresholds[indicator_id],
                wanted[indicator_id],
                now,
            )
        return CboeReport(tuple(results[i] for i in sorted(results)), stopped)

    def _save(
        self,
        indicator_id: str,
        series: Mapping[str, CboeSeries],
        threshold: Threshold,
        group: str,
        now: datetime,
    ) -> CboeResult:
        try:
            reading = reading_from_closes(CBOE_INDICATORS[indicator_id], series, threshold, group)
        except (ConnectorError, ReadingError) as exc:
            reason = exc.plain if isinstance(exc, ConnectorError) else str(exc)
            return self._failed(indicator_id, reason)
        self._store.record(reading, now)
        return CboeResult(indicator_id, reading)

    def _failed(self, indicator_id: str, reason: str) -> CboeResult:
        name = CBOE_INDICATORS[indicator_id].name
        last = self._store.latest(indicator_id)
        if last is None:
            effect = "No earlier figure is saved, so this indicator is left out of the score."
        else:
            effect = (
                f"The last saved figure is from {last.as_of.day} {last.as_of:%b %Y}. "
                "It stays in use and is left out of the score once it gets too old."
            )
        what = f"{name} could not be updated. {reason}"
        return CboeResult(indicator_id, None, Message(what, effect, _RETRY))

    @staticmethod
    def _no_levels(indicator_id: str) -> Message:
        return Message(
            f"No watch and danger levels are set for '{indicator_id}', so it was not updated.",
            "It is left out of the risk score.",
            f"Add a [risk.thresholds.{indicator_id}] section to your settings file.",
        )
