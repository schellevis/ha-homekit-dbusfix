"""Problem sensor: OK while the leak is fixed and D-Bus usage is healthy."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import patch
from .entity import FixEntity

# dbus-daemon's default per-user limit on the system bus is 256 connections.
# The limit counts every process of the user, so the warning threshold is
# applied to the per-user count. Home Assistant normally holds a handful.
DBUS_CONNECTIONS_PROBLEM = 200


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([FixProblemSensor(entry.runtime_data)])


class FixProblemSensor(FixEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "status")

    def _problem(self) -> str | None:
        data = self.coordinator.data
        if data.status is patch.PatchStatus.UNSUPPORTED:
            return f"patch not applied: {data.reason}"
        if data.dbus_lost:
            return f"system D-Bus can no longer be queried (limit reached?): {data.dbus_error}"
        if data.dbus_same_user is not None and data.dbus_same_user >= DBUS_CONNECTIONS_PROBLEM:
            return f"{data.dbus_same_user} system D-Bus connections for Home Assistant's user"
        return None

    @property
    def is_on(self) -> bool | None:
        if self._problem() is not None:
            return True
        if self.coordinator.data.dbus_unknown:
            return None  # the bus exists but never answered: can't tell
        return False

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data
        return {
            "problem": self._problem(),
            "patch_status": data.status.value,
            "dbus_connections": data.dbus_process,
            "dbus_connections_user": data.dbus_same_user,
            "dbus_connections_problem_threshold": DBUS_CONNECTIONS_PROBLEM,
            "dbus_error": data.dbus_error,
        }
