"""Prices typed in by hand, for exchanges that have no free automatic source yet.

A manual price is stored exactly like a fetched end-of-day price, marked with the source
"Manual entry", so valuation and the last-good-price fallback treat it the same way. Two
guards keep a typing slip from doing harm: a price must be a positive ordinary number on a
date that is not in the future, and an entry never replaces a quote that is newer than it.

Prices are in the unit the exchange quotes. London prices are in pence, as on the exchange.

CSV columns (header row required, any order, extra columns ignored): ``ticker``,
``exchange``, ``price``, ``date``, ``previous_close``. The exchange may be left out when
the ticker carries a suffix such as ``DEF.WA``. Like the holdings import, parsing never
touches the database and explains every bad row in plain words.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from bearproof.connectors.prices import Quote
from bearproof.db.prices import PriceStore
from bearproof.importer import RowProblem
from bearproof.tickers import get_exchange, split_symbol

MANUAL_SOURCE = "Manual entry"
REQUIRED_COLUMNS = ("ticker", "price")
KNOWN_COLUMNS = ("ticker", "exchange", "price", "date", "previous_close")

# Far above any real share price. Catches a pasted account number or a missing decimal dot.
_MAX_PRICE = Decimal("1000000000")


@dataclass
class ManualPricePreview:
    quotes: list[Quote] = field(default_factory=list)
    problems: list[RowProblem] = field(default_factory=list)


@dataclass(frozen=True)
class ManualPriceResult:
    saved: list[Quote]
    skipped: list[RowProblem]


def _price(raw: str, what: str, ticker: str) -> Decimal:
    text = raw.strip().replace(" ", "")
    if not text:
        raise ValueError(f"Enter the {what} for {ticker}, for example 12.50.")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(
            f"The {what} for {ticker} is {raw.strip()!r}, which is not a number. "
            "Use digits and a dot, for example 12.50."
        ) from None
    if not value.is_finite():
        raise ValueError(f"The {what} for {ticker} must be an ordinary number.")
    if value <= 0:
        raise ValueError(f"The {what} for {ticker} must be more than zero.")
    if value > _MAX_PRICE:
        raise ValueError(f"The {what} for {ticker} is {value}, which looks too large. Check it.")
    return value


def build_manual_quote(
    ticker: str,
    exchange: str,
    price: str,
    price_date: str,
    previous_close: str = "",
    *,
    today: date,
) -> Quote:
    """Turn text fields (from a CSV row or a form) into an end-of-day quote.

    A blank date means ``today``. Raises ``ValueError`` with a plain explanation.
    """
    symbol, suffix_exchange = split_symbol(ticker)
    if not symbol:
        raise ValueError("Enter a ticker, for example DEF.")
    code = exchange.strip().upper() or suffix_exchange or ""
    if not code:
        raise ValueError(
            f"Pick the exchange for {symbol}, or type it with a suffix such as {symbol}.WA."
        )
    listing_exchange = get_exchange(code)
    if suffix_exchange and suffix_exchange != listing_exchange.code:
        raise ValueError(
            f"{ticker.strip().upper()} ends with {suffix_exchange} but the exchange says "
            f"{listing_exchange.code}. Fix one of them."
        )
    value = _price(price, "price", symbol)
    previous = _price(previous_close, "previous close", symbol) if previous_close.strip() else None
    day = today
    if price_date.strip():
        try:
            day = date.fromisoformat(price_date.strip())
        except ValueError:
            raise ValueError(
                f"The price date for {symbol} is {price_date.strip()!r}. "
                "Write it as year-month-day, for example 2026-12-04."
            ) from None
    if day > today:
        raise ValueError(f"The price date for {symbol} ({day}) is in the future. Check the date.")
    return Quote(
        ticker=symbol,
        exchange=listing_exchange.code,
        price=value,
        previous_close=previous,
        volume=None,
        as_of=datetime(day.year, day.month, day.day, tzinfo=UTC),
        end_of_day=True,
        source=MANUAL_SOURCE,
    )


def parse_manual_prices_csv(text: str, *, today: date) -> ManualPricePreview:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    if reader.fieldnames is None:
        raise ValueError("The file is empty. Add a header row and one row per price.")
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

    preview = ManualPricePreview()
    seen: dict[tuple[str, str], int] = {}
    for row in reader:
        line = reader.line_num
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        try:
            quote = build_manual_quote(
                cell(row, "ticker"),
                cell(row, "exchange"),
                cell(row, "price"),
                cell(row, "date"),
                cell(row, "previous_close"),
                today=today,
            )
        except ValueError as exc:
            preview.problems.append(RowProblem(line, str(exc)))
            continue
        key = (quote.ticker, quote.exchange)
        if key in seen:
            preview.problems.append(
                RowProblem(
                    line,
                    f"{quote.ticker} on {quote.exchange} is already on line {seen[key]} "
                    "of this file. Keep one row per holding.",
                )
            )
            continue
        seen[key] = line
        preview.quotes.append(quote)
    return preview


def record_manual_price(store: PriceStore, quote: Quote, now: datetime) -> None:
    """Save a manual quote unless a newer price for the same listing is already stored."""
    existing = store.latest(quote.ticker, quote.exchange)
    if existing is not None and existing.as_of > quote.as_of:
        raise ValueError(
            f"A newer price for {quote.ticker} on {quote.exchange} is already saved "
            f"({existing.as_of:%Y-%m-%d}, from {existing.source}). "
            f"The price you entered is dated {quote.as_of:%Y-%m-%d}, so it was not saved."
        )
    store.save_quote(quote, now)


def import_manual_prices(
    store: PriceStore, preview: ManualPricePreview, now: datetime
) -> ManualPriceResult:
    """Save the good rows. Rows that would replace a newer price are skipped and reported."""
    saved: list[Quote] = []
    skipped = list(preview.problems)
    for quote in preview.quotes:
        try:
            record_manual_price(store, quote, now)
        except ValueError as exc:
            skipped.append(RowProblem(0, str(exc)))
            continue
        saved.append(quote)
    return ManualPriceResult(saved=saved, skipped=skipped)
