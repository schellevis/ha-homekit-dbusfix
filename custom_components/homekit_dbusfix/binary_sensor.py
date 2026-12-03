"""Problem sensor: OK while the leak is fixed and HA's D-Bus usage is healthy."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import patch
from .entity import FixEntity

# dbus-daemon's default per-user limit on the system bus is 256 connections.
# Home Assistant normally holds a handful; this many means something leaks.
DBUS_CONNECTIONS_PROBLEM = 200


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([FixProblemSensor(entry.runtime_data)])


class FixProblemSensor(FixEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "fix_problem")

    def _problem(self) -> str | None:
        data = self.coordinator.data
        if data.status is patch.PatchStatus.UNSUPPORTED:
            return f"patch not applied: {data.reason}"
        if data.dbus_connections is not None and data.dbus_connections >= DBUS_CONNECTIONS_PROBLEM:
            return f"Home Assistant holds {data.dbus_connections} system D-Bus connections"
        return None

    @property
    def is_on(self) -> bool:
        return self._problem() is not None

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data
        return {
            "problem": self._problem(),
            "patch_status": data.status.value,
            "dbus_connections": data.dbus_connections,
            "dbus_connections_problem_threshold": DBUS_CONNECTIONS_PROBLEM,
            "dbus_error": data.dbus_error,
        }
