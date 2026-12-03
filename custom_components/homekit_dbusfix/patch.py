"""Runtime patch for the aiohomekit BLE D-Bus connection leak.

aiohomekit only calls ``BleakClient.disconnect()`` when ``is_connected`` is
True. When the accessory closes the connection itself, ``is_connected`` is
already False, so ``disconnect()`` is skipped. bleak only releases its system
D-Bus connection in ``disconnect()``, so every such session leaks one D-Bus
connection until the per-user limit is reached
(home-assistant/core#179152).

This module applies the fix from schellevis/aiohomekit@c4faacb at runtime:

* ``BlePairing._close_while_locked`` and ``BleDiscovery._close`` call
  ``disconnect()`` whenever there is a client, connected or not.
* Before ``_ensure_connected`` replaces a client that the accessory has
  disconnected, the stale client is disconnected first. This is done by
  wrapping the module-level ``establish_connection`` used by ``pairing.py``
  and ``discovery.py``: it is called with the owner's bound
  ``_async_disconnected`` callback while the owner's ``_connection_lock`` is
  held, at exactly the point where the upstream fix releases the old client.

The patch is only applied when the source of every method it touches matches
the aiohomekit release it was written against. Any other aiohomekit version
is left alone. This module has no Home Assistant imports so that it can be
tested against aiohomekit directly.
"""

from __future__ import annotations

import enum
import hashlib
import importlib.metadata
import inspect
import logging
import textwrap
from dataclasses import dataclass, field
from typing import Any

_LOGGER = logging.getLogger(__name__)

# SHA-256 of the dedented source of each method we depend on, per supported
# aiohomekit version. Add a version only after checking that the methods are
# unchanged in substance (and still buggy).
SUPPORTED_SOURCES: dict[str, dict[str, str]] = {
    "4.0.1": {
        "BlePairing._ensure_connected": "c10e41634b18f84e20a78e8755ab493b0174168c1fb933eec754823757d31ad2",
        "BlePairing._close_while_locked": "e51b0068327a8b27a1236af4bc8e4695a9ac990691dfdd0ec6145a2aa56a30e3",
        "BleDiscovery._ensure_connected": "dce132b2b4a3db3e3cedad3e7669c2503b19ea647d6342ddd594f24b04057a2e",
        "BleDiscovery._close": "95c5495891bd357064a1757fe4f4091af4617fa59c382f0a175800d8d107e690",
    },
}

# The bug: disconnect() is skipped when the client is no longer connected.
_BUGGY_PATTERN = "not self.client.is_connected"


class PatchStatus(enum.StrEnum):
    """Outcome of :func:`apply`."""

    PATCHED = "patched"
    ALREADY_FIXED = "already_fixed"
    UNSUPPORTED = "unsupported"


@dataclass
class PatchResult:
    status: PatchStatus
    version: str | None
    reason: str = ""


@dataclass
class _State:
    originals: dict[tuple[Any, str], Any] = field(default_factory=dict)
    result: PatchResult | None = None


_state = _State()


@dataclass
class Stats:
    # Clients that were already disconnected by the accessory but still held a
    # D-Bus connection, and that the patch disconnected. Without the patch each
    # of these would have leaked one system D-Bus connection.
    leaks_prevented: int = 0


stats = Stats()


def _fingerprint(func: Any) -> str:
    source = textwrap.dedent(inspect.getsource(func))
    return hashlib.sha256(source.encode()).hexdigest()


def is_applied() -> bool:
    return bool(_state.originals)


def check() -> PatchResult:
    """Decide whether the installed aiohomekit can (and needs to) be patched."""
    if _state.result is not None:
        return _state.result
    try:
        version = importlib.metadata.version("aiohomekit")
        from aiohomekit.controller.ble.discovery import BleDiscovery
        from aiohomekit.controller.ble.pairing import BlePairing
    except Exception as err:  # noqa: BLE001 - anything here means "don't touch"
        return PatchResult(PatchStatus.UNSUPPORTED, None, f"cannot import aiohomekit BLE: {err!r}")

    targets = {
        "BlePairing._ensure_connected": BlePairing._ensure_connected,
        "BlePairing._close_while_locked": BlePairing._close_while_locked,
        "BleDiscovery._ensure_connected": BleDiscovery._ensure_connected,
        "BleDiscovery._close": BleDiscovery._close,
    }
    try:
        close_source = inspect.getsource(BlePairing._close_while_locked)
        prints = {name: _fingerprint(func) for name, func in targets.items()}
    except (OSError, TypeError) as err:
        return PatchResult(PatchStatus.UNSUPPORTED, version, f"cannot read aiohomekit source: {err!r}")

    if _BUGGY_PATTERN not in close_source:
        return PatchResult(
            PatchStatus.ALREADY_FIXED,
            version,
            "BlePairing._close_while_locked no longer skips disconnect() for disconnected clients",
        )

    expected = SUPPORTED_SOURCES.get(version)
    if expected is None:
        return PatchResult(PatchStatus.UNSUPPORTED, version, f"aiohomekit {version} has not been verified")
    changed = sorted(name for name, digest in expected.items() if prints[name] != digest)
    if changed:
        return PatchResult(
            PatchStatus.UNSUPPORTED,
            version,
            f"aiohomekit {version} source differs from the verified release in: {', '.join(changed)}",
        )
    return PatchResult(PatchStatus.PATCHED, version)


def apply() -> PatchResult:
    """Apply the patch if it is safe to do so. Idempotent."""
    if is_applied():
        return check()
    result = check()
    if result.status is not PatchStatus.PATCHED:
        return result

    from aiohomekit.controller.ble import discovery as discovery_mod
    from aiohomekit.controller.ble import pairing as pairing_mod
    from aiohomekit.controller.ble.discovery import BleDiscovery
    from aiohomekit.controller.ble.pairing import BlePairing
    from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS

    def _wrap_establish_connection(original: Any, module_logger: logging.Logger) -> Any:
        async def establish_connection(device, name, disconnected_callback, *args, **kwargs):
            # Called from _ensure_connected with the owner's connection lock
            # held, after it has seen that self.client is not connected.
            owner = getattr(disconnected_callback, "__self__", None)
            stale = getattr(owner, "client", None) if owner is not None else None
            if stale is not None:
                owner.client = None
                stats.leaks_prevented += 1
                try:
                    await stale.disconnect()
                except BLEAK_RETRY_EXCEPTIONS:
                    module_logger.debug("%s: Failed to release stale connection", name)
            return await original(device, name, disconnected_callback, *args, **kwargs)

        establish_connection.__wrapped__ = original  # type: ignore[attr-defined]
        return establish_connection

    async def _pairing_close_while_locked(self) -> None:
        if not self.client:
            return
        # Always call disconnect, even if the accessory already closed the
        # connection: bleak only releases the D-Bus connection in disconnect().
        if not self.client.is_connected:
            stats.leaks_prevented += 1
        try:
            await self.client.disconnect()
        except BLEAK_RETRY_EXCEPTIONS:
            pairing_mod.logger.debug(
                "%s: Failed to close connection, client may have already closed it; rssi=%s",
                self.name,
                self.rssi,
            )
        self.client = None
        self._async_reset_connection_state()
        pairing_mod.logger.debug("%s: Connection closed from close call; rssi=%s", self.name, self.rssi)

    async def _discovery_close(self) -> None:
        if not self.client:
            return
        async with self._connection_lock:
            if not self.client:
                return
            discovery_mod.logger.debug("%s: Disconnecting: %s", self.name, self.rssi)
            if not self.client.is_connected:
                stats.leaks_prevented += 1
            try:
                await self.client.disconnect()
            except BLEAK_RETRY_EXCEPTIONS:
                discovery_mod.logger.debug(
                    "%s: Failed to close connection, client may have already closed it",
                    self.name,
                )
            finally:
                self.client = None

    replacements = [
        (
            pairing_mod,
            "establish_connection",
            _wrap_establish_connection(pairing_mod.establish_connection, pairing_mod.logger),
        ),
        (
            discovery_mod,
            "establish_connection",
            _wrap_establish_connection(discovery_mod.establish_connection, discovery_mod.logger),
        ),
        (BlePairing, "_close_while_locked", _pairing_close_while_locked),
        (BleDiscovery, "_close", _discovery_close),
    ]
    for target, attr, new in replacements:
        _state.originals[(target, attr)] = target.__dict__[attr]
        setattr(target, attr, new)
    _state.result = result

    _LOGGER.info("Patched aiohomekit %s: BLE sessions now always release their D-Bus connection", result.version)
    return result


def remove() -> None:
    """Restore the original aiohomekit functions."""
    for (target, attr), original in _state.originals.items():
        setattr(target, attr, original)
    _state.originals.clear()
    _state.result = None
