from dataclasses import replace
from decimal import Decimal

import pytest

from bearproof.risk.concentration import kind_for_tags
from bearproof.risk.labels import RiskLabel, RiskLevel, label_holding
from bearproof.settings import LabelSettings, load_settings

SETTINGS = load_settings(None)
THEMES = SETTINGS.themes
LABELS = SETTINGS.labels


def label(
    tags: tuple[str, ...],
    beta: str | None,
    share: str | None = "5",
    *,
    labels: LabelSettings = LABELS,
) -> RiskLabel:
    return label_holding(
        kind_for_tags(tags, THEMES),
        tags,
        None if beta is None else Decimal(beta),
        None if share is None else Decimal(share),
        THEMES,
        labels,
    )


@pytest.mark.parametrize(
    ("beta", "expected"),
    [("1.51", RiskLevel.HIGH), ("1.50", RiskLevel.MEDIUM), ("2.00", RiskLevel.HIGH)],
)
def test_beta_above_the_high_level_is_high_and_the_level_itself_is_not(
    beta: str, expected: RiskLevel
) -> None:
    assert label(("semiconductors",), beta).level is expected


def test_high_beta_reason_says_how_much_more_it_moves() -> None:
    result = label(("semiconductors",), "2.04")
    assert result.reason == "Moves about 2.0 times as much as the market"


def test_crypto_linked_is_high_whatever_the_beta() -> None:
    for beta in (None, "0.40", "1.20"):
        result = label(("crypto-linked",), beta)
        assert result.level is RiskLevel.HIGH
        assert "crypto-linked" in result.reason


def test_speculative_tag_beats_a_broad_tag() -> None:
    assert label(("broad index", "crypto-linked"), "1.0").level is RiskLevel.HIGH


@pytest.mark.parametrize(
    ("share", "expected"), [("15", RiskLevel.MEDIUM), ("15.1", RiskLevel.HIGH)]
)
def test_more_than_the_share_limit_is_high(share: str, expected: RiskLevel) -> None:
    result = label(("semiconductors",), "0.90", share)
    assert result.level is expected
    if expected is RiskLevel.HIGH:
        assert "15.1% of your portfolio" in result.reason


def test_an_unknown_share_leaves_the_size_rule_out() -> None:
    assert label(("semiconductors",), "0.90", None).level is RiskLevel.MEDIUM


def test_a_broad_fund_is_not_high_for_size_alone_by_default() -> None:
    assert label(("broad index",), "1.00", "60").level is RiskLevel.LOWER


def test_the_size_rule_can_be_applied_to_broad_funds_too() -> None:
    strict = replace(LABELS, broad_funds_exempt_from_size=False)
    assert label(("broad index",), "1.00", "60", labels=strict).level is RiskLevel.HIGH


def test_every_high_reason_is_listed_with_the_beta_one_first() -> None:
    result = label(("crypto-linked",), "2.50", "30")
    assert result.level is RiskLevel.HIGH
    assert len(result.reasons) == 3
    assert result.reasons[0].startswith("Moves about 2.5 times")
    assert result.reason.count("; ") == 2


@pytest.mark.parametrize(
    ("beta", "expected"),
    [("0.60", RiskLevel.LOWER), ("1.00", RiskLevel.LOWER), ("1.10", RiskLevel.LOWER)]
    + [("1.11", RiskLevel.MEDIUM), ("1.50", RiskLevel.MEDIUM)],
)
def test_a_broad_fund_is_lower_only_with_a_beta_near_one_or_below(
    beta: str, expected: RiskLevel
) -> None:
    assert label(("broad index",), beta).level is expected


def test_a_broad_fund_without_a_beta_is_never_rated_lower() -> None:
    result = label(("country fund",), None)
    assert result.level is RiskLevel.MEDIUM
    assert "not known yet" in result.reason


def test_a_broad_fund_that_moves_more_than_the_market_says_so() -> None:
    result = label(("broad index",), "1.30")
    assert result.level is RiskLevel.MEDIUM
    assert "about 1.3 times as much as the market" in result.reason


def test_a_broad_fund_that_moves_far_more_than_the_market_is_high() -> None:
    assert label(("broad index",), "1.80").level is RiskLevel.HIGH


def test_a_single_sector_is_medium_and_names_the_tags() -> None:
    result = label(("semiconductors", "growth"), "0.80")
    assert result.level is RiskLevel.MEDIUM
    assert "semiconductors, growth" in result.reason


def test_medium_beta_and_sector_are_both_given_as_reasons() -> None:
    result = label(("defence",), "1.20")
    assert result.level is RiskLevel.MEDIUM
    assert result.reasons[0] == "Moves about 1.2 times as much as the market"
    assert "defence" in result.reasons[1]


def test_no_tags_is_medium_and_says_the_kind_is_assumed() -> None:
    result = label((), None)
    assert result.level is RiskLevel.MEDIUM
    assert "no theme tags" in result.reason.lower()


def test_a_missing_beta_never_lowers_the_label() -> None:
    assert label(("semiconductors",), None).level is RiskLevel.MEDIUM
    assert label((), None).level is RiskLevel.MEDIUM


def test_levels_follow_the_settings() -> None:
    loose = replace(LABELS, high_beta_above=2.0)
    assert label(("semiconductors",), "1.80", labels=loose).level is RiskLevel.MEDIUM
    tight = replace(LABELS, high_beta_above=1.2)
    assert label(("semiconductors",), "1.30", labels=tight).level is RiskLevel.HIGH


def test_a_negative_beta_is_not_high() -> None:
    assert label(("gold",), "-0.30").level is RiskLevel.MEDIUM
