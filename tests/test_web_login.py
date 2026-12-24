"""The sign-in pages and the signed-in shell, driven through the real app with a fixed clock."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from bearproof.auth import totp
from bearproof.auth.service import Enrolment, LoginService
from bearproof.connectors.prices import Quote
from bearproof.db.auth import AuthStore
from bearproof.db.connection import connect
from bearproof.db.holdings import Holding, HoldingsRepository
from bearproof.db.prices import PriceStore
from bearproof.db.readings import ReadingStore
from bearproof.db.risk_history import RiskHistoryStore
from bearproof.risk.history import DailyScore, GroupDay
from bearproof.risk.readings import IndicatorReading
from bearproof.settings import Settings, load_settings
from bearproof.web import pages
from bearproof.web.app import create_app
from bearproof.web.sample import sample_overview

PASSWORD = "tulip anchor velvet 42"
START = datetime(2026, 3, 3, 9, 0, 0, tzinfo=UTC)
ORIGIN = {"Origin": "https://testserver"}


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


class Site:
    def __init__(self, tmp_path: Path, settings: Settings, set_up: bool = True) -> None:
        self.settings = settings
        self.clock = Clock()
        self.url = f"sqlite:///{tmp_path / 'test.db'}"
        self.app = create_app(settings, self.url, self.clock)
        scheme = "https" if settings.web.secure_cookies else "http"
        self.base = f"{scheme}://testserver"
        self.client = TestClient(self.app, base_url=self.base, follow_redirects=False)
        self.enrolment: Enrolment | None = None
        if set_up:
            conn = connect(self.url)
            try:
                service = LoginService(AuthStore(conn), settings.web, hash_cost=2**4)
                self.enrolment = service.create_account(PASSWORD, START)
            finally:
                conn.close()

    def code(self, offset: int = 0) -> str:
        assert self.enrolment is not None
        step = totp.step_at(self.clock.now.timestamp()) + offset
        return totp.code_for_step(self.enrolment.totp_secret, step)

    def post(self, path: str, data: dict[str, str], **headers: str):  # type: ignore[no-untyped-def]
        sent = {"Origin": self.base, **headers}
        return self.client.post(path, data=data, headers=sent)

    def password_step(self, password: str = PASSWORD):  # type: ignore[no-untyped-def]
        return self.post("/login", {"password": password})

    def form_token(self, path: str) -> str:
        page = self.client.get(path)
        match = re.search(r'name="csrf" value="([^"]+)"', page.text)
        assert match, page.text
        return match.group(1)

    def sign_in(self) -> None:
        assert self.password_step().status_code == 303
        token = self.form_token("/login/code")
        response = self.post("/login/code", {"csrf": token, "code": self.code()})
        assert response.status_code == 303
        assert response.headers["location"] == "/"


def make_settings(**changes: object) -> Settings:
    base = load_settings()
    return replace(base, web=replace(base.web, **changes))


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    s = Site(tmp_path, make_settings())
    yield s
    s.client.close()


def cookie_headers(response) -> list[str]:  # type: ignore[no-untyped-def]
    return response.headers.get_list("set-cookie")


class TestBasics:
    def test_health_check_says_only_ok(self, site: Site) -> None:
        response = site.client.get("/healthz")
        assert response.status_code == 200
        assert response.text == "ok"

    @pytest.mark.parametrize("path", ["/", "/login", "/healthz", "/missing"])
    def test_security_headers_on_every_page(self, site: Site, path: str) -> None:
        response = site.client.get(path)
        headers = response.headers
        assert "default-src 'none'" in headers["content-security-policy"]
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert headers["referrer-policy"] == "no-referrer"
        assert headers["cache-control"] == "no-store"
        assert headers["strict-transport-security"].startswith("max-age=")

    def test_stylesheet_is_cacheable_and_still_has_headers(self, site: Site) -> None:
        response = site.client.get("/static/app.css")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/css")
        assert "no-store" not in response.headers["cache-control"]
        assert response.headers["x-content-type-options"] == "nosniff"

    def test_only_the_listed_files_are_served(self, site: Site) -> None:
        assert site.client.get("/static/../auth/service.py").status_code == 404
        assert site.client.get("/static/other.css").status_code == 404

    def test_protected_page_sends_visitors_to_sign_in(self, site: Site) -> None:
        response = site.client.get("/")
        assert response.status_code == 303
        assert response.headers["location"] == "/login"

    def test_wrong_method(self, site: Site) -> None:
        assert site.client.get("/logout").status_code == 405


class TestSignIn:
    def test_full_flow(self, site: Site) -> None:
        page = site.client.get("/login")
        assert 'autocomplete="current-password"' in page.text
        first = site.password_step()
        assert first.status_code == 303
        assert first.headers["location"] == "/login/code"
        # Not signed in yet, only half way.
        assert site.client.get("/").status_code == 303
        code_page = site.client.get("/login/code")
        assert 'autocomplete="one-time-code"' in code_page.text
        token = site.form_token("/login/code")
        done = site.post("/login/code", {"csrf": token, "code": site.code()})
        assert done.status_code == 303
        home = site.client.get("/")
        assert home.status_code == 200
        assert "Market risk" in home.text
        assert site.client.get("/login").headers["location"] == "/"

    def test_signed_in_overview_with_nothing_stored_is_plain_and_has_no_sample_figures(
        self, site: Site
    ) -> None:
        site.sign_in()
        home = site.client.get("/")
        assert home.status_code == 200
        assert "Sample data." not in home.text and "(sample)" not in home.text
        assert "No score yet" in home.text
        assert "No holdings yet." in home.text
        assert "<script" not in home.text
        assert "style=" not in home.text
        assert home.headers["cache-control"] == "no-store"
        assert "script-src" not in home.headers["content-security-policy"]
        assert "default-src 'none'" in home.headers["content-security-policy"]

    def test_signed_in_overview_shows_the_stored_score_and_holdings(self, site: Site) -> None:
        conn = connect(site.url)
        try:
            RiskHistoryStore(conn).save(
                DailyScore(
                    START.date(),
                    52.0,
                    52,
                    "Elevated",
                    7,
                    10,
                    100.0,
                    None,
                    START,
                    (GroupDay("credit", 100.0, 52.0, 52, 1.0, 1, 1),),
                )
            )
            HoldingsRepository(conn).add(Holding("ABC", "GPW", "PLN", Decimal("10")))
            PriceStore(conn).save_quote(
                Quote("ABC", "GPW", Decimal("12.5"), None, None, START, True, "Example"), START
            )
        finally:
            conn.close()
        site.sign_in()
        home = site.client.get("/").text
        assert "Sample data." not in home
        assert '<span class="num">52</span> <span class="band">Elevated</span>' in home
        assert "<strong>ABC</strong>" in home and "125" in home
        assert "Risk band is Elevated" in home

    def test_overview_uses_the_base_currency_and_the_congress_setting(self, tmp_path: Path) -> None:
        settings = load_settings(None)
        settings = replace(
            settings,
            general=replace(settings.general, base_currency="EUR"),
            congress=replace(settings.congress, enabled=True),
        )
        s = Site(tmp_path, settings)
        conn = connect(s.url)
        try:
            HoldingsRepository(conn).add(Holding("ABC", "XETRA", "EUR", Decimal("2")))
            PriceStore(conn).save_quote(
                Quote("ABC", "XETRA", Decimal("9"), None, None, START, True, "Example"), START
            )
        finally:
            conn.close()
        s.sign_in()
        home = s.client.get("/").text
        assert "Value (EUR)" in home
        assert "personal, non-commercial use only" in home
        s.client.close()

    def test_cookie_flags(self, site: Site) -> None:
        pending = cookie_headers(site.password_step())
        assert len(pending) == 1
        low = pending[0].lower()
        assert low.startswith("__host-bp_pending=")
        assert "httponly" in low and "secure" in low and "samesite=strict" in low
        assert "path=/" in low and "domain" not in low
        token = site.form_token("/login/code")
        done = site.post("/login/code", {"csrf": token, "code": site.code()})
        session = [c for c in cookie_headers(done) if c.lower().startswith("__host-bp_session=")]
        assert len(session) == 1
        low = session[0].lower()
        assert "httponly" in low and "secure" in low and "samesite=lax" in low
        assert "max-age=86400" in low and "path=/" in low and "domain" not in low
        # The half-way cookie is cleared.
        assert any(
            c.lower().startswith("__host-bp_pending=") and "max-age=0" in c.lower()
            for c in cookie_headers(done)
        )

    def test_session_token_differs_from_the_pending_one(self, site: Site) -> None:
        site.password_step()
        pending = site.client.cookies.get("__Host-bp_pending")
        token = site.form_token("/login/code")
        site.post("/login/code", {"csrf": token, "code": site.code()})
        session = site.client.cookies.get("__Host-bp_session")
        assert pending and session and pending != session

    def test_wrong_password(self, site: Site) -> None:
        response = site.password_step("not the password")
        assert response.status_code == 401
        assert "That password was not right" in response.text
        assert "not the password" not in response.text
        assert not cookie_headers(response)

    def test_wrong_code_keeps_the_form(self, site: Site) -> None:
        site.password_step()
        token = site.form_token("/login/code")
        response = site.post("/login/code", {"csrf": token, "code": "000000"})
        assert response.status_code == 401
        assert "That code was not right" in response.text
        assert site.client.get("/").status_code == 303

    def test_recovery_code_signs_in(self, site: Site) -> None:
        assert site.enrolment is not None
        site.password_step()
        token = site.form_token("/login/code")
        code = site.enrolment.recovery_codes[0]
        response = site.post("/login/code", {"csrf": token, "code": code})
        assert response.status_code == 303
        assert site.client.get("/").status_code == 200

    def test_three_wrong_codes_send_you_back_to_the_password(self, site: Site) -> None:
        site.password_step()
        token = site.form_token("/login/code")
        for _ in range(2):
            assert site.post("/login/code", {"csrf": token, "code": "000000"}).status_code == 401
        last = site.post("/login/code", {"csrf": token, "code": "000000"})
        assert last.status_code == 401
        assert "Enter your password again" in last.text
        assert site.client.get("/login/code").status_code == 303

    def test_code_page_without_the_password_step(self, site: Site) -> None:
        response = site.client.get("/login/code")
        assert response.status_code == 303
        assert response.headers["location"] == "/login"

    def test_code_post_without_the_password_step(self, site: Site) -> None:
        response = site.post("/login/code", {"csrf": "x", "code": site.code()})
        assert response.status_code == 401
        assert "Enter your password again" in response.text

    def test_code_post_needs_the_form_token(self, site: Site) -> None:
        site.password_step()
        response = site.post("/login/code", {"csrf": "wrong", "code": site.code()})
        assert response.status_code == 400
        assert site.client.get("/").status_code == 303

    def test_pending_step_runs_out(self, site: Site) -> None:
        site.password_step()
        token = site.form_token("/login/code")
        site.clock.advance(minutes=site.settings.web.pending_login_minutes, seconds=1)
        response = site.post("/login/code", {"csrf": token, "code": site.code()})
        assert response.status_code == 401
        assert "Enter your password again" in response.text

    def test_lockout_after_repeated_wrong_passwords(self, site: Site) -> None:
        for _ in range(site.settings.web.max_failed_attempts - 1):
            assert site.password_step("bad password 1").status_code == 401
        locked = site.password_step("bad password 1")
        assert locked.status_code == 429
        assert "paused until 09:15 (Europe/Warsaw)" not in locked.text  # 09:15 UTC is 10:15 local
        assert "paused until 10:15 (Europe/Warsaw)" in locked.text
        # Even the right password waits.
        assert site.password_step().status_code == 429
        site.clock.advance(minutes=site.settings.web.lockout_minutes, seconds=1)
        assert site.password_step().status_code == 303

    def test_nothing_set_up(self, tmp_path: Path) -> None:
        s = Site(tmp_path, make_settings(), set_up=False)
        response = s.password_step()
        assert "No login has been created yet" in response.text
        assert "task create-login" in response.text
        s.client.close()


class TestSessions:
    def test_idle_session_ends(self, site: Site) -> None:
        site.sign_in()
        site.clock.advance(minutes=site.settings.web.idle_minutes + 1)
        assert site.client.get("/").status_code == 303

    def test_activity_keeps_the_session_alive(self, site: Site) -> None:
        site.sign_in()
        for _ in range(4):
            site.clock.advance(minutes=site.settings.web.idle_minutes - 5)
            assert site.client.get("/").status_code == 200

    def test_sign_out(self, site: Site) -> None:
        site.sign_in()
        token = site.form_token("/")
        response = site.post("/logout", {"csrf": token})
        assert response.status_code == 303
        assert response.headers["location"] == "/login"
        assert any("max-age=0" in c.lower() for c in cookie_headers(response))
        assert site.client.get("/").status_code == 303

    def test_sign_out_with_a_wrong_form_token_does_nothing(self, site: Site) -> None:
        site.sign_in()
        assert site.post("/logout", {"csrf": "wrong"}).status_code == 400
        assert site.post("/logout", {}).status_code == 400
        assert site.client.get("/").status_code == 200

    def another_browser(self, site: Site, value: str) -> TestClient:
        other = TestClient(site.app, base_url=site.base, follow_redirects=False)
        other.cookies.set("__Host-bp_session", value)
        return other

    def test_old_session_cookie_stops_working_after_sign_out(self, site: Site) -> None:
        site.sign_in()
        stolen = site.client.cookies.get("__Host-bp_session") or ""
        with self.another_browser(site, stolen) as other:
            assert other.get("/").status_code == 200
        site.post("/logout", {"csrf": site.form_token("/")})
        with self.another_browser(site, stolen) as other:
            assert other.get("/").status_code == 303

    def test_forged_cookie_is_not_a_session(self, site: Site) -> None:
        with self.another_browser(site, "a" * 43) as other:
            assert other.get("/").status_code == 303

    def test_pending_cookie_does_not_open_the_app(self, site: Site) -> None:
        site.password_step()
        pending = site.client.cookies.get("__Host-bp_pending") or ""
        with self.another_browser(site, pending) as other:
            assert other.get("/").status_code == 303


class TestFormChecks:
    def test_other_site_origin_is_refused_and_not_counted(self, site: Site) -> None:
        response = site.client.post(
            "/login",
            data={"password": "bad password 1"},
            headers={"Origin": "https://evil.example"},
        )
        assert response.status_code == 400
        conn = connect(site.url)
        try:
            assert AuthStore(conn).throttle() == (0, None)
        finally:
            conn.close()

    def test_null_origin_is_refused(self, site: Site) -> None:
        response = site.client.post(
            "/login", data={"password": PASSWORD}, headers={"Origin": "null"}
        )
        assert response.status_code == 400

    def test_cross_site_fetch_metadata_is_refused(self, site: Site) -> None:
        response = site.client.post(
            "/login", data={"password": PASSWORD}, headers={"Sec-Fetch-Site": "cross-site"}
        )
        assert response.status_code == 400

    def test_same_origin_fetch_metadata_without_origin_is_fine(self, site: Site) -> None:
        response = site.client.post(
            "/login", data={"password": PASSWORD}, headers={"Sec-Fetch-Site": "same-origin"}
        )
        assert response.status_code == 303

    def test_only_form_posts_are_read(self, site: Site) -> None:
        response = site.client.post("/login", json={"password": PASSWORD}, headers=ORIGIN)
        assert response.status_code == 400

    def test_oversized_form_is_refused(self, site: Site) -> None:
        response = site.post("/login", {"password": "x" * 20000})
        assert response.status_code == 400

    def test_oversized_form_without_a_length_is_refused(self, site: Site) -> None:
        def body():  # type: ignore[no-untyped-def]
            yield b"password=" + b"x" * 20000

        response = site.client.post(
            "/login",
            content=body(),
            headers={**ORIGIN, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert response.status_code == 400

    @pytest.mark.parametrize("raw", [b"%ff%fe=1", b"justtext"])
    def test_unreadable_forms_are_refused(self, site: Site, raw: bytes) -> None:
        response = site.client.post(
            "/login",
            content=raw,
            headers={**ORIGIN, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert response.status_code == 400

    def test_empty_password_is_just_wrong(self, site: Site) -> None:
        assert site.post("/login", {"other": "x"}).status_code == 401
        assert site.password_step("").status_code == 401


class TestLocalMode:
    def test_http_mode_has_plain_cookie_names_and_no_hsts(self, tmp_path: Path) -> None:
        s = Site(tmp_path, make_settings(secure_cookies=False))
        page = s.client.get("/login")
        assert "strict-transport-security" not in page.headers
        response = s.password_step()
        cookie = cookie_headers(response)[0]
        assert cookie.lower().startswith("bp_pending=")
        assert "secure" not in cookie.lower()
        assert "httponly" in cookie.lower()
        s.client.close()


class TestPages:
    def test_dynamic_values_are_escaped(self) -> None:
        html = pages.code_page('"><script>alert(1)</script>', notice="<b>hi</b>")
        assert "<script>" not in html
        assert "<b>" not in html
        data = sample_overview(START)
        overview = pages.overview_page("'><img src=x>", data, START, "Europe/Warsaw", "<i>x</i>")
        assert "<img" not in overview
        assert "<i>" not in overview

    def test_pages_load_no_outside_resources(self, site: Site) -> None:
        for path in ("/login", "/static/app.css"):
            body = site.client.get(path).text
            assert "http://" not in body and "https://" not in body
            assert "<script" not in body


def keep_day(site: Site, day: date, total: int | None, band: str | None = None) -> None:
    """Keep one made-up day of score history in the site's database."""
    groups = () if total is None else (GroupDay("trend", 100.0, float(total), total, 1.0, 1, 1),)
    record = DailyScore(
        day=day,
        total=None if total is None else float(total),
        shown_total=total,
        band=band,
        available=1,
        expected=1,
        covered_weight_percent=100.0,
        unavailable_reason=None if total is not None else "Too little data.",
        computed_at=START,
        groups=groups,
    )
    conn = connect(site.url)
    try:
        RiskHistoryStore(conn).save(record)
    finally:
        conn.close()


class TestHistoryChart:
    def test_the_panel_is_there_and_collapsed_with_nothing_kept(self, site: Site) -> None:
        site.sign_in()
        home = site.client.get("/").text
        assert '<details id="history"><summary>Risk score history</summary>' in home
        assert "No risk score has been kept for this period yet." in home
        assert "<svg" not in home

    def test_kept_days_are_drawn_from_the_database(self, site: Site) -> None:
        keep_day(site, date(2026, 3, 2), 31, "Watch")
        keep_day(site, date(2026, 3, 3), 47, "Elevated")
        site.sign_in()
        home = site.client.get("/").text
        assert "<svg" in home
        assert "Latest score 47 (Elevated) on 2026-03-03." in home
        assert "style=" not in home and "<script" not in home

    def test_choosing_a_range_opens_the_panel_and_limits_the_days(self, site: Site) -> None:
        keep_day(site, date(2026, 3, 3), 47, "Elevated")
        keep_day(site, date(2026, 1, 20), 20, "Calm")  # inside 3 months, outside 1 month
        site.sign_in()
        month = site.client.get("/?range=1m").text
        assert '<details id="history" open>' in month
        assert "2026-01-20" not in month
        quarter = site.client.get("/?range=3m").text
        assert "2026-01-20" in quarter
        assert '<a href="/?range=3m#history" aria-current="true">3 months</a>' in quarter

    def test_an_unknown_range_is_ignored_safely(self, site: Site) -> None:
        site.sign_in()
        home = site.client.get('/?range="><script>alert(1)</script>')
        assert home.status_code == 200
        assert "<script>alert" not in home.text
        assert 'aria-current="true">3 months<' in home.text

    def test_today_is_the_date_in_the_owners_time_zone(self, tmp_path: Path) -> None:
        # 23:30 UTC on 3 March is already 4 March in Warsaw.
        s = Site(tmp_path, load_settings(None))
        s.clock.now = datetime(2026, 3, 3, 23, 30, tzinfo=UTC)
        keep_day(s, date(2026, 3, 4), 50, "Elevated")
        s.sign_in()
        assert "Latest score 50 (Elevated) on 2026-03-04." in s.client.get("/").text
        s.client.close()

    def test_the_chart_needs_a_signed_in_visitor(self, site: Site) -> None:
        response = site.client.get("/?range=1y")
        assert response.status_code == 303
        assert response.headers["location"] == "/login"


def keep_reading(site: Site, name: str, group: str, score: int, note: str) -> None:
    reading = IndicatorReading(
        name,
        group,
        24.1,
        21.0,
        START - timedelta(hours=2),
        score,
        note,  # type: ignore[arg-type]
        "Example source",
        "https://example.com/data",
    )
    conn = connect(site.url)
    try:
        ReadingStore(conn).record(reading, START)
    finally:
        conn.close()


class TestIndicatorPanel:
    def test_every_indicator_is_listed_with_no_data_when_nothing_is_stored(
        self, site: Site
    ) -> None:
        site.sign_in()
        home = site.client.get("/").text
        assert "<summary>All indicators</summary>" in home
        assert "<h4>Volatility</h4>" in home
        assert 'ind-no-data">No data</span>' in home

    def test_a_stored_reading_is_shown_with_its_score_note_and_source(self, site: Site) -> None:
        keep_reading(
            site, "vix_level", "volatility", 1, "The gauge is 24.1, above its watch level."
        )
        site.sign_in()
        home = site.client.get("/").text
        assert 'ind-watch">Watch</span>' in home
        assert "The gauge is 24.1, above its watch level." in home
        assert (
            '<a href="https://example.com/data" rel="noopener noreferrer">Example source</a>'
            in home
        )
        assert "<script" not in home

    def test_an_unusable_profile_is_explained_and_the_page_still_loads(
        self, site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("BEARPROOF_PROFILE_FILE", str(tmp_path / "missing.toml"))
        site.sign_in()
        response = site.client.get("/")
        assert response.status_code == 200
        assert "Your indicator profile could not be used" in response.text
