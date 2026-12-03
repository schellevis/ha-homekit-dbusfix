"""Count the system D-Bus connections held by the Home Assistant process.

The leak shows up as an ever-growing number of system bus connections owned by
the HA process, until dbus-daemon's per-user limit is hit. We ask dbus-daemon
for the credentials of every connection and count the ones whose ProcessID is
ours, and the ones with our UnixUserID (the limit is per user). Our own PID and
UID are taken from dbus-daemon's view of the connection we use for this query,
so they are correct even when HA runs in a container with its own PID
namespace. The query connection itself is excluded from both counts.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

_LOGGER = logging.getLogger(__name__)

_DBUS = {
    "destination": "org.freedesktop.DBus",
    "path": "/org/freedesktop/DBus",
    "interface": "org.freedesktop.DBus",
}
_BATCH = 32
# Upper bound for one complete sample (connect + ~300 calls). dbus-fast's
# call() has no timeout of its own.
SAMPLE_TIMEOUT = 30
# A peer that disconnected between ListNames and our credentials call.
_VANISHED = {"org.freedesktop.DBus.Error.NameHasNoOwner"}


class DbusUnavailable(Exception):
    """The system bus cannot be queried, or the sample is not trustworthy."""


class DbusLimitReached(DbusUnavailable):
    """dbus-daemon refused our connection because a limit was exceeded."""


@dataclass
class DbusSample:
    process: int  # connections of the HA process
    same_user: int  # connections of any process with HA's UID


class _Vanished(Exception):
    pass


class DbusConnectionCounter:
    def __init__(self) -> None:
        self._bus: Any = None
        self._pid: int | None = None
        self._uid: int | None = None

    async def _call(self, member: str, signature: str = "", body: list | None = None) -> Any:
        from dbus_fast import Message, MessageType

        reply = await self._bus.call(Message(member=member, signature=signature, body=body or [], **_DBUS))
        if reply is None:
            raise DbusUnavailable(f"{member}: no reply")
        if reply.message_type == MessageType.ERROR:
            if reply.error_name in _VANISHED:
                raise _Vanished
            raise DbusUnavailable(f"{member}: {reply.error_name}: {reply.body}")
        return reply.body[0]

    async def _credentials(self, name: str) -> tuple[int | None, int | None] | None:
        try:
            creds = await self._call("GetConnectionCredentials", "s", [name])
        except _Vanished:
            return None
        pid = creds.get("ProcessID")
        uid = creds.get("UnixUserID")
        return (int(pid.value) if pid else None, int(uid.value) if uid else None)

    async def _ensure_bus(self) -> None:
        if self._bus is not None and self._bus.connected:
            return
        await self.async_close()
        try:
            from dbus_fast import BusType
            from dbus_fast.aio import MessageBus

            self._bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        except Exception as err:  # no bus, no permission, limit reached, no dbus-fast
            self._bus = None
            if "LimitsExceeded" in repr(err):
                raise DbusLimitReached(repr(err)) from err
            raise DbusUnavailable(repr(err)) from err
        own = await self._credentials(self._bus.unique_name)
        if own is None or own[0] is None:
            raise DbusUnavailable("dbus-daemon does not report our ProcessID")
        self._pid, self._uid = own

    async def async_sample(self) -> DbusSample:
        """Count this process' (and this user's) system bus connections."""
        try:
            async with asyncio.timeout(SAMPLE_TIMEOUT):
                await self._ensure_bus()
                return await self._sample()
        except Exception as err:
            # Drop the connection on any failure; the next sample reconnects.
            await self.async_close()
            if isinstance(err, DbusUnavailable):
                raise
            raise DbusUnavailable(repr(err) if not isinstance(err, TimeoutError) else "timed out") from err

    async def _sample(self) -> DbusSample:
        names = await self._call("ListNames")
        unique = [n for n in names if n.startswith(":") and n != self._bus.unique_name]
        process = same_user = 0
        for i in range(0, len(unique), _BATCH):
            for creds in await asyncio.gather(*(self._credentials(n) for n in unique[i : i + _BATCH])):
                if creds is None:
                    continue
                pid, uid = creds
                process += pid == self._pid
                same_user += uid is not None and uid == self._uid
        return DbusSample(process=process, same_user=same_user)

    async def async_close(self) -> None:
        bus, self._bus = self._bus, None
        self._pid = self._uid = None
        if bus is not None:
            bus.disconnect()
