from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from bearproof.db import Holding, HoldingsRepository, connect, migrate
from bearproof.db.stops import SetStop, StopRecordError, StopStore, check_stop

NOW = datetime(2026, 12, 29, 22, 0, tzinfo=UTC)
TODAY = date(2026, 12, 29)


@pytest.fixture
def stores() -> tuple[HoldingsRepository, StopStore]:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return HoldingsRepository(conn), StopStore(conn)


def add(repo: HoldingsRepository, ticker: str) -> int:
    saved = repo.add(Holding(ticker=ticker, exchange="NYSE", currency="USD"))
    assert saved.id is not None
    return saved.id


def test_a_recorded_stop_is_read_back_exactly(
    stores: tuple[HoldingsRepository, StopStore],
) -> None:
    repo, store = stores
    hid = add(repo, "ABC")
    assert store.get(hid) is None
    store.record(hid, Decimal("39.30"), Decimal("37.34"), date(2026, 12, 20), NOW)
    assert store.get(hid) == SetStop(Decimal("39.30"), Decimal("37.34"), date(2026, 12, 20))


def test_a_stop_market_order_has_no_limit(stores: tuple[HoldingsRepository, StopStore]) -> None:
    repo, store = stores
    hid = add(repo, "ABC")
    store.record(hid, Decimal("12"), None, TODAY, NOW)
    found = store.get(hid)
    assert found is not None and found.limit is None
    assert found.as_existing().limit is None


def test_recording_again_replaces_the_earlier_stop(
    stores: tuple[HoldingsRepository, StopStore],
) -> None:
    repo, store = stores
    hid = add(repo, "ABC")
    store.record(hid, Decimal("10"), Decimal("9"), date(2026, 12, 1), NOW)
    store.record(hid, Decimal("11"), None, date(2026, 12, 15), NOW)
    assert store.get(hid) == SetStop(Decimal("11"), None, date(2026, 12, 15))
    assert len(store.all_stops()) == 1


def test_clearing_removes_the_tick(stores: tuple[HoldingsRepository, StopStore]) -> None:
    repo, store = stores
    hid = add(repo, "ABC")
    assert store.clear(hid) is False
    store.record(hid, Decimal("10"), None, TODAY, NOW)
    assert store.clear(hid) is True
    assert store.get(hid) is None


def test_all_stops_are_listed_by_holding(stores: tuple[HoldingsRepository, StopStore]) -> None:
    repo, store = stores
    a, b, c = add(repo, "ABC"), add(repo, "DEF"), add(repo, "GHI")
    store.record(a, Decimal("10"), None, TODAY, NOW)
    store.record(c, Decimal("5"), Decimal("4.5"), TODAY, NOW)
    assert set(store.all_stops()) == {a, c}
    assert b not in store.all_stops()


def test_deleting_a_holding_deletes_its_stop(
    stores: tuple[HoldingsRepository, StopStore],
) -> None:
    repo, store = stores
    hid = add(repo, "ABC")
    store.record(hid, Decimal("10"), None, TODAY, NOW)
    repo.delete(hid)
    assert store.all_stops() == {}


def test_a_missing_holding_is_explained(stores: tuple[HoldingsRepository, StopStore]) -> None:
    _, store = stores
    with pytest.raises(LookupError, match="no longer exists"):
        store.record(999, Decimal("10"), None, TODAY, NOW)


@pytest.mark.parametrize(
    ("trigger", "limit", "message"),
    [
        ("0", None, "trigger must be a number above zero"),
        ("-3", None, "trigger must be a number above zero"),
        ("NaN", None, "trigger must be a number above zero"),
        ("Infinity", None, "trigger must be a number above zero"),
        ("2000000000", None, "trigger must be a number above zero"),
        ("10", "0", "limit must be a number above zero"),
        ("10", "NaN", "limit must be a number above zero"),
        ("10", "10.5", "limit is above the trigger"),
    ],
)
def test_a_stop_that_cannot_be_right_is_refused(
    trigger: str, limit: str | None, message: str
) -> None:
    with pytest.raises(StopRecordError, match=message):
        check_stop(Decimal(trigger), None if limit is None else Decimal(limit), TODAY, TODAY)


def test_a_limit_equal_to_the_trigger_is_allowed() -> None:
    check_stop(Decimal("10"), Decimal("10"), TODAY, TODAY)


def test_a_future_date_is_refused_and_leaves_the_old_stop(
    stores: tuple[HoldingsRepository, StopStore],
) -> None:
    repo, store = stores
    hid = add(repo, "ABC")
    store.record(hid, Decimal("10"), None, TODAY, NOW)
    with pytest.raises(StopRecordError, match="in the future"):
        store.record(hid, Decimal("11"), None, date(2026, 12, 30), NOW)
    assert store.get(hid) == SetStop(Decimal("10"), None, TODAY)


def test_the_owners_own_date_decides_what_is_in_the_future(
    stores: tuple[HoldingsRepository, StopStore],
) -> None:
    repo, store = stores
    hid = add(repo, "ABC")
    # 22:00 on 29 Dec in UTC is already 30 Dec for someone in Warsaw.
    store.record(hid, Decimal("10"), None, date(2026, 12, 30), NOW, today=date(2026, 12, 30))
    assert store.get(hid) == SetStop(Decimal("10"), None, date(2026, 12, 30))
    with pytest.raises(StopRecordError, match="in the future"):
        store.record(hid, Decimal("10"), None, date(2026, 12, 31), NOW, today=date(2026, 12, 30))
