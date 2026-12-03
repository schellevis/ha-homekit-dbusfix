from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from dbus_fast import MessageType, Variant

NO_OWNER = "org.freedesktop.DBus.Error.NameHasNoOwner"


class FakeBus:
    """Answers ListNames and GetConnectionCredentials like dbus-daemon.

    creds maps a unique name to (pid, uid), or to an error name string.
    """

    def __init__(self, creds: dict[str, tuple[int, int | None] | str], unique_name: str = ":1.10") -> None:
        self.unique_name = unique_name
        self._init(creds)

    def _init(self, creds) -> None:
        self.creds = creds
        self.names = [*creds, "org.bluez", "org.freedesktop.DBus"]
        self.connected = True
        self.disconnects = 0
        self.hang = False

    async def call(self, msg):
        if self.hang:
            await asyncio.Event().wait()
        if msg.member == "ListNames":
            return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[self.names])
        assert msg.member == "GetConnectionCredentials"
        value = self.creds.get(msg.body[0], NO_OWNER)
        if isinstance(value, str):
            return SimpleNamespace(message_type=MessageType.ERROR, error_name=value, body=["error"])
        pid, uid = value
        creds = {"ProcessID": Variant("u", pid)}
        if uid is not None:
            creds["UnixUserID"] = Variant("u", uid)
        return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[creds])

    def disconnect(self) -> None:
        self.connected = False
        self.disconnects += 1


@pytest.fixture
def system_bus(monkeypatch):
    """Make MessageBus(...).connect() return the FakeBus set on this fixture."""
    import dbus_fast.aio

    holder = SimpleNamespace(bus=None, connects=0)

    class Factory:
        def __init__(self, **kwargs) -> None:
            pass

        async def connect(self):
            holder.connects += 1
            if isinstance(holder.bus, Exception):
                raise holder.bus
            holder.bus.connected = True
            return holder.bus

    monkeypatch.setattr(dbus_fast.aio, "MessageBus", Factory)
    return holder


async def test_counts_own_process_and_user_excluding_query_connection(dbus_stats, system_bus) -> None:
    system_bus.bus = FakeBus(
        {
            ":1.10": (4242, 0),  # the counter itself
            ":1.11": (4242, 0),
            ":1.12": (4242, 0),
            ":1.13": (1, 0),  # other root process
            ":1.14": (77, 1000),  # other user
            ":1.15": NO_OWNER,  # vanished meanwhile
        }
    )
    sample = await dbus_stats.DbusConnectionCounter().async_sample()
    assert (sample.process, sample.same_user) == (2, 3)


async def test_counts_many_connections_in_batches(dbus_stats, system_bus) -> None:
    creds = {":1.10": (7, 0), **{f":2.{i}": (7, 0) for i in range(250)}, **{f":3.{i}": (8, 5) for i in range(50)}}
    system_bus.bus = FakeBus(creds)
    sample = await dbus_stats.DbusConnectionCounter().async_sample()
    assert (sample.process, sample.same_user) == (250, 250)


async def test_other_error_reply_invalidates_sample(dbus_stats, system_bus) -> None:
    system_bus.bus = FakeBus({":1.10": (7, 0), ":1.11": "org.freedesktop.DBus.Error.AccessDenied"})
    counter = dbus_stats.DbusConnectionCounter()
    with pytest.raises(dbus_stats.DbusUnavailable, match="AccessDenied"):
        await counter.async_sample()
    assert system_bus.bus.disconnects == 1


async def test_close_disconnects_once(dbus_stats, system_bus) -> None:
    system_bus.bus = FakeBus({":1.10": (1, 0)})
    counter = dbus_stats.DbusConnectionCounter()
    await counter.async_sample()
    await counter.async_sample()
    assert system_bus.connects == 1
    await counter.async_close()
    await counter.async_close()
    assert system_bus.bus.disconnects == 1


async def test_no_system_bus_raises_unavailable(dbus_stats, system_bus) -> None:
    system_bus.bus = FileNotFoundError("/run/dbus/system_bus_socket")
    with pytest.raises(dbus_stats.DbusUnavailable) as exc:
        await dbus_stats.DbusConnectionCounter().async_sample()
    assert exc.value.no_bus
    assert not isinstance(exc.value, dbus_stats.DbusLimitReached)


async def test_refused_during_auth_is_not_no_bus(dbus_stats, system_bus) -> None:
    system_bus.bus = EOFError()
    with pytest.raises(dbus_stats.DbusUnavailable) as exc:
        await dbus_stats.DbusConnectionCounter().async_sample()
    assert not exc.value.no_bus


async def test_hello_error_reply_is_detected(dbus_stats, system_bus) -> None:
    """dbus-fast stores an error reply to Hello as unique_name."""
    bus = FakeBus({}, unique_name="The maximum number of active connections for UID 0 (256) has been reached")
    system_bus.bus = bus
    with pytest.raises(dbus_stats.DbusLimitReached):
        await dbus_stats.DbusConnectionCounter().async_sample()
    assert bus.disconnects == 1


async def test_limits_exceeded_error_reply(dbus_stats, system_bus) -> None:
    system_bus.bus = FakeBus({":1.10": (7, 0), ":1.11": "org.freedesktop.DBus.Error.LimitsExceeded"})
    with pytest.raises(dbus_stats.DbusLimitReached):
        await dbus_stats.DbusConnectionCounter().async_sample()


async def test_unknown_uid_gives_no_user_count(dbus_stats, system_bus) -> None:
    system_bus.bus = FakeBus({":1.10": (7, None), ":1.11": (7, None)})
    sample = await dbus_stats.DbusConnectionCounter().async_sample()
    assert (sample.process, sample.same_user) == (1, None)


async def test_limit_exceeded_on_connect(dbus_stats, system_bus) -> None:
    system_bus.bus = Exception("org.freedesktop.DBus.Error.LimitsExceeded: The maximum number of active connections")
    with pytest.raises(dbus_stats.DbusLimitReached):
        await dbus_stats.DbusConnectionCounter().async_sample()


async def test_hanging_bus_times_out_and_reconnects(dbus_stats, system_bus, monkeypatch) -> None:
    monkeypatch.setattr(dbus_stats, "SAMPLE_TIMEOUT", 0.05)
    bus = FakeBus({":1.10": (5, 0), ":1.11": (5, 0)})
    system_bus.bus = bus
    counter = dbus_stats.DbusConnectionCounter()
    assert (await counter.async_sample()).process == 1

    bus.hang = True
    with pytest.raises(dbus_stats.DbusUnavailable, match="timed out"):
        await counter.async_sample()
    assert bus.disconnects == 1

    bus.hang = False
    assert (await counter.async_sample()).process == 1
    assert system_bus.connects == 2


async def test_connection_error_during_query_reconnects_next_time(dbus_stats, system_bus) -> None:
    bus = FakeBus({":1.10": (5, 0), ":1.11": (5, 0)})
    system_bus.bus = bus
    counter = dbus_stats.DbusConnectionCounter()
    assert (await counter.async_sample()).process == 1
    original_call = bus.call

    async def broken(msg):
        raise EOFError("bus went away")

    bus.call = broken
    with pytest.raises(dbus_stats.DbusUnavailable):
        await counter.async_sample()
    assert bus.disconnects == 1

    bus.call = original_call
    assert (await counter.async_sample()).process == 1
