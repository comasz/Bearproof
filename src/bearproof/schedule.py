"""Decide which collectors are due, from the settings, the clock and the run records.

Each collector has a scheduled time every business day: end-of-day prices a little after an
exchange closes (in that exchange's own time zone, so daylight saving is followed), and the
official exchange rates after the National Bank of Poland has published, the economy and
credit figures from FRED on the morning of the American business day, and the volatility
figures from Cboe once the American market has closed. A collector is due
when its latest scheduled time has passed and no run has finished everything since then.
If a run ended with a problem it is tried again after a pause, up to a few attempts; the next
scheduled time starts fresh. A machine that was switched off simply runs the latest missed
slot, not every one it missed, because each run fetches whatever is newest.

This module only decides. Running the collectors and recording the result is done by
``bearproof.fetch_data``, so the decision can be tested with a made-up clock.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from bearproof.db.status import CollectorRun, RunStatusStore
from bearproof.settings import ScheduleSettings
from bearproof.tickers import get_exchange

FX_COLLECTOR = "fx"
FRED_COLLECTOR = "fred"
CBOE_COLLECTOR = "cboe"
# Not scheduled on its own: the score is worked out after an indicator collector has run.
SCORE_COLLECTOR = "score"
PRICES_PREFIX = "prices:"
# The National Bank of Poland publishes in Warsaw time, whatever zone the owner uses.
NBP_TIMEZONE = "Europe/Warsaw"
# FRED series and Cboe's daily files follow the American business day.
FRED_TIMEZONE = "America/New_York"
CBOE_TIMEZONE = "America/New_York"
_MAX_LOOKBACK_DAYS = 8


@dataclass(frozen=True)
class DueItem:
    collector: str
    # The scheduled time that has passed, in UTC.
    slot: datetime


def prices_collector(exchange: str) -> str:
    return PRICES_PREFIX + exchange


def exchange_of(collector: str) -> str | None:
    """The exchange code of a prices collector, or ``None`` for any other collector."""
    return collector[len(PRICES_PREFIX) :] if collector.startswith(PRICES_PREFIX) else None


def parse_clock(text: str) -> time:
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def latest_slot(now: datetime, zone: ZoneInfo, at: time, delay: timedelta) -> datetime:
    """The most recent weekday time ``at + delay`` (local to ``zone``) that is not after ``now``."""
    if now.tzinfo is None:
        raise ValueError("Times must carry a timezone.")
    today = now.astimezone(zone).date()
    for back in range(_MAX_LOOKBACK_DAYS):
        day = today - timedelta(days=back)
        if day.weekday() >= 5:
            continue
        slot = datetime.combine(day, at, tzinfo=zone) + delay
        if slot <= now:
            return slot.astimezone(UTC)
    raise AssertionError("a weekday slot always exists within eight days")  # pragma: no cover


def latest_close_day(exchange_code: str, now: datetime, delay: timedelta) -> date:
    """The local date of the newest close that ``now`` is far enough past to have a price for.

    That is the day of the latest weekday scheduled price check of the exchange: before
    today's check it is the previous weekday. Holidays are not modelled.
    """
    exchange = get_exchange(exchange_code)
    zone = ZoneInfo(exchange.timezone)
    return latest_slot(now, zone, exchange.close, delay).astimezone(zone).date()


def is_due(
    slot: datetime,
    runs_since_slot: Iterable[CollectorRun],
    now: datetime,
    retry_after: timedelta,
    max_attempts: int,
) -> bool:
    runs = sorted(runs_since_slot, key=lambda r: r.started_at)
    if not runs:
        return True
    last = runs[-1]
    if last.outcome == "ok" or len(runs) >= max_attempts:
        return False
    return now - last.finished_at >= retry_after


def due_collectors(
    schedule: ScheduleSettings,
    store: RunStatusStore,
    now: datetime,
    exchanges: Iterable[str],
    *,
    fred: bool = False,
    cboe: bool = False,
) -> list[DueItem]:
    """Collectors whose scheduled time has passed without a good run.

    ``exchanges`` are the exchanges the owner has holdings on; others are not fetched.
    ``fred`` says whether the economy and credit check applies (there is a key and the profile
    expects at least one FRED indicator); ``cboe`` says the same for the Cboe volatility check
    (which needs no key). Prices come first (sorted by exchange), then the exchange rates, then
    FRED, then Cboe.
    """
    retry_after = timedelta(minutes=schedule.retry_after_minutes)
    delay = timedelta(minutes=schedule.prices_after_close_minutes)
    candidates: list[DueItem] = []
    for code in sorted(set(exchanges)):
        exchange = get_exchange(code)
        slot = latest_slot(now, ZoneInfo(exchange.timezone), exchange.close, delay)
        candidates.append(DueItem(prices_collector(exchange.code), slot))
    fx_slot = latest_slot(
        now, ZoneInfo(NBP_TIMEZONE), parse_clock(schedule.fx_check_time), timedelta(0)
    )
    candidates.append(DueItem(FX_COLLECTOR, fx_slot))
    if fred:
        fred_slot = latest_slot(
            now, ZoneInfo(FRED_TIMEZONE), parse_clock(schedule.fred_check_time), timedelta(0)
        )
        candidates.append(DueItem(FRED_COLLECTOR, fred_slot))
    if cboe:
        cboe_slot = latest_slot(
            now, ZoneInfo(CBOE_TIMEZONE), parse_clock(schedule.cboe_check_time), timedelta(0)
        )
        candidates.append(DueItem(CBOE_COLLECTOR, cboe_slot))
    return [
        item
        for item in candidates
        if is_due(
            item.slot,
            store.runs_since(item.collector, item.slot),
            now,
            retry_after,
            schedule.max_attempts,
        )
    ]
