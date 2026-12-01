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
