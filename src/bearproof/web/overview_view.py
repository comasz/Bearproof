"""Draws the main view from ``OverviewData``. Every dynamic value is escaped."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from html import escape

from bearproof import asof
from bearproof.web.concentration_panel import render_concentration
from bearproof.web.history_chart import HistoryChart, render_history
from bearproof.web.indicator_table import render_indicator_table
from bearproof.web.overview import (
    MAX_ACTIONS,
    MAX_BRIEFING_BULLETS,
    MAX_KEY_DATES,
    MAX_LIST_ITEMS,
    BriefingView,
    HoldingRow,
    KeyDate,
    OverviewData,
    RiskBanner,
    SignalTile,
)
from bearproof.web.terms import mark_terms

MINUS = "−"
SAMPLE_NOTICE = (
    "Sample data. The figures below are made up to show the layout. "
    "Your own holdings and live data replace them as they are collected."
)
CONGRESS_NOTICE = (
    "Congress data is for personal, non-commercial use only. It is never shared or published."
)
NOT_ADVICE = "Bearproof is software, not financial, investment or tax advice."

_DETAILS = (
    ("VIX and credit spread", "The VIX and the high-yield credit spread over time."),
    ("Big investors and filings", "Recent insider buys and sells in your stocks."),
)


def _level(word: str) -> str:
    return word.lower().replace(" ", "-")


def _signed(value: Decimal | int, suffix: str = "") -> str:
    """A number with an explicit direction: plus, or a true minus sign."""
    number = Decimal(value)
    text = f"{abs(number):,.1f}{suffix}"
    if number > 0:
        return f"+{text}"
    if number < 0:
        return f"{MINUS}{text}"
    return text


def _as_of(when: datetime | None, max_age: timedelta | None, now: datetime, timezone: str) -> str:
    if when is None or max_age is None:
        return ""
    stale = asof.is_stale(when, max_age, now)
    text = escape(asof.label(when, max_age, timezone, now))
    return f'<span class="asof{" stale" if stale else ""}">{text}</span>'


def _day(value: date) -> str:
    return f"{value:%a} {value.day} {value:%b}"


def _since(b: RiskBanner) -> str:
    """ "yesterday" when the comparison day is the day before, else the day itself."""
    if b.change_since is None or b.day is None or b.change_since == b.day - timedelta(days=1):
        return "yesterday"
    return _day(b.change_since)


def _banner(data: OverviewData, now: datetime, timezone: str) -> str:
    b = data.banner
    if b is None:
        reason = data.no_score_reason or "No risk score has been worked out yet."
        return (
            '<section class="risk level-no-data" aria-labelledby="h-risk">\n'
            '<h2 id="h-risk">Market risk</h2>\n'
            '<p class="score"><span class="band">No score yet</span></p>\n'
            f"<p>{mark_terms(reason)}</p>\n</section>"
        )
    if b.change is None:
        move = "no earlier score to compare with"
    elif b.change > 0:
        move = f"▲ up {b.change} since {_since(b)}"
    elif b.change < 0:
        move = f"▼ down {-b.change} since {_since(b)}"
    else:
        move = f"no change since {_since(b)}"
    available = f"{b.indicators_available} of {b.indicators_total} indicators available"
    return (
        f'<section class="risk level-{_level(b.band)}" aria-labelledby="h-risk">\n'
        '<h2 id="h-risk">Market risk</h2>\n'
        f'<p class="score"><span class="num">{b.score}</span> '
        f'<span class="band">{escape(b.band)}</span> '
        f'<span class="delta">{move}</span></p>\n'
        f"<p>{mark_terms(b.reason)}</p>\n"
        f'<p class="muted">{available}. {_as_of(b.as_of, b.max_age, now, timezone)}</p>\n'
        "</section>"
    )


def _actions(data: OverviewData) -> str:
    items = "".join(f"<li>{mark_terms(a)}</li>" for a in data.actions[:MAX_ACTIONS])
    if not items:
        items = "<li>Nothing needs doing today.</li>"
    return (
        '<section aria-labelledby="h-todo">\n<h2 id="h-todo">What to do today</h2>\n'
        f'<ul class="plain">{items}</ul>\n</section>'
    )


def _stop(row: HoldingRow) -> str:
    if row.stop_trigger is None:
        return f'<span class="muted">{escape(row.stop_note or "No suggestion yet")}</span>'
    places = row.stop_decimals
    trigger = f"Trigger {row.stop_trigger:,.{places}f}"
    limit = f"Limit {row.stop_limit:,.{places}f}" if row.stop_limit is not None else "no limit"
    kept = (
        ' <span class="muted">Your stop is higher than the new suggestion, so keep it.</span>'
        if row.stop_kept
        else ""
    )
    return f"{trigger}, {limit}{kept}"


def _places(*values: Decimal | None) -> int:
    """Decimals to write a recorded stop with: as many as were typed, but at least two."""
    typed = [2]
    for value in values:
        exponent = None if value is None else value.as_tuple().exponent
        if isinstance(exponent, int):
            typed.append(-exponent)
    return min(6, max(typed))


def _stop_set(row: HoldingRow) -> str:
    if row.stop_is_set is None:
        return "Not tracked yet"
    if not row.stop_is_set:
        return "No"
    if row.set_trigger is None:
        return "Yes"
    places = _places(row.set_trigger, row.set_limit)
    text = f"Yes: trigger {row.set_trigger:,.{places}f}"
    if row.set_limit is not None:
        text += f", limit {row.set_limit:,.{places}f}"
    else:
        text += ", no limit"
    if row.set_on is not None:
        text += f' <span class="muted">(set {row.set_on:%d %b %Y})</span>'
    if row.price <= row.set_trigger:
        text += (
            ' <span class="muted">The price is at or below this trigger. '
            "Check the order in your broker.</span>"
        )
    return text


def _distance(row: HoldingRow) -> str:
    distance = row.stop_distance_percent
    if distance is None:
        return "&ndash;"
    return f"{distance:,.1f}% below price"


def _holding(row: HoldingRow, now: datetime, timezone: str) -> str:
    tags = ""
    if row.thin_trading:
        tags += (
            '<span class="tag">Thin trading: check the price in your broker before acting</span>'
        )
    if row.entered_by_hand:
        tags += '<span class="tag">Price entered by hand</span>'
    change = "&ndash;" if row.day_change_percent is None else _signed(row.day_change_percent, "%")
    if row.risk_label is None:
        risk = f'<span class="badge risk-none">Not rated yet</span> {escape(row.risk_reason)}'
    else:
        risk = (
            f'<span class="badge risk-{_level(row.risk_label)}">{escape(row.risk_label)}</span> '
            f"{escape(row.risk_reason)}"
        )
    return (
        "<tr>"
        f'<th scope="row"><strong>{escape(row.ticker)}</strong> '
        f'<span class="muted">{escape(row.exchange)}</span><br>'
        f"{escape(row.name) + '<br>' if row.name else ''}"
        f"{_as_of(row.price_as_of, row.price_max_age, now, timezone)}{tags}</th>"
        f'<td class="num">{row.value:,.0f}</td>'
        f'<td class="num">{row.share_percent:,.1f}%</td>'
        f'<td class="num">{change}</td>'
        f"<td>{risk}</td>"
        f"<td>{_stop(row)}</td>"
        f'<td class="num">{_distance(row)}</td>'
        f"<td>{_stop_set(row)}</td>"
        "</tr>"
    )


def _unvalued(data: OverviewData) -> str:
    if not data.unvalued:
        return ""
    items = "".join(f"<li>{escape(text)}</li>" for text in data.unvalued)
    return (
        '<div class="card"><p>These holdings are not in the table or the total:</p>'
        f"<ul>{items}</ul></div>\n"
    )


def _holdings(data: OverviewData, now: datetime, timezone: str) -> str:
    head = '<section aria-labelledby="h-holdings">\n<h2 id="h-holdings">Your holdings</h2>\n'
    if not data.holdings:
        if data.unvalued:
            return f"{head}{_unvalued(data)}</section>"
        return (
            f'{head}<p class="card">No holdings yet. Add one or import a CSV file.</p>\n</section>'
        )
    ordered = sorted(data.holdings, key=lambda r: r.value, reverse=True)
    shown, hidden = ordered[:MAX_LIST_ITEMS], len(ordered) - MAX_LIST_ITEMS
    total = sum((r.value for r in data.holdings), Decimal(0))
    base = escape(data.base_currency)
    columns = (
        '<th scope="col">Holding</th><th scope="col">Value ({base})</th>'
        '<th scope="col">Share</th><th scope="col">Today</th>'
        '<th scope="col">Risk</th>'
        f'<th scope="col">Suggested {mark_terms("stop")}</th>'
        '<th scope="col">Distance to stop</th><th scope="col">Stop set?</th>'
    ).replace("{base}", base)
    rows = "".join(_holding(r, now, timezone) for r in shown)
    more = f'<p class="muted">{hidden} more holdings are not shown here.</p>' if hidden > 0 else ""
    rates = _as_of(data.rates_as_of, data.rates_max_age, now, timezone)
    rates_text = f" Exchange rates {rates}." if rates else ""
    return (
        f"{head}"
        f'<p class="muted">Total {total:,.0f} {base}. Prices are in each stock\'s own currency; '
        f"values are converted to your base currency.{rates_text}</p>\n"
        f'<div class="scroll"><table>\n<thead><tr>{columns}</tr></thead>\n'
        f"<tbody>{rows}</tbody>\n</table></div>\n{more}\n{_unvalued(data)}</section>"
    )


def _key_dates(dates: tuple[KeyDate, ...]) -> str:
    if not dates:
        return ""
    items = "".join(
        f"<li><strong>{_day(d.when)}</strong> {escape(d.title)}<br>"
        f'<span class="muted">{mark_terms(d.why)}</span></li>'
        for d in sorted(dates, key=lambda d: d.when)[:MAX_KEY_DATES]
    )
    return (
        '<section aria-labelledby="h-dates">\n<h2 id="h-dates">Next key dates</h2>\n'
        f'<ul class="plain">{items}</ul>\n</section>'
    )


def _tile(tile: SignalTile, now: datetime, timezone: str) -> str:
    when = _as_of(tile.as_of, tile.max_age, now, timezone)
    return (
        f'<li class="tile level-{_level(tile.word)}">'
        f"<h3>{mark_terms(tile.name)}</h3>"
        f'<p class="word"><span class="dot" aria-hidden="true"></span>{escape(tile.word)}</p>'
        f"<p>{mark_terms(tile.line)}</p>"
        f'<p class="muted">{when}</p></li>'
    )


def _signals(data: OverviewData, now: datetime, timezone: str) -> str:
    tiles = "".join(_tile(t, now, timezone) for t in data.tiles[:MAX_LIST_ITEMS])
    notice = (
        f'<p class="notice info">{escape(CONGRESS_NOTICE)}</p>' if data.congress_enabled else ""
    )
    return (
        '<section aria-labelledby="h-signals">\n<h2 id="h-signals">Signals</h2>\n'
        f'<ul class="tiles plain">{tiles}</ul>\n{notice}\n</section>'
    )


def _safe_link(url: str) -> bool:
    return url.startswith(("https://", "http://"))


def _briefing(view: BriefingView | None, now: datetime, timezone: str) -> str:
    head = '<section aria-labelledby="h-brief">\n<h2 id="h-brief">Latest briefing</h2>\n'
    if view is None:
        return (
            f'{head}<p class="card">No briefing yet. The score above comes from fixed rules.</p>\n'
            "</section>"
        )
    bullets = "".join(f"<li>{mark_terms(b)}</li>" for b in view.bullets[:MAX_BRIEFING_BULLETS])
    sources = "".join(
        f'<li><a href="{escape(s.url, quote=True)}" rel="noopener noreferrer">'
        f"{escape(s.title)}</a></li>"
        if _safe_link(s.url)
        else f"<li>{escape(s.title)}</li>"
        for s in view.sources
    )
    when = _as_of(view.written_at, view.max_age, now, timezone)
    return (
        f'{head}<div class="card"><ul>{bullets}</ul>\n'
        f'<p class="muted">Written {when}. Sources:</p>\n<ul class="plain">{sources}</ul></div>\n'
        "</section>"
    )


def _history_panel(history: HistoryChart | None, open_panel: bool) -> str:
    if history is None:
        inner = (
            '<p class="muted">The risk score over time. Nothing to show yet: this fills in as '
            "the data behind it is collected.</p>"
        )
    else:
        inner = render_history(history)
    attribute = " open" if open_panel else ""
    return (
        f'<details id="history"{attribute}><summary>Risk score history</summary>\n{inner}</details>'
    )


def _indicators_panel(data: OverviewData, now: datetime, timezone: str) -> str:
    if data.indicators is not None:
        inner = render_indicator_table(data.indicators, now, timezone)
    elif data.indicators_problem:
        inner = f"<p>{escape(data.indicators_problem)}</p>"
    else:
        inner = (
            '<p class="muted">Every indicator, grouped, with its score and source. Nothing to '
            "show yet: this fills in as the data behind it is collected.</p>"
        )
    return f"<details><summary>All indicators</summary>\n{inner}</details>"


def _concentration_panel(data: OverviewData) -> str:
    inner = render_concentration(data.concentration, data.base_currency)
    return f"<details><summary>Concentration by theme</summary>\n{inner}</details>"


def _details(
    data: OverviewData,
    history: HistoryChart | None,
    open_history: bool,
    now: datetime,
    timezone: str,
) -> str:
    panels = list(_DETAILS)
    if data.congress_enabled:
        panels.append(("Congress trades", "Recent trades by members of Congress."))
    body = (
        _indicators_panel(data, now, timezone)
        + _concentration_panel(data)
        + _history_panel(history, open_history)
        + "".join(
            f"<details><summary>{escape(title)}</summary>"
            f'<p class="muted">{escape(text)} Nothing to show yet: this fills in as the data '
            "behind it is collected.</p></details>"
            for title, text in panels
        )
    )
    return (
        '<section aria-labelledby="h-details">\n<h2 id="h-details">Details</h2>\n'
        f"{body}\n</section>"
    )


def render_overview(
    data: OverviewData,
    now: datetime,
    timezone: str,
    history: HistoryChart | None = None,
    open_history: bool = False,
) -> str:
    """The inside of the main element for the overview page.

    ``history`` is the risk score chart; ``open_history`` opens its panel, for when the visitor
    just picked a range.
    """
    sample = (
        f'<p class="notice info sample" role="note">{escape(SAMPLE_NOTICE)}</p>\n'
        if data.is_sample
        else ""
    )
    parts = [
        _banner(data, now, timezone),
        _actions(data),
        _holdings(data, now, timezone),
        _key_dates(data.key_dates),
        _signals(data, now, timezone),
        _briefing(data.briefing, now, timezone),
        _details(data, history, open_history, now, timezone),
    ]
    return sample + "\n".join(parts) + f'\n<p class="muted fine">{escape(NOT_ADVICE)}</p>'
