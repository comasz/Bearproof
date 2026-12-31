import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from bearproof.connectors.prices import Quote
from bearproof.db import Holding, HoldingsRepository, connect, migrate
from bearproof.db.prices import PriceStore
from bearproof.db.stops import StopStore
from bearproof.db.themes import ThemeStore
from bearproof.entry import MAX_NOTES_LENGTH, HoldingEntry
from bearproof.settings import load_settings

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
SETTINGS = load_settings()


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = connect("sqlite:///:memory:")
    migrate(c)
    return c


@pytest.fixture
def entry(conn: sqlite3.Connection) -> HoldingEntry:
    return HoldingEntry(conn, SETTINGS, NOW)


def add_holding(
    conn: sqlite3.Connection, ticker: str = "ABC", exchange: str = "NYSE", currency: str = "USD"
) -> int:
    saved = HoldingsRepository(conn).add(
        Holding(ticker=ticker, exchange=exchange, currency=currency, quantity=Decimal(10))
    )
    assert saved.id is not None
    return saved.id


def save_price(conn: sqlite3.Connection, price: str, day: date, exchange: str = "NYSE") -> None:
    PriceStore(conn).save_quote(
        Quote(
            ticker="ABC",
            exchange=exchange,
            price=Decimal(price),
            previous_close=None,
            volume=None,
            as_of=datetime(day.year, day.month, day.day, tzinfo=UTC),
            end_of_day=True,
            source="Test",
        ),
        NOW,
    )


class TestAdd:
    def test_adds_a_holding_with_tags(self, conn: sqlite3.Connection, entry: HoldingEntry) -> None:
        result = entry.add(
            {
                "ticker": "abc",
                "exchange": "nyse",
                "quantity": "10",
                "avg_cost": "12.50",
                "purchase_date": "2026-03-14",
                "notes": " first lot ",
                "themes": "Semiconductors; growth",
            }
        )
        assert result.ok
        assert result.message == "ABC on NYSE was added to your holdings."
        [holding] = HoldingsRepository(conn).list_all()
        assert (holding.quantity, holding.avg_cost) == (Decimal(10), Decimal("12.50"))
        assert holding.notes == "first lot"
        assert holding.id is not None
        assert ThemeStore(conn).tags(holding.id) == ("semiconductors", "growth")

    def test_no_quantity_is_a_watch_list_entry(self, entry: HoldingEntry) -> None:
        result = entry.add({"ticker": "DEF.WA"})
        assert result.ok
        assert result.message == "DEF on GPW was added to your watch list."

    def test_a_bad_field_saves_nothing_and_says_why(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        result = entry.add({"ticker": "ABC", "exchange": "NYSE", "quantity": "ten"})
        assert not result.ok
        assert "'ten'" in result.message and "not a number" in result.message
        assert HoldingsRepository(conn).list_all() == []

    def test_a_bad_tag_saves_no_holding(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        result = entry.add({"ticker": "ABC", "exchange": "NYSE", "themes": "semis, bad!tag"})
        assert not result.ok
        assert "Use letters, digits" in result.message
        assert HoldingsRepository(conn).list_all() == []

    def test_too_many_tags_are_refused(self, conn: sqlite3.Connection) -> None:
        settings = replace(SETTINGS, themes=replace(SETTINGS.themes, max_tags_per_holding=2))
        result = HoldingEntry(conn, settings, NOW).add(
            {"ticker": "ABC", "exchange": "NYSE", "themes": "a, b, c"}
        )
        assert not result.ok
        assert "at most 2" in result.message
        assert HoldingsRepository(conn).list_all() == []

    def test_a_second_add_of_the_same_listing_is_refused(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        form = {"ticker": "ABC", "exchange": "NYSE", "quantity": "1"}
        assert entry.add(form).ok
        again = entry.add(form)
        assert not again.ok
        assert "already in your list" in again.message
        assert len(HoldingsRepository(conn).list_all()) == 1

    def test_a_missing_exchange_is_explained(self, entry: HoldingEntry) -> None:
        result = entry.add({"ticker": "ABC"})
        assert not result.ok
        assert "Pick the exchange for ABC" in result.message

    def test_a_very_long_note_is_refused(self, entry: HoldingEntry) -> None:
        result = entry.add(
            {"ticker": "ABC", "exchange": "NYSE", "notes": "x" * (MAX_NOTES_LENGTH + 1)}
        )
        assert not result.ok
        assert "Shorten it" in result.message


class TestEdit:
    def test_changes_quantity_cost_date_and_note(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        holding_id = add_holding(conn)
        result = entry.edit(
            holding_id,
            {"quantity": "25", "avg_cost": "11", "purchase_date": "2026-01-02", "notes": "added"},
        )
        assert result.ok
        saved = HoldingsRepository(conn).get(holding_id)
        assert saved is not None
        assert (saved.quantity, saved.avg_cost) == (Decimal(25), Decimal(11))
        assert saved.purchase_date == date(2026, 1, 2)
        assert (saved.ticker, saved.exchange, saved.currency) == ("ABC", "NYSE", "USD")
        assert saved.notes == "added"

    def test_a_blank_quantity_makes_it_watch_only(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        holding_id = add_holding(conn)
        assert entry.edit(holding_id, {"quantity": ""}).ok
        saved = HoldingsRepository(conn).get(holding_id)
        assert saved is not None and saved.watch_only

    def test_a_bad_value_changes_nothing(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        holding_id = add_holding(conn)
        result = entry.edit(holding_id, {"quantity": "-3"})
        assert not result.ok
        assert "cannot be negative" in result.message
        saved = HoldingsRepository(conn).get(holding_id)
        assert saved is not None and saved.quantity == Decimal(10)

    def test_a_holding_that_was_removed(self, entry: HoldingEntry) -> None:
        result = entry.edit(999, {"quantity": "1"})
        assert not result.ok
        assert "no longer in your list" in result.message


class TestDelete:
    def test_removes_the_holding_with_its_tags_and_stop_and_logs_it(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        keep = add_holding(conn, "DEF")
        gone = add_holding(conn)
        ThemeStore(conn).set_tags(gone, ("defence",), 6)
        assert entry.record_stop(gone, {"trigger": "9", "limit": "8", "date": "2026-12-30"}).ok
        result = entry.delete(gone)
        assert result.ok
        assert "ABC on NYSE was deleted" in result.message
        assert "Nothing was changed at your broker" in result.message
        assert [h.id for h in HoldingsRepository(conn).list_all()] == [keep]
        assert ThemeStore(conn).tags(gone) == ()
        assert StopStore(conn).get(gone) is None
        actions = [e.action for e in HoldingsRepository(conn).history(gone)]
        assert actions[-1] == "delete"

    def test_a_holding_that_is_gone_is_explained(self, entry: HoldingEntry) -> None:
        for bad in (404, 0, -1, 2**70):
            result = entry.delete(bad)
            assert not result.ok
            assert "no longer in your list" in result.message

    def test_deleting_twice_is_refused_the_second_time(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        hid = add_holding(conn)
        assert entry.delete(hid).ok
        assert not entry.delete(hid).ok

    def test_other_listings_of_the_same_ticker_stay(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        a = add_holding(conn, "ABC", "NYSE", "USD")
        b = add_holding(conn, "ABC", "TSX", "CAD")
        assert entry.delete(a).ok
        assert [h.id for h in HoldingsRepository(conn).list_all()] == [b]


class TestTags:
    def test_replaces_the_tags(self, conn: sqlite3.Connection, entry: HoldingEntry) -> None:
        holding_id = add_holding(conn)
        assert entry.set_tags(holding_id, "Defence, defence ; broad  index").ok
        assert ThemeStore(conn).tags(holding_id) == ("defence", "broad index")
        result = entry.set_tags(holding_id, "crypto-linked")
        assert result.message == "ABC is now tagged: crypto-linked."
        assert ThemeStore(conn).tags(holding_id) == ("crypto-linked",)

    def test_blank_removes_them(self, conn: sqlite3.Connection, entry: HoldingEntry) -> None:
        holding_id = add_holding(conn)
        entry.set_tags(holding_id, "defence")
        result = entry.set_tags(holding_id, "  ")
        assert result.ok and "were removed" in result.message
        assert ThemeStore(conn).tags(holding_id) == ()

    def test_a_bad_tag_keeps_the_old_ones(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        holding_id = add_holding(conn)
        entry.set_tags(holding_id, "defence")
        assert not entry.set_tags(holding_id, "ok, no/way").ok
        assert ThemeStore(conn).tags(holding_id) == ("defence",)

    def test_unknown_holding(self, entry: HoldingEntry) -> None:
        assert not entry.set_tags(5, "defence").ok


class TestStops:
    def test_records_and_replaces_a_stop(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        holding_id = add_holding(conn)
        result = entry.record_stop(
            holding_id, {"trigger": "39.30", "limit": "37.34", "date": "2026-12-29"}
        )
        assert result.ok
        assert "trigger 39.30, limit 37.34" in result.message
        assert "nothing was sent" in result.message
        stop = StopStore(conn).get(holding_id)
        assert stop is not None
        assert (stop.trigger, stop.limit, stop.set_on) == (
            Decimal("39.30"),
            Decimal("37.34"),
            date(2026, 12, 29),
        )
        assert entry.record_stop(holding_id, {"trigger": "40"}).ok
        stop = StopStore(conn).get(holding_id)
        assert stop is not None
        assert (stop.trigger, stop.limit, stop.set_on) == (Decimal(40), None, date(2026, 12, 30))

    def test_a_blank_limit_says_stop_market(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        holding_id = add_holding(conn)
        result = entry.record_stop(holding_id, {"trigger": "40"})
        assert "no limit (stop market order)" in result.message

    @pytest.mark.parametrize(
        ("form", "words"),
        [
            ({"trigger": ""}, "Enter the stop trigger"),
            ({"trigger": "abc"}, "not a number"),
            ({"trigger": "0"}, "above zero"),
            ({"trigger": "30", "limit": "35"}, "limit is above the trigger"),
            ({"trigger": "30", "date": "2027-01-05"}, "in the future"),
            ({"trigger": "30", "date": "5 Jan"}, "year-month-day"),
        ],
    )
    def test_bad_stops_are_refused_in_words(
        self, conn: sqlite3.Connection, entry: HoldingEntry, form: dict[str, str], words: str
    ) -> None:
        holding_id = add_holding(conn)
        result = entry.record_stop(holding_id, form)
        assert not result.ok
        assert words in result.message
        assert StopStore(conn).get(holding_id) is None

    def test_a_trigger_far_above_the_price_is_refused(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        holding_id = add_holding(conn, "ABC", "LSE", "GBP")
        save_price(conn, "3000", date(2026, 12, 29), exchange="LSE")  # 3000 pence
        result = entry.record_stop(holding_id, {"trigger": "2800"})
        assert not result.ok
        assert "pence" in result.message
        assert StopStore(conn).get(holding_id) is None
        assert entry.record_stop(holding_id, {"trigger": "28"}).ok

    def test_the_date_is_checked_in_the_owners_time_zone(self, conn: sqlite3.Connection) -> None:
        # 23:30 on 30 Dec in UTC is already 31 Dec in Warsaw.
        late = datetime(2026, 12, 30, 23, 30, tzinfo=UTC)
        settings = replace(SETTINGS, general=replace(SETTINGS.general, timezone="Europe/Warsaw"))
        holding_id = add_holding(conn)
        result = HoldingEntry(conn, settings, late).record_stop(
            holding_id, {"trigger": "30", "date": "2026-12-31"}
        )
        assert result.ok

    def test_an_unknown_time_zone_is_explained(self, conn: sqlite3.Connection) -> None:
        settings = replace(SETTINGS, general=replace(SETTINGS.general, timezone="Mars/Base"))
        holding_id = add_holding(conn)
        result = HoldingEntry(conn, settings, NOW).record_stop(holding_id, {"trigger": "30"})
        assert not result.ok
        assert "Mars/Base" in result.message

    def test_clearing(self, conn: sqlite3.Connection, entry: HoldingEntry) -> None:
        holding_id = add_holding(conn)
        entry.record_stop(holding_id, {"trigger": "30"})
        cleared = entry.clear_stop(holding_id)
        assert cleared.ok and "was removed" in cleared.message
        assert "Nothing was changed at your broker" in cleared.message
        assert StopStore(conn).get(holding_id) is None
        again = entry.clear_stop(holding_id)
        assert again.ok and "No stop was recorded" in again.message

    def test_unknown_holding(self, entry: HoldingEntry) -> None:
        assert not entry.record_stop(5, {"trigger": "30"}).ok
        assert not entry.clear_stop(5).ok


class TestPrices:
    def test_saves_a_manual_price(self, conn: sqlite3.Connection, entry: HoldingEntry) -> None:
        add_holding(conn)
        holding = HoldingsRepository(conn).list_all()[0]
        assert holding.id is not None
        result = entry.enter_price(
            holding.id, {"price": "41.20", "date": "2026-12-29", "previous_close": "40.90"}
        )
        assert result.ok
        assert result.message == "Saved the ABC price 41.20 dated 2026-12-29."
        quote = PriceStore(conn).latest("ABC", "NYSE")
        assert quote is not None
        assert (quote.price, quote.previous_close, quote.source) == (
            Decimal("41.20"),
            Decimal("40.90"),
            "Manual entry",
        )

    def test_a_blank_date_means_today(self, conn: sqlite3.Connection, entry: HoldingEntry) -> None:
        holding_id = add_holding(conn)
        assert entry.enter_price(holding_id, {"price": "41"}).ok
        quote = PriceStore(conn).latest("ABC", "NYSE")
        assert quote is not None and quote.as_of.date() == date(2026, 12, 30)

    def test_does_not_replace_a_newer_price(
        self, conn: sqlite3.Connection, entry: HoldingEntry
    ) -> None:
        holding_id = add_holding(conn)
        save_price(conn, "50", date(2026, 12, 29))
        result = entry.enter_price(holding_id, {"price": "41", "date": "2026-12-20"})
        assert not result.ok
        assert "newer price" in result.message
        quote = PriceStore(conn).latest("ABC", "NYSE")
        assert quote is not None and quote.price == Decimal(50)

    @pytest.mark.parametrize(
        ("form", "words"),
        [
            ({"price": ""}, "Enter the price"),
            ({"price": "0"}, "more than zero"),
            ({"price": "NaN"}, "ordinary number"),
            ({"price": "5", "date": "2027-02-01"}, "in the future"),
        ],
    )
    def test_bad_prices_are_refused_in_words(
        self, conn: sqlite3.Connection, entry: HoldingEntry, form: dict[str, str], words: str
    ) -> None:
        holding_id = add_holding(conn)
        result = entry.enter_price(holding_id, form)
        assert not result.ok
        assert words in result.message
        assert PriceStore(conn).latest("ABC", "NYSE") is None

    def test_unknown_holding(self, entry: HoldingEntry) -> None:
        assert not entry.enter_price(5, {"price": "1"}).ok
