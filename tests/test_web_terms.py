from __future__ import annotations

from bearproof import glossary
from bearproof.web.terms import mark_terms, term_html


def test_plain_text_is_only_escaped() -> None:
    assert mark_terms("Fish & <chips>") == "Fish &amp; &lt;chips&gt;"


def test_term_gets_its_definition() -> None:
    html = mark_terms("The yield rose.")
    assert 'class="term"' in html
    assert glossary.define("yield") in html
    assert html.startswith("The ")
    assert html.endswith(" rose.")


def test_matching_ignores_case_and_allows_a_plural() -> None:
    assert 'tabindex="0">spreads<span' in mark_terms("Credit spreads widened")
    assert 'tabindex="0">VIX<span' in mark_terms("The VIX is high")


def test_aliases_and_multi_word_terms() -> None:
    assert 'tabindex="0">put call ratio<span' in mark_terms("The put call ratio fell")
    assert 'tabindex="0">Limit price<span' in mark_terms("Limit price is set")
    assert glossary.define("limit price") in mark_terms("The limit is set")


def test_only_the_first_use_in_a_text_is_marked() -> None:
    assert mark_terms("beta and beta again").count('class="term"') == 1


def test_words_that_only_contain_a_term_are_left_alone() -> None:
    assert 'class="term"' not in mark_terms("Triggered by yielding, stopwatch, hedgehog")


def test_definition_text_is_escaped() -> None:
    assert "<script>" not in term_html("<script>", "beta")
    assert "&lt;script&gt;" in term_html("<script>", "beta")


def test_text_around_a_term_stays_escaped() -> None:
    html = mark_terms("<b>beta</b> & more")
    assert html.startswith("&lt;b&gt;")
    assert html.endswith("&lt;/b&gt; &amp; more")
