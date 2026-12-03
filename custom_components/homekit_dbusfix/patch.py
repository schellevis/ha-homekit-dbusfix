# Portions of this file (the replacement close methods below) are adapted from
# aiohomekit, Copyright 2022 aiohomekit team, licensed under the Apache License,
# Version 2.0, and from the fix in schellevis/aiohomekit@c4faacb.
# Modified to be applied at runtime. See LICENSE and NOTICE.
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
  The order of clearing ``client`` and awaiting ``disconnect()`` follows the
  fork per module (pairing clears first, discovery clears afterwards).

The patch is only applied when the source of every method it touches matches
a verified aiohomekit release (SHA-256 fingerprints). "Already fixed" is only
reported for verified fixed sources. Anything else is left alone and reported
as unsupported. This module has no Home Assistant imports so that it can be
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

# Methods the patch relies on (it replaces or wraps around these).
PATCHED_METHODS = (
    "BlePairing._ensure_connected",
    "BlePairing._close_while_locked",
    "BleDiscovery._ensure_connected",
    "BleDiscovery._close",
)


@dataclass(frozen=True)
class VerifiedSource:
    label: str
    versions: frozenset[str]
    # "Class.method" -> SHA-256 of its dedented source
    methods: dict[str, str]


# Buggy releases this patch was verified against. Both the version and the
# source of every method in PATCHED_METHODS must match: a new release with
# unchanged methods may still have changed what they call. Add entries only
# after reviewing the diff of pairing.py/discovery.py (see README).
BUGGY_SOURCES: list[VerifiedSource] = [
    VerifiedSource(
        "aiohomekit 4.0.0 / 4.0.1",
        frozenset({"4.0.0", "4.0.1"}),
        {
            "BlePairing._ensure_connected": "c10e41634b18f84e20a78e8755ab493b0174168c1fb933eec754823757d31ad2",
            "BlePairing._close_while_locked": "e51b0068327a8b27a1236af4bc8e4695a9ac990691dfdd0ec6145a2aa56a30e3",
            "BleDiscovery._ensure_connected": "dce132b2b4a3db3e3cedad3e7669c2503b19ea647d6342ddd594f24b04057a2e",
            "BleDiscovery._close": "95c5495891bd357064a1757fe4f4091af4617fa59c382f0a175800d8d107e690",
        },
    ),
]

# Sources verified to contain the complete fix, including the helpers that do
# the actual release. Only these produce ALREADY_FIXED (which tells users they
# can remove this integration).
FIXED_SOURCES: list[VerifiedSource] = [
    VerifiedSource(
        "schellevis/aiohomekit fork with c4faacb",
        frozenset({"4.0.1"}),
        {
            "BlePairing._ensure_connected": "89e951d8308e2badef1db6bff0ded21232a0cf9d1d7264bb53698df2be2359dc",
            "BlePairing._close_while_locked": "480e2f7e19926493da76e5916d4229b579a38574f8cdebf89356c88656b26cd1",
            "BlePairing._async_release_stale_client": "aab5cf983a744200c905cdce9369ae6a39fad08c026903c45bf1c041f264d0dc",
            "BleDiscovery._ensure_connected": "21dbd98936d50e05397326587da7491bfb08730c74bb5ce88d67bcf5fab6b77c",
            "BleDiscovery._close": "5ff076eb5dc11bca9ff395bb3ee0b0669395ba2466394e8e847e92c21b092186",
            "BleDiscovery._close_while_locked": "f6d3a8df940d4beb0e58155986dd87650d6c9250ab5692cdbccce244b10b04d2",
        },
    ),
]

# The bug: disconnect() is skipped when the client is no longer connected.
_BUGGY_PATTERN = "not self.client.is_connected"


class PatchStatus(enum.StrEnum):
    """Outcome of :func:`check`."""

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
    # Cleanup attempts: disconnect() calls the patch made on clients that were
    # no longer connected (the calls unpatched aiohomekit skips). An activity
    # indicator, not an exact leak count: clients on Bluetooth proxies and
    # clients aiohomekit had already disconnected itself are counted too.
    stale_clients_released: int = 0


stats = Stats()


def _fingerprint(func: Any) -> str:
    source = textwrap.dedent(inspect.getsource(func))
    return hashlib.sha256(source.encode()).hexdigest()


def is_applied() -> bool:
    return bool(_state.originals)


def _matches(source: VerifiedSource, version: str, fingerprint: Any) -> bool:
    return version in source.versions and all(fingerprint(name) == digest for name, digest in source.methods.items())


def check() -> PatchResult:
    """Decide whether the installed aiohomekit can (and needs to) be patched.

    Blocking (imports, reads source files): run it in an executor.
    """
    if _state.result is not None:
        return _state.result
    try:
        version = importlib.metadata.version("aiohomekit")
        from aiohomekit.controller.ble import discovery, pairing
    except Exception as err:  # noqa: BLE001 - anything here means "do not touch"
        return PatchResult(PatchStatus.UNSUPPORTED, None, f"cannot import aiohomekit BLE: {err!r}")

    classes = {
        "BlePairing": getattr(pairing, "BlePairing", None),
        "BleDiscovery": getattr(discovery, "BleDiscovery", None),
    }
    cache: dict[str, str | None] = {}

    def fingerprint(name: str) -> str | None:
        """SHA-256 of Class.method, or None if it does not exist or has no source."""
        if name not in cache:
            cls, meth = name.split(".")
            try:
                cache[name] = _fingerprint(getattr(classes[cls], meth))
            except Exception:  # noqa: BLE001 - renamed classes/methods, missing source
                cache[name] = None
        return cache[name]

    for source in FIXED_SOURCES:
        if _matches(source, version, fingerprint):
            return PatchResult(PatchStatus.ALREADY_FIXED, version, f"verified fixed source ({source.label})")
    for source in BUGGY_SOURCES:
        if _matches(source, version, fingerprint):
            return PatchResult(PatchStatus.PATCHED, version)

    missing = [name for name in PATCHED_METHODS if fingerprint(name) is None]
    if missing:
        return PatchResult(
            PatchStatus.UNSUPPORTED,
            version,
            f"aiohomekit {version} has an unexpected layout (missing: {', '.join(missing)})",
        )
    if _BUGGY_PATTERN not in inspect.getsource(classes["BlePairing"]._close_while_locked):
        return PatchResult(
            PatchStatus.UNSUPPORTED,
            version,
            f"aiohomekit {version} looks like it may contain the fix, but this has not been verified",
        )
    reason = f"aiohomekit {version} has not been verified"
    for source in BUGGY_SOURCES:
        changed = [name for name, digest in source.methods.items() if fingerprint(name) != digest]
        reason += f" (vs {source.label}: " + (
            f"changed {', '.join(changed)})" if changed else "same source, new version)"
        )
    return PatchResult(PatchStatus.UNSUPPORTED, version, reason)


def install(result: PatchResult) -> None:
    """Install the patch after :func:`check` returned PATCHED. Idempotent.

    Only swaps attributes on already-imported modules, so it is cheap and
    meant to run on the event loop.
    """
    if result.status is not PatchStatus.PATCHED or is_applied():
        return

    from aiohomekit.controller.ble import discovery as discovery_mod
    from aiohomekit.controller.ble import pairing as pairing_mod
    from aiohomekit.controller.ble.discovery import BleDiscovery
    from aiohomekit.controller.ble.pairing import BlePairing
    from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS

    def _owner_and_stale(disconnected_callback: Any) -> tuple[Any, Any]:
        owner = getattr(disconnected_callback, "__self__", None)
        return owner, getattr(owner, "client", None) if owner is not None else None

    # Both wrappers are called from _ensure_connected with the owner's
    # connection lock held, right after it found self.client not connected.
    def _wrap_pairing(original: Any) -> Any:
        async def establish_connection(device, name, disconnected_callback, *args, **kwargs):
            owner, stale = _owner_and_stale(disconnected_callback)
            if stale is not None:
                # Fork: BlePairing._async_release_stale_client clears first.
                owner.client = None
                stats.stale_clients_released += 1
                try:
                    await stale.disconnect()
                except BLEAK_RETRY_EXCEPTIONS:
                    pairing_mod.logger.debug("%s: Failed to release stale connection", name)
            return await original(device, name, disconnected_callback, *args, **kwargs)

        establish_connection.__wrapped__ = original  # type: ignore[attr-defined]
        return establish_connection

    def _wrap_discovery(original: Any) -> Any:
        async def establish_connection(device, name, disconnected_callback, *args, **kwargs):
            owner, stale = _owner_and_stale(disconnected_callback)
            if stale is not None:
                # Fork: BleDiscovery._close_while_locked keeps the reference
                # until the disconnect has finished.
                stats.stale_clients_released += 1
                try:
                    await stale.disconnect()
                except BLEAK_RETRY_EXCEPTIONS:
                    discovery_mod.logger.debug(
                        "%s: Failed to close connection, client may have already closed it", name
                    )
                finally:
                    owner.client = None
            return await original(device, name, disconnected_callback, *args, **kwargs)

        establish_connection.__wrapped__ = original  # type: ignore[attr-defined]
        return establish_connection

    async def _pairing_close_while_locked(self) -> None:
        if not self.client:
            return
        # Always call disconnect, even if the accessory already closed the
        # connection: bleak only releases the D-Bus connection in disconnect().
        if not self.client.is_connected:
            stats.stale_clients_released += 1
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
                stats.stale_clients_released += 1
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
        (pairing_mod, "establish_connection", _wrap_pairing(pairing_mod.establish_connection)),
        (discovery_mod, "establish_connection", _wrap_discovery(discovery_mod.establish_connection)),
        (BlePairing, "_close_while_locked", _pairing_close_while_locked),
        (BleDiscovery, "_close", _discovery_close),
    ]
    for target, attr, new in replacements:
        _state.originals[(target, attr)] = getattr(target, "__dict__", vars(target))[attr]
        setattr(target, attr, new)
    _state.result = result

    _LOGGER.info("Patched aiohomekit %s: BLE sessions now always release their D-Bus connection", result.version)


def apply() -> PatchResult:
    """check() + install(). Convenience for tests and scripts."""
    result = check()
    install(result)
    return result


def remove() -> None:
    """Restore the original aiohomekit functions."""
    for (target, attr), original in _state.originals.items():
        setattr(target, attr, original)
    _state.originals.clear()
    _state.result = None
