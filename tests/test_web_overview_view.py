"""The drawn main view: what is shown, what is flagged, and that nothing is injected."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from bearproof.db import Holding
from bearproof.risk.concentration import theme_concentration
from bearproof.settings import load_settings
from bearproof.valuation import HoldingValue
from bearproof.web import overview, overview_view, sample
from bearproof.web.concentration_panel import render_concentration
from bearproof.web.indicator_table import IndicatorGroup, IndicatorRow, IndicatorTable
from bearproof.web.overview import BriefingView, Source

NOW = datetime(2026, 3, 3, 14, 0, tzinfo=UTC)
ZONE = "Europe/Warsaw"


def render(data: overview.OverviewData | None = None) -> str:
    return overview_view.render_overview(data or sample.sample_overview(NOW), NOW, ZONE)


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def test_sections_come_in_the_order_of_the_spec() -> None:
    html = render()
    order = ["h-risk", "h-todo", "h-holdings", "h-dates", "h-signals", "h-brief", "h-details"]
    positions = [html.index(f'id="{name}"') for name in order]
    assert positions == sorted(positions)


def test_sample_data_is_labelled_and_live_data_is_not() -> None:
    assert "Sample data." in render()
    live = replace(sample.sample_overview(NOW), is_sample=False)
    assert "Sample data." not in render(live)


def test_banner_shows_score_band_and_change_in_words() -> None:
    text = text_of(render())
    assert "62 Elevated" in text
    assert "up 2 since yesterday" in text
    assert "34 of 39 indicators available" in text
    data = sample.sample_overview(NOW)
    down = replace(data, banner=replace(data.banner, change=-3))
    flat = replace(data, banner=replace(data.banner, change=0))
    assert "down 3 since yesterday" in text_of(render(down))
    assert "no change since yesterday" in text_of(render(flat))


def test_every_number_group_carries_an_as_of_label() -> None:
    html = render()
    assert html.count('class="asof') >= 1 + 4 + 5 + 1  # banner, holdings, tiles, briefing
    assert "as of 14:48" in html  # twelve minutes before "now" (14:00 UTC = 15:00 Warsaw)


def test_stale_price_is_marked_with_a_word_not_only_style() -> None:
    html = render()
    stale = re.findall(r'<span class="asof stale">([^<]+)</span>', html)
    assert len(stale) == 1
    assert stale[0].endswith("(stale)")


def test_holdings_table_has_the_columns_of_the_spec() -> None:
    html = render()
    head = text_of(html[html.index("<thead>") : html.index("</thead>")])
    for column in [
        "Holding",
        "Value (PLN)",
        "Share",
        "Today",
        "Risk",
        "Suggested",
        "Distance",
        "Stop set?",
    ]:
        assert column in head
    # Largest holding first.
    assert html.index("<strong>ABC</strong>") < html.index("<strong>DEF</strong>")


def test_known_stop_example_is_drawn_as_trigger_and_limit() -> None:
    text = text_of(render())
    assert "Trigger 39.30, Limit 37.34" in text
    assert "3.1% below price" in text


def test_stop_market_order_and_missing_suggestion() -> None:
    data = sample.sample_overview(NOW)
    rows = (
        replace(data.holdings[0], stop_limit=None),
        replace(data.holdings[1], stop_trigger=None, stop_limit=None),
    )
    text = text_of(render(replace(data, holdings=rows)))
    assert "Trigger 112.90, no limit" in text
    assert "No suggestion yet" in text


def test_a_missing_suggestion_gives_its_reason_in_plain_words_and_escaped() -> None:
    data = sample.sample_overview(NOW)
    note = "The stored price is out of date <check it>."
    row = replace(data.holdings[0], stop_trigger=None, stop_limit=None, stop_note=note)
    html = render(replace(data, holdings=(row,)))
    assert "The stored price is out of date &lt;check it&gt;." in html
    assert "<check it>" not in html


def test_stop_prices_use_the_number_of_decimals_of_the_suggestion() -> None:
    data = sample.sample_overview(NOW)
    row = replace(
        data.holdings[0],
        price=Decimal("0.5"),
        stop_trigger=Decimal("0.4900"),
        stop_limit=Decimal("0.4557"),
        stop_decimals=4,
    )
    text = text_of(render(replace(data, holdings=(row,))))
    assert "Trigger 0.4900, Limit 0.4557" in text


def test_changes_use_a_real_minus_and_a_plus() -> None:
    text = text_of(render())
    assert "−1.8%" in text
    assert "+0.6%" in text


def test_risk_label_is_a_word_next_to_the_reason() -> None:
    html = render()
    assert re.search(r'<span class="badge risk-high">High</span> Moves about twice', html)
    assert "Thin trading: check the price in your broker before acting" in html
    assert "Price entered by hand" in html


def test_a_risk_reason_is_plain_text_so_ordinary_words_are_not_taken_for_terms() -> None:
    html = render()
    assert "Spread across hundreds of companies" in html


def test_jargon_in_the_page_has_a_definition() -> None:
    html = render()
    for term in ["volatility", "breadth", "stop"]:
        assert re.search(rf'class="term" tabindex="0">[^<]*{term}', html, re.I), term


def test_never_more_than_seven_holdings_and_the_rest_are_counted() -> None:
    data = sample.sample_overview(NOW)
    many = tuple(
        replace(data.holdings[0], ticker=f"T{i:02d}", value=Decimal(1000 + i)) for i in range(10)
    )
    html = render(replace(data, holdings=many))
    assert html.count("<tbody><tr>") == 1
    assert html.count('<th scope="row">') == overview.MAX_LIST_ITEMS
    assert "3 more holdings are not shown here." in html
    assert "<strong>T09</strong>" in html and "<strong>T02</strong>" not in html


def test_empty_states_are_plain_sentences() -> None:
    data = sample.sample_overview(NOW)
    empty = replace(data, holdings=(), actions=(), key_dates=(), briefing=None)
    text = text_of(render(empty))
    assert "No holdings yet." in text
    assert "Nothing needs doing today." in text
    assert "No briefing yet." in text
    assert "Next key dates" not in text


def test_only_three_key_dates_and_three_actions_in_date_order() -> None:
    data = sample.sample_overview(NOW)
    extra = tuple(
        overview.KeyDate((NOW + timedelta(days=d)).date(), f"Item {d}", "Why.")
        for d in (9, 2, 5, 1)
    )
    html = render(replace(data, key_dates=extra, actions=("a", "b", "c", "d")))
    assert html.count("<li><strong>") == 3
    assert html.index("Item 1") < html.index("Item 2") < html.index("Item 5")
    assert "Item 9" not in html
    assert "<li>d</li>" not in html


def test_each_signal_tile_shows_a_word() -> None:
    html = render()
    tiles = re.findall(
        r'<li class="tile level-([a-z-]+)">.*?<p class="word">.*?</span>([^<]+)</p>', html
    )
    assert len(tiles) == 6
    for level, word in tiles:
        assert level == word.lower().replace(" ", "-")


def test_congress_is_off_without_a_notice_and_on_with_one() -> None:
    off = text_of(render())
    assert "Switched off" in off
    assert overview_view.CONGRESS_NOTICE not in off
    on = text_of(render(sample.sample_overview(NOW, congress_enabled=True)))
    assert overview_view.CONGRESS_NOTICE in on
    assert "Congress trades" in on and "Congress trades" not in off


def test_details_panels_start_collapsed() -> None:
    html = render()
    assert html.count("<details") == 5
    assert "<details open" not in html and '<details id="history" open' not in html


def test_briefing_links_every_source_and_refuses_unsafe_addresses() -> None:
    data = sample.sample_overview(NOW)
    assert data.briefing is not None
    sources = (
        Source("Good", "https://example.com/a?x=1&y=2"),
        Source("Script", "javascript:alert(1)"),
        Source("Quote", 'https://example.com/"onmouseover="x'),
    )
    html = render(replace(data, briefing=replace(data.briefing, sources=sources)))
    assert 'href="https://example.com/a?x=1&amp;y=2"' in html
    assert "javascript:" not in html.replace("<li>Script</li>", "")
    assert "<li>Script</li>" in html
    assert 'onmouseover="x' not in html
    assert "&quot;onmouseover=&quot;x" in html


def test_briefing_shows_when_it_was_written() -> None:
    data = sample.sample_overview(NOW)
    assert data.briefing is not None
    old = BriefingView(NOW - timedelta(days=2), timedelta(hours=12), ("Old.",), ())
    assert "(stale)" in text_of(render(replace(data, briefing=old)))
    assert "(stale)" not in text_of(render()).split("Latest briefing")[1]


def test_text_from_data_is_escaped() -> None:
    data = sample.sample_overview(NOW)
    evil = "<img src=x onerror=alert(1)>"
    row = replace(data.holdings[0], name=evil, risk_reason=evil, ticker=evil, exchange=evil)
    banner = replace(data.banner, reason=evil)
    tile = replace(data.tiles[0], name=evil, line=evil)
    html = render(
        replace(
            data,
            holdings=(row,),
            banner=banner,
            tiles=(tile,),
            actions=(evil,),
            base_currency=evil,
            key_dates=(overview.KeyDate(NOW.date(), evil, evil),),
        )
    )
    assert "<img" not in html


def test_disclaimer_is_on_the_page() -> None:
    assert "not financial, investment or tax advice" in render()


def test_no_script_or_outside_resources_in_the_page() -> None:
    html = render()
    assert "<script" not in html and "<link" not in html and "<img" not in html
    assert "style=" not in html  # the content policy allows no inline styles


def test_a_missing_score_says_so_and_gives_the_reason() -> None:
    data = sample.sample_overview(NOW)
    text = text_of(render(replace(data, banner=None, no_score_reason="Too little data yet.")))
    assert "No score yet" in text
    assert "Too little data yet." in text
    assert "indicators available" not in text


def test_a_change_is_measured_from_the_day_named_when_it_is_not_yesterday() -> None:
    data = sample.sample_overview(NOW)
    day = date(2026, 3, 3)
    same = replace(data.banner, day=day, change_since=day - timedelta(days=1))
    older = replace(data.banner, day=day, change_since=date(2026, 2, 27))
    first = replace(data.banner, change=None)
    assert "up 2 since yesterday" in text_of(render(replace(data, banner=same)))
    assert "up 2 since Fri 27 Feb" in text_of(render(replace(data, banner=older)))
    assert "no earlier score to compare with" in text_of(render(replace(data, banner=first)))


def test_unknown_values_are_shown_as_unknown_not_as_zero_or_no() -> None:
    data = sample.sample_overview(NOW)
    row = replace(data.holdings[0], day_change_percent=None, risk_label=None, stop_is_set=None)
    html = render(replace(data, holdings=(row,)))
    text = text_of(html)
    assert "Not rated yet" in text and "Not tracked yet" in text
    assert "0.0%" not in text


def test_holdings_that_could_not_be_valued_are_listed_with_the_reason() -> None:
    data = sample.sample_overview(NOW)
    note = "No recent price for XYZ, so it is not valued."
    text = text_of(render(replace(data, unvalued=(note,))))
    assert "not in the table or the total" in text
    assert note in text
    only = text_of(render(replace(data, holdings=(), unvalued=(note,))))
    assert note in only and "No holdings yet." not in only


def test_exchange_rates_carry_their_own_as_of_label() -> None:
    data = sample.sample_overview(NOW)
    old = NOW - timedelta(days=9)
    text = text_of(render(replace(data, rates_as_of=old, rates_max_age=timedelta(days=5))))
    assert "Exchange rates as of 22 Feb, 15:00 (stale)" in text
    assert "Exchange rates" not in text_of(render(data))


def test_the_indicators_panel_is_a_placeholder_for_sample_data_and_a_table_for_live_data() -> None:
    html = render()
    assert "<summary>All indicators</summary>" in html
    assert "Nothing to show yet" in html.split("<summary>All indicators</summary>")[1][:300]
    table = IndicatorTable(
        (IndicatorGroup("Volatility", 10.0, (IndicatorRow("Made-up gauge", "No data"),)),)
    )
    live = replace(sample.sample_overview(NOW), indicators=table)
    drawn = render(live)
    assert "<h4>Volatility</h4>" in drawn
    assert "Made-up gauge" in drawn


def test_the_indicators_panel_comes_first_in_details_and_is_collapsed() -> None:
    html = render()
    details = html[html.index('id="h-details"') :]
    assert details.index("All indicators") < details.index("Risk score history")
    assert "<details><summary>All indicators</summary>" in details


# --- concentration by theme --------------------------------------------------------------


def concentration_html(*pairs: tuple[int, str, str, tuple[str, ...]]) -> str:
    holdings = [
        HoldingValue(
            Holding(ticker, "NYSE", "USD", Decimal(1), id=i), None, value_base=Decimal(value)
        )
        for i, ticker, value, _ in pairs
    ]
    tags = {i: tags for i, _, _, tags in pairs}
    result = theme_concentration(holdings, tags, load_settings(None).themes)
    return render_concentration(result, "PLN")


def test_the_panel_has_a_table_and_a_warning_in_words() -> None:
    html = concentration_html(
        (1, "ABC", "600", ("semiconductors", "ai")),
        (2, "DEF", "300", ("broad index",)),
        (3, "GHI", "100", ()),
    )
    text = text_of(html)
    assert "Semiconductors makes up 60% of your portfolio (ABC)" in text
    assert "Large share of your portfolio" in text
    assert "Without a tag: GHI (10.0% of the value)" in text
    assert "can add up to more than 100%" in text  # ABC carries two tags
    assert 'scope="row">semiconductors<' in html and "60.0%" in html


def test_a_tag_is_escaped_in_the_panel() -> None:
    html = concentration_html((1, "ABC", "100", ("a<b",)))
    assert "a&lt;b" in html and "a<b" not in html


def test_the_panel_explains_each_empty_case() -> None:
    assert "Nothing to show yet" in render_concentration(None, "PLN")
    assert "No holding could be valued" in concentration_html()
    assert "None of your holdings has a theme tag" in concentration_html((1, "ABC", "100", ()))


def test_the_overview_has_a_concentration_panel_that_starts_collapsed() -> None:
    html = render()
    assert "<summary>Concentration by theme</summary>" in html


def test_a_recorded_stop_is_written_with_its_prices_and_date() -> None:
    data = sample.sample_overview(NOW)
    row = replace(
        data.holdings[0],
        price=Decimal("40.55"),
        stop_is_set=True,
        set_trigger=Decimal("39.3"),
        set_limit=Decimal("37.34"),
        set_on=date(2026, 12, 20),
    )
    text = text_of(render(replace(data, holdings=(row,))))
    assert "Yes: trigger 39.30, limit 37.34 (set 20 Dec 2026)" in text
    assert "at or below this trigger" not in text


def test_a_stop_market_order_and_a_price_below_the_trigger_are_written_plainly() -> None:
    data = sample.sample_overview(NOW)
    row = replace(
        data.holdings[0],
        price=Decimal("38"),
        stop_is_set=True,
        set_trigger=Decimal("39.30"),
        set_limit=None,
        set_on=None,
    )
    text = text_of(render(replace(data, holdings=(row,))))
    assert "Yes: trigger 39.30, no limit" in text
    assert "The price is at or below this trigger. Check the order in your broker." in text


def test_a_kept_stop_says_so_and_no_stop_reads_no() -> None:
    data = sample.sample_overview(NOW)
    kept = replace(data.holdings[0], stop_kept=True)
    assert "Your stop is higher than the new suggestion, so keep it." in text_of(
        render(replace(data, holdings=(kept,)))
    )
    none = replace(data.holdings[0], stop_is_set=False)
    assert "Not tracked yet" not in text_of(render(replace(data, holdings=(none,))))
