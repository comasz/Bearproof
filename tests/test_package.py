import importlib

import pytest

import bearproof

MODULES = ["connectors", "risk", "analyst", "alerts", "web", "bot"]


def test_version_is_set() -> None:
    assert bearproof.__version__


@pytest.mark.parametrize("name", MODULES)
def test_module_boundaries_exist(name: str) -> None:
    module = importlib.import_module(f"bearproof.{name}")
    assert module.__doc__
