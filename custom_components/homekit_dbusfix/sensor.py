from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import patch
from .const import DOMAIN
from .entity import FixEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    # v0.1.x had a "stale clients released" counter; PR #615's code has none.
    registry = er.async_get(hass)
    if old := registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_stale_clients_released"):
        registry.async_remove(old)
    async_add_entities(
        [
            DbusConnectionsSensor(coordinator, "dbus_connections", "dbus_process"),
            DbusConnectionsSensor(coordinator, "dbus_connections_user", "dbus_same_user"),
            PatchStatusSensor(coordinator),
        ]
    )


class DbusConnectionsSensor(FixEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:connection"

    def __init__(self, coordinator, key: str, field: str) -> None:
        super().__init__(coordinator, key)
        self._field = field

    @property
    def available(self) -> bool:
        return super().available and getattr(self.coordinator.data, self._field) is not None

    @property
    def native_value(self) -> int | None:
        return getattr(self.coordinator.data, self._field)


class PatchStatusSensor(FixEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "patch_status")
        self._attr_options = [s.value for s in patch.PatchStatus]

    @property
    def native_value(self) -> str:
        return self.coordinator.data.status.value

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data
        return {"aiohomekit_version": data.aiohomekit_version, "reason": data.reason or None}
