"""Integration tests in a real Home Assistant instance."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.homekit_dbusfix import patch as hk_patch
from custom_components.homekit_dbusfix.const import DOMAIN
from custom_components.homekit_dbusfix.dbus_stats import DbusLimitReached, DbusSample, DbusUnavailable


async def test_config_flow_creates_single_entry(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hk_patch.is_applied()

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hk_patch.is_applied()


async def test_setup_patches_and_unload_restores(hass: HomeAssistant) -> None:
    from aiohomekit.controller.ble import pairing as pairing_mod

    original = pairing_mod.BlePairing
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert pairing_mod.BlePairing is not original
    assert hasattr(pairing_mod, "_ClientLock")
    assert not ir.async_get(hass).issues

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert pairing_mod.BlePairing is original


async def test_unsupported_version_raises_repair_issue(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    with patch.dict(hk_patch.BASE_FILES, {"client.py": "0" * 64}):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert not hk_patch.is_applied()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "unsupported")
    assert issue is not None
    assert "not been verified" in issue.translation_placeholders["reason"]

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, "unsupported") is None


def _entity_id(hass: HomeAssistant, platform: str, entry: MockConfigEntry, key: str) -> str:
    from homeassistant.helpers import entity_registry as er

    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}")
    assert entity_id is not None, key
    return entity_id


def _state(hass: HomeAssistant, platform: str, entry: MockConfigEntry, key: str):
    return hass.states.get(_entity_id(hass, platform, entry, key))


async def _setup(hass: HomeAssistant, sample) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    kwargs = {"side_effect": sample} if isinstance(sample, Exception) else {"return_value": sample}
    with patch("custom_components.homekit_dbusfix.coordinator.DbusConnectionCounter.async_sample", **kwargs):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_entities_when_fix_works(hass: HomeAssistant) -> None:
    entry = await _setup(hass, DbusSample(process=7, same_user=12))

    status = _state(hass, "binary_sensor", entry, "status")
    assert status.entity_id == "binary_sensor.homekit_ble_d_bus_leak_fix_status"
    assert status.state == "off"
    assert status.attributes["device_class"] == "problem"
    assert status.attributes["patch_status"] == "patched"
    assert _state(hass, "sensor", entry, "dbus_connections").state == "7"
    assert _state(hass, "sensor", entry, "dbus_connections_user").state == "12"
    patch_status = _state(hass, "sensor", entry, "patch_status")
    assert patch_status.state == "patched"
    assert patch_status.attributes["options"] == ["patched", "already_fixed", "unsupported"]

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_problem_when_user_connections_pile_up(hass: HomeAssistant) -> None:
    entry = await _setup(hass, DbusSample(process=150, same_user=230))
    status = _state(hass, "binary_sensor", entry, "status")
    assert status.state == "on"
    assert "230" in status.attributes["problem"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_problem_when_patch_not_applied(hass: HomeAssistant) -> None:
    with patch.dict(hk_patch.BASE_FILES, {"client.py": "0" * 64}):
        entry = await _setup(hass, DbusSample(process=7, same_user=7))
    status = _state(hass, "binary_sensor", entry, "status")
    assert status.state == "on"
    assert "not applied" in status.attributes["problem"]
    assert _state(hass, "sensor", entry, "patch_status").state == "unsupported"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_without_system_bus_count_is_unavailable_but_ok(hass: HomeAssistant) -> None:
    entry = await _setup(hass, DbusUnavailable("no bus", no_bus=True))
    assert _state(hass, "sensor", entry, "dbus_connections").state == "unavailable"
    status = _state(hass, "binary_sensor", entry, "status")
    assert status.state == "off"
    assert status.attributes["dbus_error"] == "no bus"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unknown_when_bus_never_answered(hass: HomeAssistant) -> None:
    entry = await _setup(hass, DbusUnavailable("EOFError()"))
    assert _state(hass, "binary_sensor", entry, "status").state == "unknown"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_problem_when_limit_reached(hass: HomeAssistant) -> None:
    entry = await _setup(hass, DbusLimitReached("LimitsExceeded"))
    assert _state(hass, "binary_sensor", entry, "status").state == "on"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_problem_when_bus_lost_after_working(hass: HomeAssistant) -> None:
    entry = await _setup(hass, DbusSample(process=7, same_user=7))
    coordinator = entry.runtime_data
    with patch.object(coordinator.counter, "async_sample", side_effect=DbusUnavailable("EOFError()")):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        # A single failure after the bus worked is not an alarm yet.
        assert _state(hass, "binary_sensor", entry, "status").state == "off"
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    status = _state(hass, "binary_sensor", entry, "status")
    assert status.state == "on"
    assert "no longer be queried" in status.attributes["problem"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_failed_setup_removes_patch(hass: HomeAssistant) -> None:
    from aiohomekit.controller.ble import pairing as pairing_mod

    original = pairing_mod.BlePairing
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    with patch(
        "custom_components.homekit_dbusfix.coordinator.FixCoordinator.async_config_entry_first_refresh",
        side_effect=RuntimeError("boom"),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    assert not hk_patch.is_applied()
    assert pairing_mod.BlePairing is original


async def test_old_counter_entity_is_removed(hass: HomeAssistant) -> None:
    from homeassistant.helpers import entity_registry as er

    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    old = registry.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_stale_clients_released", config_entry=entry)
    with patch(
        "custom_components.homekit_dbusfix.coordinator.DbusConnectionCounter.async_sample",
        return_value=DbusSample(process=1, same_user=1),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert registry.async_get(old.entity_id) is None
    assert await hass.config_entries.async_unload(entry.entry_id)
