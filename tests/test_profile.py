from dataclasses import replace
from pathlib import Path

import pytest

from bearproof.risk.catalogue import DEFAULT_INDICATORS
from bearproof.risk.profile import (
    PROFILE_FILE_ENV,
    ProfileError,
    apply_profile,
    load_profile,
    parse_profile,
)
from bearproof.risk.scoring import Threshold
from bearproof.settings import RiskSettings, load_settings

VIX = Threshold("higher_is_worse", 20.0, 30.0)


def base_risk(**changes: object) -> RiskSettings:
    risk = load_settings().risk
    return replace(risk, thresholds={"vix_level": VIX}, **changes)  # type: ignore[arg-type]


def test_no_profile_gives_the_built_in_set() -> None:
    setup = apply_profile(base_risk())
    assert set(setup.indicators) == set(DEFAULT_INDICATORS)
    assert setup.expected["vix_level"] == "volatility"
    assert setup.risk.thresholds == {"vix_level": VIX}


def test_a_misspelt_threshold_name_is_refused_with_a_suggestion() -> None:
    risk = replace(base_risk(), thresholds={"vix_levl": VIX})
    with pytest.raises(ProfileError, match="vix_levl.*Did you mean 'vix_level'"):
        apply_profile(risk)


def test_a_profile_adds_an_indicator_with_its_levels() -> None:
    profile = parse_profile(
        """
        [indicators.my_gauge]
        group = "volatility"
        label = "My own gauge"
        [thresholds.my_gauge]
        direction = "lower_is_worse"
        watch = 5
        danger = 2
        """
    )
    setup = apply_profile(base_risk(), profile)
    assert setup.expected["my_gauge"] == "volatility"
    assert setup.indicators["my_gauge"].label == "My own gauge"
    assert setup.risk.thresholds["my_gauge"] == Threshold("lower_is_worse", 5.0, 2.0)
    assert setup.risk.thresholds["vix_level"] == VIX  # defaults kept where not overridden


def test_the_profile_wins_where_it_differs() -> None:
    profile = parse_profile(
        """
        [indicators.vix_level]
        group = "options"
        [thresholds.vix_level]
        direction = "higher_is_worse"
        watch = 18
        danger = 25
        [stale_after_days_by_group]
        options = 3
        """
    )
    setup = apply_profile(base_risk(), profile)
    assert setup.expected["vix_level"] == "options"
    assert setup.risk.thresholds["vix_level"].watch == 18.0
    assert setup.risk.stale_after_days_by_group["options"] == 3
    assert setup.indicators["vix_level"].label == "Vix level"


def test_built_in_indicators_can_be_removed_and_leftover_levels_are_dropped() -> None:
    profile = parse_profile('remove_indicators = ["vix_level", "us_dollar"]')
    setup = apply_profile(base_risk(), profile)
    assert "vix_level" not in setup.indicators
    assert "us_dollar" not in setup.indicators
    assert "vix_level" not in setup.risk.thresholds


def test_removing_an_unknown_indicator_is_refused() -> None:
    with pytest.raises(ProfileError, match="'vix_levl' cannot be removed.*vix_level"):
        apply_profile(base_risk(), parse_profile('remove_indicators = ["vix_levl"]'))


def test_removed_and_defined_or_given_levels_is_a_contradiction() -> None:
    with pytest.raises(ProfileError, match="both removed and defined"):
        parse_profile('remove_indicators = ["a"]\n[indicators.a]\ngroup = "credit"\n')
    with pytest.raises(ProfileError, match="removed but also has levels"):
        parse_profile(
            'remove_indicators = ["a"]\n'
            '[thresholds.a]\ndirection = "higher_is_worse"\nwatch = 1\ndanger = 2\n'
        )


def test_weights_are_merged_and_must_still_add_up_to_100() -> None:
    profile = parse_profile("[weights]\nvolatility = 14\ncredit = 8\n")
    setup = apply_profile(base_risk(), profile)
    assert setup.risk.weights["volatility"] == 14.0
    assert setup.risk.weights["credit"] == 8.0
    assert sum(setup.risk.weights.values()) == pytest.approx(100.0)

    with pytest.raises(ProfileError, match="add up to 100, but they add up to 104.*profile"):
        apply_profile(base_risk(), parse_profile("[weights]\nvolatility = 14\n"))


def test_a_new_group_needs_a_weight_that_keeps_the_total() -> None:
    profile = parse_profile(
        """
        [indicators.my_gauge]
        group = "private_group"
        [weights]
        private_group = 5
        credit = 7
        """
    )
    setup = apply_profile(base_risk(), profile)
    assert setup.risk.weights["private_group"] == 5.0
    assert setup.expected["my_gauge"] == "private_group"


def test_an_indicator_in_a_group_without_a_weight_is_refused() -> None:
    profile = parse_profile('[indicators.my_gauge]\ngroup = "nowhere"\n')
    with pytest.raises(ProfileError, match="my_gauge.*'nowhere'.*no weight"):
        apply_profile(base_risk(), profile)


def test_a_stale_limit_for_an_unknown_group_is_refused() -> None:
    profile = parse_profile("[stale_after_days_by_group]\ncredt = 3\n")
    with pytest.raises(ProfileError, match="'credt'.*Did you mean 'credit'"):
        apply_profile(base_risk(), profile)


def test_levels_for_an_unknown_indicator_in_a_profile_are_refused() -> None:
    profile = parse_profile(
        '[thresholds.mystery]\ndirection = "higher_is_worse"\nwatch = 1\ndanger = 2\n'
    )
    with pytest.raises(ProfileError, match="'mystery'.*no indicator with that name"):
        apply_profile(base_risk(), profile)


def test_indicators_without_levels_are_listed_for_active_groups_only() -> None:
    risk = base_risk()
    # Switch Congress off and give its 4 points to volatility, so the total stays 100.
    weights = {**risk.weights, "congress": 0.0, "volatility": risk.weights["volatility"] + 4}
    risk = replace(risk, weights=weights)
    setup = apply_profile(risk)
    missing = setup.without_levels()
    assert "vix_level" not in missing
    assert "vix_vs_vix3m" in missing
    assert "congress_net_buying" not in missing  # its group is switched off
    assert missing == sorted(missing)


def test_the_setup_feeds_compute_score() -> None:
    from datetime import UTC, datetime

    from bearproof.risk.readings import IndicatorReading
    from bearproof.risk.weighting import compute_score

    now = datetime(2026, 12, 16, 12, tzinfo=UTC)
    setup = apply_profile(base_risk())
    reading = IndicatorReading(
        "vix_level", "volatility", 35.0, None, now, 2, "VIX is high.", "Test", "https://example.org"
    )
    result = compute_score(setup.expected, [reading], setup.risk, now)
    assert result.expected == len(DEFAULT_INDICATORS) - sum(
        1 for i in DEFAULT_INDICATORS.values() if setup.risk.weights[i.group] == 0
    )
    assert result.available == 1


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("this is = not [toml", "could not be read"),
        ("colour = 1", "Unknown part 'colour'"),
        ('remove_indicators = "vix_level"', "must be a list"),
        ("remove_indicators = [1]", "must be a list"),
        ("indicators = 3", "'indicators' must be a section"),
        ("[indicators]\nBad-Name = {group = 'credit'}", "lower-case"),
        ("[indicators]\nok = 3", "must be a section with a group"),
        ("[indicators.ok]\nlabel = 'x'", "needs a 'group'"),
        ("[indicators.ok]\ngroup = 'credit'\ncolour = 1", "Unknown setting"),
        ("[indicators.ok]\ngroup = 'Credit'", "group name"),
        ("[indicators.ok]\ngroup = 'credit'\nlabel = ''", "short piece of text"),
        ("[indicators.ok]\ngroup = 'credit'\nlabel = 5", "short piece of text"),
        ("[weights]\ncredit = 'lots'", "should be a number"),
        ("[weights]\ncredit = -1", "between 0 and 100"),
        ("[weights]\ncredit = nan", "between 0 and 100"),
        ("[weights]\ncredit = true", "should be a number"),
        ("[weights]\nBad = 1", "group name"),
        ("[stale_after_days_by_group]\ncredit = 0", "between 1 and 365"),
        ("[stale_after_days_by_group]\ncredit = 2.5", "whole number"),
        ("[thresholds.vix_level]\ndirection = 'higher_is_worse'\nwatch = 30\ndanger = 20", "below"),
        ("[thresholds.vix_level]\nwatch = 1", "missing"),
    ],
)
def test_bad_profiles_are_refused_in_plain_words(text: str, message: str) -> None:
    with pytest.raises(ProfileError, match=message):
        parse_profile(text)


def test_loading_from_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PROFILE_FILE_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    assert load_profile() is None  # nothing named, nothing there: defaults

    file = tmp_path / "mine.private.toml"
    file.write_text('remove_indicators = ["us_dollar"]\n', "utf-8")
    profile = load_profile(file)
    assert profile is not None
    assert profile.remove_indicators == ("us_dollar",)
    assert "mine.private.toml" in profile.source
    assert str(tmp_path) not in profile.source  # messages show the file name, not the folder


def test_the_default_location_and_the_environment_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "profiles/private").mkdir(parents=True)
    (tmp_path / "profiles/private/profile.toml").write_text(
        'remove_indicators = ["us_dollar"]\n', "utf-8"
    )
    monkeypatch.delenv(PROFILE_FILE_ENV, raising=False)
    found = load_profile()
    assert found is not None and found.remove_indicators == ("us_dollar",)

    other = tmp_path / "other.private.toml"
    other.write_text('remove_indicators = ["gold_trend"]\n', "utf-8")
    monkeypatch.setenv(PROFILE_FILE_ENV, str(other))
    named = load_profile()
    assert named is not None and named.remove_indicators == ("gold_trend",)


def test_a_named_file_that_is_missing_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(PROFILE_FILE_ENV, raising=False)
    with pytest.raises(ProfileError, match="was not found"):
        load_profile(tmp_path / "missing.toml")
    monkeypatch.setenv(PROFILE_FILE_ENV, str(tmp_path / "missing.toml"))
    with pytest.raises(ProfileError, match="was not found"):
        load_profile()


def test_a_file_that_is_not_text_is_reported(tmp_path: Path) -> None:
    file = tmp_path / "broken.toml"
    file.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(ProfileError, match="could not be read"):
        load_profile(file)


def test_the_default_profile_locations_are_ignored_by_git() -> None:
    ignore = (Path(__file__).resolve().parent.parent / ".gitignore").read_text("utf-8")
    assert "profiles/private/" in ignore
    assert "*.private.toml" in ignore
