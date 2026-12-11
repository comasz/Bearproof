"""The main-view data model and the sample figures that fill it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from bearproof import asof
from bearproof.web import overview, sample

NOW = datetime(2026, 3, 3, 14, 0, tzinfo=UTC)


def data(**kwargs: bool) -> overview.OverviewData:
    return sample.sample_overview(NOW, **kwargs)


def test_sample_is_labelled_as_sample() -> None:
    assert data().is_sample


def test_sample_respects_the_list_limits_of_the_spec() -> None:
    d = data()
    assert 1 <= len(d.actions) <= overview.MAX_ACTIONS
    assert len(d.key_dates) <= overview.MAX_KEY_DATES
    assert len(d.tiles) == 6
    assert d.briefing is not None
    assert len(d.briefing.bullets) <= overview.MAX_BRIEFING_BULLETS
    assert len(d.holdings) <= overview.MAX_LIST_ITEMS


def test_sample_uses_only_made_up_tickers() -> None:
    assert {row.ticker for row in data().holdings} == {"ABC", "DEF", "GHI", "JKL"}
    assert all("(sample)" in row.name for row in data().holdings)


def test_shares_add_up_to_the_whole_portfolio() -> None:
    assert sum(row.share_percent for row in data().holdings) == Decimal("100.0")


def test_known_stop_example_from_the_spec() -> None:
    row = next(r for r in data().holdings if r.ticker == "GHI")
    assert row.price == Decimal("40.55")
    assert row.stop_trigger == Decimal("39.30")
    assert row.stop_limit == Decimal("37.34")
    assert round(row.stop_distance_percent or 0, 1) == Decimal("3.1")


def test_stop_distance_needs_a_trigger_and_a_price() -> None:
    row = data().holdings[0]
    assert replace(row, stop_trigger=None).stop_distance_percent is None
    assert replace(row, price=Decimal(0)).stop_distance_percent is None


def test_sample_has_one_stale_and_one_hand_entered_price() -> None:
    stale = [r for r in data().holdings if asof.is_stale(r.price_as_of, r.price_max_age, NOW)]
    assert [r.ticker for r in stale] == ["DEF"]
    assert [r.ticker for r in data().holdings if r.entered_by_hand] == ["DEF"]


def test_sample_banner_is_consistent() -> None:
    banner = data().banner
    assert banner.band == "Elevated"
    assert 45 <= banner.score <= 64
    assert banner.indicators_available <= banner.indicators_total


def test_congress_tile_is_off_by_default_and_on_when_enabled() -> None:
    def tile(d: overview.OverviewData) -> overview.SignalTile:
        return next(t for t in d.tiles if t.name == "Congress")

    assert tile(data()).word == "Off"
    assert not data().congress_enabled
    assert tile(data(congress_enabled=True)).word == "Calm"
    assert data(congress_enabled=True).congress_enabled


def test_unknown_band_score_label_and_word_are_refused() -> None:
    d = data()
    with pytest.raises(ValueError, match="band"):
        replace(d, banner=replace(d.banner, band="Scary"))
    with pytest.raises(ValueError, match="between 0 and 100"):
        replace(d, banner=replace(d.banner, score=101))
    with pytest.raises(ValueError, match="risk label"):
        replace(d, holdings=(replace(d.holdings[0], risk_label="Safe"),))
    with pytest.raises(ValueError, match="signal word"):
        replace(d, tiles=(replace(d.tiles[0], word="Green"),))


def test_times_are_aware_so_labels_are_unambiguous() -> None:
    d = data()
    assert d.banner.as_of.tzinfo is not None
    assert all(r.price_as_of.tzinfo is not None for r in d.holdings)
    assert d.briefing is not None and d.briefing.written_at - NOW < timedelta(0)
