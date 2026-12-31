"""The Holdings page and its forms, driven through the real app."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from html import unescape
from pathlib import Path

import pytest

from bearproof.connectors.prices import Quote
from bearproof.db.connection import connect
from bearproof.db.holdings import Holding, HoldingsRepository
from bearproof.db.prices import PriceStore
from bearproof.db.stops import StopStore
from bearproof.db.themes import ThemeStore
from tests.test_web_login import Site, make_settings

ADD = {
    "ticker": "ABC",
    "exchange": "NYSE",
    "quantity": "10",
    "avg_cost": "12.50",
    "themes": "semiconductors, growth",
}


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    s = Site(tmp_path, make_settings())
    s.sign_in()
    yield s
    s.client.close()


def stored(site: Site) -> list[tuple[int | None, str, str]]:
    conn = connect(site.url)
    try:
        return [(h.id, h.ticker, h.exchange) for h in HoldingsRepository(conn).list_all()]
    finally:
        conn.close()


def send(site: Site, path: str, data: dict[str, str], token: str | None = None):  # type: ignore[no-untyped-def]
    csrf = site.form_token("/holdings") if token is None else token
    return site.post(path, {"csrf": csrf, **data})


def add_abc(site: Site) -> int:
    assert send(site, "/holdings/add", ADD).status_code == 200
    [(holding_id, _, _)] = stored(site)
    assert holding_id is not None
    return holding_id


def notice_text(html: str) -> str:
    match = re.search(r'<p class="notice[^"]*" role="alert">(.*?)</p>', html, re.S)
    assert match, html
    return match.group(1)


class TestAccess:
    def test_the_page_needs_a_signed_in_visitor(self, tmp_path: Path) -> None:
        anonymous = Site(tmp_path, make_settings())
        try:
            response = anonymous.client.get("/holdings")
            assert (response.status_code, response.headers["location"]) == (303, "/login")
            posted = anonymous.post("/holdings/add", {"csrf": "x", **ADD})
            assert posted.status_code == 303
            assert stored(anonymous) == []
        finally:
            anonymous.client.close()

    def test_a_form_from_another_site_is_refused(self, site: Site) -> None:
        token = site.form_token("/holdings")
        response = site.post("/holdings/add", {"csrf": token, **ADD}, Origin="https://evil.example")
        assert response.status_code == 400
        assert stored(site) == []

    def test_a_wrong_or_missing_form_token_is_refused(self, site: Site) -> None:
        assert send(site, "/holdings/add", ADD, token="wrong").status_code == 400
        assert site.post("/holdings/add", ADD).status_code == 400
        assert stored(site) == []

    def test_the_page_is_not_cached(self, site: Site) -> None:
        assert site.client.get("/holdings").headers["cache-control"] == "no-store"


class TestPage:
    def test_empty_list_explains_how_to_start(self, site: Site) -> None:
        page = site.client.get("/holdings").text
        assert "<h1>Holdings</h1>" in page
        assert "Add a holding" in page
        assert "No holdings yet" in page
        assert "task import-holdings" in page

    def test_the_menu_marks_the_current_page(self, site: Site) -> None:
        holdings = site.client.get("/holdings").text
        assert '<a href="/holdings" aria-current="page">Holdings</a>' in holdings
        assert '<a href="/">Overview</a>' in holdings
        overview = site.client.get("/").text
        assert '<a href="/" aria-current="page">Overview</a>' in overview
        assert '<a href="/holdings">Holdings</a>' in overview

    def test_the_exchange_picker_lists_every_known_exchange(self, site: Site) -> None:
        page = site.client.get("/holdings").text
        for code in ("NYSE", "NASDAQ", "TSX", "GPW", "XETRA", "LSE"):
            assert f'<option value="{code}">' in page


class TestAdd:
    def test_added_holding_is_listed_with_its_tags(self, site: Site) -> None:
        response = send(site, "/holdings/add", ADD)
        assert response.status_code == 200
        assert "ABC on NYSE was added to your holdings." in notice_text(response.text)
        assert "10 shares" in response.text
        assert "semiconductors, growth" in response.text
        assert "No price yet" in response.text
        assert "No stop recorded" in response.text
        assert len(stored(site)) == 1

    def test_a_refusal_says_why_and_keeps_the_page(self, site: Site) -> None:
        response = send(site, "/holdings/add", {**ADD, "quantity": "ten"})
        assert response.status_code == 422
        assert "not a number" in notice_text(response.text)
        assert "Add a holding" in response.text
        assert stored(site) == []

    def test_what_the_owner_typed_is_escaped(self, site: Site) -> None:
        payload = '<script>alert(1)</script>"'
        response = send(site, "/holdings/add", {**ADD, "notes": payload})
        assert response.status_code == 200
        page = site.client.get("/holdings").text
        assert "<script>alert" not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;&quot;" in page


class TestChange:
    def test_edit_prefills_and_saves(self, site: Site) -> None:
        holding_id = add_abc(site)
        page = site.client.get("/holdings").text
        assert 'name="quantity" type="text" value="10"' in page
        response = send(
            site, f"/holdings/{holding_id}/edit", {"quantity": "25", "avg_cost": "11", "notes": "n"}
        )
        assert response.status_code == 200
        assert "ABC on NYSE was updated." in notice_text(response.text)
        assert "25 shares" in response.text

    def test_a_bad_edit_changes_nothing(self, site: Site) -> None:
        holding_id = add_abc(site)
        response = send(site, f"/holdings/{holding_id}/edit", {"quantity": "-1"})
        assert response.status_code == 422
        assert "10 shares" in response.text

    def test_tags_are_replaced_and_can_be_removed(self, site: Site) -> None:
        holding_id = add_abc(site)
        response = send(site, f"/holdings/{holding_id}/tags", {"themes": "Defence"})
        assert "ABC is now tagged: defence." in notice_text(response.text)
        send(site, f"/holdings/{holding_id}/tags", {"themes": ""})
        conn = connect(site.url)
        try:
            assert ThemeStore(conn).tags(holding_id) == ()
        finally:
            conn.close()

    def test_a_stop_is_recorded_shown_and_removed(self, site: Site) -> None:
        # A Warsaw listing, so the overview can value it in the base currency (PLN).
        send(site, "/holdings/add", {"ticker": "ABC", "exchange": "GPW", "quantity": "10"})
        [(holding_id, _, _)] = stored(site)
        assert holding_id is not None
        response = send(
            site,
            f"/holdings/{holding_id}/stop",
            {"trigger": "39.30", "limit": "37.34", "date": "2026-03-02"},
        )
        assert response.status_code == 200
        assert "nothing was sent" in notice_text(response.text)
        assert "Trigger 39.30, limit 37.34, set 2026-03-02" in response.text
        assert "Remove recorded stop" in response.text
        send(site, f"/holdings/{holding_id}/price", {"price": "41.20", "date": "2026-03-02"})
        overview = site.client.get("/").text
        assert "39.30" in overview and "Yes" in overview
        cleared = send(site, f"/holdings/{holding_id}/stop/clear", {})
        assert cleared.status_code == 200
        assert "No stop recorded" in cleared.text
        assert "Remove recorded stop" not in cleared.text
        conn = connect(site.url)
        try:
            assert StopStore(conn).get(holding_id) is None
        finally:
            conn.close()

    def test_a_bad_stop_is_refused_in_words(self, site: Site) -> None:
        holding_id = add_abc(site)
        response = send(site, f"/holdings/{holding_id}/stop", {"trigger": "30", "limit": "35"})
        assert response.status_code == 422
        assert "limit is above the trigger" in notice_text(response.text)

    def test_a_price_is_saved_and_shown_with_its_date(self, site: Site) -> None:
        holding_id = add_abc(site)
        response = send(
            site, f"/holdings/{holding_id}/price", {"price": "41.20", "date": "2026-03-02"}
        )
        assert response.status_code == 200
        assert "41.20 USD, as of 2026-03-02" in response.text
        conn = connect(site.url)
        try:
            quote = PriceStore(conn).latest("ABC", "NYSE")
        finally:
            conn.close()
        assert quote is not None and quote.price == Decimal("41.20")

    def test_london_forms_name_their_units(self, site: Site) -> None:
        send(site, "/holdings/add", {"ticker": "DEF", "exchange": "LSE", "quantity": "5"})
        page = site.client.get("/holdings").text
        assert "End-of-day price (pence)" in page
        assert "Stop trigger (pounds)" in page

    def test_a_holding_removed_meanwhile_is_explained(self, site: Site) -> None:
        response = send(site, "/holdings/999/price", {"price": "1"})
        assert response.status_code == 422
        assert "no longer in your list" in notice_text(response.text)

    def test_a_form_for_a_non_numeric_id_is_not_found(self, site: Site) -> None:
        response = send(site, "/holdings/abc/price", {"price": "1"})
        assert response.status_code == 404

    def test_a_newer_stored_price_is_not_replaced(self, site: Site) -> None:
        holding_id = add_abc(site)
        conn = connect(site.url)
        try:
            PriceStore(conn).save_quote(
                Quote(
                    ticker="ABC",
                    exchange="NYSE",
                    price=Decimal(50),
                    previous_close=None,
                    volume=None,
                    as_of=datetime(2026, 3, 2, tzinfo=UTC),
                    end_of_day=True,
                    source="Test",
                ),
                datetime(2026, 3, 3, tzinfo=UTC),
            )
        finally:
            conn.close()
        response = send(
            site, f"/holdings/{holding_id}/price", {"price": "41", "date": str(date(2026, 2, 1))}
        )
        assert response.status_code == 422
        assert "newer price" in notice_text(response.text)

    def test_an_absurdly_large_id_is_explained_not_a_crash(self, site: Site) -> None:
        response = send(site, f"/holdings/{10**30}/price", {"price": "1"})
        assert response.status_code == 422
        assert "no longer in your list" in notice_text(response.text)


class TestDelete:
    def test_the_confirm_page_deletes_nothing(self, site: Site) -> None:
        hid = add_abc(site)
        response = site.client.get(f"/holdings/{hid}/delete")
        assert response.status_code == 200
        assert "Delete ABC on NYSE?" in response.text
        assert f'action="/holdings/{hid}/delete"' in response.text
        assert "changes nothing at your broker" in response.text
        assert len(stored(site)) == 1

    def test_the_holding_page_links_to_the_confirm_step(self, site: Site) -> None:
        hid = add_abc(site)
        assert f'<a href="/holdings/{hid}/delete">Delete this holding</a>' in (
            site.client.get("/holdings").text
        )

    def test_confirming_deletes_and_shows_the_list_again(self, site: Site) -> None:
        hid = add_abc(site)
        response = send(site, f"/holdings/{hid}/delete", {"confirm": "yes"})
        assert response.status_code == 200
        assert "ABC on NYSE was deleted" in notice_text(response.text)
        assert stored(site) == []
        assert "No holdings yet" in response.text

    def test_a_post_without_the_confirmation_deletes_nothing(self, site: Site) -> None:
        hid = add_abc(site)
        response = send(site, f"/holdings/{hid}/delete", {})
        assert response.status_code == 422
        assert "Confirm it first" in notice_text(response.text)
        assert len(stored(site)) == 1

    def test_a_missing_or_huge_id_is_explained(self, site: Site) -> None:
        assert site.client.get("/holdings/99/delete").status_code == 404
        assert "no longer in your list" in notice_text(site.client.get("/holdings/99/delete").text)
        huge = 2**80
        assert site.client.get(f"/holdings/{huge}/delete").status_code == 404
        response = send(site, f"/holdings/{huge}/delete", {"confirm": "yes"})
        assert response.status_code == 422

    def test_the_delete_form_needs_the_token_and_the_same_site(self, site: Site) -> None:
        hid = add_abc(site)
        assert (
            send(site, f"/holdings/{hid}/delete", {"confirm": "yes"}, token="x").status_code == 400
        )
        token = site.form_token("/holdings")
        evil = site.post(
            f"/holdings/{hid}/delete",
            {"csrf": token, "confirm": "yes"},
            Origin="https://evil.example",
        )
        assert evil.status_code == 400
        assert len(stored(site)) == 1

    def test_a_visitor_who_is_not_signed_in_cannot_see_or_delete(self, tmp_path: Path) -> None:
        anonymous = Site(tmp_path, make_settings())
        try:
            conn = connect(anonymous.url)
            try:
                saved = HoldingsRepository(conn).add(
                    Holding(ticker="ABC", exchange="NYSE", currency="USD", quantity=Decimal(1))
                )
            finally:
                conn.close()
            path = f"/holdings/{saved.id}/delete"
            assert anonymous.client.get(path).headers["location"] == "/login"
            assert anonymous.post(path, {"csrf": "x", "confirm": "yes"}).status_code == 303
            assert len(stored(anonymous)) == 1
        finally:
            anonymous.client.close()


HOLDINGS_CSV = "ticker,exchange,quantity\nABC,NYSE,10\nDEF.WA,,\nXYZ,,5\n"


def pre_text(html: str) -> str:
    match = re.search(r'<pre class="report">(.*?)</pre>', html, re.S)
    assert match, html
    return match.group(1)


def preview(site: Site, kind: str, text: str, token: str | None = None):  # type: ignore[no-untyped-def]
    return send(site, "/holdings/import/preview", {"kind": kind, "text": text}, token)


def hidden_text(html: str) -> str:
    match = re.search(r'<input type="hidden" name="text" value="([^"]*)">', html, re.S)
    assert match, html
    return unescape(match.group(1))


class TestImport:
    def test_the_page_has_a_paste_form(self, site: Site) -> None:
        page = site.client.get("/holdings").text
        assert 'action="/holdings/import/preview"' in page
        assert "<textarea" in page
        for code in ("holdings", "prices", "stops"):
            assert f'<option value="{code}">' in page

    def test_a_preview_shows_the_rows_and_keeps_nothing(self, site: Site) -> None:
        response = preview(site, "holdings", HOLDINGS_CSV)
        assert response.status_code == 200
        report = pre_text(response.text)
        assert "2 rows are fine, 1 skipped." in report
        assert "ABC on NYSE: quantity 10" in report
        assert "Line 4:" in report
        assert "Press Save these rows to keep them." in report
        assert "--save" not in response.text
        assert 'action="/holdings/import/save"' in response.text
        assert stored(site) == []

    def test_confirming_saves_the_previewed_text(self, site: Site) -> None:
        shown = preview(site, "holdings", HOLDINGS_CSV)
        done = send(
            site,
            "/holdings/import/save",
            {"kind": "holdings", "text": hidden_text(shown.text)},
        )
        assert done.status_code == 200
        report = pre_text(done.text)
        assert "2 rows saved, 1 skipped." in report and "Done." in report
        assert "Save these rows" not in done.text
        assert sorted(t for _, t, _ in stored(site)) == ["ABC", "DEF"]

    def test_saving_the_same_rows_twice_adds_nothing_new(self, site: Site) -> None:
        for _ in range(2):
            send(site, "/holdings/import/save", {"kind": "holdings", "text": HOLDINGS_CSV})
        assert len(stored(site)) == 2

    def test_prices_and_stops_go_through_the_same_steps(self, site: Site) -> None:
        add_abc(site)
        today = site.clock.now.date().isoformat()
        prices = f"ticker,exchange,price,date\nABC,NYSE,13.10,{today}\n"
        shown = preview(site, "prices", prices)
        assert "ABC on NYSE: 13.10 dated" in pre_text(shown.text)
        assert "No price yet" in site.client.get("/holdings").text
        send(site, "/holdings/import/save", {"kind": "prices", "text": prices})
        assert "13.10 USD" in site.client.get("/holdings").text
        stops = f"ticker,exchange,trigger,limit,date\nABC,NYSE,11,10,{today}\n"
        assert "trigger 11" in pre_text(preview(site, "stops", stops).text)
        assert "No stop recorded" in site.client.get("/holdings").text
        send(site, "/holdings/import/save", {"kind": "stops", "text": stops})
        assert "Trigger 11" in site.client.get("/holdings").text

    def test_nothing_to_keep_has_no_save_button(self, site: Site) -> None:
        response = preview(site, "holdings", "ticker,exchange,quantity\nXYZ,,5\n")
        assert "0 rows are fine, 1 skipped." in pre_text(response.text)
        assert "Fix the text and paste it again." in pre_text(response.text)
        assert "/holdings/import/save" not in response.text

    def test_what_the_file_contains_is_escaped(self, site: Site) -> None:
        evil = 'ticker,exchange,quantity\n"<script>alert(1)</script>",NYSE,"1"\n'
        report = pre_text(preview(site, "holdings", evil).text)
        assert "<script>" not in report
        text = preview(site, "holdings", 'ticker,exchange,notes\nABC,NYSE,"\'"><b>x"\n').text
        assert "<b>x" not in text
        # the carried text survives a round trip through the hidden field exactly
        sample = 'ticker,exchange,notes\r\nABC,NYSE,"a ""quoted"" <b> & more"\r\n'
        assert hidden_text(preview(site, "holdings", sample).text) == sample

    def test_a_bad_paste_is_explained_on_the_holdings_page(self, site: Site) -> None:
        empty = preview(site, "holdings", "   \n")
        assert empty.status_code == 422
        assert "Nothing was pasted" in notice_text(empty.text)
        assert "Add a holding" in empty.text
        wrong = preview(site, "holdings", "foo,bar\n1,2\n")
        assert wrong.status_code == 422
        assert "The CSV could not be used." in notice_text(wrong.text)
        unknown = preview(site, "orders", HOLDINGS_CSV)
        assert unknown.status_code == 422
        assert stored(site) == []

    def test_text_over_two_megabytes_is_refused_not_read(self, site: Site) -> None:
        big = "ticker,exchange\n" + "ABC,NYSE\n" * 250_000
        response = preview(site, "holdings", big)
        assert response.status_code == 422
        assert "too big" in notice_text(response.text)
        assert stored(site) == []

    def test_a_body_beyond_the_route_limit_is_refused(self, site: Site) -> None:
        response = preview(site, "holdings", "x" * 6_500_000)
        assert response.status_code == 400
        assert stored(site) == []

    def test_other_forms_keep_the_small_limit(self, site: Site) -> None:
        response = send(site, "/holdings/add", {**ADD, "notes": "x" * 9000})
        assert response.status_code == 400

    def test_a_cell_too_long_for_the_csv_reader_is_explained(self, site: Site) -> None:
        cell = "ticker,exchange,notes\nABC,NYSE," + "x" * 200_000 + "\n"
        response = preview(site, "holdings", cell)
        assert response.status_code == 422
        assert "could not be read as a CSV table" in notice_text(response.text)

    def test_the_forms_need_the_token_and_the_same_site(self, site: Site) -> None:
        for path in ("/holdings/import/preview", "/holdings/import/save"):
            wrong = send(site, path, {"kind": "holdings", "text": HOLDINGS_CSV}, token="x")
            assert wrong.status_code == 400
            token = site.form_token("/holdings")
            evil = site.post(
                path,
                {"csrf": token, "kind": "holdings", "text": HOLDINGS_CSV},
                Origin="https://evil.example",
            )
            assert evil.status_code == 400
        assert stored(site) == []

    def test_a_visitor_who_is_not_signed_in_is_sent_to_sign_in_without_reading_the_body(
        self, tmp_path: Path
    ) -> None:
        anonymous = Site(tmp_path, make_settings())
        try:
            for path in ("/holdings/import/preview", "/holdings/import/save"):
                response = anonymous.post(
                    path, {"csrf": "x", "kind": "holdings", "text": HOLDINGS_CSV}
                )
                assert response.status_code == 303
                assert response.headers["location"] == "/login"
            assert stored(anonymous) == []
        finally:
            anonymous.client.close()

    def test_a_date_in_the_future_is_checked_in_the_owners_time_zone(self, site: Site) -> None:
        add_abc(site)
        prices = "ticker,exchange,price,date\nABC,NYSE,13.10,2099-01-01\n"
        report = pre_text(preview(site, "prices", prices).text)
        assert "0 rows are fine, 1 skipped." in report
        assert "future" in report
