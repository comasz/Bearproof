from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from bearproof.connectors.fx import NbpRate
from bearproof.db import connect, migrate
from bearproof.db.fx import FxStore

FETCHED = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)


def rate(currency: str, day: str, value: str, table_no: str = "1/A/NBP/2026") -> NbpRate:
    return NbpRate(currency, date.fromisoformat(day), Decimal(value), table_no)


@pytest.fixture
def store() -> FxStore:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return FxStore(conn)


def test_empty_store(store: FxStore) -> None:
    assert store.latest_date() is None
    assert store.latest_table() is None
    assert store.rate_on("USD", date(2026, 12, 4)) is None
    assert store.rate_before("USD", date(2026, 12, 4)) is None
    assert store.count() == 0


def test_save_and_read_back_exact_values(store: FxStore) -> None:
    assert (
        store.save_rates(
            [rate("USD", "2026-12-03", "4.1002"), rate("EUR", "2026-12-03", "4.25")], FETCHED
        )
        == 2
    )
    found = store.rate_on("usd", date(2026, 12, 3))
    assert found == rate("USD", "2026-12-03", "4.1002")
    assert store.latest_date() == date(2026, 12, 3)


def test_latest_table_returns_only_the_newest_day(store: FxStore) -> None:
    store.save_rates(
        [
            rate("USD", "2026-12-03", "4.10"),
            rate("EUR", "2026-12-03", "4.25"),
            rate("USD", "2026-12-04", "4.12"),
        ],
        FETCHED,
    )
    assert store.latest_table() == (date(2026, 12, 4), {"USD": Decimal("4.12")})


def test_saving_a_day_again_replaces_the_rate(store: FxStore) -> None:
    store.save_rates([rate("USD", "2026-12-03", "4.10")], FETCHED)
    store.save_rates([rate("USD", "2026-12-03", "4.11", "2/A/NBP/2026")], FETCHED)
    assert store.count() == 1
    found = store.rate_on("USD", date(2026, 12, 3))
    assert found is not None and found.pln_per_unit == Decimal("4.11")
    assert found.table_no == "2/A/NBP/2026"


def test_rate_before_is_the_previous_business_day(store: FxStore) -> None:
    store.save_rates(
        [
            rate("USD", "2026-12-03", "4.10"),  # Thursday
            rate("USD", "2026-12-04", "4.12"),  # Friday
            rate("USD", "2026-12-07", "4.14"),  # Monday
        ],
        FETCHED,
    )
    # A trade on Monday uses Friday's table, never its own day's.
    before_monday = store.rate_before("USD", date(2026, 12, 7))
    assert before_monday is not None and before_monday.effective_date == date(2026, 12, 4)
    # A trade on a Saturday or Sunday also uses Friday.
    for day in (date(2026, 12, 5), date(2026, 12, 6)):
        found = store.rate_before("USD", day)
        assert found is not None and found.effective_date == date(2026, 12, 4)
    assert store.rate_before("USD", date(2026, 12, 3)) is None
    assert store.rate_before("EUR", date(2026, 12, 7)) is None


def test_rate_before_can_refuse_old_rates(store: FxStore) -> None:
    store.save_rates([rate("USD", "2026-11-02", "4.00")], FETCHED)
    assert store.rate_before("USD", date(2026, 12, 7)) is not None
    assert store.rate_before("USD", date(2026, 12, 7), max_age_days=7) is None
    assert store.rate_before("USD", date(2026, 11, 6), max_age_days=7) is not None


def test_times_need_a_timezone(store: FxStore) -> None:
    with pytest.raises(ValueError, match="timezone"):
        store.save_rates([rate("USD", "2026-12-03", "4.1")], datetime(2026, 12, 8, 15, 0))
