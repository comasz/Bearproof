"""Keep the stored official exchange rates up to date.

The first run fetches a number of days of history; later runs fetch only what has been
published since the newest stored day. A failed fetch never removes anything: the stored
rates stay in use and the owner gets a plain-language explanation. Rates that are too old
are flagged as out of date.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from bearproof.connectors.fx import NbpClient
from bearproof.connectors.http import ConnectorError
from bearproof.db.fx import FxStore
from bearproof.messages import Message
from bearproof.valuation import FxRates, fx_rates_from_pln


@dataclass(frozen=True)
class FxReport:
    # Rows saved by this run (one per currency and publication day).
    saved: int
    # Newest publication day in the store, or None when nothing is stored.
    latest: date | None
    # True when there are no stored rates, or the newest is older than the limit.
    stale: bool
    problem: Message | None = None


def _day_label(day: date) -> str:
    return f"{day.day} {day:%b}"


class FxService:
    def __init__(
        self,
        client: NbpClient,
        store: FxStore,
        timezone: str,
        backfill_days: int,
        stale_after_days: int,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client
        self._store = store
        self._zone = ZoneInfo(timezone)
        self._backfill = backfill_days
        self._stale_after = stale_after_days
        self._clock = clock

    def refresh(self) -> FxReport:
        now = self._clock()
        today = now.astimezone(self._zone).date()
        latest = self._store.latest_date()
        start = latest + timedelta(days=1) if latest else today - timedelta(days=self._backfill)
        saved = 0
        failure: ConnectorError | None = None
        if start <= today:
            try:
                rates = self._client.fetch_range(start, today, now)
            except ConnectorError as exc:
                failure = exc
            else:
                saved = self._store.save_rates(rates, now)
        latest = self._store.latest_date()
        stale = latest is None or (today - latest).days > self._stale_after
        return FxReport(saved, latest, stale, self._problem(latest, stale, failure))

    def _problem(
        self, latest: date | None, stale: bool, failure: ConnectorError | None
    ) -> Message | None:
        if failure is None and not stale:
            return None
        if latest is None:
            effect = (
                "No exchange rates are saved yet, so holdings in other currencies cannot be valued."
            )
        else:
            effect = f"Showing the official rates of {_day_label(latest)}."
            if stale:
                effect += " They may be out of date."
        if failure is not None:
            what = f"New exchange rates could not be fetched. {failure.plain}"
            retry = "Nothing, unless this lasts more than a day. The check will retry by itself."
        else:
            since = "yet" if latest is None else f"since {_day_label(latest)}"
            what = f"The National Bank of Poland has published no new rates {since}."
            retry = "Nothing, unless this lasts more than a few days."
        return Message(what, effect, retry)

    def rates(self, base: str) -> FxRates | None:
        """The newest stored rates as ``FxRates`` for ``base``.

        Returns ``None`` when no rates are stored yet. Raises ``MissingRateError`` (with a
        plain message) when the base currency itself is not in the official table.
        """
        table = self._store.latest_table()
        if table is None:
            return None
        day, pln_per_unit = table
        return fx_rates_from_pln(
            base, pln_per_unit, datetime(day.year, day.month, day.day, tzinfo=UTC)
        )
