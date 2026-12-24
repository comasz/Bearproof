"""Made-up figures for testing the layout of the main view.

Everything here is invented: the tickers (ABC, DEF and so on), the companies, the prices and the
news. None of it comes from a provider and none of it describes real holdings. The dashboard does
not show it; it exists so the layout can be tested with a full set of figures, and the view labels
it as sample data when it is drawn.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from bearproof.web.overview import (
    BriefingView,
    HoldingRow,
    KeyDate,
    OverviewData,
    RiskBanner,
    SignalTile,
    Source,
)

_D = Decimal
_DAY = timedelta(hours=30)  # end-of-day prices are expected daily, with some slack


def _share(value: Decimal, total: Decimal) -> Decimal:
    return (value / total * 100).quantize(_D("0.1"))


def sample_overview(
    now: datetime, base_currency: str = "PLN", congress_enabled: bool = False
) -> OverviewData:
    """Sample figures for the main view, with times counted back from ``now``."""
    values = {"ABC": _D("41200"), "DEF": _D("27800"), "GHI": _D("23500"), "JKL": _D("7500")}
    total = sum(values.values(), _D(0))
    holdings = (
        HoldingRow(
            ticker="ABC",
            name="ABC Chip Systems (sample)",
            exchange="NYSE",
            value=values["ABC"],
            share_percent=_share(values["ABC"], total),
            day_change_percent=_D("-1.8"),
            risk_label="High",
            risk_reason="Moves about twice as much as the market",
            price=_D("118.40"),
            price_currency="USD",
            price_as_of=now - timedelta(minutes=12),
            price_max_age=timedelta(minutes=45),
            stop_trigger=_D("112.90"),
            stop_limit=_D("105.00"),
            stop_is_set=True,
        ),
        HoldingRow(
            ticker="DEF",
            name="DEF Bank (sample)",
            exchange="GPW",
            value=values["DEF"],
            share_percent=_share(values["DEF"], total),
            day_change_percent=_D("0.6"),
            risk_label="Medium",
            risk_reason="One sector, so it can fall with that sector",
            price=_D("64.20"),
            price_currency="PLN",
            price_as_of=now - timedelta(days=3, hours=2),
            price_max_age=_DAY,
            stop_trigger=_D("62.90"),
            stop_limit=_D("58.50"),
            entered_by_hand=True,
        ),
        HoldingRow(
            ticker="GHI",
            name="GHI Broad Market ETF (sample)",
            exchange="NYSE Arca",
            value=values["GHI"],
            share_percent=_share(values["GHI"], total),
            day_change_percent=_D("-0.4"),
            risk_label="Lower",
            risk_reason="Spread across hundreds of companies",
            price=_D("40.55"),
            price_currency="USD",
            price_as_of=now - timedelta(minutes=12),
            price_max_age=timedelta(minutes=45),
            stop_trigger=_D("39.30"),
            stop_limit=_D("37.34"),
        ),
        HoldingRow(
            ticker="JKL",
            name="JKL Digital Assets Trust (sample)",
            exchange="NASDAQ",
            value=values["JKL"],
            share_percent=_share(values["JKL"], total),
            day_change_percent=_D("-4.2"),
            risk_label="High",
            risk_reason="Linked to crypto, which can swing sharply",
            price=_D("9.85"),
            price_currency="USD",
            price_as_of=now - timedelta(minutes=12),
            price_max_age=timedelta(minutes=45),
            stop_trigger=_D("9.30"),
            stop_limit=_D("8.40"),
            thin_trading=True,
        ),
    )
    today = now.date()
    return OverviewData(
        is_sample=True,
        base_currency=base_currency,
        banner=RiskBanner(
            score=62,
            band="Elevated",
            change=2,
            reason="Credit markets are getting nervous and volatility is above normal.",
            as_of=now - timedelta(hours=2),
            max_age=timedelta(hours=26),
            indicators_available=34,
            indicators_total=39,
        ),
        actions=(
            "Risk band is Elevated: check that every High-risk holding has a stop set.",
            "DEF has no stop set. Its suggested stop is shown in the table.",
        ),
        holdings=holdings,
        key_dates=(
            KeyDate(
                today + timedelta(days=1),
                "Central bank rate decision (sample)",
                "Interest rate news can move bonds and shares within minutes.",
            ),
            KeyDate(
                today + timedelta(days=3),
                "Earnings of ABC (sample)",
                "A held company reports; the price can jump either way.",
            ),
            KeyDate(
                today + timedelta(days=8),
                "Monthly options expiry (sample)",
                "Trading volume is often higher and prices can swing more than usual.",
            ),
        ),
        tiles=(
            SignalTile(
                "Volatility",
                "Watch",
                "Fear is above its usual level, but not extreme.",
                now - timedelta(hours=2),
                timedelta(hours=26),
            ),
            SignalTile(
                "Credit",
                "Danger",
                "Lenders are asking for more to hold risky debt.",
                now - timedelta(hours=20),
                timedelta(hours=48),
            ),
            SignalTile(
                "Market breadth",
                "Watch",
                "Fewer stocks are joining the rises.",
                now - timedelta(hours=2),
                timedelta(hours=26),
            ),
            SignalTile(
                "Big investors",
                "Calm",
                "Company insiders are buying about as much as usual.",
                now - timedelta(hours=5),
                timedelta(hours=26),
            ),
            _congress_tile(now, congress_enabled),
            SignalTile(
                "World events",
                "Watch",
                "Two news items to read before the market opens.",
                now - timedelta(hours=3),
                timedelta(hours=12),
            ),
        ),
        briefing=BriefingView(
            written_at=now - timedelta(hours=3),
            max_age=timedelta(hours=12),
            bullets=(
                "Sample text: shares ended mixed while bond yields rose.",
                "Sample text: ABC reports in three days, so its price may swing.",
                "Sample text: the rule-based score is unchanged by the news.",
            ),
            sources=(
                Source("Example news item one", "https://example.com/news/one"),
                Source("Example news item two", "https://example.com/news/two"),
            ),
        ),
        congress_enabled=congress_enabled,
    )


def _congress_tile(now: datetime, enabled: bool) -> SignalTile:
    if not enabled:
        return SignalTile("Congress", "Off", "Switched off. You can turn it on in your settings.")
    return SignalTile(
        "Congress",
        "Calm",
        "Lawmakers' trades show no clear lean either way.",
        now - timedelta(days=1),
        timedelta(days=3),
    )
