from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import patch
from .entity import FixEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [
            DbusConnectionsSensor(coordinator, "dbus_connections", "dbus_process"),
            DbusConnectionsSensor(coordinator, "dbus_connections_user", "dbus_same_user"),
            StaleClientsReleasedSensor(coordinator),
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


class StaleClientsReleasedSensor(FixEntity, SensorEntity):
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:broom"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "stale_clients_released")

    @property
    def native_value(self) -> int:
        return self.coordinator.data.stale_clients_released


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
