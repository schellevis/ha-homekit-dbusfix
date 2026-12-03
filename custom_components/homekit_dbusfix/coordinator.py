"""Polls the patch state and the HA process' D-Bus connection count."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from . import patch
from .const import DOMAIN
from .dbus_stats import DbusConnectionCounter, DbusUnavailable

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(minutes=5)


@dataclass
class FixData:
    status: patch.PatchStatus
    aiohomekit_version: str | None
    reason: str
    leaks_prevented: int
    dbus_connections: int | None
    dbus_error: str | None


class FixCoordinator(DataUpdateCoordinator[FixData]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, result: patch.PatchResult) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=UPDATE_INTERVAL)
        self.result = result
        self.counter = DbusConnectionCounter()

    async def _async_update_data(self) -> FixData:
        count: int | None = None
        error: str | None = None
        try:
            count = await self.counter.async_count()
        except DbusUnavailable as err:
            error = str(err)
            _LOGGER.debug("Cannot count D-Bus connections: %s", err)
        return FixData(
            status=self.result.status,
            aiohomekit_version=self.result.version,
            reason=self.result.reason,
            leaks_prevented=patch.stats.leaks_prevented,
            dbus_connections=count,
            dbus_error=error,
        )

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        await self.counter.async_close()
