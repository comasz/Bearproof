from pathlib import Path

import pytest

from bearproof.risk.scoring import Threshold
from bearproof.settings import SettingsError, load_secrets, load_settings


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "settings.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_defaults_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BEARPROOF_SETTINGS_FILE", raising=False)
    s = load_settings()
    assert s.congress.enabled is False
    assert s.ai.daily_cost_cap_usd == 1.0
    assert s.ai.max_score_adjustment == 5
    assert s.alerts.daily_cap == 8
    assert s.connectors.edgar_max_requests_per_second == 10


def test_user_file_overrides_only_given_entries(tmp_path: Path) -> None:
    s = load_settings(write(tmp_path, "[alerts]\ndaily_cap = 3\n"))
    assert s.alerts.daily_cap == 3
    assert s.alerts.quiet_hours_start == "23:00"


def test_integer_accepted_for_float(tmp_path: Path) -> None:
    s = load_settings(write(tmp_path, "[ai]\ndaily_cost_cap_usd = 2\n"))
    assert s.ai.daily_cost_cap_usd == 2.0


def test_unknown_setting_rejected(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="alerts.daily_capp"):
        load_settings(write(tmp_path, "[alerts]\ndaily_capp = 3\n"))


def test_wrong_type_rejected(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="should be int"):
        load_settings(write(tmp_path, '[alerts]\ndaily_cap = "many"\n'))


def test_section_versus_value_rejected(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="must be a section"):
        load_settings(write(tmp_path, "alerts = 3\n"))


def test_liquidity_defaults_follow_the_dashboard_spec(tmp_path: Path) -> None:
    lq = load_settings(None).liquidity
    assert lq.thin_volume_shares == 50_000
    assert (lq.average_days, lq.min_days) == (20, 5)
    stricter = load_settings(write(tmp_path, "[liquidity]\nthin_volume_shares = 100000\n"))
    assert stricter.liquidity.thin_volume_shares == 100_000


def test_label_defaults_follow_the_dashboard_spec(tmp_path: Path) -> None:
    lb = load_settings(None).labels
    assert (lb.high_beta_above, lb.medium_beta_from, lb.high_share_percent) == (1.5, 1.0, 15.0)
    assert lb.lower_beta_up_to == 1.1
    assert lb.broad_funds_exempt_from_size is True
    stricter = load_settings(write(tmp_path, "[labels]\nhigh_share_percent = 10\n"))
    assert stricter.labels.high_share_percent == 10.0


@pytest.mark.parametrize(
    "text",
    [
        "[ai]\nmax_score_adjustment = 6\n",
        "[ai]\ndaily_cost_cap_usd = -1.0\n",
        "[connectors]\nedgar_max_requests_per_second = 11\n",
        '[alerts]\nquiet_hours_start = "25:00"\n',
        '[alerts]\ndaily_wrap_time = "soon"\n',
        "[alerts]\ndaily_cap = -1\n",
        "[web]\nprice_max_age_hours = 23\n",
        "[web]\nprice_max_age_hours = 721\n",
        "[stops]\nbelow_close_percent = 0.0\n",
        "[stops]\nbelow_low_percent = 51.0\n",
        "[stops]\nlimit_buffer_broad_percent = -1.0\n",
        "[stops]\nprice_decimals = 7\n",
        "[stops]\nprice_decimals = 3\nsmall_price_decimals = 2\n",
        "[stops]\nsmall_price_below = 0.0\n",
        "[liquidity]\nthin_volume_shares = 0\n",
        "[liquidity]\nheavy_volume_shares = 50000\n",
        "[liquidity]\naverage_days = 0\n",
        "[liquidity]\nmin_days = 21\n",
        "[liquidity]\nbeta_days = 19\n",
        "[liquidity]\nbeta_min_returns = 9\n",
        "[liquidity]\nbeta_min_returns = 251\n",
        "[liquidity]\nbeta_max_gap_days = 0\n",
        "[labels]\nmedium_beta_from = 0.0\n",
        "[labels]\nmedium_beta_from = 1.6\n",
        "[labels]\nhigh_beta_above = 11.0\n",
        "[labels]\nlower_beta_up_to = 1.6\n",
        "[labels]\nhigh_share_percent = 0.0\n",
        "[labels]\nhigh_share_percent = 101\n",
    ],
)
def test_out_of_range_values_rejected(tmp_path: Path, text: str) -> None:
    with pytest.raises(SettingsError):
        load_settings(write(tmp_path, text))


def test_broken_toml_gives_plain_message(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="could not be read"):
        load_settings(write(tmp_path, "[alerts\n"))


def test_missing_explicit_file(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="not found"):
        load_settings(tmp_path / "nope.toml")


def test_env_var_selects_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = write(tmp_path, "[congress]\nenabled = true\n")
    monkeypatch.setenv("BEARPROOF_SETTINGS_FILE", str(p))
    assert load_settings().congress.enabled is True


def test_secrets_come_from_environment_and_are_not_in_repr() -> None:
    secrets = load_secrets({"BEARPROOF_FINNHUB_API_KEY": "dummy-value", "OTHER": "x"})
    assert secrets.finnhub_api_key == "dummy-value"
    assert secrets.fred_api_key == ""
    assert "dummy-value" not in repr(secrets)
    both = load_secrets({"BEARPROOF_ALPHAVANTAGE_API_KEY": "dummy-av-value"})
    assert both.alphavantage_api_key == "dummy-av-value"
    assert "dummy-av-value" not in repr(both)
    assert secrets.database_url == "sqlite:///data/bearproof.db"


@pytest.mark.parametrize(
    "text",
    [
        "[connectors]\nstooq_max_requests_per_minute = 0\n",
        "[connectors]\nnbp_max_requests_per_minute = 0\n",
        "[connectors]\nalphavantage_max_requests_per_minute = 0\n",
        "[connectors]\nalphavantage_max_requests_per_day = 0\n",
        "[connectors]\ngpw_max_requests_per_minute = 0\n",
        "[connectors]\ngpw_max_requests_per_minute = 11\n",
        "[connectors]\nfred_max_requests_per_minute = 0\n",
        "[connectors]\nfred_max_requests_per_minute = 121\n",
        "[connectors]\ncboe_max_requests_per_minute = 0\n",
        "[fx]\nbackfill_days = 0\n",
        "[fx]\nstale_after_days = 0\n",
        "[fx]\nstale_after_days = 90\n",
        "[connectors]\nrequest_timeout_seconds = 0\n",
        "[connectors]\nmax_retries = 11\n",
        "[connectors]\nretry_backoff_seconds = 30.0\nretry_backoff_max_seconds = 5.0\n",
    ],
)
def test_connector_limits_rejected(tmp_path: Path, text: str) -> None:
    with pytest.raises(SettingsError):
        load_settings(write(tmp_path, text))


def test_connector_defaults() -> None:
    c = load_settings(None).connectors
    assert c.stooq_max_requests_per_minute == 20
    assert c.alphavantage_max_requests_per_minute == 5
    assert c.alphavantage_max_requests_per_day == 25
    assert c.gpw_max_requests_per_minute == 2
    assert c.max_retries == 3


def test_price_age_limit_covers_a_weekend_and_can_be_changed(tmp_path: Path) -> None:
    assert load_settings(None).web.price_max_age_hours == 96
    assert (
        load_settings(write(tmp_path, "[web]\nprice_max_age_hours = 48\n")).web.price_max_age_hours
        == 48
    )


def test_fx_defaults() -> None:
    s = load_settings(None)
    assert s.connectors.nbp_max_requests_per_minute == 20
    assert s.connectors.fred_max_requests_per_minute == 60
    assert s.schedule.fred_check_time == "09:00"
    assert s.connectors.cboe_max_requests_per_minute == 10
    assert s.schedule.cboe_check_time == "17:30"
    assert s.fx.backfill_days == 90
    assert s.fx.stale_after_days == 5


# --- risk thresholds -------------------------------------------------------------------


def test_levels_for_the_fred_indicators_are_shipped(tmp_path: Path) -> None:
    levels = load_settings(write(tmp_path, "")).risk.thresholds
    assert levels["hy_spread"] == Threshold("higher_is_worse", 4.5, 6.5)
    assert levels["yield_curve_10y_2y"] == Threshold("lower_is_worse", 0.25, 0.0)
    assert levels["jobless_claims"] == Threshold("higher_is_worse", 250000.0, 300000.0)


def test_user_file_overrides_one_shipped_level(tmp_path: Path) -> None:
    s = load_settings(write(tmp_path, "[risk.thresholds.hy_spread]\nwatch = 5.0\n"))
    assert s.risk.thresholds["hy_spread"] == Threshold("higher_is_worse", 5.0, 6.5)


def test_user_file_adds_levels_for_a_new_indicator(tmp_path: Path) -> None:
    s = load_settings(
        write(
            tmp_path,
            "[risk.thresholds.vix_level]\n"
            'direction = "higher_is_worse"\nwatch = 20\ndanger = 30.5\n'
            "[risk.thresholds.yield_curve]\n"
            'direction = "lower_is_worse"\nwatch = 0.5\ndanger = 0.0\n',
        )
    )
    assert s.risk.thresholds["vix_level"] == Threshold("higher_is_worse", 20.0, 30.5)
    assert s.risk.thresholds["yield_curve"] == Threshold("lower_is_worse", 0.5, 0.0)


@pytest.mark.parametrize(
    ("body", "words"),
    [
        ('direction = "sideways"\nwatch = 1\ndanger = 2\n', "higher_is_worse"),
        ("direction = 3\nwatch = 1\ndanger = 2\n", "higher_is_worse"),
        ('direction = "higher_is_worse"\nwatch = 1\n', "missing 'danger'"),
        ('direction = "higher_is_worse"\nwatch = "x"\ndanger = 2\n', "should be a number"),
        ('direction = "higher_is_worse"\nwatch = true\ndanger = 2\n', "should be a number"),
        ('direction = "higher_is_worse"\nwatch = 5\ndanger = 2\n', "below the danger"),
        ('direction = "lower_is_worse"\nwatch = 1\ndanger = 2\n', "above the danger"),
        ('direction = "higher_is_worse"\nwatch = 2\ndanger = 2\n', "below the danger"),
        ('direction = "higher_is_worse"\nwatch = nan\ndanger = 2\n', "ordinary numbers"),
        ('direction = "higher_is_worse"\nwatch = 1\ndanger = 2\nextra = 1\n', "extra"),
    ],
)
def test_bad_threshold_sections_are_explained(tmp_path: Path, body: str, words: str) -> None:
    with pytest.raises(SettingsError, match=words):
        load_settings(write(tmp_path, "[risk.thresholds.abc_level]\n" + body))


def test_threshold_name_must_be_a_plain_identifier(tmp_path: Path) -> None:
    text = '[risk.thresholds."VIX Level"]\ndirection = "higher_is_worse"\nwatch = 1\ndanger = 2\n'
    with pytest.raises(SettingsError, match="lower-case"):
        load_settings(write(tmp_path, text))


def test_threshold_must_be_a_section(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="must be a section"):
        load_settings(write(tmp_path, "[risk.thresholds]\nvix_level = 20\n"))


def test_other_risk_settings_still_reject_unknown_names(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="risk.colours"):
        load_settings(write(tmp_path, "[risk.colours]\ncredit = 12\n"))
    with pytest.raises(SettingsError, match="risk.stale_after_hours"):
        load_settings(write(tmp_path, "[risk]\nstale_after_hours = 3\n"))


# --- risk group weights and staleness ------------------------------------------------------


def test_default_weights_cover_the_thirteen_groups_and_add_up_to_100() -> None:
    weights = load_settings(None).risk.weights
    assert len(weights) == 13
    assert weights["credit"] == 12.0
    assert weights["congress"] == 4.0
    assert sum(weights.values()) == 100.0


def test_default_staleness_limits() -> None:
    r = load_settings(None).risk
    assert r.stale_after_days == 5
    assert r.stale_after_days_by_group["positioning"] == 60
    assert r.min_available_weight_percent == 50.0


def test_user_file_can_move_weight_between_groups(tmp_path: Path) -> None:
    s = load_settings(write(tmp_path, "[risk.weights]\ncredit = 14\nhistory = 2\n"))
    assert s.risk.weights["credit"] == 14.0
    assert s.risk.weights["history"] == 2.0
    assert s.risk.weights["volatility"] == 10.0


def test_user_file_can_switch_off_a_group_and_add_one_of_its_own(tmp_path: Path) -> None:
    s = load_settings(write(tmp_path, "[risk.weights]\nhistory = 0\nmy_group = 4\n"))
    assert s.risk.weights["history"] == 0.0
    assert s.risk.weights["my_group"] == 4.0


def test_weights_that_do_not_add_up_to_100_are_refused(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="add up to 100, but they add up to 102"):
        load_settings(write(tmp_path, "[risk.weights]\ncredit = 14\n"))


@pytest.mark.parametrize(
    ("body", "words"),
    [
        ("[risk.weights]\ncredit = -2\nhistory = 18\n", "zero or more"),
        ('[risk.weights]\ncredit = "big"\n', "should be a number"),
        ("[risk.weights]\ncredit = true\n", "should be a number"),
        ("[risk.weights]\ncredit = nan\n", "zero or more"),
        ('[risk.weights]\n"Big Group" = 0\n', "lower-case"),
        ("[risk]\nstale_after_days = 0\n", "between 1 and 365"),
        ("[risk]\nstale_after_days = 2.5\n", "whole number"),
        ("[risk]\nstale_after_days = true\n", "whole number"),
        ("[risk.stale_after_days_by_group]\neconomy = 400\n", "economy"),
        ('[risk.stale_after_days_by_group]\n"Odd Name" = 4\n', "lower-case"),
        ("[risk]\nmin_available_weight_percent = 0\n", "1 to 100"),
        ("[risk]\nmin_available_weight_percent = 101\n", "1 to 100"),
        ('[risk]\nmin_available_weight_percent = "half"\n', "should be a number"),
        ("[risk]\nweights = 3\n", "must be a section"),
    ],
)
def test_bad_weights_and_staleness_are_explained(tmp_path: Path, body: str, words: str) -> None:
    with pytest.raises(SettingsError, match=words):
        load_settings(write(tmp_path, body))


# --- risk bands ----------------------------------------------------------------------------


def test_default_bands_match_the_spec() -> None:
    bands = load_settings(None).risk.bands
    assert bands.starts == (25, 45, 65, 80)


def test_user_file_can_move_one_band_edge(tmp_path: Path) -> None:
    bands = load_settings(write(tmp_path, "[risk.bands]\nhigh = 70\n")).risk.bands
    assert bands.starts == (25, 45, 70, 80)


@pytest.mark.parametrize(
    ("body", "words"),
    [
        ("elevated = 20\n", "Elevated band must start above the Watch band"),
        ("extreme = 101\n", "between 1 and 100"),
        ("watch = 0\n", "between 1 and 100"),
        ("watch = 25.5\n", "should be a whole number"),
        ('watch = "low"\n', "should be a whole number"),
        ("calm = 0\n", "risk.bands.calm"),
    ],
)
def test_bad_band_settings_are_refused_in_plain_words(
    tmp_path: Path, body: str, words: str
) -> None:
    with pytest.raises(SettingsError, match=words):
        load_settings(write(tmp_path, "[risk.bands]\n" + body))


def test_stop_defaults_follow_the_dashboard_spec(tmp_path: Path) -> None:
    st = load_settings(None).stops
    assert (st.below_close_percent, st.below_low_percent) == (2.0, 0.5)
    assert (
        st.limit_buffer_broad_percent,
        st.limit_buffer_sector_percent,
        st.limit_buffer_speculative_percent,
    ) == (5.0, 7.0, 10.0)
    wider = load_settings(write(tmp_path, "[stops]\nbelow_close_percent = 3\n")).stops
    assert wider.below_close_percent == 3.0
