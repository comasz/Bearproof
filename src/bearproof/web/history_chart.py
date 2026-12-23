"""The risk score history chart: the data behind it and the drawing of it.

The chart is a plain SVG drawn on the server, so it needs no scripts. The five bands are shaded
zones, the line joins the daily totals, and a day that has no total is left as a gap instead of
being joined over. Every figure is also given as text (a summary line and a table), so nothing
is conveyed by colour alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from html import escape

from bearproof.risk.bands import BAND_NAMES, MAX_SCORE, BandLevels
from bearproof.risk.history import DailyScore

# Range buttons: key, label and how many calendar days the range covers (today included).
RANGES: dict[str, tuple[str, int]] = {
    "1m": ("1 month", 30),
    "3m": ("3 months", 91),
    "1y": ("1 year", 365),
}
DEFAULT_RANGE = "3m"

# Scores are worked out on business days, so two stored days up to this far apart (a long
# weekend) are joined by the line. Anything further apart is a gap.
MAX_JOIN_DAYS = 4

WIDTH = 640
HEIGHT = 280
LEFT = 30
RIGHT = 8
TOP = 8
BOTTOM = 30


def range_key(value: str | None) -> str:
    """A range from the address, falling back to the default for anything unknown."""
    return value if value in RANGES else DEFAULT_RANGE


@dataclass(frozen=True)
class ChartPoint:
    day: date
    score: int
    band: str


@dataclass(frozen=True)
class ChartGap:
    day: date
    reason: str


@dataclass(frozen=True)
class HistoryChart:
    key: str
    start: date
    end: date
    levels: BandLevels
    points: tuple[ChartPoint, ...]
    gaps: tuple[ChartGap, ...]

    @property
    def segments(self) -> tuple[tuple[ChartPoint, ...], ...]:
        """Runs of points the line may join, oldest first."""
        runs: list[list[ChartPoint]] = []
        gap_days = sorted(g.day for g in self.gaps)
        for point in self.points:
            if runs:
                last = runs[-1][-1].day
                close = (point.day - last).days <= MAX_JOIN_DAYS
                broken = any(last < d < point.day for d in gap_days)
                if close and not broken:
                    runs[-1].append(point)
                    continue
            runs.append([point])
        return tuple(tuple(run) for run in runs)


def build_history(
    days: list[DailyScore], levels: BandLevels, end: date, key: str = DEFAULT_RANGE
) -> HistoryChart:
    """Pick the days inside the range ending on ``end`` and sort them into points and gaps."""
    key = range_key(key)
    start = end - timedelta(days=RANGES[key][1] - 1)
    points: list[ChartPoint] = []
    gaps: list[ChartGap] = []
    for record in sorted(days, key=lambda d: d.day):
        if not start <= record.day <= end:
            continue
        if record.shown_total is None or record.band is None:
            gaps.append(ChartGap(record.day, record.unavailable_reason or "No total."))
        else:
            points.append(ChartPoint(record.day, record.shown_total, record.band))
    return HistoryChart(key, start, end, levels, tuple(points), tuple(gaps))


def _x(chart: HistoryChart, day: date) -> float:
    span = max((chart.end - chart.start).days, 1)
    return LEFT + (day - chart.start).days / span * (WIDTH - LEFT - RIGHT)


def _y(score: float) -> float:
    return TOP + (MAX_SCORE - score) / MAX_SCORE * (HEIGHT - TOP - BOTTOM)


def _n(value: float) -> str:
    return f"{value:.1f}"


def _zones(chart: HistoryChart) -> str:
    starts = (0, *chart.levels.starts, MAX_SCORE)
    parts: list[str] = []
    for name, low, high in zip(BAND_NAMES, starts[:-1], starts[1:], strict=True):
        top, bottom = _y(high), _y(low)
        css = name.lower()
        parts.append(
            f'<rect class="zone zone-{css}" x="{LEFT}" y="{_n(top)}" '
            f'width="{WIDTH - LEFT - RIGHT}" height="{_n(bottom - top)}"/>'
        )
        parts.append(
            f'<text class="zone-name" x="{WIDTH - RIGHT - 4}" y="{_n(bottom - 4)}" '
            f'text-anchor="end">{escape(name)}</text>'
        )
    return "\n".join(parts)


def _axis(chart: HistoryChart) -> str:
    parts: list[str] = []
    for score in (0, *chart.levels.starts, MAX_SCORE):
        parts.append(
            f'<text class="tick" x="{LEFT - 4}" y="{_n(_y(score) + 3)}" '
            f'text-anchor="end">{score}</text>'
        )
    middle = chart.start + (chart.end - chart.start) / 2
    for day, anchor in ((chart.start, "start"), (middle, "middle"), (chart.end, "end")):
        x = _x(chart, day)
        parts.append(
            f'<text class="tick" x="{_n(x)}" y="{HEIGHT - BOTTOM + 16}" '
            f'text-anchor="{anchor}">{day.isoformat()}</text>'
        )
    return "\n".join(parts)


def _gaps(chart: HistoryChart) -> str:
    height = HEIGHT - TOP - BOTTOM
    return "\n".join(
        f'<rect class="gap" x="{_n(_x(chart, g.day) - 1.5)}" y="{TOP}" width="3" '
        f'height="{height}"><title>{g.day.isoformat()}: {escape(g.reason)}</title></rect>'
        for g in chart.gaps
    )


def _lines(chart: HistoryChart) -> str:
    parts: list[str] = []
    for run in chart.segments:
        if len(run) > 1:
            coords = " ".join(f"{_n(_x(chart, p.day))},{_n(_y(p.score))}" for p in run)
            parts.append(f'<polyline class="line" points="{coords}"/>')
    # A lone point has no line to show it, and the newest point is marked so it is easy to find.
    marked = {run[0] for run in chart.segments if len(run) == 1}
    if chart.points:
        marked.add(chart.points[-1])
    for p in sorted(marked, key=lambda p: p.day):
        parts.append(
            f'<circle class="dot" cx="{_n(_x(chart, p.day))}" cy="{_n(_y(p.score))}" r="3.5">'
            f"<title>{p.day.isoformat()}: {p.score} ({escape(p.band)})</title></circle>"
        )
    return "\n".join(parts)


def summary_line(chart: HistoryChart) -> str:
    """The chart in one sentence, for the picture's text alternative and for reading aloud."""
    if not chart.points:
        return "No risk score has been kept for this period yet."
    low = min(chart.points, key=lambda p: p.score)
    high = max(chart.points, key=lambda p: p.score)
    last = chart.points[-1]
    text = (
        f"Latest score {last.score} ({last.band}) on {last.day.isoformat()}. "
        f"Lowest {low.score} on {low.day.isoformat()}, highest {high.score} on "
        f"{high.day.isoformat()}."
    )
    if chart.gaps:
        count = len(chart.gaps)
        text += f" {count} {'day' if count == 1 else 'days'} had no score and show as gaps."
    return text


def _table(chart: HistoryChart) -> str:
    rows = [(p.day, f"{p.score}", p.band) for p in chart.points]
    rows += [(g.day, "No score", g.reason) for g in chart.gaps]
    body = "".join(
        f'<tr><td>{day.isoformat()}</td><td class="num">{escape(score)}</td>'
        f"<td>{escape(note)}</td></tr>"
        for day, score, note in sorted(rows, key=lambda r: r[0], reverse=True)
    )
    return (
        '<details class="inner"><summary>Show the figures as a table</summary>'
        '<div class="scroll"><table><thead><tr><th scope="col">Day</th>'
        '<th scope="col" class="num">Score</th><th scope="col">Band or reason</th></tr></thead>'
        f"<tbody>{body}</tbody></table></div></details>"
    )


def _range_links(chart: HistoryChart) -> str:
    items = []
    for key, (label, _) in RANGES.items():
        if key == chart.key:
            items.append(
                f'<li><a href="/?range={key}#history" aria-current="true">{label}</a></li>'
            )
        else:
            items.append(f'<li><a href="/?range={key}#history">{label}</a></li>')
    return f'<nav aria-label="Chart range"><ul class="ranges">{"".join(items)}</ul></nav>'


def render_history(chart: HistoryChart) -> str:
    """The range buttons, the picture and its text equivalents."""
    summary = summary_line(chart)
    if not chart.points and not chart.gaps:
        return f'{_range_links(chart)}<p class="muted">{escape(summary)}</p>'
    svg = (
        f'<svg class="chart" viewBox="0 0 {WIDTH} {HEIGHT}" role="img" '
        f'aria-labelledby="history-title history-desc" preserveAspectRatio="xMidYMid meet">'
        f'<title id="history-title">Risk score history, {escape(RANGES[chart.key][0])}</title>'
        f'<desc id="history-desc">{escape(summary)}</desc>\n'
        f"{_zones(chart)}\n{_axis(chart)}\n{_gaps(chart)}\n{_lines(chart)}\n</svg>"
    )
    return f'{_range_links(chart)}\n{svg}\n<p class="muted">{escape(summary)}</p>\n{_table(chart)}'
