"""Load patch.py directly: it has no Home Assistant imports."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).parents[1] / "custom_components" / "homekit_dbusfix" / "patch.py"
_spec = importlib.util.spec_from_file_location("homekit_dbusfix_patch", _PATH)
patch_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = patch_module
_spec.loader.exec_module(patch_module)


@pytest.fixture
def hk_patch():
    patch_module.remove()
    yield patch_module
    patch_module.remove()
