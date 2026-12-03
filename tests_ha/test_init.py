"""Integration tests in a real Home Assistant instance."""

from __future__ import annotations

from unittest.mock import patch

from aiohomekit.controller.ble.pairing import BlePairing
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.homekit_dbusfix import patch as hk_patch
from custom_components.homekit_dbusfix.const import DOMAIN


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
    original = BlePairing.__dict__["_close_while_locked"]
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert BlePairing.__dict__["_close_while_locked"] is not original
    assert not ir.async_get(hass).issues

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert BlePairing.__dict__["_close_while_locked"] is original


async def test_unsupported_version_raises_repair_issue(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)

    with patch.object(hk_patch.importlib.metadata, "version", return_value="9.9.9"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert not hk_patch.is_applied()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "unsupported")
    assert issue is not None
    assert issue.translation_placeholders["version"] == "9.9.9"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, "unsupported") is None


def _entity_id(hass: HomeAssistant, platform: str, entry: MockConfigEntry, key: str) -> str:
    from homeassistant.helpers import entity_registry as er

    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}")
    assert entity_id is not None, key
    return entity_id


async def _setup(hass: HomeAssistant, count) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    kwargs = {"side_effect": count} if isinstance(count, Exception) else {"return_value": count}
    with patch("custom_components.homekit_dbusfix.coordinator.DbusConnectionCounter.async_count", **kwargs):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_entities_when_fix_works(hass: HomeAssistant) -> None:
    hk_patch.stats.leaks_prevented = 3
    entry = await _setup(hass, 7)

    problem = hass.states.get(_entity_id(hass, "binary_sensor", entry, "fix_problem"))
    assert problem.state == "off"
    assert problem.attributes["device_class"] == "problem"
    assert problem.attributes["patch_status"] == "patched"
    assert hass.states.get(_entity_id(hass, "sensor", entry, "dbus_connections")).state == "7"
    assert hass.states.get(_entity_id(hass, "sensor", entry, "leaks_prevented")).state == "3"
    status = hass.states.get(_entity_id(hass, "sensor", entry, "patch_status"))
    assert status.state == "patched"
    assert status.attributes["aiohomekit_version"] == "4.0.1"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_problem_when_connections_pile_up(hass: HomeAssistant) -> None:
    entry = await _setup(hass, 230)
    problem = hass.states.get(_entity_id(hass, "binary_sensor", entry, "fix_problem"))
    assert problem.state == "on"
    assert "230" in problem.attributes["problem"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_problem_when_patch_not_applied(hass: HomeAssistant) -> None:
    with patch.object(hk_patch.importlib.metadata, "version", return_value="9.9.9"):
        entry = await _setup(hass, 7)
    problem = hass.states.get(_entity_id(hass, "binary_sensor", entry, "fix_problem"))
    assert problem.state == "on"
    assert "not applied" in problem.attributes["problem"]
    assert hass.states.get(_entity_id(hass, "sensor", entry, "patch_status")).state == "unsupported"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_without_system_bus_connection_sensor_is_unavailable(hass: HomeAssistant) -> None:
    from custom_components.homekit_dbusfix.dbus_stats import DbusUnavailable

    entry = await _setup(hass, DbusUnavailable("no bus"))
    assert hass.states.get(_entity_id(hass, "sensor", entry, "dbus_connections")).state == "unavailable"
    problem = hass.states.get(_entity_id(hass, "binary_sensor", entry, "fix_problem"))
    assert problem.state == "off"
    assert problem.attributes["dbus_error"] == "no bus"
    assert await hass.config_entries.async_unload(entry.entry_id)
