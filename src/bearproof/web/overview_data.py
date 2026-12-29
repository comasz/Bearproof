"""Builds the main view from what is stored: the score history, readings, holdings and prices.

Nothing here fetches anything. Whatever is missing is shown as missing, with a plain reason,
and never filled in with a guess. Parts that later phases will provide (the owner's own
stops, key dates, the briefing) are left empty for now.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from bearproof import asof
from bearproof.connectors.prices import Quote
from bearproof.db.fx import FxStore
from bearproof.db.holdings import HoldingsRepository
from bearproof.db.prices import PriceStore
from bearproof.db.readings import ReadingStore
from bearproof.db.risk_history import RiskHistoryStore
from bearproof.db.stops import SetStop, StopStore
from bearproof.db.themes import ThemeStore
from bearproof.manual_prices import MANUAL_SOURCE
from bearproof.risk.bands import BAND_NAMES
from bearproof.risk.concentration import ThemeConcentration, kind_for_tags, theme_concentration
from bearproof.risk.history import DailyScore
from bearproof.risk.holding_analysis import build_holding_analysis
from bearproof.risk.labels import RiskLevel, label_holding
from bearproof.risk.profile import Profile, ProfileError, apply_profile
from bearproof.risk.readings import IndicatorReading
from bearproof.settings import RiskSettings, Settings
from bearproof.valuation import (
    FxRates,
    HoldingValue,
    MissingRateError,
    fx_rates_from_pln,
    price_in_major_units,
    value_portfolio,
)
from bearproof.web.indicator_table import IndicatorTable, build_indicator_table
from bearproof.web.overview import (
    MAX_ACTIONS,
    HoldingRow,
    OverviewData,
    RiskBanner,
    SignalTile,
)

# How the signal tiles of the spec gather the indicator groups. A group that belongs to no tile
# still counts in the score; it just has no tile of its own.
TILE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Volatility", ("volatility", "options")),
    ("Credit", ("credit",)),
    ("Market breadth", ("breadth", "market_trend")),
    ("Big investors", ("big_investors",)),
    ("Congress", ("congress",)),
    ("World events", ()),
)
_SCORE_WORDS = ("Calm", "Watch", "Danger")

_GROUP_NAMES = {
    "market_trend": "the market's trend",
    "volatility": "volatility",
    "options": "options trading",
    "big_investors": "big investors",
    "positioning": "investor positioning",
    "breadth": "market breadth",
    "credit": "credit markets",
    "cash_and_liquidity": "cash and liquidity",
    "economy": "the economy",
    "sentiment": "investor sentiment",
    "safe_havens": "safe havens",
    "congress": "Congress trades",
    "history": "past patterns",
}

# The score is refreshed once a day, so it is allowed a little more than that.
_SCORE_MAX_AGE = timedelta(hours=26)
_ELEVATED = BAND_NAMES.index("Elevated")
# Most tickers named in one line of "What to do today".
_MAX_NAMED = 5


def _group_name(group: str) -> str:
    return _GROUP_NAMES.get(group, group.replace("_", " "))


def _reason(day: DailyScore) -> str:
    """One sentence naming the groups that add the most points."""
    drivers = sorted(
        (g for g in day.groups if (g.shown_points or 0) > 0),
        key=lambda g: (-(g.shown_points or 0), g.group),
    )[:2]
    if not drivers:
        return "No group of indicators is adding to the score right now."
    names = " and ".join(_group_name(g.group) for g in drivers)
    return f"The biggest contributors to the score are {names}."


def _banner(history: RiskHistoryStore) -> tuple[RiskBanner | None, str]:
    """The banner of the latest stored day, or the reason there is none."""
    latest = history.latest()
    if latest is None:
        return None, (
            "No risk score has been worked out yet. Run the data collection to get one: "
            "the score appears once enough indicators have data."
        )
    if latest.shown_total is None or latest.band is None:
        return None, f"{latest.unavailable_reason} ({latest.day.day} {latest.day:%b %Y})"
    moved = history.change_since_previous(latest.day)
    return (
        RiskBanner(
            score=latest.shown_total,
            band=latest.band,
            change=None if moved is None else moved.change,
            reason=_reason(latest),
            as_of=latest.computed_at,
            max_age=_SCORE_MAX_AGE,
            indicators_available=latest.available,
            indicators_total=latest.expected,
            day=latest.day,
            change_since=None if moved is None else moved.since,
        ),
        "",
    )


def _stale_limit(risk: RiskSettings, group: str) -> timedelta:
    return timedelta(days=risk.stale_after_days_by_group.get(group, risk.stale_after_days))


def _tile(
    name: str,
    groups: tuple[str, ...],
    readings: list[IndicatorReading],
    risk: RiskSettings,
    now: datetime,
) -> SignalTile:
    mine = [r for r in readings if r.group in groups]
    fresh = [r for r in mine if timedelta(0) <= now - r.as_of <= _stale_limit(risk, r.group)]
    if not fresh:
        line = (
            "The latest readings are out of date."
            if mine
            else "No readings have been collected for this signal yet."
        )
        return SignalTile(name, "No data", line)
    # The worst reading speaks for the tile; the newest one wins a tie.
    worst = max(fresh, key=lambda r: (r.score, r.as_of, r.indicator_id))
    return SignalTile(
        name, _SCORE_WORDS[worst.score], worst.note, worst.as_of, _stale_limit(risk, worst.group)
    )


def _tiles(
    readings: list[IndicatorReading], risk: RiskSettings, now: datetime, congress_enabled: bool
) -> tuple[SignalTile, ...]:
    tiles: list[SignalTile] = []
    for name, groups in TILE_GROUPS:
        if name == "Congress" and not congress_enabled:
            tiles.append(
                SignalTile(name, "Off", "Switched off. You can turn it on in your settings.")
            )
        elif not groups:
            tiles.append(
                SignalTile(name, "No data", "News and event checks are not switched on yet.")
            )
        else:
            tiles.append(_tile(name, groups, readings, risk, now))
    return tuple(tiles)


def _rates(conn: sqlite3.Connection, base: str, now: datetime) -> FxRates:
    """The newest stored exchange rates; with none, only holdings in the base currency count."""
    table = FxStore(conn).latest_table()
    if table is not None:
        day, per_unit = table
        try:
            return fx_rates_from_pln(
                base, per_unit, datetime(day.year, day.month, day.day, tzinfo=UTC)
            )
        except MissingRateError:
            pass
    return FxRates(base, {}, now)


def _change_percent(price: Decimal, previous: Decimal | None) -> Decimal | None:
    if previous is None or previous <= 0:
        return None
    return (price - previous) / previous * 100


def _row(
    item: HoldingValue,
    quote: Quote | None,
    max_age: timedelta,
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    tags: tuple[str, ...],
    set_stop: SetStop | None,
) -> HoldingRow | None:
    holding = item.holding
    if quote is None or item.value_base is None or item.share_pct is None:
        return None
    kind = kind_for_tags(tags, settings.themes)
    analysis = build_holding_analysis(
        conn,
        settings,
        holding,
        now,
        kind=kind,
        existing=None if set_stop is None else set_stop.as_existing(),
    )
    stop = analysis.stop
    label = label_holding(
        kind, tags, analysis.beta.beta, item.share_pct, settings.themes, settings.labels
    )
    return HoldingRow(
        ticker=holding.ticker,
        name="",
        exchange=holding.exchange,
        value=item.value_base,
        share_percent=item.share_pct,
        day_change_percent=_change_percent(quote.price, quote.previous_close),
        risk_label=label.level.value,
        risk_reason=label.reason,
        price=price_in_major_units(quote.price, holding.exchange),
        price_currency=holding.currency,
        price_as_of=quote.as_of,
        price_max_age=max_age,
        stop_trigger=None if stop is None else stop.trigger,
        stop_limit=None if stop is None else stop.limit,
        stop_decimals=2 if stop is None else stop.decimals,
        stop_note=analysis.stop_problem,
        stop_is_set=set_stop is not None,
        set_trigger=None if set_stop is None else set_stop.trigger,
        set_limit=None if set_stop is None else set_stop.limit,
        set_on=None if set_stop is None else set_stop.set_on,
        stop_kept=stop is not None and stop.kept_existing,
        thin_trading=analysis.liquidity.thin is True,
        entered_by_hand=quote.source == MANUAL_SOURCE,
    )


def _actions(
    banner: RiskBanner | None,
    rows: tuple[HoldingRow, ...],
    unvalued: tuple[str, ...],
    concentration: ThemeConcentration,
    now: datetime,
) -> tuple[str, ...]:
    actions: list[str] = []
    if banner is not None and BAND_NAMES.index(banner.band) >= _ELEVATED:
        high_rows = [r for r in rows if r.risk_label == RiskLevel.HIGH]
        high = sorted(r.ticker for r in high_rows if not r.stop_is_set)
        if high:
            named = ", ".join(high[:_MAX_NAMED])
            more = f" and {len(high) - _MAX_NAMED} more" if len(high) > _MAX_NAMED else ""
            verb = "has" if len(high) == 1 else "have"
            actions.append(
                f"Risk band is {banner.band}: check that {named}{more} (High risk) "
                f"{verb} a stop in place."
            )
        elif high_rows:
            actions.append(
                f"Risk band is {banner.band}: every High-risk holding has a stop recorded. "
                "Check that each one still sits where you want it."
            )
        else:
            actions.append(
                f"Risk band is {banner.band}: look over your holdings and your stop plans today."
            )
    if unvalued:
        count = len(unvalued)
        actions.append(
            f"{count} {'holding is' if count == 1 else 'holdings are'} not valued: "
            "see the note under your holdings."
        )
    stale = sorted(r.ticker for r in rows if asof.is_stale(r.price_as_of, r.price_max_age, now))
    if stale:
        actions.append(f"The price of {', '.join(stale)} is out of date. Check it in your broker.")
    if concentration.warnings:
        actions.append(concentration.warnings[0])
    return tuple(actions[:MAX_ACTIONS])


def _indicators(
    readings: list[IndicatorReading],
    settings: Settings,
    now: datetime,
    load_profile: Callable[[], Profile | None] | None,
) -> tuple[IndicatorTable | None, str]:
    """The table of every indicator, or why it cannot be built (a profile that is not usable)."""
    try:
        setup = apply_profile(settings.risk, load_profile() if load_profile else None)
    except ProfileError as exc:
        return None, f"Your indicator profile could not be used: {exc}"
    return build_indicator_table(setup, readings, now), ""


def build_overview(
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    load_profile: Callable[[], Profile | None] | None = None,
) -> OverviewData:
    """The overview of ``now`` from the stored data. Reads only; never changes the database.

    ``load_profile`` reads the owner's indicator profile for the table of indicators; without
    it the built-in indicators are listed.
    """
    base = settings.general.base_currency.strip().upper()
    max_age = timedelta(hours=settings.web.price_max_age_hours)
    banner, no_score = _banner(RiskHistoryStore(conn))

    rates = _rates(conn, base, now)
    held = [h for h in HoldingsRepository(conn).list_all() if not h.watch_only]
    prices = PriceStore(conn)
    quotes = {(h.ticker, h.exchange): prices.latest(h.ticker, h.exchange) for h in held}
    portfolio = value_portfolio(
        held, {key: q.price for key, q in quotes.items() if q is not None}, rates
    )

    tags_by_holding = ThemeStore(conn).all_tags()
    stops_by_holding = StopStore(conn).all_stops()
    rows: list[HoldingRow] = []
    unvalued: list[str] = []
    for item in portfolio.holdings:
        row = _row(
            item,
            quotes[(item.holding.ticker, item.holding.exchange)],
            max_age,
            conn,
            settings,
            now,
            tags_by_holding.get(item.holding.id or 0, ()),
            stops_by_holding.get(item.holding.id or 0),
        )
        if row is not None:
            rows.append(row)
        elif item.problem:
            unvalued.append(item.problem)
    shown = tuple(rows)
    concentration = theme_concentration(portfolio.holdings, tags_by_holding, settings.themes)
    readings = ReadingStore(conn).latest_all()
    table, table_problem = _indicators(readings, settings, now, load_profile)
    return OverviewData(
        is_sample=False,
        base_currency=base,
        banner=banner,
        actions=_actions(banner, shown, tuple(unvalued), concentration, now),
        holdings=shown,
        key_dates=(),
        tiles=_tiles(readings, settings.risk, now, settings.congress.enabled),
        briefing=None,
        congress_enabled=settings.congress.enabled,
        no_score_reason=no_score,
        unvalued=tuple(unvalued),
        rates_as_of=rates.as_of if rates.rates else None,
        rates_max_age=timedelta(days=settings.fx.stale_after_days),
        indicators=table,
        indicators_problem=table_problem,
        concentration=concentration,
    )
