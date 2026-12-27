"""The step that looks at one holding: liquidity, beta and a suggested stop, from stored data.

It joins the rules that already exist (``check_liquidity``, ``compute_beta``, ``suggest_stop``)
so the overview and the risk label read one result instead of repeating the wiring:

1. The liquidity check and beta come from the listing's stored daily bars and the stored closes
   of the S&P 500.
2. A thinly traded holding gets the widest limit buffer; a heavily traded one gets a stop
   market order (no limit).
3. The stop is suggested from the latest stored price. Today's low is used only when the price
   is an end-of-day one, because an intraday low can still fall. A price that is out of date,
   dated in the future or missing gives no stop and says why: a suggestion built on an old
   price would only look precise.

Nothing here fetches, saves or places anything. Whatever cannot be worked out is reported as
unknown with a plain reason, never as zero.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from bearproof import asof
from bearproof.connectors.prices import Quote
from bearproof.db.bars import BarStore
from bearproof.db.holdings import Holding
from bearproof.db.prices import PriceStore
from bearproof.db.themes import ThemeStore
from bearproof.risk.beta import BetaResult, compute_beta
from bearproof.risk.concentration import kind_for_tags
from bearproof.risk.liquidity import DailyBar, LiquidityCheck, check_liquidity, stop_kind_for
from bearproof.risk.stops import ExistingStop, StopError, StopKind, StopSuggestion, suggest_stop
from bearproof.settings import Settings
from bearproof.valuation import price_in_major_units

# The stored index series that beta is measured against (kept by the FRED refresh).
BETA_MARKET_SERIES = "SP500"

# A price stamped a little after "now" is clock skew; further ahead is wrong data.
_FUTURE_TOLERANCE = timedelta(hours=1)

# Used for a holding with no theme tags, whose kind is therefore not known: the middle buffer.
DEFAULT_KIND = StopKind.SECTOR


@dataclass(frozen=True)
class HoldingAnalysis:
    ticker: str
    exchange: str
    liquidity: LiquidityCheck
    beta: BetaResult
    # The kind the limit buffer was chosen from, after a thinly traded holding was widened.
    stop_kind: StopKind
    # True when the holding's own kind was not known and the default was used.
    kind_assumed: bool
    # ``None`` when no stop can be suggested; ``stop_problem`` then says why.
    stop: StopSuggestion | None
    stop_problem: str
    # Last price in the listing's currency (pounds for London), as the overview shows it.
    price: Decimal | None
    price_as_of: datetime | None
    # Day of the newest stored daily bar the liquidity figures end on.
    bars_through: date | None
    # Plain sentences about how the figures were worked out (assumptions, ignored data).
    notes: tuple[str, ...]


def _major(value: Decimal | None, exchange: str) -> Decimal | None:
    return None if value is None else price_in_major_units(value, exchange)


def _price_problem(quote: Quote | None, now: datetime, max_age: timedelta) -> str:
    """Why the latest price cannot be used for a stop, or an empty string when it can."""
    if quote is None:
        return "No recent price is stored, so no stop is suggested."
    if quote.as_of > now + _FUTURE_TOLERANCE:
        return (
            "The stored price is dated in the future, so one of the dates is wrong. "
            "No stop is suggested until the price data is checked."
        )
    if asof.is_stale(quote.as_of, max_age, now):
        return (
            f"The stored price is from {quote.as_of:%d %b %Y} and is out of date, so no stop "
            "is suggested. Check the price in your broker."
        )
    return ""


def analyse_holding(
    ticker: str,
    exchange: str,
    quote: Quote | None,
    bars: list[DailyBar],
    market_closes: dict[date, Decimal],
    settings: Settings,
    now: datetime,
    *,
    kind: StopKind | None = None,
    existing: ExistingStop | None = None,
) -> HoldingAnalysis:
    """Work out liquidity, beta and the stop suggestion for one listing from what is given.

    ``kind`` is the kind of holding that decides the limit buffer; ``None`` means it is not
    known yet and the middle buffer is used, with a note saying so. ``existing`` is a stop the
    owner has already set: it is never moved down.
    """
    liquidity = check_liquidity(bars, settings.liquidity)
    beta = compute_beta({bar.day: bar.close for bar in bars}, market_closes, settings.liquidity)
    chosen = stop_kind_for(DEFAULT_KIND if kind is None else kind, liquidity)
    notes: list[str] = []
    if kind is None:
        notes.append(
            "This holding has no theme tags, so the limit uses the buffer for sector funds and "
            "large single stocks. Tag it as a broad index or crypto-linked to change that."
        )

    stop: StopSuggestion | None = None
    problem = _price_problem(quote, now, timedelta(hours=settings.web.price_max_age_hours))
    price: Decimal | None = None
    if quote is not None:
        price = price_in_major_units(quote.price, exchange)
    if not problem and quote is not None:
        low = _major(quote.day_low, exchange)
        if not quote.end_of_day:
            if low is not None:
                notes.append(
                    "The price is from during the trading day and today's low can still fall, "
                    "so only the rule based on the latest price was used. The suggestion is "
                    "worked out again after the close."
                )
            low = None
        try:
            stop = suggest_stop(
                price_in_major_units(quote.price, exchange),
                low,
                chosen,
                settings.stops,
                stop_market=liquidity.heavily_traded and not liquidity.thin,
                existing=existing,
            )
        except StopError as exc:
            problem = f"No stop is suggested: {exc}"

    return HoldingAnalysis(
        ticker=ticker,
        exchange=exchange,
        liquidity=liquidity,
        beta=beta,
        stop_kind=chosen,
        kind_assumed=kind is None,
        stop=stop,
        stop_problem=problem,
        price=price,
        price_as_of=None if quote is None else quote.as_of,
        bars_through=max((bar.day for bar in bars), default=None),
        notes=tuple(notes),
    )


def build_holding_analysis(
    conn: sqlite3.Connection,
    settings: Settings,
    holding: Holding,
    now: datetime,
    *,
    kind: StopKind | None = None,
    existing: ExistingStop | None = None,
) -> HoldingAnalysis:
    """Read what is stored for ``holding`` and analyse it. Reads only; changes nothing.

    Without a ``kind`` the holding's own theme tags decide it (none means it is assumed).
    """
    if kind is None and holding.id is not None:
        kind = kind_for_tags(ThemeStore(conn).tags(holding.id), settings.themes)
    liquidity = settings.liquidity
    bars = BarStore(conn)
    return analyse_holding(
        holding.ticker,
        holding.exchange,
        PriceStore(conn).latest(holding.ticker, holding.exchange),
        bars.bars(
            holding.ticker, holding.exchange, max(liquidity.average_days, liquidity.beta_days + 1)
        ),
        bars.closes(BETA_MARKET_SERIES, liquidity.beta_days + 1),
        settings,
        now,
        kind=kind,
        existing=existing,
    )
