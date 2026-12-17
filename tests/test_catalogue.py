import pytest

from bearproof.risk.catalogue import DEFAULT_INDICATORS, IndicatorInfo
from bearproof.risk.readings import is_valid_id
from bearproof.settings import load_settings


def test_every_entry_is_filed_under_its_own_name() -> None:
    for name, info in DEFAULT_INDICATORS.items():
        assert info.indicator_id == name
        assert is_valid_id(name)
        assert info.label.strip()


def test_every_group_has_a_weight_in_the_default_settings() -> None:
    weights = load_settings().risk.weights
    groups = {info.group for info in DEFAULT_INDICATORS.values()}
    assert groups == set(weights)


def test_labels_are_not_repeated() -> None:
    labels = [info.label for info in DEFAULT_INDICATORS.values()]
    assert len(labels) == len(set(labels))


def test_a_bad_name_is_refused_in_plain_words() -> None:
    with pytest.raises(ValueError, match="lower-case"):
        IndicatorInfo("VIX Level", "volatility", "VIX")
    with pytest.raises(ValueError, match="group name"):
        IndicatorInfo("vix_level", "Volatility!", "VIX")
