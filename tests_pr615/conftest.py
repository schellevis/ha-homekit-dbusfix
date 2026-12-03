"""Run aiohomekit PR #615's own BLE tests against an unmodified aiohomekit 4.0.1
with this integration's runtime patch applied.

The two test files are copied unmodified from the PR (Jc2k/aiohomekit#615 at
d76453f, Apache-2.0). The patch is applied here, at collection time, before
those files import aiohomekit.controller.ble.pairing.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).parents[1] / "custom_components" / "homekit_dbusfix" / "patch.py"
_spec = importlib.util.spec_from_file_location("homekit_dbusfix_patch_pr615", _PATH)
hk_patch = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = hk_patch
_spec.loader.exec_module(hk_patch)

_result = hk_patch.apply()
if _result.status is not hk_patch.PatchStatus.PATCHED:
    raise RuntimeError(f"PR #615 tests need aiohomekit 4.0.1: {_result.status} {_result.reason}")


@pytest.fixture(autouse=True)
def _patch_is_active():
    assert hk_patch.is_applied()
