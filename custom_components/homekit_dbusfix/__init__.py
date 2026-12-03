"""HomeKit BLE D-Bus leak fix.

Patches aiohomekit at runtime so HomeKit-over-Bluetooth sessions always
release their system D-Bus connection. See patch.py for details.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from . import patch
from .const import DOMAIN, UPSTREAM_ISSUE
from .coordinator import FixCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Reading aiohomekit's source and importing it is blocking I/O.
    result = await hass.async_add_executor_job(patch.apply)

    ir.async_delete_issue(hass, DOMAIN, "unsupported")
    ir.async_delete_issue(hass, DOMAIN, "already_fixed")

    if result.status is patch.PatchStatus.UNSUPPORTED:
        _LOGGER.warning("Not patching aiohomekit: %s", result.reason)
        ir.async_create_issue(
            hass,
            DOMAIN,
            "unsupported",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="unsupported",
            translation_placeholders={"version": result.version or "?", "reason": result.reason},
            learn_more_url=UPSTREAM_ISSUE,
        )
    elif result.status is patch.PatchStatus.ALREADY_FIXED:
        _LOGGER.info("aiohomekit %s already contains the D-Bus leak fix; nothing to do", result.version)
        ir.async_create_issue(
            hass,
            DOMAIN,
            "already_fixed",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="already_fixed",
            translation_placeholders={"version": result.version or "?"},
        )

    coordinator = FixCoordinator(hass, entry, result)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_shutdown()
    patch.remove()
    ir.async_delete_issue(hass, DOMAIN, "unsupported")
    ir.async_delete_issue(hass, DOMAIN, "already_fixed")
    return True
