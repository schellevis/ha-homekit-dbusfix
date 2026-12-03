from __future__ import annotations

from types import SimpleNamespace

import pytest
from dbus_fast import MessageType, Variant


class FakeBus:
    """Answers ListNames and GetConnectionCredentials like dbus-daemon."""

    unique_name = ":1.10"

    def __init__(self, pids: dict[str, int | None], names: list[str] | None = None) -> None:
        self.pids = pids
        self.names = names if names is not None else [*pids, "org.bluez", "org.freedesktop.DBus"]
        self.connected = True
        self.disconnects = 0

    async def call(self, msg):
        if msg.member == "ListNames":
            return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[self.names])
        assert msg.member == "GetConnectionCredentials"
        pid = self.pids.get(msg.body[0])
        if pid is None:
            return SimpleNamespace(message_type=MessageType.ERROR, body=["name has no owner"])
        return SimpleNamespace(
            message_type=MessageType.METHOD_RETURN,
            body=[{"ProcessID": Variant("u", pid), "UnixUserID": Variant("u", 0)}],
        )

    def disconnect(self) -> None:
        self.connected = False
        self.disconnects += 1


def _counter(dbus_stats, bus: FakeBus):
    counter = dbus_stats.DbusConnectionCounter()

    async def connect() -> None:
        if counter._bus is None or not counter._bus.connected:
            counter._bus = bus
            bus.connected = True
            counter._pid = await counter._pid_of(bus.unique_name)

    counter._ensure_bus = connect
    return counter


async def test_counts_only_own_process_excluding_query_connection(dbus_stats) -> None:
    bus = FakeBus({":1.10": 4242, ":1.11": 4242, ":1.12": 4242, ":1.13": 1, ":1.14": None})
    counter = _counter(dbus_stats, bus)
    assert await counter.async_count() == 2


async def test_counts_many_connections_in_batches(dbus_stats) -> None:
    pids = {":1.10": 7, **{f":2.{i}": 7 for i in range(250)}, **{f":3.{i}": 8 for i in range(50)}}
    counter = _counter(dbus_stats, FakeBus(pids))
    assert await counter.async_count() == 250


async def test_close_disconnects_once(dbus_stats) -> None:
    bus = FakeBus({":1.10": 1})
    counter = _counter(dbus_stats, bus)
    await counter.async_count()
    await counter.async_close()
    await counter.async_close()
    assert bus.disconnects == 1


async def test_no_system_bus_raises_unavailable(dbus_stats, monkeypatch) -> None:
    import dbus_fast.aio

    class NoBus:
        def __init__(self, **kwargs) -> None:
            pass

        async def connect(self):
            raise FileNotFoundError("/run/dbus/system_bus_socket")

    monkeypatch.setattr(dbus_fast.aio, "MessageBus", NoBus)
    counter = dbus_stats.DbusConnectionCounter()
    with pytest.raises(dbus_stats.DbusUnavailable):
        await counter.async_count()


async def test_connection_error_during_query_reconnects_next_time(dbus_stats) -> None:
    bus = FakeBus({":1.10": 5, ":1.11": 5})
    counter = _counter(dbus_stats, bus)
    assert await counter.async_count() == 1
    original_call = bus.call

    async def broken(msg):
        raise EOFError("bus went away")

    bus.call = broken
    with pytest.raises(dbus_stats.DbusUnavailable):
        await counter.async_count()
    assert bus.disconnects == 1

    bus.call = original_call
    assert await counter.async_count() == 1
