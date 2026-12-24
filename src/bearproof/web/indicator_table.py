"""The "All indicators" panel: every indicator, grouped, with its score and source.

``build_indicator_table`` turns the stored readings into plain rows and ``render_indicator_table``
draws them. The panel shows what the score is built from, so a gap is shown as a gap: an
indicator with no reading says "No data", and one whose latest reading is too old to count in
the score says "Out of date" and why. Nothing is guessed or filled in.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape

from bearproof import asof
from bearproof.risk.profile import RiskSetup
from bearproof.risk.readings import IndicatorReading
from bearproof.risk.weighting import why_unusable
from bearproof.web.terms import mark_terms

# The word shown next to each row. Never colour alone.
WORDS = ("Calm", "Watch", "Danger")
NO_DATA = "No data"
OUT_OF_DATE = "Out of date"

GROUP_TITLES = {
    "market_trend": "Market trend",
    "volatility": "Volatility",
    "options": "Options trading",
    "big_investors": "Big investors",
    "positioning": "Investor positioning",
    "breadth": "Market breadth",
    "credit": "Credit markets",
    "cash_and_liquidity": "Cash and liquidity",
    "economy": "The economy",
    "sentiment": "Investor sentiment",
    "safe_havens": "Safe havens",
    "congress": "Congress trades",
    "history": "Past patterns",
}


def group_title(group: str) -> str:
    return GROUP_TITLES.get(group, group.replace("_", " ").capitalize())


@dataclass(frozen=True)
class IndicatorRow:
    label: str
    word: str  # "Calm", "Watch", "Danger", "Out of date" or "No data"
    value: float | None = None
    previous_value: float | None = None
    note: str = ""
    source_name: str = ""
    source_url: str = ""
    as_of: datetime | None = None
    max_age: timedelta | None = None


@dataclass(frozen=True)
class IndicatorGroup:
    title: str
    weight: float
    rows: tuple[IndicatorRow, ...]

    @property
    def switched_off(self) -> bool:
        return self.weight <= 0

    @property
    def counted(self) -> int:
        """Indicators whose latest reading counts in the score."""
        return sum(1 for row in self.rows if row.word in WORDS)


@dataclass(frozen=True)
class IndicatorTable:
    groups: tuple[IndicatorGroup, ...]


def _row(
    label: str, reading: IndicatorReading | None, now: datetime, limit: timedelta, limit_days: int
) -> IndicatorRow:
    if reading is None:
        return IndicatorRow(label, NO_DATA, note="No reading has been collected yet.")
    problem = why_unusable(reading, now, limit_days)
    word = WORDS[reading.score] if problem is None else OUT_OF_DATE
    note = reading.note if problem is None else f"Not counted in the score: {problem}."
    return IndicatorRow(
        label,
        word,
        value=reading.value,
        previous_value=reading.previous_value,
        note=note,
        source_name=reading.source_name,
        source_url=reading.source_url,
        as_of=reading.as_of,
        max_age=limit,
    )


def build_indicator_table(
    setup: RiskSetup, readings: Iterable[IndicatorReading], now: datetime
) -> IndicatorTable:
    """Rows for every indicator the score expects, in the order of the group weights.

    ``readings`` may hold several readings of one indicator; the newest is shown. Readings of
    indicators the setup does not expect are left out, as they do not count in the score either.
    """
    newest: dict[str, IndicatorReading] = {}
    for reading in readings:
        current = newest.get(reading.indicator_id)
        if current is None or reading.as_of > current.as_of:
            newest[reading.indicator_id] = reading
    risk = setup.risk
    order = list(risk.weights)
    order += sorted({i.group for i in setup.indicators.values() if i.group not in risk.weights})
    groups: list[IndicatorGroup] = []
    for group in order:
        members = sorted(
            (i for i in setup.indicators.values() if i.group == group),
            key=lambda i: (i.label.lower(), i.indicator_id),
        )
        if not members:
            continue
        days = risk.stale_after_days_by_group.get(group, risk.stale_after_days)
        rows = tuple(
            _row(i.label, newest.get(i.indicator_id), now, timedelta(days=days), days)
            for i in members
        )
        groups.append(IndicatorGroup(group_title(group), risk.weights.get(group, 0.0), rows))
    return IndicatorTable(tuple(groups))


def _number(value: float | None) -> str:
    if value is None:
        return "&ndash;"
    digits = 0 if abs(value) >= 1000 else 2
    return escape(f"{value:,.{digits}f}".replace("-", "−"))


def _source(row: IndicatorRow) -> str:
    if not row.source_name:
        return "&ndash;"
    name = escape(row.source_name)
    if row.source_url.startswith(("https://", "http://")):
        return (
            f'<a href="{escape(row.source_url, quote=True)}" rel="noopener noreferrer">{name}</a>'
        )
    return name


def _when(row: IndicatorRow, now: datetime, timezone: str) -> str:
    if row.as_of is None or row.max_age is None:
        return "&ndash;"
    stale = asof.is_stale(row.as_of, row.max_age, now)
    text = escape(asof.label(row.as_of, row.max_age, timezone, now))
    return f'<span class="asof{" stale" if stale else ""}">{text}</span>'


def _level(word: str) -> str:
    return word.lower().replace(" ", "-")


def _render_row(row: IndicatorRow, now: datetime, timezone: str) -> str:
    return (
        "<tr>"
        f'<th scope="row">{mark_terms(row.label)}</th>'
        f'<td><span class="badge ind-{_level(row.word)}">{escape(row.word)}</span></td>'
        f'<td class="num">{_number(row.value)}</td>'
        f'<td class="num">{_number(row.previous_value)}</td>'
        f"<td>{mark_terms(row.note)}</td>"
        f"<td>{_source(row)}</td>"
        f"<td>{_when(row, now, timezone)}</td>"
        "</tr>"
    )


def _render_group(group: IndicatorGroup, now: datetime, timezone: str) -> str:
    total = len(group.rows)
    if group.switched_off:
        summary = "Switched off: not counted in the score."
    else:
        summary = f"{group.counted} of {total} indicators count in the score."
    head = (
        '<tr><th scope="col">Indicator</th><th scope="col">Score</th>'
        '<th scope="col">Value</th><th scope="col">Before</th>'
        '<th scope="col">What it says</th><th scope="col">Source</th>'
        '<th scope="col">As of</th></tr>'
    )
    rows = "".join(_render_row(r, now, timezone) for r in group.rows)
    return (
        f'<section class="indicator-group"><h4>{escape(group.title)}</h4>\n'
        f'<p class="muted">{escape(summary)}</p>\n'
        f'<div class="scroll"><table>\n<thead>{head}</thead>\n<tbody>{rows}</tbody>\n'
        "</table></div></section>"
    )


def render_indicator_table(table: IndicatorTable, now: datetime, timezone: str) -> str:
    """The inside of the panel. Every dynamic value is escaped."""
    if not table.groups:
        return '<p class="muted">No indicators are set up.</p>'
    intro = (
        '<p class="muted">Every indicator the score is built from, by group. '
        "An indicator without a current reading is left out of the score, and the groups "
        "that do have readings carry its weight.</p>"
    )
    return intro + "\n" + "\n".join(_render_group(g, now, timezone) for g in table.groups)
