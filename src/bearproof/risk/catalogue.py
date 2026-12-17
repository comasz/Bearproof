"""The built-in indicator catalogue: which indicators exist and which group each belongs to.

This is the default set from the dashboard spec (13 groups). The catalogue says what is
expected, so "X of N indicators available" has a fixed N. The watch and danger levels for each
indicator ship with the connector that supplies it, and a private profile may add, change or
remove entries (see ``bearproof.risk.profile``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from bearproof.risk.readings import is_valid_id


@dataclass(frozen=True)
class IndicatorInfo:
    indicator_id: str
    group: str
    # A short plain-language name for the indicator table.
    label: str

    def __post_init__(self) -> None:
        for kind, name in (("indicator", self.indicator_id), ("group", self.group)):
            if not is_valid_id(name):
                raise ValueError(
                    f"The {kind} name '{name}' should use lower-case letters, digits and "
                    "underscores, starting with a letter."
                )


_ENTRIES: tuple[tuple[str, str, str], ...] = (
    ("market_trend", "sp500_vs_50d", "S&P 500 versus its 50-day average"),
    ("market_trend", "sp500_vs_200d", "S&P 500 versus its 200-day average"),
    ("market_trend", "sp500_drawdown", "S&P 500 drop from its last high"),
    ("volatility", "vix_level", "VIX level"),
    ("volatility", "vix_vs_vix3m", "VIX versus 3-month VIX"),
    ("options", "put_call_ratio", "Put/call ratio"),
    ("options", "downside_put_demand", "Demand for downside puts"),
    ("big_investors", "insider_buy_sell_ratio", "Insider buying versus selling"),
    ("big_investors", "insider_cluster_buys", "Insider cluster buys"),
    ("big_investors", "institutional_13f_changes", "Large-fund position changes (13F)"),
    ("positioning", "margin_debt", "Margin debt"),
    ("positioning", "stock_etf_flows", "Fund flows into stock ETFs"),
    ("breadth", "pct_above_200d", "Share of S&P 500 stocks above their 200-day average"),
    ("breadth", "advancers_vs_decliners", "Advancing versus declining stocks"),
    ("credit", "hy_spread", "High-yield bond spread"),
    ("credit", "hy_spread_change_20d", "High-yield spread, change over 20 days"),
    ("cash_and_liquidity", "yield_2y", "2-year Treasury yield"),
    ("cash_and_liquidity", "fed_balance_sheet", "Federal Reserve balance sheet"),
    ("cash_and_liquidity", "money_market_assets", "Money market fund assets"),
    ("economy", "jobless_claims", "Weekly jobless claims"),
    ("economy", "yield_curve_10y_2y", "Yield curve (10-year minus 2-year)"),
    ("economy", "factory_surveys", "Factory surveys"),
    ("sentiment", "aaii_bull_bear", "AAII bull/bear survey"),
    ("safe_havens", "gold_trend", "Gold price trend"),
    ("safe_havens", "gold_vs_sp500", "Gold versus the S&P 500"),
    ("safe_havens", "us_dollar", "US dollar"),
    ("congress", "congress_net_buying", "Net buying by members of Congress"),
    ("history", "pre_drop_similarity", "Similarity to the months before past drops"),
)

DEFAULT_INDICATORS: Mapping[str, IndicatorInfo] = {
    indicator_id: IndicatorInfo(indicator_id, group, label)
    for group, indicator_id, label in _ENTRIES
}
