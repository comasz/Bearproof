"""Base-currency valuation of holdings.

Rates are quoted as "units of base currency per one unit of the foreign currency". Money
is handled as ``Decimal``. A holding that cannot be valued (no price or no rate) is
listed with a plain-language reason and left out of totals and shares, never guessed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from bearproof.db.holdings import Holding
from bearproof.tickers import get_exchange

_MINOR_UNITS = Decimal(100)


class MissingRateError(ValueError):
    """Raised when no exchange rate is known for a currency."""


def _code(currency: str) -> str:
    return currency.strip().upper()


@dataclass(frozen=True)
class FxRates:
    base: str
    rates: Mapping[str, Decimal]
    as_of: datetime

    def __post_init__(self) -> None:
        if self.as_of.tzinfo is None:
            raise ValueError("Exchange rates need a timezone-aware 'as of' time")
        cleaned: dict[str, Decimal] = {}
        for currency, rate in self.rates.items():
            if not rate.is_finite() or rate <= 0:
                raise ValueError(f"The exchange rate for {currency} must be a positive number")
            cleaned[_code(currency)] = rate
        object.__setattr__(self, "base", _code(self.base))
        object.__setattr__(self, "rates", cleaned)

    def rate_to_base(self, currency: str) -> Decimal:
        code = _code(currency)
        if code == self.base:
            return Decimal(1)
        try:
            return self.rates[code]
        except KeyError:
            raise MissingRateError(
                f"We have no exchange rate for {code} to {self.base} yet."
            ) from None

    def to_base(self, amount: Decimal, currency: str) -> Decimal:
        return amount * self.rate_to_base(currency)

    def convert(self, amount: Decimal, source: str, target: str) -> Decimal:
        """Convert through the base currency."""
        if _code(source) == _code(target):
            return amount
        return self.to_base(amount, source) / self.rate_to_base(target)


def fx_rates_from_pln(base: str, pln_per_unit: Mapping[str, Decimal], as_of: datetime) -> FxRates:
    """Build ``FxRates`` from official zloty rates (zloty per one unit of each currency).

    For a base other than the zloty, each rate is a cross rate through the zloty, and the
    zloty itself becomes a foreign currency. Raises ``MissingRateError`` when the base
    currency has no rate, since nothing could then be valued.
    """
    code = _code(base)
    if code == "PLN":
        return FxRates(code, dict(pln_per_unit), as_of)
    try:
        base_in_pln = pln_per_unit[code]
    except KeyError:
        raise MissingRateError(f"We have no exchange rate for {code} to PLN yet.") from None
    rates = {cur: rate / base_in_pln for cur, rate in pln_per_unit.items() if cur != code}
    rates["PLN"] = Decimal(1) / base_in_pln
    return FxRates(code, rates, as_of)


@dataclass(frozen=True)
class HoldingValue:
    holding: Holding
    price: Decimal | None
    value_local: Decimal | None = None
    value_base: Decimal | None = None
    cost_base: Decimal | None = None
    gain_base: Decimal | None = None
    gain_pct: Decimal | None = None
    share_pct: Decimal | None = None
    problem: str | None = None

    @property
    def valued(self) -> bool:
        return self.value_base is not None


@dataclass(frozen=True)
class Portfolio:
    base: str
    rates_as_of: datetime
    holdings: tuple[HoldingValue, ...]
    total_base: Decimal

    @property
    def unvalued(self) -> tuple[HoldingValue, ...]:
        return tuple(h for h in self.holdings if not h.valued)


def price_in_major_units(price: Decimal, exchange: str) -> Decimal:
    """London prices arrive in pence; convert to pounds so they match the listing currency."""
    return price / _MINOR_UNITS if get_exchange(exchange).quoted_in_minor_units else price


def value_holding(holding: Holding, price: Decimal | None, fx: FxRates) -> HoldingValue:
    if holding.quantity is None:
        return HoldingValue(holding, price, problem="Watch only: no shares to value.")
    if price is None:
        return HoldingValue(
            holding, None, problem=f"No recent price for {holding.ticker}, so it is not valued."
        )
    try:
        local = holding.quantity * price_in_major_units(price, holding.exchange)
        base_value = fx.to_base(local, holding.currency)
        cost_base = (
            fx.to_base(holding.quantity * holding.avg_cost, holding.currency)
            if holding.avg_cost is not None
            else None
        )
    except MissingRateError as exc:
        return HoldingValue(holding, price, problem=str(exc))
    gain = base_value - cost_base if cost_base is not None else None
    pct = gain / cost_base * 100 if gain is not None and cost_base else None
    return HoldingValue(holding, price, local, base_value, cost_base, gain, pct)


def value_portfolio(
    holdings: Iterable[Holding], prices: Mapping[tuple[str, str], Decimal], fx: FxRates
) -> Portfolio:
    """Value holdings; ``prices`` is keyed by ``(ticker, exchange)`` in quote units."""
    rows = [value_holding(h, prices.get((h.ticker, h.exchange)), fx) for h in holdings]
    total = sum((r.value_base for r in rows if r.value_base is not None), Decimal(0))
    out = tuple(_with_share(r, total) if r.value_base is not None else r for r in rows)
    return Portfolio(fx.base, fx.as_of, out, total)


def _with_share(row: HoldingValue, total: Decimal) -> HoldingValue:
    assert row.value_base is not None
    share = row.value_base / total * 100 if total else Decimal(0)
    return replace(row, share_pct=share)
