"""Tests for applying PR #615 at runtime (patch.py).

The behaviour of the applied code is covered by the PR's own tests in
tests_pr615/; these tests cover the gate, the switch-over and the rollback.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import aiohomekit.controller.ble as ble_pkg
import pytest
from aiohomekit.characteristic_cache import CharacteristicCacheMemory
from aiohomekit.controller.ble import client as client_mod
from aiohomekit.controller.ble import controller as controller_mod
from aiohomekit.controller.ble import discovery as discovery_mod
from aiohomekit.controller.ble import pairing as pairing_mod
from aiohomekit.controller.ble.controller import BleController

PAIRING_DATA = {
    "AccessoryPairingID": "aa:bb:cc:dd:ee:ff",
    "AccessoryAddress": "AA:BB:CC:DD:EE:FF",
    "Connection": "BLE",
}
ORIGINAL_CLS = pairing_mod.BlePairing
ORIGINAL_CLIENT_FUNC = client_mod.disconnect_on_missing_services


def _pairing():
    return pairing_mod.BlePairing(BleController(CharacteristicCacheMemory()), dict(PAIRING_DATA))


def _disconnected_client() -> AsyncMock:
    client = AsyncMock()
    client.is_connected = False
    return client


def test_installed_aiohomekit_is_the_pr_base(hk_patch) -> None:
    result = hk_patch.check()
    assert result.status is hk_patch.PatchStatus.PATCHED, result.reason
    assert result.version == "4.0.1"
    assert set(result.code) == {"pairing.py", "client.py"}


def test_shipped_pr_files_are_verified(hk_patch, tmp_path) -> None:
    for name in ("pairing.py", "client.py"):
        (tmp_path / name).write_bytes((hk_patch.PR_DIR / name).read_bytes())
    (tmp_path / "pairing.py").write_bytes((tmp_path / "pairing.py").read_bytes() + b"\n# tampered\n")
    with patch.object(hk_patch, "PR_DIR", tmp_path):
        result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.UNSUPPORTED
    assert "does not match PR #615" in result.reason
    assert not hk_patch.is_applied()


def test_other_version_with_same_files_is_not_patched(hk_patch) -> None:
    with patch.object(hk_patch.importlib.metadata, "version", return_value="4.0.2"):
        result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.UNSUPPORTED
    assert "same files, new version" in result.reason
    assert not hk_patch.is_applied()


def test_changed_files_are_not_patched(hk_patch) -> None:
    with patch.dict(hk_patch.BASE_FILES, {"client.py": "0" * 64}):
        result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.UNSUPPORTED
    assert "changed: client.py" in result.reason
    assert not hk_patch.is_applied()


def test_verified_fixed_file_is_already_fixed(hk_patch) -> None:
    with patch.dict(hk_patch.FIXED_PAIRING_FILES, {hk_patch.BASE_FILES["pairing.py"]: "pretend fixed"}):
        result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.ALREADY_FIXED
    assert not hk_patch.is_applied()


def test_unverified_fix_is_unsupported(hk_patch) -> None:
    with (
        patch.dict(hk_patch.BASE_FILES, {"pairing.py": "0" * 64}),
        patch.object(hk_patch, "_BUGGY_PATTERN", b"pattern that is not in the file"),
    ):
        result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.UNSUPPORTED
    assert "looks like it may contain the fix" in result.reason


def test_apply_switches_classes_and_existing_pairings(hk_patch) -> None:
    before = _pairing()
    assert hk_patch.apply().status is hk_patch.PatchStatus.PATCHED

    new_cls = pairing_mod.BlePairing
    assert new_cls is not ORIGINAL_CLS
    assert hasattr(pairing_mod, "_ClientLock")
    for module in (ble_pkg, controller_mod, discovery_mod):
        assert module.BlePairing is new_cls
    assert type(before) is new_cls
    assert isinstance(before._client_lock, pairing_mod._ClientLock)
    assert isinstance(_pairing()._client_lock, pairing_mod._ClientLock)
    # client.py: only disconnect_on_missing_services, and discovery keeps its own.
    assert "close_pairing" in client_mod.disconnect_on_missing_services.__code__.co_varnames
    assert discovery_mod.disconnect_on_missing_services is ORIGINAL_CLIENT_FUNC


def test_apply_is_idempotent(hk_patch) -> None:
    hk_patch.apply()
    new_cls = pairing_mod.BlePairing
    assert hk_patch.apply().status is hk_patch.PatchStatus.PATCHED
    assert pairing_mod.BlePairing is new_cls


def test_remove_restores_everything(hk_patch) -> None:
    before = _pairing()
    original_globals = dict(pairing_mod.__dict__)
    hk_patch.apply()
    during = _pairing()

    hk_patch.remove()

    assert not hk_patch.is_applied()
    assert pairing_mod.__dict__ == original_globals
    for module in (ble_pkg, controller_mod, discovery_mod):
        assert module.BlePairing is ORIGINAL_CLS
    assert type(before) is ORIGINAL_CLS
    assert type(during) is ORIGINAL_CLS
    assert client_mod.disconnect_on_missing_services is ORIGINAL_CLIENT_FUNC


def test_failed_apply_leaves_aiohomekit_unchanged(hk_patch) -> None:
    original_globals = dict(pairing_mod.__dict__)
    result = hk_patch.check()
    broken = hk_patch.PatchResult(
        result.status,
        result.version,
        code={**result.code, "pairing.py": compile("raise RuntimeError('boom')", "x", "exec")},
    )
    outcome = hk_patch.install(broken)
    assert outcome.status is hk_patch.PatchStatus.UNSUPPORTED
    assert "boom" in outcome.reason
    assert not hk_patch.is_applied()
    assert pairing_mod.__dict__ == original_globals
    assert client_mod.disconnect_on_missing_services is ORIGINAL_CLIENT_FUNC


async def test_unpatched_aiohomekit_leaks(hk_patch) -> None:
    """Guard: the installed aiohomekit really has the bug."""
    pairing = _pairing()
    client = _disconnected_client()
    pairing.client = client
    await pairing.close()
    client.disconnect.assert_not_awaited()


async def test_patched_close_releases_disconnected_client(hk_patch) -> None:
    hk_patch.apply()
    pairing = _pairing()
    client = _disconnected_client()
    pairing.client = client
    await pairing.close()
    client.disconnect.assert_awaited_once()
    assert pairing.client is None


async def test_pairing_created_before_patch_works_after(hk_patch) -> None:
    pairing = _pairing()
    hk_patch.apply()
    client = _disconnected_client()
    pairing.client = client
    await pairing.close()
    client.disconnect.assert_awaited_once()


@pytest.mark.parametrize("name", ["pairing.py", "client.py"])
def test_pr_files_have_aiohomekit_license_header(hk_patch, name) -> None:
    head = (hk_patch.PR_DIR / name).read_text().splitlines()[:5]
    assert any("Apache License" in line for line in head)
