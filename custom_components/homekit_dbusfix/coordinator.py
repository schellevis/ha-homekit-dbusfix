"""Polls the patch state and the D-Bus connection counts."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from . import patch
from .const import DOMAIN
from .dbus_stats import DbusConnectionCounter, DbusLimitReached, DbusUnavailable

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(minutes=5)
# After the bus has worked, this many failed samples in a row count as "lost"
# (one timeout or hiccup should not raise an alarm).
LOST_AFTER_FAILURES = 2


@dataclass
class FixData:
    status: patch.PatchStatus
    aiohomekit_version: str | None
    reason: str
    stale_clients_released: int
    dbus_process: int | None
    dbus_same_user: int | None
    dbus_error: str | None
    # The bus refused us (limit) or became unreachable after it had worked:
    # both mean the connection count can no longer be trusted to be healthy.
    dbus_lost: bool
    # The bus exists but has never answered: health cannot be determined.
    dbus_unknown: bool


class FixCoordinator(DataUpdateCoordinator[FixData]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, result: patch.PatchResult) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=UPDATE_INTERVAL)
        self.result = result
        self.counter = DbusConnectionCounter()
        self._had_sample = False
        self._failures = 0

    async def _async_update_data(self) -> FixData:
        process = same_user = None
        error = None
        lost = unknown = False
        try:
            sample = await self.counter.async_sample()
        except DbusUnavailable as err:
            error = str(err)
            self._failures += 1
            if isinstance(err, DbusLimitReached):
                lost = True
            elif not err.no_bus:
                if self._had_sample:
                    lost = self._failures >= LOST_AFTER_FAILURES
                else:
                    unknown = True
            _LOGGER.debug("Cannot count D-Bus connections: %s", err)
        else:
            self._had_sample = True
            self._failures = 0
            process, same_user = sample.process, sample.same_user
        return FixData(
            status=self.result.status,
            aiohomekit_version=self.result.version,
            reason=self.result.reason,
            stale_clients_released=patch.stats.stale_clients_released,
            dbus_process=process,
            dbus_same_user=same_user,
            dbus_error=error,
            dbus_lost=lost,
            dbus_unknown=unknown,
        )

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        await self.counter.async_close()
