from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D

import pytest

from bearproof.risk.stops import ENTRY_NOTE, ExistingStop, StopError, StopKind, suggest_stop
from bearproof.settings import load_settings

S = load_settings(None).stops


def test_known_example_from_the_acceptance_checklist() -> None:
    # Close 40.55, low 39.50, broad ETF: 0.5% below the low (39.3025) is lower than 2% below
    # the close (39.739), so the trigger is 39.30 and the limit 5% below it.
    s = suggest_stop(D("40.55"), D("39.50"), StopKind.BROAD, S)
    assert s.trigger == D("39.30")
    assert s.limit == D("37.34")
    assert s.used_low and not s.kept_existing and not s.is_market_order
    assert s.summary() == "Trigger 39.30, Limit 37.34, 3.1% below today's close"
    assert s.notes[-1] == ENTRY_NOTE


def test_the_lower_of_the_two_prices_is_used() -> None:
    # A low only a little under the close: 2% below the close is the lower price.
    s = suggest_stop(D("100"), D("99.90"), StopKind.BROAD, S)
    assert s.trigger == D("98.00")
    # A low far under the close: 0.5% below the low wins.
    assert suggest_stop(D("100"), D("90"), StopKind.BROAD, S).trigger == D("89.55")


def test_limit_buffer_follows_the_kind_of_holding() -> None:
    limits = {
        kind: suggest_stop(D("100"), D("100"), kind, S).limit
        for kind in (StopKind.BROAD, StopKind.SECTOR, StopKind.SPECULATIVE)
    }
    assert limits == {
        StopKind.BROAD: D("93.10"),
        StopKind.SECTOR: D("91.14"),
        StopKind.SPECULATIVE: D("88.20"),
    }


def test_stop_market_has_no_limit() -> None:
    s = suggest_stop(D("100"), D("100"), StopKind.SECTOR, S, stop_market=True)
    assert s.limit is None and s.is_market_order
    assert s.summary() == "Trigger 98.00, stop market order (no limit), 2.0% below today's close"


def test_unknown_low_uses_the_close_rule_and_says_so() -> None:
    s = suggest_stop(D("40.55"), None, StopKind.BROAD, S)
    assert s.trigger == D("39.74")
    assert not s.used_low
    assert "low is not known" in s.notes[0]


def test_settings_change_the_result() -> None:
    wide = replace(S, below_close_percent=5.0, limit_buffer_broad_percent=10.0)
    s = suggest_stop(D("100"), None, StopKind.BROAD, wide)
    assert (s.trigger, s.limit) == (D("95.00"), D("85.50"))


def test_low_prices_get_finer_rounding() -> None:
    s = suggest_stop(D("0.5000"), D("0.4900"), StopKind.SPECULATIVE, S)
    assert s.trigger == D("0.4876")
    assert s.limit == D("0.4388")
    assert s.summary().startswith("Trigger 0.4876, Limit 0.4388")


def test_a_trigger_never_rounds_up_to_the_close() -> None:
    tiny = replace(S, small_price_decimals=4)
    s = suggest_stop(D("0.0003"), None, StopKind.BROAD, tiny)
    assert s.trigger < D("0.0003")
    assert s.limit is not None and s.limit < s.trigger


def test_a_price_too_small_to_round_is_refused() -> None:
    with pytest.raises(StopError, match="too small"):
        suggest_stop(D("0.0001"), None, StopKind.BROAD, S)


def test_an_existing_stop_is_never_moved_down() -> None:
    mine = ExistingStop(D("45.30"), D("43.00"))
    s = suggest_stop(D("46.00"), D("45.50"), StopKind.BROAD, S, existing=mine)
    assert s.kept_existing
    assert (s.trigger, s.limit) == (D("45.30"), D("43.00"))
    assert any("never moved down" in n for n in s.notes)
    assert s.summary() == "Trigger 45.30, Limit 43.00, 1.5% below today's close"


def test_a_higher_suggestion_raises_the_existing_stop() -> None:
    s = suggest_stop(D("50.00"), D("49.50"), StopKind.BROAD, S, existing=ExistingStop(D("40.00")))
    assert not s.kept_existing
    assert s.trigger == D("49.00")


def test_a_kept_stop_without_a_limit_is_noted() -> None:
    s = suggest_stop(D("46.00"), None, StopKind.BROAD, S, existing=ExistingStop(D("45.50")))
    assert s.kept_existing and s.limit is None
    assert any("no limit" in n for n in s.notes)


def test_a_kept_stop_keeps_its_own_precision() -> None:
    s = suggest_stop(D("46.00"), None, StopKind.BROAD, S, existing=ExistingStop(D("45.4321")))
    assert s.summary().startswith("Trigger 45.4321")


def test_an_existing_stop_above_the_close_is_described_in_words() -> None:
    s = suggest_stop(D("46.00"), None, StopKind.BROAD, S, existing=ExistingStop(D("47.00")))
    assert s.kept_existing
    assert s.summary().endswith("at or above today's close")


@pytest.mark.parametrize(
    ("close", "low", "message"),
    [
        (D("0"), None, "last close"),
        (D("-1"), None, "last close"),
        (D("NaN"), None, "last close"),
        (D("Infinity"), None, "last close"),
        (D("10"), D("0"), "low"),
        (D("10"), D("11"), "above the last close"),
    ],
)
def test_bad_prices_are_refused_in_plain_words(close: D, low: D | None, message: str) -> None:
    with pytest.raises(StopError, match=message):
        suggest_stop(close, low, StopKind.BROAD, S)


def test_a_bad_existing_stop_is_refused() -> None:
    with pytest.raises(StopError, match="existing stop"):
        suggest_stop(D("10"), None, StopKind.BROAD, S, existing=ExistingStop(D("0")))
