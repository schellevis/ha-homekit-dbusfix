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
