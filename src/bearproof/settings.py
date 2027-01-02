"""Settings loader.

Defaults ship in ``settings_defaults.toml``. An optional user file overrides single entries.
Secrets are read only from environment variables and are never part of the settings file.
"""

from __future__ import annotations

import math
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from importlib import resources
from pathlib import Path
from typing import Any, TypeVar

from bearproof.risk.bands import BandError, BandLevels
from bearproof.risk.readings import is_valid_id
from bearproof.risk.scoring import DIRECTIONS, ScoringError, Threshold
from bearproof.risk.themes import HARD_MAX_TAGS, ThemeError, normalise_tag

ENV_PREFIX = "BEARPROOF_"
SETTINGS_FILE_ENV = "BEARPROOF_SETTINGS_FILE"

T = TypeVar("T")

# Names in these sections are free-form, so a user file can add its own indicators and groups.
# Their values are checked when the settings are built.
OPEN_SECTIONS = ("risk.thresholds.", "risk.weights.", "risk.stale_after_days_by_group.")
WEIGHT_TOTAL = 100.0


class SettingsError(ValueError):
    """Raised with a plain-language message when the settings cannot be used."""


@dataclass(frozen=True)
class GeneralSettings:
    base_currency: str
    timezone: str


@dataclass(frozen=True)
class CongressSettings:
    enabled: bool


@dataclass(frozen=True)
class AiSettings:
    enabled: bool
    model: str
    daily_cost_cap_usd: float
    max_score_adjustment: int


@dataclass(frozen=True)
class AlertSettings:
    quiet_hours_start: str
    quiet_hours_end: str
    daily_cap: int
    daily_wrap_time: str
    big_jump_points: int
    near_stop_percent: float


@dataclass(frozen=True)
class ConnectorSettings:
    edgar_max_requests_per_second: int
    finnhub_max_requests_per_minute: int
    stooq_max_requests_per_minute: int
    alphavantage_max_requests_per_minute: int
    alphavantage_max_requests_per_day: int
    gpw_max_requests_per_minute: int
    nbp_max_requests_per_minute: int
    fred_max_requests_per_minute: int
    cboe_max_requests_per_minute: int
    request_timeout_seconds: float
    max_retries: int
    retry_backoff_seconds: float
    retry_backoff_max_seconds: float


@dataclass(frozen=True)
class FxSettings:
    backfill_days: int
    stale_after_days: int


@dataclass(frozen=True)
class ScheduleSettings:
    prices_after_close_minutes: int
    fx_check_time: str
    fred_check_time: str
    cboe_check_time: str
    retry_after_minutes: int
    max_attempts: int


@dataclass(frozen=True)
class WebSettings:
    host: str
    port: int
    secure_cookies: bool
    min_password_length: int
    session_hours: int
    idle_minutes: int
    pending_login_minutes: int
    second_factor_tries: int
    max_failed_attempts: int
    lockout_minutes: int
    price_max_age_hours: int


@dataclass(frozen=True)
class StopSettings:
    # The trigger is the lower of: this percent below the last close, or ...
    below_close_percent: float
    # ... this percent below today's low.
    below_low_percent: float
    # How far below the trigger the limit sits, by kind of holding (percent).
    limit_buffer_broad_percent: float
    limit_buffer_sector_percent: float
    limit_buffer_speculative_percent: float
    # Decimals in suggested prices, and the finer rounding used for prices below the line.
    price_decimals: int
    small_price_below: float
    small_price_decimals: int


@dataclass(frozen=True)
class ThemeSettings:
    # Tags (see the theme tags on a holding) that mark broad index and country funds. They get
    # the narrow limit buffer and are never counted as a concentration.
    broad_tags: tuple[str, ...]
    # Tags that mark crypto-linked and other speculative holdings: the widest limit buffer.
    speculative_tags: tuple[str, ...]
    # A theme holding at least this percent of the portfolio is pointed out.
    concentration_warn_percent: float
    # Most tags one holding can carry.
    max_tags_per_holding: int


@dataclass(frozen=True)
class LabelSettings:
    # A holding that has moved more than this many times as much as the market is High risk.
    high_beta_above: float
    # From this beta up to ``high_beta_above`` a holding is Medium risk.
    medium_beta_from: float
    # A broad fund with a beta of at most this is Lower risk.
    lower_beta_up_to: float
    # A holding worth more than this percent of the portfolio is High risk.
    high_share_percent: float
    # Whether a broad index or country fund is left out of the size rule.
    broad_funds_exempt_from_size: bool


@dataclass(frozen=True)
class LiquiditySettings:
    # Average daily volume (shares) below which a holding is tagged as thinly traded.
    thin_volume_shares: int
    # Average daily volume (shares) from which a large company counts as heavily traded and
    # gets a stop market order suggested instead of a stop limit.
    heavy_volume_shares: int
    # Trading days averaged for volume and for the daily range.
    average_days: int
    # Fewest days with a figure before an average is given at all.
    min_days: int
    # Most daily returns used for beta, and fewest shared with the market before one is given.
    beta_days: int
    beta_min_returns: int
    # A return spanning more calendar days than this (a long gap in the data) is left out of beta.
    beta_max_gap_days: int


@dataclass(frozen=True)
class RiskSettings:
    # Watch and danger levels by indicator name, from the [risk.thresholds.*] sections.
    thresholds: dict[str, Threshold]
    # Points each indicator group can add to the 0 to 100 score, adding up to 100.
    weights: dict[str, float]
    stale_after_days: int
    # Days after which a reading of a group is stale, where it differs from ``stale_after_days``.
    stale_after_days_by_group: dict[str, int]
    # Share of the total weight (percent) that must have data for a score to be shown.
    min_available_weight_percent: float
    # The first whole-number score of each band above Calm, from [risk.bands].
    bands: BandLevels


@dataclass(frozen=True)
class Settings:
    general: GeneralSettings
    congress: CongressSettings
    ai: AiSettings
    alerts: AlertSettings
    connectors: ConnectorSettings
    fx: FxSettings
    schedule: ScheduleSettings
    web: WebSettings
    risk: RiskSettings
    stops: StopSettings
    liquidity: LiquiditySettings
    themes: ThemeSettings
    labels: LabelSettings


@dataclass(frozen=True)
class Secrets:
    """Keys and tokens from the environment. ``repr`` never shows values."""

    telegram_bot_token: str = field(default="", repr=False)
    telegram_chat_id: str = field(default="", repr=False)
    finnhub_api_key: str = field(default="", repr=False)
    fred_api_key: str = field(default="", repr=False)
    alphavantage_api_key: str = field(default="", repr=False)
    edgar_contact_name: str = field(default="", repr=False)
    edgar_contact_email: str = field(default="", repr=False)
    openai_api_key: str = field(default="", repr=False)
    database_url: str = field(default="sqlite:///data/bearproof.db", repr=False)


def default_settings_text() -> str:
    return resources.files("bearproof").joinpath("settings_defaults.toml").read_text("utf-8")


def _merge(base: dict[str, Any], override: Mapping[str, Any], path: str = "") -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        where = f"{path}{key}"
        if key not in base and path in OPEN_SECTIONS:
            result[key] = value
            continue
        if key not in base:
            raise SettingsError(
                f"Unknown setting '{where}'. Check the spelling in your settings file."
            )
        current = base[key]
        if isinstance(current, dict):
            if not isinstance(value, Mapping):
                raise SettingsError(f"Setting '{where}' must be a section, not a single value.")
            result[key] = _merge(current, value, f"{where}.")
        else:
            if isinstance(value, Mapping):
                raise SettingsError(f"Setting '{where}' must be a single value, not a section.")
            result[key] = value
    return result


def _build(cls: type[T], data: Mapping[str, Any], path: str) -> T:
    kwargs: dict[str, Any] = {}
    for f in fields(cls):  # type: ignore[arg-type]
        raw = data[f.name]
        where = f"{path}.{f.name}"
        if str(f.type) == "tuple[str, ...]":
            kwargs[f.name] = _text_list(raw, where)
            continue
        expected = {"bool": bool, "str": str, "int": int, "float": float}[str(f.type)]
        if expected is float and isinstance(raw, int) and not isinstance(raw, bool):
            raw = float(raw)
        if type(raw) is not expected:
            raise SettingsError(
                f"Setting '{where}' should be {expected.__name__}, got {type(raw).__name__}."
            )
        kwargs[f.name] = raw
    return cls(**kwargs)


def _text_list(raw: object, where: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise SettingsError(f"Setting '{where}' should be a list of words in quotes.")
    return tuple(raw)


def build_thresholds(raw_section: Mapping[str, Any], section: str) -> dict[str, Threshold]:
    """Check and build watch/danger levels. ``section`` names the table in error messages."""
    thresholds: dict[str, Threshold] = {}
    for name, raw in raw_section.items():
        where = f"{section}.{name}"
        if not is_valid_id(name):
            raise SettingsError(
                f"The indicator name '{name}' in '{where}' should use lower-case letters, "
                "digits and underscores, starting with a letter."
            )
        if not isinstance(raw, Mapping):
            raise SettingsError(
                f"Setting '{where}' must be a section with direction, watch and danger."
            )
        unknown = set(raw) - {"direction", "watch", "danger"}
        if unknown:
            raise SettingsError(f"Unknown setting '{where}.{sorted(unknown)[0]}'.")
        missing = [k for k in ("direction", "watch", "danger") if k not in raw]
        if missing:
            raise SettingsError(f"Setting '{where}' is missing '{missing[0]}'.")
        direction = raw["direction"]
        if not isinstance(direction, str) or direction not in DIRECTIONS:
            raise SettingsError(
                f"Setting '{where}.direction' must be 'higher_is_worse' or 'lower_is_worse'."
            )
        levels: dict[str, float] = {}
        for key in ("watch", "danger"):
            level = raw[key]
            if isinstance(level, bool) or not isinstance(level, int | float):
                raise SettingsError(f"Setting '{where}.{key}' should be a number.")
            levels[key] = float(level)
        try:
            thresholds[name] = Threshold(
                direction=direction,  # type: ignore[arg-type]
                watch=levels["watch"],
                danger=levels["danger"],
            )
        except ScoringError as exc:
            raise SettingsError(f"Setting '{where}': {exc}") from exc
    return thresholds


def _build_risk(data: Mapping[str, Any]) -> RiskSettings:
    thresholds = build_thresholds(data["thresholds"], "risk.thresholds")
    weights = build_weights(data["weights"])
    stale_after = whole_number("risk.stale_after_days", data["stale_after_days"])
    by_group = {
        group_name("risk.stale_after_days_by_group", name): whole_number(
            f"risk.stale_after_days_by_group.{name}", days
        )
        for name, days in data["stale_after_days_by_group"].items()
    }
    minimum = data["min_available_weight_percent"]
    if isinstance(minimum, bool) or not isinstance(minimum, int | float):
        raise SettingsError("Setting 'risk.min_available_weight_percent' should be a number.")
    return RiskSettings(
        thresholds, weights, stale_after, by_group, float(minimum), _build_bands(data["bands"])
    )


def _build_bands(raw: Mapping[str, Any]) -> BandLevels:
    starts: dict[str, int] = {}
    for key in ("watch", "elevated", "high", "extreme"):
        value = whole_number(f"risk.bands.{key}", raw[key])
        starts[key] = value
    try:
        return BandLevels(**starts)
    except BandError as exc:
        raise SettingsError(f"Setting 'risk.bands': {exc}") from exc


def group_name(section: str, name: str) -> str:
    if not is_valid_id(name):
        raise SettingsError(
            f"The group name '{name}' in '{section}' should use lower-case letters, "
            "digits and underscores, starting with a letter."
        )
    return name


def whole_number(where: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError(f"Setting '{where}' should be a whole number.")
    return value


def build_weights(raw: Mapping[str, Any], section: str = "risk.weights") -> dict[str, float]:
    """Check group weights: ordinary numbers, zero or more, adding up to 100."""
    weights: dict[str, float] = {}
    for name, value in raw.items():
        where = f"{section}.{name}"
        group_name(section, name)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise SettingsError(f"Setting '{where}' should be a number.")
        if not math.isfinite(value) or value < 0:
            raise SettingsError(f"Setting '{where}' must be an ordinary number, zero or more.")
        weights[name] = float(value)
    total = sum(weights.values())
    if abs(total - WEIGHT_TOTAL) > 1e-6:
        raise SettingsError(
            f"The group weights in '{section}' must add up to 100, but they add up to "
            f"{total:g}. Change another group's weight when you change one."
        )
    return weights


def _validate(settings: Settings) -> None:
    a, ai, c = settings.alerts, settings.ai, settings.connectors
    if a.daily_cap < 0:
        raise SettingsError("Setting 'alerts.daily_cap' cannot be negative.")
    if ai.daily_cost_cap_usd < 0:
        raise SettingsError("Setting 'ai.daily_cost_cap_usd' cannot be negative.")
    if not 0 <= ai.max_score_adjustment <= 5:
        raise SettingsError("Setting 'ai.max_score_adjustment' must be between 0 and 5.")
    if not 1 <= c.edgar_max_requests_per_second <= 10:
        raise SettingsError(
            "Setting 'connectors.edgar_max_requests_per_second' must be between 1 and 10 "
            "(the SEC limit)."
        )
    if c.finnhub_max_requests_per_minute < 1:
        raise SettingsError(
            "Setting 'connectors.finnhub_max_requests_per_minute' must be 1 or more."
        )
    if c.stooq_max_requests_per_minute < 1:
        raise SettingsError("Setting 'connectors.stooq_max_requests_per_minute' must be 1 or more.")
    if c.alphavantage_max_requests_per_minute < 1:
        raise SettingsError(
            "Setting 'connectors.alphavantage_max_requests_per_minute' must be 1 or more."
        )
    if c.alphavantage_max_requests_per_day < 1:
        raise SettingsError(
            "Setting 'connectors.alphavantage_max_requests_per_day' must be 1 or more."
        )
    if not 1 <= c.gpw_max_requests_per_minute <= 10:
        raise SettingsError(
            "Setting 'connectors.gpw_max_requests_per_minute' must be between 1 and 10. "
            "The price archive is downloaded once a day, so a low number is enough."
        )
    if c.nbp_max_requests_per_minute < 1:
        raise SettingsError("Setting 'connectors.nbp_max_requests_per_minute' must be 1 or more.")
    if not 1 <= c.fred_max_requests_per_minute <= 120:
        raise SettingsError(
            "Setting 'connectors.fred_max_requests_per_minute' must be between 1 and 120 "
            "(the FRED limit)."
        )
    if c.cboe_max_requests_per_minute < 1:
        raise SettingsError("Setting 'connectors.cboe_max_requests_per_minute' must be 1 or more.")
    if not 1 <= settings.fx.backfill_days <= 3660:
        raise SettingsError("Setting 'fx.backfill_days' must be between 1 and 3660.")
    if not 1 <= settings.fx.stale_after_days <= 60:
        raise SettingsError("Setting 'fx.stale_after_days' must be between 1 and 60.")
    if c.request_timeout_seconds <= 0:
        raise SettingsError("Setting 'connectors.request_timeout_seconds' must be above 0.")
    if not 0 <= c.max_retries <= 10:
        raise SettingsError("Setting 'connectors.max_retries' must be between 0 and 10.")
    if c.retry_backoff_seconds <= 0 or c.retry_backoff_max_seconds < c.retry_backoff_seconds:
        raise SettingsError(
            "Settings 'connectors.retry_backoff_seconds' and "
            "'connectors.retry_backoff_max_seconds' must be above 0, and the maximum "
            "must not be below the first wait."
        )
    for name in ("quiet_hours_start", "quiet_hours_end", "daily_wrap_time"):
        _check_clock("alerts", name, getattr(a, name))
    sc = settings.schedule
    if not 0 <= sc.prices_after_close_minutes <= 720:
        raise SettingsError("Setting 'schedule.prices_after_close_minutes' must be 0 to 720.")
    _check_clock("schedule", "fx_check_time", sc.fx_check_time)
    _check_clock("schedule", "fred_check_time", sc.fred_check_time)
    _check_clock("schedule", "cboe_check_time", sc.cboe_check_time)
    if not 1 <= sc.retry_after_minutes <= 1440:
        raise SettingsError("Setting 'schedule.retry_after_minutes' must be between 1 and 1440.")
    if not 1 <= sc.max_attempts <= 10:
        raise SettingsError("Setting 'schedule.max_attempts' must be between 1 and 10.")
    _validate_risk(settings.risk)
    _validate_web(settings.web)
    _validate_stops(settings.stops)
    _validate_liquidity(settings.liquidity)
    _validate_themes(settings.themes)
    _validate_labels(settings.labels)


def _validate_risk(r: RiskSettings) -> None:
    if not 1 <= r.stale_after_days <= 365:
        raise SettingsError("Setting 'risk.stale_after_days' must be between 1 and 365.")
    for name, days in r.stale_after_days_by_group.items():
        if not 1 <= days <= 365:
            raise SettingsError(
                f"Setting 'risk.stale_after_days_by_group.{name}' must be between 1 and 365."
            )
    if not 1 <= r.min_available_weight_percent <= 100:
        raise SettingsError("Setting 'risk.min_available_weight_percent' must be 1 to 100.")


def _validate_stops(st: StopSettings) -> None:
    for name in (
        "below_close_percent",
        "below_low_percent",
        "limit_buffer_broad_percent",
        "limit_buffer_sector_percent",
        "limit_buffer_speculative_percent",
    ):
        if not 0 < getattr(st, name) <= 50:
            raise SettingsError(f"Setting 'stops.{name}' must be above 0 and at most 50.")
    for name in ("price_decimals", "small_price_decimals"):
        if not 0 <= getattr(st, name) <= 6:
            raise SettingsError(f"Setting 'stops.{name}' must be between 0 and 6.")
    if st.small_price_decimals < st.price_decimals:
        raise SettingsError(
            "Setting 'stops.small_price_decimals' cannot be below 'stops.price_decimals'."
        )
    if st.small_price_below <= 0:
        raise SettingsError("Setting 'stops.small_price_below' must be above 0.")


def _validate_liquidity(lq: LiquiditySettings) -> None:
    if lq.thin_volume_shares < 1:
        raise SettingsError("Setting 'liquidity.thin_volume_shares' must be at least 1.")
    if lq.heavy_volume_shares <= lq.thin_volume_shares:
        raise SettingsError(
            "Setting 'liquidity.heavy_volume_shares' must be above 'liquidity.thin_volume_shares'."
        )
    if not 1 <= lq.average_days <= 250:
        raise SettingsError("Setting 'liquidity.average_days' must be between 1 and 250.")
    if not 1 <= lq.min_days <= lq.average_days:
        raise SettingsError(
            "Setting 'liquidity.min_days' must be at least 1 and no more than "
            "'liquidity.average_days'."
        )
    if not 20 <= lq.beta_days <= 1000:
        raise SettingsError("Setting 'liquidity.beta_days' must be between 20 and 1000.")
    if not 10 <= lq.beta_min_returns <= lq.beta_days:
        raise SettingsError(
            "Setting 'liquidity.beta_min_returns' must be at least 10 and no more than "
            "'liquidity.beta_days'."
        )
    if not 1 <= lq.beta_max_gap_days <= 30:
        raise SettingsError("Setting 'liquidity.beta_max_gap_days' must be between 1 and 30.")


def _clean_tags(where: str, tags: tuple[str, ...]) -> tuple[str, ...]:
    try:
        return tuple(dict.fromkeys(normalise_tag(tag) for tag in tags))
    except ThemeError as exc:
        raise SettingsError(f"Setting '{where}': {exc}") from exc


def _build_themes(data: Mapping[str, Any]) -> ThemeSettings:
    """Build the theme settings with the tags written in their cleaned form."""
    raw = _build(ThemeSettings, data, "themes")
    return replace(
        raw,
        broad_tags=_clean_tags("themes.broad_tags", raw.broad_tags),
        speculative_tags=_clean_tags("themes.speculative_tags", raw.speculative_tags),
    )


def _validate_themes(th: ThemeSettings) -> None:
    if not 0 < th.concentration_warn_percent <= 100:
        raise SettingsError(
            "Setting 'themes.concentration_warn_percent' must be above 0 and at most 100."
        )
    if not 1 <= th.max_tags_per_holding <= HARD_MAX_TAGS:
        raise SettingsError(
            f"Setting 'themes.max_tags_per_holding' must be between 1 and {HARD_MAX_TAGS}."
        )
    both = set(th.broad_tags) & set(th.speculative_tags)
    if both:
        raise SettingsError(
            f"The tag '{sorted(both)[0]}' is in both 'themes.broad_tags' and "
            "'themes.speculative_tags'. A tag can mark only one of them."
        )


def _validate_labels(lb: LabelSettings) -> None:
    if not 0 < lb.medium_beta_from <= lb.high_beta_above <= 10:
        raise SettingsError(
            "Settings 'labels.medium_beta_from' and 'labels.high_beta_above' must be above 0, "
            "no more than 10, and the first must not be above the second."
        )
    if not 0 < lb.lower_beta_up_to <= lb.high_beta_above:
        raise SettingsError(
            "Setting 'labels.lower_beta_up_to' must be above 0 and not above "
            "'labels.high_beta_above'."
        )
    if not 0 < lb.high_share_percent <= 100:
        raise SettingsError("Setting 'labels.high_share_percent' must be above 0 and at most 100.")


def _validate_web(w: WebSettings) -> None:
    if not w.host.strip():
        raise SettingsError("Setting 'web.host' cannot be empty.")
    if not 1 <= w.port <= 65535:
        raise SettingsError("Setting 'web.port' must be between 1 and 65535.")
    if not 8 <= w.min_password_length <= 128:
        raise SettingsError("Setting 'web.min_password_length' must be between 8 and 128.")
    if not 1 <= w.session_hours <= 24 * 30:
        raise SettingsError("Setting 'web.session_hours' must be between 1 and 720.")
    if not 5 <= w.idle_minutes <= w.session_hours * 60:
        raise SettingsError(
            "Setting 'web.idle_minutes' must be at least 5 and no longer than the session itself."
        )
    if not 1 <= w.pending_login_minutes <= 30:
        raise SettingsError("Setting 'web.pending_login_minutes' must be between 1 and 30.")
    if not 1 <= w.second_factor_tries <= 10:
        raise SettingsError("Setting 'web.second_factor_tries' must be between 1 and 10.")
    if not 3 <= w.max_failed_attempts <= 20:
        raise SettingsError("Setting 'web.max_failed_attempts' must be between 3 and 20.")
    if not 1 <= w.lockout_minutes <= 1440:
        raise SettingsError("Setting 'web.lockout_minutes' must be between 1 and 1440.")
    if not 24 <= w.price_max_age_hours <= 24 * 30:
        raise SettingsError("Setting 'web.price_max_age_hours' must be between 24 and 720.")


def _check_clock(section: str, name: str, value: str) -> None:
    try:
        hour, minute = value.split(":")
        ok = len(hour) == 2 and len(minute) == 2 and 0 <= int(hour) < 24 and 0 <= int(minute) < 60
    except ValueError:
        ok = False
    if not ok:
        raise SettingsError(f"Setting '{section}.{name}' must look like 07:30, got '{value}'.")


def load_settings(path: str | os.PathLike[str] | None = None) -> Settings:
    """Load defaults, then apply the user file if there is one.

    The user file is ``path``, else the file named in ``BEARPROOF_SETTINGS_FILE``,
    else ``settings.toml`` in the current folder if it exists.
    """
    data: dict[str, Any] = tomllib.loads(default_settings_text())
    chosen = path or os.environ.get(SETTINGS_FILE_ENV)
    user_file = Path(chosen) if chosen else Path("settings.toml")
    if user_file.is_file():
        try:
            override = tomllib.loads(user_file.read_text("utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise SettingsError(f"Your settings file could not be read: {exc}") from exc
        data = _merge(data, override)
    elif chosen:
        raise SettingsError(f"Settings file '{user_file}' was not found.")
    settings = Settings(
        general=_build(GeneralSettings, data["general"], "general"),
        congress=_build(CongressSettings, data["congress"], "congress"),
        ai=_build(AiSettings, data["ai"], "ai"),
        alerts=_build(AlertSettings, data["alerts"], "alerts"),
        connectors=_build(ConnectorSettings, data["connectors"], "connectors"),
        fx=_build(FxSettings, data["fx"], "fx"),
        schedule=_build(ScheduleSettings, data["schedule"], "schedule"),
        web=_build(WebSettings, data["web"], "web"),
        risk=_build_risk(data["risk"]),
        stops=_build(StopSettings, data["stops"], "stops"),
        liquidity=_build(LiquiditySettings, data["liquidity"], "liquidity"),
        themes=_build_themes(data["themes"]),
        labels=_build(LabelSettings, data["labels"], "labels"),
    )
    _validate(settings)
    return settings


def load_secrets(environ: Mapping[str, str] | None = None) -> Secrets:
    env = os.environ if environ is None else environ
    values: dict[str, str] = {}
    for f in fields(Secrets):
        raw = env.get(ENV_PREFIX + f.name.upper())
        if raw:
            values[f.name] = raw
    return Secrets(**values)
