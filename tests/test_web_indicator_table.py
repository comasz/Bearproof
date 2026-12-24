"""The "All indicators" panel: rows built from stored readings, and how they are drawn."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from bearproof.risk.profile import RiskSetup, apply_profile
from bearproof.risk.readings import IndicatorReading, Score
from bearproof.settings import load_settings
from bearproof.web.indicator_table import (
    NO_DATA,
    OUT_OF_DATE,
    IndicatorGroup,
    IndicatorRow,
    IndicatorTable,
    build_indicator_table,
    group_title,
    render_indicator_table,
)

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
ZONE = "Europe/Warsaw"


@pytest.fixture
def setup() -> RiskSetup:
    return apply_profile(load_settings(None).risk)


def reading(
    name: str,
    group: str,
    score: Score = 0,
    as_of: datetime = NOW - timedelta(hours=3),
    value: float = 21.5,
    previous: float | None = 20.0,
    note: str = "A made-up note.",
    url: str = "https://example.com/data",
) -> IndicatorReading:
    return IndicatorReading(name, group, value, previous, as_of, score, note, "Example source", url)


def rows_of(table: IndicatorTable, title: str) -> dict[str, IndicatorRow]:
    (group,) = [g for g in table.groups if g.title == title]
    return {r.label: r for r in group.rows}


def test_every_expected_indicator_has_a_row_in_its_group(setup: RiskSetup) -> None:
    table = build_indicator_table(setup, [], NOW)
    shown = sum(len(g.rows) for g in table.groups)
    assert shown == len(setup.indicators)
    assert [g.title for g in table.groups][:3] == ["Market trend", "Volatility", "Options trading"]
    assert all(r.word == NO_DATA for g in table.groups for r in g.rows)


def test_a_current_reading_shows_its_score_word_value_note_and_source(setup: RiskSetup) -> None:
    got = reading("vix_level", "volatility", 1, note="VIX is 21.5, above its watch level.")
    row = rows_of(build_indicator_table(setup, [got], NOW), "Volatility")["VIX level"]
    assert row.word == "Watch"
    assert (row.value, row.previous_value) == (21.5, 20.0)
    assert row.note == "VIX is 21.5, above its watch level."
    assert (row.source_name, row.source_url) == ("Example source", "https://example.com/data")
    assert row.as_of == got.as_of
    assert row.max_age == timedelta(
        days=setup.risk.stale_after_days_by_group.get("volatility", setup.risk.stale_after_days)
    )


@pytest.mark.parametrize(("score", "word"), [(0, "Calm"), (1, "Watch"), (2, "Danger")])
def test_each_score_has_its_own_word(setup: RiskSetup, score: Score, word: str) -> None:
    table = build_indicator_table(setup, [reading("vix_level", "volatility", score)], NOW)
    assert rows_of(table, "Volatility")["VIX level"].word == word


def test_an_old_reading_says_out_of_date_and_why_it_does_not_count(setup: RiskSetup) -> None:
    old = reading("vix_level", "volatility", 2, as_of=NOW - timedelta(days=30))
    row = rows_of(build_indicator_table(setup, [old], NOW), "Volatility")["VIX level"]
    assert row.word == OUT_OF_DATE
    assert row.note.startswith("Not counted in the score: its latest reading is 30 days old")
    assert row.value == 21.5  # the old figure is still shown, with its date


def test_a_reading_dated_in_the_future_is_not_counted(setup: RiskSetup) -> None:
    ahead = reading("vix_level", "volatility", 2, as_of=NOW + timedelta(days=10))
    row = rows_of(build_indicator_table(setup, [ahead], NOW), "Volatility")["VIX level"]
    assert row.word == OUT_OF_DATE
    assert "dated in the future" in row.note


def test_only_the_newest_reading_of_an_indicator_is_shown(setup: RiskSetup) -> None:
    older = reading("vix_level", "volatility", 2, as_of=NOW - timedelta(days=2), value=40.0)
    newer = reading("vix_level", "volatility", 0, as_of=NOW - timedelta(hours=1), value=15.0)
    row = rows_of(build_indicator_table(setup, [newer, older], NOW), "Volatility")["VIX level"]
    assert (row.word, row.value) == ("Calm", 15.0)


def test_a_reading_of_an_indicator_the_score_does_not_expect_is_left_out(
    setup: RiskSetup,
) -> None:
    stray = reading("not_an_indicator", "volatility")
    table = build_indicator_table(setup, [stray], NOW)
    assert all(r.word == NO_DATA for g in table.groups for r in g.rows)


def test_the_stale_limit_follows_the_group(setup: RiskSetup) -> None:
    risk = replace(
        setup.risk, stale_after_days_by_group={**setup.risk.stale_after_days_by_group, "credit": 9}
    )
    table = build_indicator_table(replace(setup, risk=risk), [reading("hy_spread", "credit")], NOW)
    assert rows_of(table, "Credit markets")["High-yield bond spread"].max_age == timedelta(days=9)


def test_a_switched_off_group_is_listed_as_not_counted(setup: RiskSetup) -> None:
    weights = {
        **setup.risk.weights,
        "volatility": 0.0,
        "credit": setup.risk.weights["credit"] + (setup.risk.weights["volatility"]),
    }
    table = build_indicator_table(
        replace(setup, risk=replace(setup.risk, weights=weights)), [], NOW
    )
    (volatility,) = [g for g in table.groups if g.title == "Volatility"]
    assert volatility.switched_off
    html = render_indicator_table(table, NOW, ZONE)
    assert "Switched off: not counted in the score." in html


def test_a_group_made_up_in_a_profile_gets_a_readable_title() -> None:
    assert group_title("my_own_group") == "My own group"
    assert group_title("credit") == "Credit markets"


def test_the_counts_say_how_many_indicators_count(setup: RiskSetup) -> None:
    got = [reading("vix_level", "volatility"), reading("vix_vs_vix3m", "volatility", 1)]
    table = build_indicator_table(setup, got, NOW)
    html = render_indicator_table(table, NOW, ZONE)
    assert "2 of 2 indicators count in the score." in html
    assert "0 of 2 indicators count in the score." in html  # options has no data


def test_the_panel_draws_word_value_source_link_and_as_of(setup: RiskSetup) -> None:
    got = reading("vix_level", "volatility", 1, value=1234.6, previous=-0.25)
    html = render_indicator_table(build_indicator_table(setup, [got], NOW), NOW, ZONE)
    assert '<span class="badge ind-watch">Watch</span>' in html
    assert '<td class="num">1,235</td>' in html
    assert '<td class="num">−0.25</td>' in html
    assert '<a href="https://example.com/data" rel="noopener noreferrer">Example source</a>' in html
    assert "as of 10:00" in html  # 09:00 UTC is 10:00 in Warsaw
    assert '<span class="badge ind-no-data">No data</span>' in html
    assert "<script" not in html


def test_an_old_reading_is_marked_stale_in_its_as_of_label(setup: RiskSetup) -> None:
    old = reading("vix_level", "volatility", as_of=NOW - timedelta(days=30))
    html = render_indicator_table(build_indicator_table(setup, [old], NOW), NOW, ZONE)
    assert "(stale)" in html
    assert '<span class="badge ind-out-of-date">Out of date</span>' in html


def test_text_from_a_reading_cannot_inject_markup(setup: RiskSetup) -> None:
    evil = reading("vix_level", "volatility", note="<script>alert(1)</script>")
    html = render_indicator_table(build_indicator_table(setup, [evil], NOW), NOW, ZONE)
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_a_source_that_is_not_a_web_address_is_named_but_not_linked() -> None:
    row = IndicatorRow("Gauge", "Calm", source_name="Example", source_url="javascript:alert(1)")
    html = render_indicator_table(
        IndicatorTable((IndicatorGroup("Volatility", 10.0, (row,)),)), NOW, ZONE
    )
    assert "javascript:" not in html
    assert "<td>Example</td>" in html


def test_a_profile_label_is_escaped() -> None:
    table = IndicatorTable(
        (IndicatorGroup("Volatility", 10.0, (IndicatorRow("<b>x</b>", NO_DATA),)),)
    )
    html = render_indicator_table(table, NOW, ZONE)
    assert "<b>x</b>" not in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html


def test_nothing_set_up_is_said_in_words() -> None:
    assert "No indicators are set up." in render_indicator_table(IndicatorTable(()), NOW, ZONE)
