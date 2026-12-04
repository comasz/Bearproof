import pytest

from bearproof.tickers import (
    Listing,
    get_exchange,
    resolve_listing,
    search_listings,
    split_symbol,
)

CATALOGUE = [
    Listing("ABC", "Abc Motors Inc", "NASDAQ"),
    Listing("ABC", "Abc Motors CDR", "TSX"),
    Listing("ABCD", "Abcd Mining", "NYSE"),
    Listing("DEF", "Def Bank SA", "GPW"),
    Listing("GHI", "Motors Holding AG", "XETRA"),
]


def test_currency_comes_from_exchange() -> None:
    assert Listing("DEF", "Def Bank SA", "GPW").currency == "PLN"
    assert get_exchange(" tsx ").currency == "CAD"


def test_unknown_exchange_message_is_plain() -> None:
    with pytest.raises(ValueError, match="do not support the exchange"):
        get_exchange("MOON")


def test_split_symbol_suffix() -> None:
    assert split_symbol("abc.to") == ("ABC", "TSX")
    assert split_symbol("DEF.WA") == ("DEF", "GPW")
    assert split_symbol("BRK.B") == ("BRK.B", None)


def test_finnhub_symbol() -> None:
    assert Listing("ABC", "x", "TSX").finnhub_symbol == "ABC.TO"
    assert Listing("ABC", "x", "NASDAQ").finnhub_symbol == "ABC"


def test_search_ranks_exact_then_prefix_then_name() -> None:
    result = search_listings("abc", CATALOGUE)
    assert [(r.ticker, r.exchange) for r in result] == [
        ("ABC", "NASDAQ"),
        ("ABC", "TSX"),
        ("ABCD", "NYSE"),
    ]
    names = search_listings("motors", CATALOGUE)
    assert [r.exchange for r in names] == ["XETRA", "NASDAQ", "TSX"]


def test_search_with_suffix_limits_to_exchange() -> None:
    assert search_listings("ABC.TO", CATALOGUE) == [CATALOGUE[1]]


def test_search_empty_and_limit() -> None:
    assert search_listings("  ", CATALOGUE) == []
    assert len(search_listings("a", CATALOGUE, limit=2)) == 2


def test_label_shows_exchange_and_currency() -> None:
    assert CATALOGUE[1].label == "ABC - Abc Motors CDR (TSX, CAD)"


def test_resolve_listing() -> None:
    assert resolve_listing("DEF", CATALOGUE).exchange == "GPW"
    assert resolve_listing("abc.to", CATALOGUE).exchange == "TSX"
    with pytest.raises(ValueError, match="more than one exchange"):
        resolve_listing("ABC", CATALOGUE)
    with pytest.raises(ValueError, match="could not find"):
        resolve_listing("ZZZ", CATALOGUE)
