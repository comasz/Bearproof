"""Private indicator profiles.

The repository ships the default indicator set (``bearproof.risk.catalogue``). An owner can load
a profile of their own from a file that git ignores, so a personal or licensed methodology never
enters the public repo. Where the profile differs from the defaults, the profile wins.

A profile file is TOML with these optional parts::

    remove_indicators = ["us_dollar"]        # drop built-in indicators

    [indicators.my_gauge]                    # add an indicator, or move a built-in to a group
    group = "volatility"
    label = "My own gauge"                   # optional

    [thresholds.my_gauge]                    # same shape as [risk.thresholds.<name>]
    direction = "higher_is_worse"
    watch = 10
    danger = 20

    [weights]                                # changed or new groups; the total must stay 100
    volatility = 12

    [stale_after_days_by_group]
    volatility = 3

``apply_profile`` merges a profile (or none) into the risk settings and checks the result, so a
typo in a threshold name is reported instead of silently never scoring anything.
"""

from __future__ import annotations

import difflib
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from bearproof.risk.catalogue import DEFAULT_INDICATORS, IndicatorInfo
from bearproof.risk.readings import is_valid_id
from bearproof.risk.scoring import Threshold
from bearproof.settings import (
    ENV_PREFIX,
    RiskSettings,
    SettingsError,
    build_thresholds,
    build_weights,
    group_name,
    whole_number,
)

PROFILE_FILE_ENV = ENV_PREFIX + "PROFILE_FILE"
# Used when nothing else is named. The folder is ignored by git (see .gitignore).
DEFAULT_PROFILE_PATH = Path("profiles/private/profile.toml")
_KNOWN_KEYS = {
    "remove_indicators",
    "indicators",
    "thresholds",
    "weights",
    "stale_after_days_by_group",
}
_MAX_LABEL = 100


class ProfileError(ValueError):
    """Raised with a plain-language message when a profile or the indicator set cannot be used."""


@dataclass(frozen=True)
class Profile:
    # Where it was read from, for messages.
    source: str
    indicators: dict[str, IndicatorInfo]
    remove_indicators: tuple[str, ...]
    thresholds: dict[str, Threshold]
    # Changed or added group weights only. The total is checked once merged with the defaults.
    weights: dict[str, float]
    stale_after_days_by_group: dict[str, int]


@dataclass(frozen=True)
class RiskSetup:
    """Risk settings with any profile applied, and the indicators the score expects."""

    risk: RiskSettings
    indicators: dict[str, IndicatorInfo]

    @property
    def expected(self) -> dict[str, str]:
        """Indicator name to group, the form ``compute_score`` takes."""
        return {name: info.group for name, info in self.indicators.items()}

    def without_levels(self) -> list[str]:
        """Indicators in groups that are switched on but have no watch and danger levels."""
        return sorted(
            name
            for name, info in self.indicators.items()
            if name not in self.risk.thresholds and self.risk.weights.get(info.group, 0) > 0
        )


def _suggest(name: str, known: Mapping[str, object]) -> str:
    close = difflib.get_close_matches(name, list(known), n=1)
    return f" Did you mean '{close[0]}'?" if close else ""


def _label(name: str) -> str:
    return name.replace("_", " ").capitalize()


def _section(data: Mapping[str, Any], key: str, source: str) -> Mapping[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, Mapping):
        raise ProfileError(f"In {source}, '{key}' must be a section.")
    return value


def parse_profile(text: str, source: str = "your profile") -> Profile:
    """Read a profile from TOML text and check each part on its own."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"{source} could not be read: {exc}") from exc
    unknown = sorted(set(data) - _KNOWN_KEYS)
    if unknown:
        raise ProfileError(
            f"Unknown part '{unknown[0]}' in {source}. "
            f"The allowed parts are: {', '.join(sorted(_KNOWN_KEYS))}."
        )

    removed_raw = data.get("remove_indicators", [])
    if not isinstance(removed_raw, list) or not all(isinstance(r, str) for r in removed_raw):
        raise ProfileError(f"In {source}, 'remove_indicators' must be a list of indicator names.")
    removed = tuple(dict.fromkeys(removed_raw))

    indicators: dict[str, IndicatorInfo] = {}
    for name, raw in _section(data, "indicators", source).items():
        where = f"indicators.{name}"
        if not is_valid_id(name):
            raise ProfileError(
                f"The indicator name '{name}' in {source} should use lower-case letters, "
                "digits and underscores, starting with a letter."
            )
        if not isinstance(raw, Mapping):
            raise ProfileError(f"In {source}, '{where}' must be a section with a group.")
        extra = sorted(set(raw) - {"group", "label"})
        if extra:
            raise ProfileError(f"Unknown setting '{where}.{extra[0]}' in {source}.")
        group = raw.get("group")
        if not isinstance(group, str):
            raise ProfileError(f"In {source}, '{where}' needs a 'group' in quotes.")
        label = raw.get("label", _label(name))
        if not isinstance(label, str) or not label.strip() or len(label) > _MAX_LABEL:
            raise ProfileError(
                f"In {source}, '{where}.label' must be a short piece of text "
                f"(up to {_MAX_LABEL} characters)."
            )
        try:
            indicators[name] = IndicatorInfo(name, group, label.strip())
        except ValueError as exc:
            raise ProfileError(f"In {source}, '{where}': {exc}") from exc

    try:
        thresholds = build_thresholds(_section(data, "thresholds", source), "thresholds")
        weights: dict[str, float] = {}
        for name, value in _section(data, "weights", source).items():
            group_name("weights", name)
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise SettingsError(f"Setting 'weights.{name}' should be a number.")
            weights[name] = float(value)
        for name, value in weights.items():
            if not 0 <= value <= 100:  # also rejects nan
                raise SettingsError(f"Setting 'weights.{name}' must be between 0 and 100.")
        stale: dict[str, int] = {}
        for name, days in _section(data, "stale_after_days_by_group", source).items():
            where = f"stale_after_days_by_group.{name}"
            stale[group_name("stale_after_days_by_group", name)] = whole_number(where, days)
            if not 1 <= stale[name] <= 365:
                raise SettingsError(f"Setting '{where}' must be between 1 and 365.")
    except SettingsError as exc:
        raise ProfileError(f"In {source}: {exc}") from exc

    both = sorted(set(removed) & set(indicators))
    if both:
        raise ProfileError(f"In {source}, '{both[0]}' is both removed and defined.")
    gone = sorted(set(removed) & set(thresholds))
    if gone:
        raise ProfileError(f"In {source}, '{gone[0]}' is removed but also has levels set.")
    return Profile(source, indicators, removed, thresholds, weights, stale)


def load_profile(path: str | os.PathLike[str] | None = None) -> Profile | None:
    """Load the private profile if there is one.

    The file is ``path``, else the one named in ``BEARPROOF_PROFILE_FILE``, else
    ``profiles/private/profile.toml`` if it exists. A file that is named but missing is an error;
    when nothing is named and nothing is there, the defaults are used and None is returned.
    """
    chosen = path or os.environ.get(PROFILE_FILE_ENV)
    file = Path(chosen) if chosen else DEFAULT_PROFILE_PATH
    if not file.is_file():
        if chosen:
            raise ProfileError(f"The profile file '{file}' was not found.")
        return None
    try:
        text = file.read_text("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f"The profile file '{file.name}' could not be read: {exc}") from exc
    return parse_profile(text, f"the profile '{file.name}'")


def apply_profile(risk: RiskSettings, profile: Profile | None = None) -> RiskSetup:
    """Merge a profile into the risk settings and check that the whole set hangs together.

    With no profile this still checks the settings against the built-in indicators, so a
    threshold section named after a misspelt indicator is reported.
    """
    source = profile.source if profile else "your settings"
    indicators = dict(DEFAULT_INDICATORS)
    removed: set[str] = set()
    if profile:
        for name in profile.remove_indicators:
            if name not in indicators:
                raise ProfileError(
                    f"In {profile.source}, '{name}' cannot be removed because it is not a "
                    f"built-in indicator.{_suggest(name, indicators)}"
                )
            removed.add(name)
            del indicators[name]
        indicators.update(profile.indicators)

    weights_in = {**risk.weights, **(profile.weights if profile else {})}
    try:
        weights = build_weights(weights_in)
    except SettingsError as exc:
        hint = " Your profile changes some weights, so change others to match." if profile else ""
        raise ProfileError(f"{exc}{hint}") from exc
    for info in indicators.values():
        if info.group not in weights:
            raise ProfileError(
                f"The indicator '{info.indicator_id}' belongs to the group '{info.group}', "
                f"which has no weight. Add it under [weights] in {source} or [risk.weights] "
                "in your settings file."
            )

    merged = {**risk.thresholds, **(profile.thresholds if profile else {})}
    thresholds: dict[str, Threshold] = {}
    for name, level in merged.items():
        if name in indicators:
            thresholds[name] = level
        elif name not in removed:
            raise ProfileError(
                f"Levels are set for '{name}', but there is no indicator with that name."
                f"{_suggest(name, indicators)} Add it under [indicators] in a profile if it "
                "is one of your own."
            )

    stale = {
        **risk.stale_after_days_by_group,
        **(profile.stale_after_days_by_group if profile else {}),
    }
    for name in stale:
        if name not in weights:
            raise ProfileError(
                f"A stale limit is set for the group '{name}', which has no weight."
                f"{_suggest(name, weights)}"
            )

    setup = replace(risk, thresholds=thresholds, weights=weights, stale_after_days_by_group=stale)
    return RiskSetup(setup, indicators)
