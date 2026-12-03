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
        [DbusConnectionsSensor(coordinator), LeaksPreventedSensor(coordinator), PatchStatusSensor(coordinator)]
    )


class DbusConnectionsSensor(FixEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:connection"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "dbus_connections")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.dbus_connections is not None

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.dbus_connections


class LeaksPreventedSensor(FixEntity, SensorEntity):
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:shield-check"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "leaks_prevented")

    @property
    def native_value(self) -> int:
        return self.coordinator.data.leaks_prevented


class PatchStatusSensor(FixEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = tuple(s.value for s in patch.PatchStatus)

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "patch_status")

    @property
    def native_value(self) -> str:
        return self.coordinator.data.status.value

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data
        return {"aiohomekit_version": data.aiohomekit_version, "reason": data.reason or None}
