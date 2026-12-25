import pytest

from bearproof import glossary


def test_lookup_is_case_and_space_insensitive() -> None:
    assert glossary.define("  Put/Call   Ratio ") == glossary.define("put/call ratio")


def test_aliases_resolve() -> None:
    assert glossary.canonical_term("Treasury bill") == "t-bill"
    assert glossary.canonical_term("13-F") == "13f"


def test_unknown_term_raises_readable_error() -> None:
    with pytest.raises(KeyError, match="not in the glossary"):
        glossary.define("flux capacitor")


def test_spec_terms_are_defined_briefly() -> None:
    for term in ["hedge", "yield", "T-bill", "put/call ratio", "spread", "13F", "beta"]:
        text = glossary.define(term)
        assert 20 < len(text) < 300
        assert text.endswith(".")


def test_terms_sorted() -> None:
    assert glossary.terms() == sorted(glossary.terms())


def test_every_alias_points_at_a_real_term() -> None:
    for alias, key in glossary.aliases().items():
        assert key in glossary.terms(), alias
        assert glossary.canonical_term(alias) == key


def test_dashboard_terms_are_defined() -> None:
    for term in [
        "stop",
        "trigger",
        "limit price",
        "volatility",
        "breadth",
        "VIX",
        "stop order",
        "thin trading",
        "thinly traded",
        "daily range",
        "average daily range",
    ]:
        text = glossary.define(term)
        assert 20 < len(text) < 300
        assert text.endswith(".")
