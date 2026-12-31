"""The web app: sign-in with a password and a one-time code, and the signed-in shell.

Cookies are random tokens kept as hashes in the database. They are HttpOnly, and Secure unless
the owner turns that off to try the app on a local http address. Every page is sent with
``no-store`` and a strict content policy, and every form post is checked for a matching origin
and, once signed in, a per-session form token.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from importlib import resources
from typing import TypeVar
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.types import Message as AsgiMessage

from bearproof.auth.service import LoginResult, LoginService, LoginStatus, csrf_matches
from bearproof.db.auth import AuthStore
from bearproof.db.connection import connect
from bearproof.db.migrations import migrate
from bearproof.db.risk_history import RiskHistoryStore
from bearproof.entry import GONE as GONE_HOLDING
from bearproof.entry import EntryResult, HoldingEntry
from bearproof.import_data import MAX_FILE_BYTES, ImportReport, clean_pasted, run_import
from bearproof.messages import Message
from bearproof.risk.profile import load_profile
from bearproof.settings import Settings
from bearproof.web import pages
from bearproof.web.history_chart import RANGES, HistoryChart, build_history, range_key
from bearproof.web.holdings_page import HoldingEntryRow, build_holding_rows
from bearproof.web.import_panel import render_import_result
from bearproof.web.overview import OverviewData
from bearproof.web.overview_data import build_overview

Clock = Callable[[], datetime]
T = TypeVar("T")

MAX_FORM_BYTES = 8192
# A pasted CSV of up to MAX_FILE_BYTES; form encoding can make each byte three characters long.
MAX_IMPORT_FORM_BYTES = 3 * MAX_FILE_BYTES + MAX_FORM_BYTES
SESSION_COOKIE = "bp_session"
PENDING_COOKIE = "bp_pending"
HOST_PREFIX = "__Host-"

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}

NOT_SET_UP = Message(
    what="No login has been created yet.",
    next_step="On the machine that runs Bearproof, run: task create-login",
)
WRONG_PASSWORD = Message(what="That password was not right.", next_step="Check it and try again.")
WRONG_CODE = Message(
    what="That code was not right.",
    next_step="Wait for the app to show a new code, or use a recovery code.",
)
RESTART = Message(what="That sign-in attempt has ended.", next_step="Enter your password again.")
BAD_FORM = Message(what="That form could not be used.", next_step="Go back and try again.")


class FormError(ValueError):
    pass


def _static_css() -> bytes:
    return resources.files("bearproof.web").joinpath("static/app.css").read_bytes()


class WebApp:
    """Holds what the request handlers share: settings, database address and the clock."""

    def __init__(self, settings: Settings, database_url: str, clock: Clock | None = None) -> None:
        self.settings = settings
        self.database_url = database_url
        self.clock: Clock = clock or (lambda: datetime.now(UTC))
        secure = settings.web.secure_cookies
        prefix = HOST_PREFIX if secure else ""
        self.session_cookie = prefix + SESSION_COOKIE
        self.pending_cookie = prefix + PENDING_COOKIE
        self._css = _static_css()

    # --- plumbing ---

    async def _call(self, work: Callable[[LoginService, datetime], T]) -> T:
        now = self.clock()
        url = self.database_url

        def job() -> T:
            conn = connect(url)
            try:
                return work(LoginService(AuthStore(conn), self.settings.web), now)
            finally:
                conn.close()

        return await run_in_threadpool(job)

    def _set_cookie(
        self, response: Response, name: str, value: str, max_age: int, path: str, strict: bool
    ) -> None:
        response.set_cookie(
            name,
            value,
            max_age=max_age,
            path=path,
            secure=self.settings.web.secure_cookies,
            httponly=True,
            samesite="strict" if strict else "lax",
        )

    def _clear_cookie(self, response: Response, name: str, path: str) -> None:
        response.delete_cookie(
            name,
            path=path,
            secure=self.settings.web.secure_cookies,
            httponly=True,
            samesite="lax",
        )

    def _page(self, html: str, status: int = 200) -> Response:
        return Response(html, status_code=status, media_type="text/html")

    def _local_time(self, moment: datetime) -> str:
        zone = self.settings.general.timezone
        return f"{moment.astimezone(ZoneInfo(zone)):%H:%M} ({zone})"

    def _lock_message(self, until: datetime | None) -> Message:
        when = f" until {self._local_time(until)}" if until is not None else ""
        return Message(
            what=f"Too many wrong tries, so sign-in is paused{when}.",
            effect="This protects your account from guessing.",
            next_step="Wait, then try again. If it was not you, change your password.",
        )

    # --- request checks ---

    @staticmethod
    def _same_origin(request: Request) -> bool:
        """Reject a form post that a browser says came from another site."""
        origin = request.headers.get("origin")
        if origin is not None:
            host = request.headers.get("host", "")
            return origin != "null" and urlsplit(origin).netloc == host
        site = request.headers.get("sec-fetch-site")
        return site is None or site in ("same-origin", "none")

    @staticmethod
    async def _form(request: Request, limit: int = MAX_FORM_BYTES) -> dict[str, str]:
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/x-www-form-urlencoded":
            raise FormError("unsupported content type")
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > limit):
            raise FormError("form too large")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > limit:
                raise FormError("form too large")
        try:
            parsed = parse_qs(
                body.decode("utf-8"),
                keep_blank_values=True,
                errors="strict",
                strict_parsing=bool(body),
            )
        except (UnicodeDecodeError, ValueError) as exc:
            raise FormError("unreadable form") from exc
        return {key: values[-1] for key, values in parsed.items()}

    async def _post_form(self, request: Request) -> dict[str, str] | None:
        if not self._same_origin(request):
            return None
        try:
            return await self._form(request)
        except FormError:
            return None

    def _bad_form(self) -> Response:
        return self._page(pages.message_page("Something went wrong", BAD_FORM.text()), 400)

    async def _signed_in(self, request: Request) -> tuple[str, str] | None:
        """(cookie token, form token) for a signed-in request, else None."""
        token = request.cookies.get(self.session_cookie)
        if not token:
            return None
        session = await self._call(lambda service, now: service.session(token, now))
        return None if session is None else (token, session.csrf_token)

    # --- handlers ---

    async def login_form(self, request: Request) -> Response:
        if await self._signed_in(request):
            return RedirectResponse("/", status_code=303)
        return self._page(pages.password_page())

    async def login_submit(self, request: Request) -> Response:
        form = await self._post_form(request)
        if form is None:
            return self._bad_form()
        password = form.get("password", "")
        result = await self._call(lambda service, now: service.begin_login(password, now))
        if result.status is LoginStatus.NEEDS_SECOND_FACTOR and result.token:
            response: Response = RedirectResponse("/login/code", status_code=303)
            self._set_cookie(
                response,
                self.pending_cookie,
                result.token,
                self.settings.web.pending_login_minutes * 60,
                path="/",
                strict=True,
            )
            return response
        return self._password_failure(result)

    def _password_failure(self, result: LoginResult) -> Response:
        if result.status is LoginStatus.LOCKED:
            return self._page(
                pages.password_page(self._lock_message(result.locked_until).text()), 429
            )
        if result.status is LoginStatus.NOT_SET_UP:
            return self._page(pages.password_page(info=NOT_SET_UP.text()), 200)
        return self._page(pages.password_page(WRONG_PASSWORD.text()), 401)

    async def code_form(self, request: Request) -> Response:
        token = request.cookies.get(self.pending_cookie)
        csrf = await self._call(lambda service, now: service.pending_csrf(token, now))
        if csrf is None:
            return RedirectResponse("/login", status_code=303)
        return self._page(pages.code_page(csrf))

    async def code_submit(self, request: Request) -> Response:
        form = await self._post_form(request)
        if form is None:
            return self._bad_form()
        token = request.cookies.get(self.pending_cookie)
        csrf = await self._call(lambda service, now: service.pending_csrf(token, now))
        if token is None or csrf is None:
            return self._restart()
        if not csrf_matches(csrf, form.get("csrf", "")):
            return self._bad_form()
        typed = form.get("code", "")
        result = await self._call(lambda service, now: service.complete_login(token, typed, now))
        if result.status is LoginStatus.SIGNED_IN and result.token:
            response: Response = RedirectResponse("/", status_code=303)
            self._clear_cookie(response, self.pending_cookie, "/")
            self._set_cookie(
                response,
                self.session_cookie,
                result.token,
                self.settings.web.session_hours * 3600,
                path="/",
                strict=False,
            )
            return response
        if result.status is LoginStatus.WRONG:
            return self._page(pages.code_page(csrf, WRONG_CODE.text()), 401)
        if result.status is LoginStatus.LOCKED:
            response = self._page(
                pages.password_page(self._lock_message(result.locked_until).text()), 429
            )
            self._clear_cookie(response, self.pending_cookie, "/")
            return response
        return self._restart()

    def _restart(self) -> Response:
        response = self._page(pages.password_page(RESTART.text()), 401)
        self._clear_cookie(response, self.pending_cookie, "/")
        return response

    async def overview(self, request: Request) -> Response:
        signed_in = await self._signed_in(request)
        if signed_in is None:
            return RedirectResponse("/login", status_code=303)
        now = self.clock()
        settings = self.settings
        data = await self._overview_data(now)
        picked = request.query_params.get("range")
        history = await self._history(range_key(picked), now)
        html = pages.overview_page(
            signed_in[1],
            data,
            now,
            settings.general.timezone,
            history=history,
            open_history=picked is not None,
        )
        return self._page(html)

    async def _overview_data(self, now: datetime) -> OverviewData:
        """The main view from what is stored. Reading only; nothing is fetched here."""
        settings = self.settings
        url = self.database_url

        def job() -> OverviewData:
            conn = connect(url)
            try:
                return build_overview(conn, settings, now, load_profile)
            finally:
                conn.close()

        return await run_in_threadpool(job)

    async def _history(self, key: str, now: datetime) -> HistoryChart:
        """The stored daily scores of the chosen range, ending on today in the owner's zone."""
        today = now.astimezone(ZoneInfo(self.settings.general.timezone)).date()
        start = today - timedelta(days=RANGES[key][1] - 1)
        levels = self.settings.risk.bands
        url = self.database_url

        def job() -> HistoryChart:
            conn = connect(url)
            try:
                days = RiskHistoryStore(conn).between(start, today)
            finally:
                conn.close()
            return build_history(days, levels, today, key)

        return await run_in_threadpool(job)

    # --- holdings entry ---

    async def holdings(self, request: Request) -> Response:
        signed_in = await self._signed_in(request)
        if signed_in is None:
            return RedirectResponse("/login", status_code=303)
        rows = await self._holding_rows()
        return self._page(pages.holdings_page(signed_in[1], rows))

    async def _holding_rows(self) -> list[HoldingEntryRow]:
        url = self.database_url
        now = self.clock()
        zone = self.settings.general.timezone

        def job() -> list[HoldingEntryRow]:
            conn = connect(url)
            try:
                return build_holding_rows(conn, now, zone)
            finally:
                conn.close()

        return await run_in_threadpool(job)

    async def _entry(
        self, request: Request, action: Callable[[HoldingEntry, dict[str, str]], EntryResult]
    ) -> Response:
        """Run one form on the Holdings page: same-origin, signed in, form token, then the work.

        The page is drawn again with what happened, so a refusal keeps the owner where they are.
        """
        form = await self._post_form(request)
        if form is None:
            return self._bad_form()
        signed_in = await self._signed_in(request)
        if signed_in is None:
            return RedirectResponse("/login", status_code=303)
        if not csrf_matches(signed_in[1], form.get("csrf", "")):
            return self._bad_form()
        url = self.database_url
        settings = self.settings
        now = self.clock()

        def job() -> tuple[EntryResult, list[HoldingEntryRow]]:
            conn = connect(url)
            try:
                result = action(HoldingEntry(conn, settings, now), form)
                return result, build_holding_rows(conn, now, settings.general.timezone)
            finally:
                conn.close()

        result, rows = await run_in_threadpool(job)
        html = pages.holdings_page(signed_in[1], rows, result.message, failed=not result.ok)
        return self._page(html, 200 if result.ok else 422)

    async def holding_add(self, request: Request) -> Response:
        return await self._entry(request, lambda entry, form: entry.add(form))

    async def holding_edit(self, request: Request) -> Response:
        hid = int(request.path_params["holding_id"])
        return await self._entry(request, lambda entry, form: entry.edit(hid, form))

    async def holding_tags(self, request: Request) -> Response:
        hid = int(request.path_params["holding_id"])
        return await self._entry(
            request, lambda entry, form: entry.set_tags(hid, form.get("themes", ""))
        )

    async def holding_stop(self, request: Request) -> Response:
        hid = int(request.path_params["holding_id"])
        return await self._entry(request, lambda entry, form: entry.record_stop(hid, form))

    async def holding_stop_clear(self, request: Request) -> Response:
        hid = int(request.path_params["holding_id"])
        return await self._entry(request, lambda entry, form: entry.clear_stop(hid))

    async def import_preview(self, request: Request) -> Response:
        return await self._import(request, save=False)

    async def import_save(self, request: Request) -> Response:
        return await self._import(request, save=True)

    async def _import(self, request: Request, save: bool) -> Response:
        """Show what pasted CSV rows would do, or save them after the owner has seen that.

        The body can be large, so it is read only after the visitor is known to be signed in.
        """
        if not self._same_origin(request):
            return self._bad_form()
        signed_in = await self._signed_in(request)
        if signed_in is None:
            return RedirectResponse("/login", status_code=303)
        try:
            form = await self._form(request, MAX_IMPORT_FORM_BYTES)
        except FormError:
            return self._bad_form()
        if not csrf_matches(signed_in[1], form.get("csrf", "")):
            return self._bad_form()
        url = self.database_url
        settings = self.settings
        now = self.clock()
        kind = form.get("kind", "")

        def job() -> tuple[ImportReport | str, str]:
            conn = connect(url)
            try:
                text = clean_pasted(form.get("text", ""))
                return run_import(kind, text, conn, settings, now, save=save), text
            except ValueError as exc:
                return Message(f"The CSV could not be used. {exc}").text(), ""
            finally:
                conn.close()

        outcome, text = await run_in_threadpool(job)
        if isinstance(outcome, str):
            rows = await self._holding_rows()
            html = pages.holdings_page(signed_in[1], rows, outcome, failed=True)
            return self._page(html, 422)
        html = pages.import_page(signed_in[1], render_import_result(outcome, text, signed_in[1]))
        return self._page(html)

    async def holding_delete_ask(self, request: Request) -> Response:
        """Show the "are you sure" page. Reading only: nothing is deleted by this request."""
        signed_in = await self._signed_in(request)
        if signed_in is None:
            return RedirectResponse("/login", status_code=303)
        hid = int(request.path_params["holding_id"])
        rows = await self._holding_rows()
        row = next((r for r in rows if r.id == hid), None)
        if row is None:
            html = pages.holdings_page(signed_in[1], rows, GONE_HOLDING, failed=True)
            return self._page(html, 404)
        return self._page(pages.delete_confirm_page(signed_in[1], row))

    async def holding_delete(self, request: Request) -> Response:
        hid = int(request.path_params["holding_id"])

        def action(entry: HoldingEntry, form: dict[str, str]) -> EntryResult:
            if form.get("confirm") != "yes":
                return EntryResult(False, "The holding was not deleted. Confirm it first.")
            return entry.delete(hid)

        return await self._entry(request, action)

    async def holding_price(self, request: Request) -> Response:
        hid = int(request.path_params["holding_id"])
        return await self._entry(request, lambda entry, form: entry.enter_price(hid, form))

    async def logout(self, request: Request) -> Response:
        form = await self._post_form(request)
        if form is None:
            return self._bad_form()
        signed_in = await self._signed_in(request)
        if signed_in is None:
            return RedirectResponse("/login", status_code=303)
        if not csrf_matches(signed_in[1], form.get("csrf", "")):
            return self._bad_form()
        token = signed_in[0]
        await self._call(lambda service, now: service.sign_out(token))
        response: Response = RedirectResponse("/login", status_code=303)
        self._clear_cookie(response, self.session_cookie, "/")
        return response

    async def health(self, request: Request) -> Response:
        return PlainTextResponse("ok")

    async def stylesheet(self, request: Request) -> Response:
        return Response(
            self._css,
            media_type="text/css",
            headers={"Cache-Control": "public, max-age=3600"},
        )


def create_app(settings: Settings, database_url: str, clock: Clock | None = None) -> Starlette:
    """Build the app. The database is brought up to date before the first request."""
    conn: sqlite3.Connection = connect(database_url)
    try:
        migrate(conn)
    finally:
        conn.close()
    web = WebApp(settings, database_url, clock)
    routes = [
        Route("/", web.overview, methods=["GET"]),
        Route("/holdings", web.holdings, methods=["GET"]),
        Route("/holdings/add", web.holding_add, methods=["POST"]),
        Route("/holdings/import/preview", web.import_preview, methods=["POST"]),
        Route("/holdings/import/save", web.import_save, methods=["POST"]),
        Route("/holdings/{holding_id:int}/edit", web.holding_edit, methods=["POST"]),
        Route("/holdings/{holding_id:int}/tags", web.holding_tags, methods=["POST"]),
        Route("/holdings/{holding_id:int}/stop", web.holding_stop, methods=["POST"]),
        Route("/holdings/{holding_id:int}/stop/clear", web.holding_stop_clear, methods=["POST"]),
        Route("/holdings/{holding_id:int}/price", web.holding_price, methods=["POST"]),
        Route("/holdings/{holding_id:int}/delete", web.holding_delete_ask, methods=["GET"]),
        Route("/holdings/{holding_id:int}/delete", web.holding_delete, methods=["POST"]),
        Route("/login", web.login_form, methods=["GET"]),
        Route("/login", web.login_submit, methods=["POST"]),
        Route("/login/code", web.code_form, methods=["GET"]),
        Route("/login/code", web.code_submit, methods=["POST"]),
        Route("/logout", web.logout, methods=["POST"]),
        Route("/healthz", web.health, methods=["GET"]),
        Route("/static/app.css", web.stylesheet, methods=["GET"]),
    ]
    app = Starlette(routes=routes)
    app.add_middleware(_Headers, secure=settings.web.secure_cookies)
    return app


class _Headers:
    """Adds the security headers to every response (an ASGI middleware, so errors get them too)."""

    def __init__(self, app: ASGIApp, secure: bool) -> None:
        self.app = app
        self.secure = secure

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")

        async def send_with_headers(message: AsgiMessage) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {key.lower() for key, _ in headers}
                extra = dict(SECURITY_HEADERS)
                if not path.startswith("/static/"):
                    extra["Cache-Control"] = "no-store"
                if self.secure:
                    extra["Strict-Transport-Security"] = "max-age=31536000"
                for key, value in extra.items():
                    if key.lower().encode() not in present:
                        headers.append((key.lower().encode(), value.encode()))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)
