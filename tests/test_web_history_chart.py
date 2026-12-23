"""The risk score history chart: which days it shows, where the line breaks, how it is drawn."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from bearproof.risk.bands import BandLevels
from bearproof.risk.history import DailyScore, GroupDay
from bearproof.web import history_chart
from bearproof.web.history_chart import RANGES, build_history, render_history

LEVELS = BandLevels(25, 45, 65, 80)
END = date(2026, 12, 16)
NOW = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)


def day(when: date, total: int | None, band: str | None = None, reason: str = "") -> DailyScore:
    groups = () if total is None else (GroupDay("trend", 100.0, float(total), total, 1.0, 1, 1),)
    return DailyScore(
        day=when,
        total=None if total is None else float(total),
        shown_total=total,
        band=band if total is not None else None,
        available=1,
        expected=1,
        covered_weight_percent=100.0,
        unavailable_reason=None if total is not None else (reason or "Too little data."),
        computed_at=NOW,
        groups=groups,
    )


def run(first: date, scores: list[int | None]) -> list[DailyScore]:
    return [
        day(first + timedelta(days=i), s, "Watch" if s is not None else None)
        for i, s in enumerate(scores)
    ]


def test_only_days_inside_the_range_are_used() -> None:
    days = [day(END - timedelta(days=n), 30, "Watch") for n in (0, 29, 30, 60)]
    chart = build_history(days, LEVELS, END, "1m")
    assert chart.start == END - timedelta(days=29)
    assert [p.day for p in chart.points] == [END - timedelta(days=29), END]


def test_ranges_cover_a_month_three_months_and_a_year() -> None:
    assert {k: v[1] for k, v in RANGES.items()} == {"1m": 30, "3m": 91, "1y": 365}


@pytest.mark.parametrize("value", [None, "", "5y", "1M", "<script>", "3m "])
def test_an_unknown_range_falls_back_to_the_default(value: str | None) -> None:
    assert history_chart.range_key(value) == history_chart.DEFAULT_RANGE
    assert build_history([], LEVELS, END, value or "").key == history_chart.DEFAULT_RANGE


def test_days_without_a_total_are_gaps_with_their_reason() -> None:
    days = run(date(2026, 12, 10), [30, None, 40])
    chart = build_history(days, LEVELS, END, "1m")
    assert [p.score for p in chart.points] == [30, 40]
    assert [(g.day, g.reason) for g in chart.gaps] == [(date(2026, 12, 11), "Too little data.")]


def test_the_line_does_not_join_across_a_day_without_a_total() -> None:
    chart = build_history(run(date(2026, 12, 8), [30, 31, None, 33, 34]), LEVELS, END, "1m")
    assert [[p.score for p in seg] for seg in chart.segments] == [[30, 31], [33, 34]]


def test_a_weekend_does_not_break_the_line_but_a_long_absence_does() -> None:
    days = [
        day(date(2026, 12, 4), 30, "Watch"),  # Friday
        day(date(2026, 12, 7), 32, "Watch"),  # Monday
        day(date(2026, 12, 14), 35, "Watch"),  # a week later
        day(date(2026, 12, 16), 36, "Watch"),
    ]
    chart = build_history(days, LEVELS, END, "1m")
    assert [[p.score for p in seg] for seg in chart.segments] == [[30, 32], [35, 36]]


def test_input_in_any_order_gives_the_same_chart() -> None:
    days = run(date(2026, 12, 10), [30, 31, 32])
    assert build_history(list(reversed(days)), LEVELS, END, "1m") == build_history(
        days, LEVELS, END, "1m"
    )


def test_the_shown_number_is_drawn_not_the_exact_total() -> None:
    record = replace(day(END, 25, "Watch"), total=24.6)
    chart = build_history([record], LEVELS, END, "1m")
    assert [(p.score, p.band) for p in chart.points] == [(25, "Watch")]


def test_nothing_kept_says_so_and_draws_no_picture() -> None:
    html = render_history(build_history([], LEVELS, END, "3m"))
    assert "<svg" not in html
    assert "No risk score has been kept for this period yet." in html
    assert 'aria-current="true">3 months<' in html


def test_the_picture_has_all_five_zones_and_a_word_for_each() -> None:
    html = render_history(build_history(run(date(2026, 12, 1), [20, 30, 50]), LEVELS, END, "1m"))
    for band in ("calm", "watch", "elevated", "high", "extreme"):
        assert f'class="zone zone-{band}"' in html
    names = re.findall(r'<text class="zone-name"[^>]*>([^<]+)</text>', html)
    assert names == ["Calm", "Watch", "Elevated", "High", "Extreme"]


def test_zone_edges_follow_the_band_levels() -> None:
    html = render_history(build_history(run(date(2026, 12, 1), [20, 30]), LEVELS, END, "1m"))
    ticks = re.findall(r'<text class="tick" x="26"[^>]*>(\d+)</text>', html)
    assert ticks == ["0", "25", "45", "65", "80", "100"]


def test_points_sit_higher_when_the_score_is_higher() -> None:
    html = render_history(build_history(run(date(2026, 12, 1), [10, 90]), LEVELS, END, "1m"))
    line = re.search(r'<polyline class="line" points="([^"]+)"', html)
    assert line is not None
    (_, y_low), (_, y_high) = (tuple(map(float, p.split(","))) for p in line.group(1).split())
    assert y_high < y_low


def test_a_single_point_and_the_newest_point_are_marked() -> None:
    one = render_history(build_history(run(END, [40]), LEVELS, END, "1m"))
    assert one.count("<circle") == 1 and "<polyline" not in one
    many = render_history(build_history(run(date(2026, 12, 10), [30, 31, 32]), LEVELS, END, "1m"))
    assert many.count("<circle") == 1 and many.count("<polyline") == 1


def test_gaps_are_drawn_with_their_reason_in_plain_words() -> None:
    days = run(date(2026, 12, 10), [30, None, 40])
    days[1] = day(days[1].day, None, reason="Less than half of the weight has data.")
    html = render_history(build_history(days, LEVELS, END, "1m"))
    assert html.count('class="gap"') == 1
    assert "2026-12-11: Less than half of the weight has data." in html
    assert "1 day had no score and show as gaps." in html


def test_the_figures_are_also_given_as_text_newest_first() -> None:
    html = render_history(build_history(run(date(2026, 12, 10), [30, None, 40]), LEVELS, END))
    rows = re.findall(r"<tr><td>(\d{4}-\d\d-\d\d)</td><td class=\"num\">([^<]+)</td>", html)
    assert rows == [
        ("2026-12-12", "40"),
        ("2026-12-11", "No score"),
        ("2026-12-10", "30"),
    ]
    assert "Latest score 40 (Watch) on 2026-12-12." in html
    assert "Lowest 30 on 2026-12-10, highest 40 on 2026-12-12." in html


def test_the_picture_has_a_title_and_description_for_screen_readers() -> None:
    html = render_history(build_history(run(END, [40]), LEVELS, END, "1y"))
    assert 'role="img"' in html and 'aria-labelledby="history-title history-desc"' in html
    assert "Risk score history, 1 year" in html


def test_the_chosen_range_is_marked_and_the_others_link_to_it() -> None:
    html = render_history(build_history([], LEVELS, END, "1y"))
    assert html.count('aria-current="true"') == 1
    assert '<a href="/?range=1y#history" aria-current="true">1 year</a>' in html
    assert '<a href="/?range=1m#history">1 month</a>' in html


def test_nothing_in_the_chart_needs_scripts_or_inline_styles() -> None:
    html = render_history(build_history(run(date(2026, 12, 1), [20, None, 50]), LEVELS, END))
    assert "<script" not in html
    assert "style=" not in html
    assert not re.search(r"<[^>]* on[a-z]+=", html)


def test_a_reason_with_markup_is_escaped_everywhere() -> None:
    days = [day(END, None, reason='<img src=x onerror="alert(1)">')]
    html = render_history(build_history(days, LEVELS, END, "1m"))
    assert "<img" not in html
    assert "&lt;img" in html
