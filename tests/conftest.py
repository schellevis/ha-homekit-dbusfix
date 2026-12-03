"""Load patch.py directly: it has no Home Assistant imports."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_DIR = Path(__file__).parents[1] / "custom_components" / "homekit_dbusfix"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"homekit_dbusfix_{name}", _DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


patch_module = _load("patch")
dbus_stats_module = _load("dbus_stats")


@pytest.fixture
def hk_patch():
    patch_module.remove()
    patch_module.stats.stale_clients_released = 0
    yield patch_module
    patch_module.remove()


@pytest.fixture
def dbus_stats():
    return dbus_stats_module
