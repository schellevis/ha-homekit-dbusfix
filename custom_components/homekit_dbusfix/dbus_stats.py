"""Count the system D-Bus connections held by the Home Assistant process.

The leak shows up as an ever-growing number of system bus connections owned by
the HA process, until dbus-daemon's per-user limit is hit. We ask dbus-daemon
for the credentials of every connection and count the ones whose ProcessID is
ours. Our own PID is taken from dbus-daemon's view of the connection we use for
this query, so it is correct even when HA runs in a container with its own PID
namespace. The query connection itself is excluded from the count.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

_LOGGER = logging.getLogger(__name__)

_DBUS = {
    "destination": "org.freedesktop.DBus",
    "path": "/org/freedesktop/DBus",
    "interface": "org.freedesktop.DBus",
}
_BATCH = 32


class DbusUnavailable(Exception):
    """The system bus cannot be queried."""


class DbusConnectionCounter:
    def __init__(self) -> None:
        self._bus: Any = None
        self._pid: int | None = None

    async def _call(self, member: str, signature: str = "", body: list | None = None) -> Any:
        from dbus_fast import Message, MessageType

        reply = await self._bus.call(Message(member=member, signature=signature, body=body or [], **_DBUS))
        if reply is None or reply.message_type == MessageType.ERROR:
            return None
        return reply.body[0]

    async def _pid_of(self, name: str) -> int | None:
        creds = await self._call("GetConnectionCredentials", "s", [name])
        if not creds or "ProcessID" not in creds:
            return None
        return int(creds["ProcessID"].value)

    async def _ensure_bus(self) -> None:
        if self._bus is not None and self._bus.connected:
            return
        try:
            from dbus_fast import BusType
            from dbus_fast.aio import MessageBus

            self._bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        except Exception as err:  # no bus, no permission or no dbus-fast
            self._bus = None
            raise DbusUnavailable(repr(err)) from err
        self._pid = await self._pid_of(self._bus.unique_name)
        if self._pid is None:
            await self.async_close()
            raise DbusUnavailable("dbus-daemon does not report our ProcessID")

    async def async_count(self) -> int:
        """Return the number of system bus connections of this process."""
        await self._ensure_bus()
        try:
            return await self._count()
        except DbusUnavailable:
            raise
        except Exception as err:  # connection dropped mid-query; reconnect next time
            await self.async_close()
            raise DbusUnavailable(repr(err)) from err

    async def _count(self) -> int:
        names = await self._call("ListNames")
        if names is None:
            raise DbusUnavailable("ListNames failed")
        unique = [n for n in names if n.startswith(":") and n != self._bus.unique_name]
        count = 0
        for i in range(0, len(unique), _BATCH):
            # Connections may disappear between ListNames and this call; those
            # return an error reply and are not counted.
            pids = await asyncio.gather(*(self._pid_of(n) for n in unique[i : i + _BATCH]))
            count += sum(1 for pid in pids if pid == self._pid)
        return count

    async def async_close(self) -> None:
        if self._bus is not None:
            self._bus.disconnect()
            self._bus = None
