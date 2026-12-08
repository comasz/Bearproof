from datetime import UTC, datetime
from decimal import Decimal as D

import pytest

from bearproof.db.holdings import Holding
from bearproof.valuation import (
    FxRates,
    MissingRateError,
    fx_rates_from_pln,
    value_holding,
    value_portfolio,
)

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
FX = FxRates("PLN", {"USD": D("4.00"), "gbp": D("5.00")}, NOW)


def test_convert_through_base() -> None:
    assert FX.convert(D(10), "USD", "PLN") == D(40)
    assert FX.convert(D(10), "USD", "GBP") == D(8)
    assert FX.convert(D(7), "pln", "PLN") == D(7)


def test_missing_rate_is_plain() -> None:
    with pytest.raises(MissingRateError, match="no exchange rate for CAD"):
        FX.to_base(D(1), "CAD")


def test_bad_rates_rejected() -> None:
    with pytest.raises(ValueError):
        FxRates("PLN", {"USD": D(0)}, NOW)
    with pytest.raises(ValueError):
        FxRates("PLN", {"USD": D("NaN")}, NOW)
    with pytest.raises(ValueError):
        FxRates("PLN", {}, datetime(2026, 1, 1))


def test_value_with_gain() -> None:
    h = Holding("ABC", "NYSE", "USD", D(10), D(20))
    v = value_holding(h, D(25), FX)
    assert v.value_local == D(250)
    assert v.value_base == D(1000)
    assert v.cost_base == D(800)
    assert v.gain_base == D(200)
    assert v.gain_pct == D(25)


def test_london_pence_converted() -> None:
    h = Holding("DEF", "LSE", "GBP", D(100), D(2))
    v = value_holding(h, D(250), FX)  # 250 pence = 2.50 pounds
    assert v.value_local == D(250)
    assert v.value_base == D(1250)


def test_problems_are_reported_not_guessed() -> None:
    assert "Watch only" in (value_holding(Holding("ABC", "NYSE", "USD"), D(1), FX).problem or "")
    no_price = value_holding(Holding("ABC", "NYSE", "USD", D(1)), None, FX)
    assert not no_price.valued and "No recent price" in (no_price.problem or "")
    no_rate = value_holding(Holding("GHI", "TSX", "CAD", D(1)), D(5), FX)
    assert not no_rate.valued and "CAD" in (no_rate.problem or "")


def test_portfolio_shares_and_exclusions() -> None:
    holdings = [
        Holding("ABC", "NYSE", "USD", D(10)),
        Holding("DEF", "GPW", "PLN", D(30)),
        Holding("GHI", "TSX", "CAD", D(1)),
        Holding("JKL", "NYSE", "USD"),
    ]
    prices = {("ABC", "NYSE"): D(25), ("DEF", "GPW"): D(10), ("GHI", "TSX"): D(5)}
    p = value_portfolio(holdings, prices, FX)
    assert p.total_base == D(1300)
    shares = {h.holding.ticker: h.share_pct for h in p.holdings}
    assert shares["ABC"] == D(1000) / D(1300) * 100
    assert shares["GHI"] is None
    assert [h.holding.ticker for h in p.unvalued] == ["GHI", "JKL"]


def test_empty_portfolio() -> None:
    p = value_portfolio([], {}, FX)
    assert p.total_base == 0 and p.holdings == ()


def test_rates_from_official_zloty_table() -> None:
    fx = fx_rates_from_pln("pln", {"USD": D("4.00"), "EUR": D("4.50")}, NOW)
    assert fx.base == "PLN"
    assert fx.to_base(D(10), "EUR") == D(45)


def test_rates_from_official_table_for_another_base() -> None:
    fx = fx_rates_from_pln("USD", {"USD": D("4.00"), "EUR": D("5.00")}, NOW)
    assert fx.base == "USD"
    assert fx.rate_to_base("EUR") == D("1.25")
    assert fx.rate_to_base("PLN") == D("0.25")
    assert fx.rate_to_base("USD") == 1
    # A holding priced in euros is valued in dollars through the zloty.
    assert fx.convert(D(80), "EUR", "PLN") == D(400)


def test_rates_from_official_table_without_the_base() -> None:
    with pytest.raises(MissingRateError, match="XYZ"):
        fx_rates_from_pln("XYZ", {"USD": D("4.00")}, NOW)
