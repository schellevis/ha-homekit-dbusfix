from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohomekit.characteristic_cache import CharacteristicCacheMemory
from aiohomekit.controller.ble import connection as connection_mod
from aiohomekit.controller.ble import discovery as discovery_mod
from aiohomekit.controller.ble import pairing as pairing_mod
from aiohomekit.controller.ble.controller import BleController
from aiohomekit.controller.ble.discovery import BleDiscovery
from aiohomekit.controller.ble.pairing import BlePairing
from bleak.backends.device import BLEDevice

BLE_PAIRING_DATA = {
    "AccessoryPairingID": "aa:bb:cc:dd:ee:ff",
    "AccessoryAddress": "AA:BB:CC:DD:EE:FF",
    "Connection": "BLE",
}


def _device() -> BLEDevice:
    return BLEDevice(address="AA:BB:CC:DD:EE:FF", name="Test", details=None)


def _disconnected_client() -> AsyncMock:
    client = AsyncMock()
    client.is_connected = False
    return client


@pytest.fixture
def ble_pairing() -> BlePairing:
    return BlePairing(BleController(CharacteristicCacheMemory()), dict(BLE_PAIRING_DATA))


@pytest.fixture
def ble_discovery() -> BleDiscovery:
    description = MagicMock()
    description.name = "Test"
    description.address = "AA:BB:CC:DD:EE:FF"
    return BleDiscovery(BleController(CharacteristicCacheMemory()), _device(), description, None)


# --- check / apply / remove -------------------------------------------------


def test_installed_version_is_supported(hk_patch) -> None:
    result = hk_patch.check()
    assert result.status is hk_patch.PatchStatus.PATCHED, result.reason
    assert result.version in ("4.0.0", "4.0.1")


def test_apply_is_idempotent_and_removable(hk_patch) -> None:
    original_close = BlePairing.__dict__["_close_while_locked"]
    original_establish = pairing_mod.establish_connection

    assert hk_patch.apply().status is hk_patch.PatchStatus.PATCHED
    patched_close = BlePairing.__dict__["_close_while_locked"]
    assert patched_close is not original_close
    assert pairing_mod.establish_connection.__wrapped__ is original_establish

    # A second apply neither re-wraps nor reports "already fixed".
    assert hk_patch.apply().status is hk_patch.PatchStatus.PATCHED
    assert BlePairing.__dict__["_close_while_locked"] is patched_close
    assert pairing_mod.establish_connection.__wrapped__ is original_establish

    hk_patch.remove()
    assert BlePairing.__dict__["_close_while_locked"] is original_close
    assert pairing_mod.establish_connection is original_establish
    assert discovery_mod.establish_connection is connection_mod.establish_connection
    assert not hk_patch.is_applied()


def _buggy(hk_patch):
    (source,) = hk_patch.BUGGY_SOURCES
    return source


def test_changed_source_is_not_patched(hk_patch) -> None:
    source = _buggy(hk_patch)
    changed = hk_patch.VerifiedSource("test", source.versions, {**source.methods, "BleDiscovery._close": "0" * 64})
    with patch.object(hk_patch, "BUGGY_SOURCES", [changed]):
        result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.UNSUPPORTED
    assert "BleDiscovery._close" in result.reason
    assert not hk_patch.is_applied()


def test_unknown_version_with_same_source_is_not_patched(hk_patch) -> None:
    with patch.object(hk_patch.importlib.metadata, "version", return_value="4.0.2"):
        result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.UNSUPPORTED
    assert "4.0.2" in result.reason
    assert "same source, new version" in result.reason
    assert not hk_patch.is_applied()


def test_missing_method_is_unsupported(hk_patch, monkeypatch) -> None:
    monkeypatch.delattr(BleDiscovery, "_close")
    result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.UNSUPPORTED
    assert "unexpected layout" in result.reason
    assert "BleDiscovery._close" in result.reason
    assert not hk_patch.is_applied()


def test_verified_fixed_source_is_already_fixed(hk_patch) -> None:
    source = _buggy(hk_patch)
    fixed = hk_patch.VerifiedSource("pretend fixed", source.versions, source.methods)
    with patch.object(hk_patch, "BUGGY_SOURCES", []), patch.object(hk_patch, "FIXED_SOURCES", [fixed]):
        result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.ALREADY_FIXED
    assert not hk_patch.is_applied()


def test_fixed_source_requires_its_helpers(hk_patch) -> None:
    """A fixed signature whose release helper is missing/changed does not match."""
    source = _buggy(hk_patch)
    fixed = hk_patch.VerifiedSource(
        "pretend fixed",
        source.versions,
        {**source.methods, "BlePairing._async_release_stale_client": "0" * 64},
    )
    with patch.object(hk_patch, "BUGGY_SOURCES", []), patch.object(hk_patch, "FIXED_SOURCES", [fixed]):
        result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.UNSUPPORTED


async def _fixed_close_while_locked(self) -> None:
    if not self.client:
        return
    await self.client.disconnect()
    self.client = None


def test_unverified_partial_upstream_fix_is_unsupported(hk_patch) -> None:
    """Only the close path fixed: must not tell users to uninstall."""
    with patch.object(BlePairing, "_close_while_locked", _fixed_close_while_locked):
        result = hk_patch.apply()
    assert result.status is hk_patch.PatchStatus.UNSUPPORTED
    assert "not been verified" in result.reason
    assert not hk_patch.is_applied()


# --- the bug, unpatched -----------------------------------------------------


async def test_unpatched_aiohomekit_leaks(hk_patch, ble_pairing: BlePairing) -> None:
    """Guard: the installed aiohomekit really has the bug these tests cover."""
    client = _disconnected_client()
    ble_pairing.client = client
    await ble_pairing.close()
    client.disconnect.assert_not_awaited()


# --- behaviour once patched (ported from schellevis/aiohomekit@c4faacb) ------


async def test_close_disconnects_client_already_disconnected_by_accessory(hk_patch, ble_pairing: BlePairing) -> None:
    hk_patch.apply()
    client = _disconnected_client()
    ble_pairing.client = client

    await ble_pairing.close()

    client.disconnect.assert_awaited_once()
    assert ble_pairing.client is None
    assert hk_patch.stats.stale_clients_released == 1


async def test_close_of_connected_client_is_not_counted(hk_patch, ble_pairing: BlePairing) -> None:
    hk_patch.apply()
    client = AsyncMock()
    client.is_connected = True
    ble_pairing.client = client

    await ble_pairing.close()

    client.disconnect.assert_awaited_once()
    assert hk_patch.stats.stale_clients_released == 0


async def test_close_clears_client_when_dbus_connection_died(hk_patch, ble_pairing: BlePairing) -> None:
    hk_patch.apply()
    client = AsyncMock()
    client.is_connected = True
    client.disconnect.side_effect = EOFError("dbus connection died")
    ble_pairing.client = client

    await ble_pairing.close()

    client.disconnect.assert_awaited_once()
    assert ble_pairing.client is None


async def test_ensure_connected_releases_stale_client(hk_patch, ble_pairing: BlePairing) -> None:
    hk_patch.apply()
    stale_client = _disconnected_client()
    new_client = AsyncMock()
    ble_pairing.client = stale_client
    ble_pairing.device = _device()

    with patch.object(connection_mod, "retry_establish_connection", return_value=new_client) as connect:
        async with ble_pairing._config_lock:
            assert await ble_pairing._ensure_connected() is True

    stale_client.disconnect.assert_awaited_once()
    connect.assert_awaited_once()
    assert ble_pairing.client is new_client
    assert hk_patch.stats.stale_clients_released == 1


async def test_ensure_connected_survives_failing_release(hk_patch, ble_pairing: BlePairing) -> None:
    hk_patch.apply()
    stale_client = _disconnected_client()
    stale_client.disconnect.side_effect = EOFError("dbus connection died")
    new_client = AsyncMock()
    ble_pairing.client = stale_client
    ble_pairing.device = _device()

    with patch.object(connection_mod, "retry_establish_connection", return_value=new_client):
        async with ble_pairing._config_lock:
            assert await ble_pairing._ensure_connected() is True

    assert ble_pairing.client is new_client


async def test_ensure_connected_without_previous_client(hk_patch, ble_pairing: BlePairing) -> None:
    hk_patch.apply()
    new_client = AsyncMock()
    ble_pairing.device = _device()

    with patch.object(connection_mod, "retry_establish_connection", return_value=new_client):
        async with ble_pairing._config_lock:
            assert await ble_pairing._ensure_connected() is True

    assert ble_pairing.client is new_client
    assert hk_patch.stats.stale_clients_released == 0


async def test_discovery_close_disconnects_already_disconnected_client(hk_patch, ble_discovery: BleDiscovery) -> None:
    hk_patch.apply()
    client = _disconnected_client()
    ble_discovery.client = client

    await ble_discovery._close()

    client.disconnect.assert_awaited_once()
    assert ble_discovery.client is None


async def test_discovery_ensure_connected_releases_stale_client(hk_patch, ble_discovery: BleDiscovery) -> None:
    hk_patch.apply()
    stale_client = _disconnected_client()
    new_client = AsyncMock()
    ble_discovery.client = stale_client

    with patch.object(connection_mod, "retry_establish_connection", return_value=new_client):
        await ble_discovery._ensure_connected()

    stale_client.disconnect.assert_awaited_once()
    assert ble_discovery.client is new_client


async def test_discovery_close_during_stale_release_closes_replacement(hk_patch, ble_discovery: BleDiscovery) -> None:
    """Like the fork, discovery keeps the stale client until it is released.

    A concurrent _close() that arrives meanwhile must not return early; it
    queues on the lock and closes the replacement client.
    """
    hk_patch.apply()
    release = asyncio.Event()
    stale_client = _disconnected_client()

    async def slow_disconnect() -> None:
        await release.wait()

    stale_client.disconnect.side_effect = slow_disconnect
    new_client = AsyncMock()
    new_client.is_connected = True
    ble_discovery.client = stale_client

    with patch.object(connection_mod, "retry_establish_connection", return_value=new_client):
        connect = asyncio.create_task(ble_discovery._ensure_connected())
        await asyncio.sleep(0)
        assert ble_discovery.client is stale_client
        close = asyncio.create_task(ble_discovery._close())
        await asyncio.sleep(0)
        release.set()
        await connect
        await close

    new_client.disconnect.assert_awaited_once()
    assert ble_discovery.client is None
