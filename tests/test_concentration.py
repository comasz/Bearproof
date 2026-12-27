from decimal import Decimal
from pathlib import Path

import pytest

from bearproof.db import Holding
from bearproof.risk.concentration import kind_for_tags, theme_concentration
from bearproof.risk.stops import StopKind
from bearproof.settings import SettingsError, ThemeSettings, load_settings
from bearproof.valuation import HoldingValue

THEMES = load_settings(None).themes


def item(holding_id: int, ticker: str, value: str | None) -> HoldingValue:
    holding = Holding(ticker=ticker, exchange="NYSE", currency="USD", id=holding_id)
    return HoldingValue(
        holding=holding,
        price=None,
        value_base=None if value is None else Decimal(value),
        problem="no price" if value is None else None,
    )


def test_untagged_holding_has_no_kind() -> None:
    assert kind_for_tags((), THEMES) is None


@pytest.mark.parametrize(
    ("tags", "kind"),
    [
        (("broad index",), StopKind.BROAD),
        (("country fund", "europe"), StopKind.BROAD),
        (("semiconductors",), StopKind.SECTOR),
        (("defence", "energy"), StopKind.SECTOR),
        (("crypto-linked",), StopKind.SPECULATIVE),
        # Tags that disagree: the widest buffer wins.
        (("broad index", "crypto-linked"), StopKind.SPECULATIVE),
    ],
)
def test_kind_from_tags(tags: tuple[str, ...], kind: StopKind) -> None:
    assert kind_for_tags(tags, THEMES) is kind


def test_shares_of_the_valued_portfolio() -> None:
    result = theme_concentration(
        [item(1, "ABC", "500"), item(2, "DEF", "300"), item(3, "GHI", "200")],
        {1: ("semiconductors",), 2: ("semiconductors", "growth"), 3: ("broad index",)},
        THEMES,
    )
    assert result.total == Decimal(1000)
    by_theme = {s.theme: s for s in result.themes}
    assert by_theme["semiconductors"].share_percent == Decimal(80)
    assert by_theme["semiconductors"].tickers == ("ABC", "DEF")
    assert by_theme["growth"].share_percent == Decimal(30)
    assert [s.theme for s in result.themes] == ["semiconductors", "growth", "broad index"]
    assert result.untagged == ()
    assert result.overlaps


def test_only_a_non_broad_theme_over_the_line_is_pointed_out() -> None:
    result = theme_concentration(
        [item(1, "ABC", "500"), item(2, "DEF", "500")],
        {1: ("semiconductors",), 2: ("broad index",)},
        THEMES,
    )
    assert [s.theme for s in result.themes if s.concentrated] == ["semiconductors"]
    assert len(result.warnings) == 1
    assert "Semiconductors makes up 50%" in result.warnings[0]
    assert "ABC" in result.warnings[0]


def test_a_theme_just_under_the_line_is_not_pointed_out() -> None:
    result = theme_concentration(
        [item(1, "ABC", "399"), item(2, "DEF", "601")], {1: ("energy",), 2: ("defence",)}, THEMES
    )
    assert result.warnings == (
        "Defence makes up 60% of your portfolio (DEF). Holdings in one "
        "theme tend to fall together.",
    )
    at_line = theme_concentration(
        [item(1, "ABC", "400"), item(2, "DEF", "600")], {1: ("energy",)}, THEMES
    )
    assert at_line.themes[0].concentrated  # exactly 40% reaches the line


def test_unvalued_and_untagged_holdings() -> None:
    result = theme_concentration(
        [item(1, "ABC", "100"), item(2, "DEF", None), item(3, "GHI", "300")],
        {1: ("energy",), 2: ("energy",)},
        THEMES,
    )
    # DEF has no value: it neither adds to the total nor to the theme.
    assert result.total == Decimal(400)
    assert result.themes[0].tickers == ("ABC",)
    assert result.untagged == ("GHI",)
    assert result.untagged_share_percent == Decimal(75)


def test_empty_portfolio_has_no_shares_and_no_division() -> None:
    result = theme_concentration([], {}, THEMES)
    assert result.total == 0 and result.themes == () and result.untagged_share_percent == 0
    only_unvalued = theme_concentration([item(1, "ABC", None)], {1: ("energy",)}, THEMES)
    assert only_unvalued.themes == ()


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "settings.toml"
    path.write_text(text, "utf-8")
    return path


def test_theme_defaults_and_overrides(tmp_path: Path) -> None:
    assert THEMES.concentration_warn_percent == 40
    assert "crypto-linked" in THEMES.speculative_tags
    custom = load_settings(
        write(
            tmp_path, '[themes]\nbroad_tags = ["World  Index"]\nconcentration_warn_percent = 25\n'
        )
    ).themes
    assert custom.broad_tags == ("world index",)
    assert custom.concentration_warn_percent == 25
    assert isinstance(custom, ThemeSettings)


@pytest.mark.parametrize(
    "text",
    [
        "[themes]\nconcentration_warn_percent = 0\n",
        "[themes]\nconcentration_warn_percent = 101\n",
        "[themes]\nmax_tags_per_holding = 0\n",
        "[themes]\nmax_tags_per_holding = 21\n",
        '[themes]\nbroad_tags = "broad index"\n',
        "[themes]\nbroad_tags = [1]\n",
        '[themes]\nbroad_tags = ["a/b"]\n',
        '[themes]\nbroad_tags = ["Crypto Linked"]\nspeculative_tags = ["crypto linked"]\n',
    ],
)
def test_bad_theme_settings_are_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(SettingsError):
        load_settings(write(tmp_path, text))
