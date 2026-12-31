"""Stops the owner has set at the broker, entered by hand from a CSV file.

This records what the owner tells us so the overview can show "Stop set? Yes" and keep the
suggestion from moving a stop down. It never places, changes or cancels an order.

CSV columns (header row required, any order, extra columns ignored): ``ticker``, ``exchange``,
``trigger``, ``limit``, ``date``, ``set``. The exchange may be left out when the ticker carries
a suffix such as ``ABC.TO``. A blank ``limit`` means a stop market order, a blank ``date``
means today, and ``set`` is ``yes`` (the default) or ``no``; ``no`` clears the stop of that
holding and needs no prices. Prices are in the unit the overview shows, which is pounds for
London listings.

Like the other imports, parsing never touches the database and every bad row is explained in
plain words, so the owner can check before anything is saved.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from bearproof.db.holdings import Holding, HoldingsRepository
from bearproof.db.prices import PriceStore
from bearproof.db.stops import MAX_STOP_PRICE, StopRecordError, StopStore, check_stop
from bearproof.importer import RowProblem
from bearproof.tickers import get_exchange, split_symbol
from bearproof.valuation import price_in_major_units

REQUIRED_COLUMNS = ("ticker", "trigger")
KNOWN_COLUMNS = ("ticker", "exchange", "trigger", "limit", "date", "set")

# A trigger this many times the latest price is almost always a London price typed in pence.
_PRICE_MULTIPLE_LIMIT = Decimal(5)

_YES = {"yes", "y", "true", "1", "set"}
_NO = {"no", "n", "false", "0", "clear"}


@dataclass(frozen=True)
class StopEntry:
    ticker: str
    exchange: str
    # ``None`` for ``clear`` rows.
    trigger: Decimal | None
    limit: Decimal | None
    set_on: date
    clear: bool = False


@dataclass
class StopPreview:
    entries: list[StopEntry] = field(default_factory=list)
    problems: list[RowProblem] = field(default_factory=list)


@dataclass(frozen=True)
class StopImportResult:
    recorded: list[StopEntry]
    cleared: list[StopEntry]
    skipped: list[RowProblem]


def _price(raw: str, what: str, ticker: str) -> Decimal:
    text = raw.strip().replace(" ", "")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(
            f"The {what} for {ticker} is {raw.strip()!r}, which is not a number. "
            "Use digits and a dot, for example 39.30."
        ) from None
    if not value.is_finite() or value <= 0:
        raise ValueError(f"The {what} for {ticker} must be a number above zero.")
    if value > MAX_STOP_PRICE:
        raise ValueError(f"The {what} for {ticker} is {value}, which looks too large. Check it.")
    return value


def build_stop_entry(
    ticker: str,
    exchange: str,
    trigger: str,
    limit: str = "",
    set_date: str = "",
    set_flag: str = "",
    *,
    today: date,
) -> StopEntry:
    """Turn text fields (from a CSV row or a form) into a stop entry, or explain what is wrong."""
    symbol, suffix_exchange = split_symbol(ticker)
    if not symbol:
        raise ValueError("Enter a ticker, for example ABC.")
    code = exchange.strip().upper() or suffix_exchange or ""
    if not code:
        raise ValueError(
            f"Pick the exchange for {symbol}, or type it with a suffix such as {symbol}.TO."
        )
    listing_exchange = get_exchange(code)
    if suffix_exchange and suffix_exchange != listing_exchange.code:
        raise ValueError(
            f"{ticker.strip().upper()} ends with {suffix_exchange} but the exchange says "
            f"{listing_exchange.code}. Fix one of them."
        )
    flag = set_flag.strip().lower()
    if flag and flag not in _YES | _NO:
        raise ValueError(
            f"The set column for {symbol} says {set_flag.strip()!r}. Write yes if the stop is "
            "set at your broker, or no to remove the tick."
        )
    if flag in _NO:
        return StopEntry(
            symbol, listing_exchange.code, trigger=None, limit=None, set_on=today, clear=True
        )

    if not trigger.strip():
        raise ValueError(f"Enter the stop trigger for {symbol}, for example 39.30.")
    trigger_value = _price(trigger, "stop trigger", symbol)
    limit_value = _price(limit, "stop limit", symbol) if limit.strip() else None
    day = today
    if set_date.strip():
        try:
            day = date.fromisoformat(set_date.strip())
        except ValueError:
            raise ValueError(
                f"The date for the {symbol} stop is {set_date.strip()!r}. "
                "Write it as year-month-day, for example 2026-12-04."
            ) from None
    try:
        check_stop(trigger_value, limit_value, day, today)
    except StopRecordError as exc:
        raise ValueError(f"{symbol}: {exc}") from None
    return StopEntry(symbol, listing_exchange.code, trigger_value, limit_value, day)


def parse_stops_csv(text: str, *, today: date) -> StopPreview:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    if reader.fieldnames is None:
        raise ValueError("The file is empty. Add a header row and one row per stop.")
    names = {(name or "").strip().lower(): name for name in reader.fieldnames}
    missing = [c for c in REQUIRED_COLUMNS if c not in names]
    if missing:
        raise ValueError(
            f"The file has no {', '.join(missing)} column. "
            f"The first row should name the columns: {', '.join(KNOWN_COLUMNS)}."
        )

    def cell(row: dict[str, str | None], column: str) -> str:
        key = names.get(column)
        return (row.get(key) or "") if key is not None else ""

    preview = StopPreview()
    seen: dict[tuple[str, str], int] = {}
    for row in reader:
        line = reader.line_num
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        try:
            entry = build_stop_entry(
                cell(row, "ticker"),
                cell(row, "exchange"),
                cell(row, "trigger"),
                cell(row, "limit"),
                cell(row, "date"),
                cell(row, "set"),
                today=today,
            )
        except ValueError as exc:
            preview.problems.append(RowProblem(line, str(exc)))
            continue
        key = (entry.ticker, entry.exchange)
        if key in seen:
            preview.problems.append(
                RowProblem(
                    line,
                    f"{entry.ticker} on {entry.exchange} is already on line {seen[key]} "
                    "of this file. Keep one row per holding.",
                )
            )
            continue
        seen[key] = line
        preview.entries.append(entry)
    return preview


def _find(holdings: list[Holding], entry: StopEntry) -> Holding | None:
    for holding in holdings:
        if holding.ticker == entry.ticker and holding.exchange == entry.exchange:
            return holding
    return None


def _price_problem(entry: StopEntry, prices: PriceStore) -> str:
    """Why the trigger looks wrong next to the latest stored price, or an empty string."""
    quote = prices.latest(entry.ticker, entry.exchange)
    if quote is None or entry.trigger is None:
        return ""
    price = price_in_major_units(quote.price, entry.exchange)
    if price > 0 and entry.trigger > price * _PRICE_MULTIPLE_LIMIT:
        hint = (
            " London prices are written in pounds here, not pence."
            if entry.exchange == "LSE"
            else ""
        )
        return (
            f"The {entry.ticker} trigger {entry.trigger} is far above its latest price "
            f"{price:.2f}, so it was not saved. Check it.{hint}"
        )
    return ""


def import_stops(
    holdings: HoldingsRepository,
    stops: StopStore,
    prices: PriceStore,
    preview: StopPreview,
    now: datetime,
    today: date | None = None,
) -> StopImportResult:
    """Record the good rows. A row for a holding that is not in the list is skipped and reported."""
    listed = holdings.list_all()
    recorded: list[StopEntry] = []
    cleared: list[StopEntry] = []
    skipped = list(preview.problems)
    for entry in preview.entries:
        holding = _find(listed, entry)
        if holding is None or holding.id is None:
            skipped.append(
                RowProblem(
                    0,
                    f"{entry.ticker} on {entry.exchange} is not in your holdings list. "
                    "Add it first, then record its stop.",
                )
            )
            continue
        if entry.clear:
            stops.clear(holding.id)
            cleared.append(entry)
            continue
        problem = _price_problem(entry, prices)
        if problem:
            skipped.append(RowProblem(0, problem))
            continue
        assert entry.trigger is not None
        try:
            stops.record(holding.id, entry.trigger, entry.limit, entry.set_on, now, today)
        except (StopRecordError, LookupError) as exc:
            skipped.append(RowProblem(0, f"{entry.ticker}: {exc}"))
            continue
        recorded.append(entry)
    return StopImportResult(recorded=recorded, cleared=cleared, skipped=skipped)


__all__ = [
    "KNOWN_COLUMNS",
    "StopEntry",
    "StopImportResult",
    "StopPreview",
    "build_stop_entry",
    "import_stops",
    "parse_stops_csv",
]
