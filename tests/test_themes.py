import pytest

from bearproof.db import Holding, HoldingsRepository, connect, migrate
from bearproof.db.themes import ThemeStore
from bearproof.risk.themes import ThemeError, normalise_tag, normalise_tags, parse_tags


def test_tags_are_cleaned_to_one_form() -> None:
    assert normalise_tag("  Broad   Index ") == "broad index"
    assert normalise_tag("Crypto_Linked") == "crypto linked"
    assert normalise_tag("crypto-linked") == "crypto-linked"
    assert normalise_tag("Półprzewodniki") == "półprzewodniki"


@pytest.mark.parametrize("raw", ["", "   ", "x" * 41, "AI<script>", "a/b", "oil & gas"])
def test_unusable_tags_are_explained(raw: str) -> None:
    with pytest.raises(ThemeError):
        normalise_tag(raw)


def test_repeats_are_dropped_and_order_kept() -> None:
    assert normalise_tags(["Defence", "energy", "DEFENCE"], 5) == ("defence", "energy")


def test_too_many_tags_are_refused_after_repeats_are_removed() -> None:
    assert normalise_tags(["a", "A", "b"], 2) == ("a", "b")
    with pytest.raises(ThemeError, match="at most 2"):
        normalise_tags(["a", "b", "c"], 2)


def test_parse_accepts_commas_and_semicolons_and_blank() -> None:
    assert parse_tags("Defence; broad index, ,energy", 5) == ("defence", "broad index", "energy")
    assert parse_tags("   ", 5) == ()
    assert parse_tags("", 5) == ()


@pytest.fixture
def stores() -> tuple[HoldingsRepository, ThemeStore]:
    conn = connect("sqlite:///:memory:")
    migrate(conn)
    return HoldingsRepository(conn), ThemeStore(conn)


def add(repo: HoldingsRepository, ticker: str) -> int:
    saved = repo.add(Holding(ticker=ticker, exchange="NYSE", currency="USD"))
    assert saved.id is not None
    return saved.id


def test_tags_are_kept_in_order_and_replaced(stores: tuple[HoldingsRepository, ThemeStore]) -> None:
    repo, themes = stores
    abc, def_ = add(repo, "ABC"), add(repo, "DEF")
    assert themes.tags(abc) == ()
    assert themes.set_tags(abc, ["Semiconductors", "AI"], 5) == ("semiconductors", "ai")
    themes.set_tags(def_, ["energy"], 5)
    assert themes.tags(abc) == ("semiconductors", "ai")
    themes.set_tags(abc, ["defence"], 5)
    assert themes.tags(abc) == ("defence",)
    assert themes.all_tags() == {abc: ("defence",), def_: ("energy",)}
    themes.set_tags(abc, [], 5)
    assert themes.all_tags() == {def_: ("energy",)}


def test_a_bad_tag_leaves_the_old_tags(stores: tuple[HoldingsRepository, ThemeStore]) -> None:
    repo, themes = stores
    abc = add(repo, "ABC")
    themes.set_tags(abc, ["energy"], 5)
    with pytest.raises(ThemeError):
        themes.set_tags(abc, ["defence", "bad/tag"], 5)
    assert themes.tags(abc) == ("energy",)


def test_unknown_holding_is_refused(stores: tuple[HoldingsRepository, ThemeStore]) -> None:
    _, themes = stores
    with pytest.raises(LookupError):
        themes.set_tags(999, ["energy"], 5)


def test_deleting_a_holding_removes_its_tags(
    stores: tuple[HoldingsRepository, ThemeStore],
) -> None:
    repo, themes = stores
    abc = add(repo, "ABC")
    themes.set_tags(abc, ["energy"], 5)
    repo.delete(abc)
    assert themes.all_tags() == {}
