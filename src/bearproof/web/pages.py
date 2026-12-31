"""HTML for the login pages and the app shell. Every dynamic value is escaped."""

from __future__ import annotations

from datetime import datetime
from html import escape

from bearproof.web.history_chart import HistoryChart
from bearproof.web.holdings_page import HoldingEntryRow, render_delete_confirm, render_holdings
from bearproof.web.overview import OverviewData
from bearproof.web.overview_view import render_overview

TITLE = "Bearproof"


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="robots" content="noindex, nofollow">\n'
        f"<title>{escape(title)} - {TITLE}</title>\n"
        '<link rel="stylesheet" href="/static/app.css">\n'
        f"</head>\n<body>\n{body}\n</body>\n</html>\n"
    )


def _notice(text: str | None, info: bool = False) -> str:
    if not text:
        return ""
    kind = "notice info" if info else "notice"
    return f'<p class="{kind}" role="alert">{escape(text)}</p>'


def password_page(notice: str | None = None, info: str | None = None) -> str:
    body = (
        "<main>\n<h1>Sign in to Bearproof</h1>\n"
        '<div class="card">\n'
        f"{_notice(notice)}{_notice(info, info=True)}"
        '<form method="post" action="/login">\n'
        '<label for="password">Password</label>\n'
        '<input id="password" name="password" type="password" '
        'autocomplete="current-password" required autofocus>\n'
        '<button type="submit">Continue</button>\n'
        "</form>\n</div>\n"
        '<p class="muted">Next you will be asked for the code from your authenticator app.</p>\n'
        "</main>"
    )
    return _page("Sign in", body)


def code_page(csrf_token: str, notice: str | None = None) -> str:
    body = (
        "<main>\n<h1>Enter your code</h1>\n"
        '<div class="card">\n'
        f"{_notice(notice)}"
        '<form method="post" action="/login/code">\n'
        f'<input type="hidden" name="csrf" value="{escape(csrf_token, quote=True)}">\n'
        '<label for="code">6-digit code from your authenticator app</label>\n'
        '<input id="code" name="code" type="text" inputmode="numeric" '
        'autocomplete="one-time-code" autocapitalize="off" spellcheck="false" '
        'maxlength="32" required autofocus>\n'
        '<button type="submit">Sign in</button>\n'
        "</form>\n</div>\n"
        '<p class="muted">Lost your phone? Type one of your recovery codes instead. '
        "Each works once.</p>\n"
        '<p><a href="/login">Start again</a></p>\n'
        "</main>"
    )
    return _page("Enter your code", body)


MENU = (("/", "Overview"), ("/holdings", "Holdings"))


def _signed_in_page(title: str, csrf_token: str, current: str, main: str) -> str:
    """The signed-in shell: header with sign-out, the page, and the bottom menu."""
    links = "".join(
        f'<a href="{path}"' + (' aria-current="page"' if path == current else "") + f">{label}</a>"
        for path, label in MENU
    )
    body = (
        '<header class="bar"><strong>Bearproof</strong>\n'
        '<form method="post" action="/logout">\n'
        f'<input type="hidden" name="csrf" value="{escape(csrf_token, quote=True)}">\n'
        '<button type="submit" class="link">Sign out</button>\n'
        "</form></header>\n"
        f"{main}\n"
        f'<nav class="menu" aria-label="Pages">{links}</nav>'
    )
    return _page(title, body)


def overview_page(
    csrf_token: str,
    data: OverviewData,
    now: datetime,
    timezone: str,
    notice: str | None = None,
    history: HistoryChart | None = None,
    open_history: bool = False,
) -> str:
    main = (
        '<main class="wide">\n<h1>Overview</h1>\n'
        f"{_notice(notice, info=True)}"
        f"{render_overview(data, now, timezone, history, open_history)}\n</main>"
    )
    return _signed_in_page("Overview", csrf_token, "/", main)


def holdings_page(
    csrf_token: str,
    rows: list[HoldingEntryRow],
    notice: str | None = None,
    failed: bool = False,
) -> str:
    """The Holdings page. ``notice`` says what the last form did; ``failed`` marks a refusal."""
    main = (
        '<main class="wide">\n<h1>Holdings</h1>\n'
        f"{_notice(notice, info=not failed)}"
        f"{render_holdings(rows, csrf_token)}\n</main>"
    )
    return _signed_in_page("Holdings", csrf_token, "/holdings", main)


def import_page(csrf_token: str, result_html: str) -> str:
    """A CSV preview or the result of saving one."""
    main = f'<main class="wide">\n<h1>Holdings</h1>\n{result_html}\n</main>'
    return _signed_in_page("Bring in a CSV", csrf_token, "/holdings", main)


def delete_confirm_page(csrf_token: str, row: HoldingEntryRow) -> str:
    main = (
        f'<main class="wide">\n<h1>Holdings</h1>\n{render_delete_confirm(row, csrf_token)}\n</main>'
    )
    return _signed_in_page("Delete a holding", csrf_token, "/holdings", main)


def message_page(title: str, text: str) -> str:
    body = (
        f'<main>\n<h1>{escape(title)}</h1>\n<div class="card"><p>{escape(text)}</p></div>\n</main>'
    )
    return _page(title, body)
