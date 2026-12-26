from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from bearproof.db import connect, migrate
from bearproof.db.bars import BarStore
from bearproof.risk.liquidity import DailyBar

AT = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)


def bar(
    day: str, high: str = "11", low: str = "9", close: str = "10", volume: int | None = 1000
) -> DailyBar:
    return DailyBar(date.fromisoformat(day), Decimal(high), Decimal(low), Decimal(close), volume)


@pytest.fixture
def store() -> BarStore:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return BarStore(conn)


def test_empty_store(store: BarStore) -> None:
    assert store.bars("ABC", "NYSE") == []
    assert store.latest_bar_day("ABC", "NYSE") is None
    assert store.closes("SP500") == {}
    assert store.latest_close_day("SP500") is None


def test_bars_come_back_exact_and_oldest_first(store: BarStore) -> None:
    saved = store.save_bars(
        "ABC",
        "NYSE",
        [bar("2026-12-03", close="10.125"), bar("2026-12-01", volume=None), bar("2026-12-02")],
        "Finnhub",
        AT,
    )
    assert saved == 3
    found = store.bars("ABC", "NYSE")
    assert [b.day for b in found] == [date(2026, 12, d) for d in (1, 2, 3)]
    assert found[2].close == Decimal("10.125")
    assert found[0].volume is None
    assert store.latest_bar_day("ABC", "NYSE") == date(2026, 12, 3)


def test_limit_keeps_the_newest_days(store: BarStore) -> None:
    store.save_bars("ABC", "NYSE", [bar(f"2026-12-0{d}") for d in range(1, 6)], "x", AT)
    assert [b.day.day for b in store.bars("ABC", "NYSE", limit=2)] == [4, 5]


def test_listings_are_kept_apart(store: BarStore) -> None:
    store.save_bars("ABC", "NYSE", [bar("2026-12-01")], "x", AT)
    store.save_bars("ABC", "TSX", [bar("2026-12-01", close="13")], "x", AT)
    store.save_bars("DEF", "NYSE", [bar("2026-12-01", close="7")], "x", AT)
    assert store.bars("ABC", "NYSE")[0].close == Decimal(10)
    assert store.bars("ABC", "TSX")[0].close == Decimal(13)
    assert store.bars("DEF", "NYSE")[0].close == Decimal(7)


def test_saving_a_day_again_replaces_it(store: BarStore) -> None:
    store.save_bars("ABC", "NYSE", [bar("2026-12-01", close="10")], "x", AT)
    store.save_bars("ABC", "NYSE", [bar("2026-12-01", close="10.5", volume=2000)], "y", AT)
    found = store.bars("ABC", "NYSE")
    assert len(found) == 1
    assert (found[0].close, found[0].volume) == (Decimal("10.5"), 2000)


@pytest.mark.parametrize(
    "bad",
    [
        bar("2026-12-02", high="8", low="9"),
        bar("2026-12-02", low="0"),
        bar("2026-12-02", close="-1"),
        bar("2026-12-02", close="NaN"),
        bar("2026-12-02", high="Infinity"),
        bar("2026-12-02", volume=-5),
    ],
)
def test_an_unusable_bar_writes_nothing(store: BarStore, bad: DailyBar) -> None:
    with pytest.raises(ValueError, match="2026-12-02"):
        store.save_bars("ABC", "NYSE", [bar("2026-12-01"), bad], "x", AT)
    assert store.bars("ABC", "NYSE") == []


def test_times_need_a_timezone(store: BarStore) -> None:
    with pytest.raises(ValueError, match="timezone"):
        store.save_bars("ABC", "NYSE", [bar("2026-12-01")], "x", datetime(2026, 12, 26))


def test_market_closes_round_trip(store: BarStore) -> None:
    closes = {date(2026, 12, 2): Decimal("6000.5"), date(2026, 12, 1): Decimal("5990")}
    assert store.save_closes("SP500", closes, "FRED", AT) == 2
    assert list(store.closes("SP500")) == [date(2026, 12, 1), date(2026, 12, 2)]
    assert store.closes("SP500", limit=1) == {date(2026, 12, 2): Decimal("6000.5")}
    assert store.latest_close_day("SP500") == date(2026, 12, 2)
    assert store.closes("OTHER") == {}


def test_market_close_replaced_and_checked(store: BarStore) -> None:
    store.save_closes("SP500", {date(2026, 12, 1): Decimal(100)}, "FRED", AT)
    store.save_closes("SP500", {date(2026, 12, 1): Decimal(101)}, "FRED", AT)
    assert store.closes("SP500") == {date(2026, 12, 1): Decimal(101)}
    with pytest.raises(ValueError, match="2026-12-02"):
        store.save_closes(
            "SP500", {date(2026, 12, 3): Decimal(5), date(2026, 12, 2): Decimal(0)}, "FRED", AT
        )
    assert list(store.closes("SP500")) == [date(2026, 12, 1)]


def test_stored_bars_feed_the_liquidity_check(store: BarStore) -> None:
    from bearproof.risk.liquidity import check_liquidity
    from bearproof.settings import load_settings

    store.save_bars(
        "ABC", "NYSE", [bar(f"2026-12-{d:02d}", volume=1000) for d in range(1, 8)], "x", AT
    )
    result = check_liquidity(store.bars("ABC", "NYSE"), load_settings().liquidity)
    assert result.thin is True
    assert result.average_volume == 1000
