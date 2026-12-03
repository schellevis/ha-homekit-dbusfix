"""Run the code of aiohomekit PR #615 on an unmodified aiohomekit 4.0.1.

aiohomekit only calls ``BleakClient.disconnect()`` when ``is_connected`` is
True, and ``_ensure_connected`` replaces a disconnected client without
disconnecting it. bleak only releases its system D-Bus connection in
``disconnect()``, so every session the accessory ends leaks one D-Bus
connection until the per-user limit is reached (home-assistant/core#179152).

https://github.com/Jc2k/aiohomekit/pull/615 fixes this in
``aiohomekit/controller/ble/pairing.py`` (and adds a ``close_pairing`` option
to ``disconnect_on_missing_services`` in ``client.py``). This module applies
that code 1:1 at runtime. The PR files are shipped unmodified in ``pr615/``:

* ``pr615/pairing.py`` is executed in the namespace of the already imported
  ``aiohomekit.controller.ble.pairing`` module, exactly as
  ``importlib.reload`` would do with the PR's file. Module globals, so also
  test patches like ``patch("aiohomekit.controller.ble.pairing.X")``, keep
  working.
* From ``pr615/client.py`` only ``disconnect_on_missing_services`` (the only
  function the PR changes there) replaces the installed one. ``BleDiscovery``
  keeps the function it imported, as the PR intends.
* Modules that imported ``BlePairing`` by name get the new class, and existing
  ``BlePairing`` instances are switched to it. The PR creates
  ``_client_lock`` in ``__init__``; instances created before the patch get
  one when they are switched. This is the only addition to the PR's code.

PR #615 does not change ``BleDiscovery``, so its smaller leak (only while
pairing a new accessory or pressing Identify) is accepted.

Only applied when the installed ``pairing.py`` and ``client.py`` are
byte-identical to aiohomekit 4.0.1, the base of the PR, and the shipped PR
files are intact. This module has no Home Assistant imports so that it can be
tested against aiohomekit directly.
"""

from __future__ import annotations

import builtins
import enum
import gc
import hashlib
import importlib.metadata
import logging
from dataclasses import dataclass, field
from pathlib import Path
from types import CodeType
from typing import Any

_LOGGER = logging.getLogger(__name__)

PR_URL = "https://github.com/Jc2k/aiohomekit/pull/615"
PR_COMMIT = "d76453f55ac0c597a0b6e7af28f4ee3d6fda954f"
PR_DIR = Path(__file__).parent / "pr615"

# SHA-256 of the files the PR applies to (aiohomekit 4.0.1 = PR base 562b382).
BASE_VERSION = "4.0.1"
BASE_FILES = {
    "pairing.py": "b51cdae7d237da0c7e19ef6e5e9e252fce1bd60178469b57eedcac51b2c0082a",
    "client.py": "e434b084a0c5e2cce5899080f61b2eb66b60f4cb033168b8d82c244bb4040edc",
}
# SHA-256 of the shipped PR files (Jc2k/aiohomekit#615 at PR_COMMIT).
PR_FILES = {
    "pairing.py": "20347540691fad30cd4bd6fa994600e66510eb104135ea15eb4245ae7b1489f2",
    "client.py": "9688773da0718c48e57a0aa5fad1e74b151d2dee32b69e5d904339c74ffcb721",
}
# Installed pairing.py files verified to contain the leak fix already. Only
# these produce ALREADY_FIXED (which tells users they can remove this
# integration). BleDiscovery is not considered (see module docstring).
FIXED_PAIRING_FILES = {
    PR_FILES["pairing.py"]: "aiohomekit with PR #615",
    "fd46af00903d726f8088c96a68cc58ac8cbae73c3b308ac6a729b5047a3cbe5c": "schellevis/aiohomekit fork with c4faacb",
}

# The bug: disconnect() is skipped when the client is no longer connected.
_BUGGY_PATTERN = b"if not self.client or not self.client.is_connected:\n            return\n        try:"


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
    # Compiled PR code, set when status is PATCHED.
    code: dict[str, CodeType] = field(default_factory=dict, repr=False, compare=False)


@dataclass
class _State:
    result: PatchResult | None = None
    pairing_globals: dict[str, Any] = field(default_factory=dict)
    client_func: Any = None
    old_cls: Any = None
    new_cls: Any = None
    rebound: list[Any] = field(default_factory=list)


_state = _State()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def is_applied() -> bool:
    return _state.new_cls is not None


def check() -> PatchResult:
    """Decide whether the installed aiohomekit can (and needs to) be patched.

    Blocking (imports, reads and compiles files): run it in an executor.
    """
    if _state.result is not None:
        return _state.result
    try:
        version = importlib.metadata.version("aiohomekit")
        from aiohomekit.controller.ble import client, pairing
    except Exception as err:  # noqa: BLE001 - anything here means "do not touch"
        return PatchResult(PatchStatus.UNSUPPORTED, None, f"cannot import aiohomekit BLE: {err!r}")

    try:
        installed = {"pairing.py": Path(pairing.__file__), "client.py": Path(client.__file__)}
        digests = {name: _sha256(path) for name, path in installed.items()}
        pairing_source = installed["pairing.py"].read_bytes()
    except Exception as err:  # noqa: BLE001 - no source files, ...
        return PatchResult(PatchStatus.UNSUPPORTED, version, f"cannot read aiohomekit {version} source: {err!r}")

    if digests["pairing.py"] in FIXED_PAIRING_FILES:
        label = FIXED_PAIRING_FILES[digests["pairing.py"]]
        return PatchResult(PatchStatus.ALREADY_FIXED, version, f"verified fixed source ({label})")

    if version == BASE_VERSION and digests == BASE_FILES:
        try:
            code = {}
            for name, expected in PR_FILES.items():
                path = PR_DIR / name
                if _sha256(path) != expected:
                    raise ValueError(f"shipped {path.name} does not match PR #615")
                code[name] = compile(path.read_bytes(), str(path), "exec")
        except Exception as err:  # noqa: BLE001 - damaged installation of this integration
            return PatchResult(PatchStatus.UNSUPPORTED, version, f"cannot load PR #615 code: {err!r}")
        return PatchResult(PatchStatus.PATCHED, version, code=code)

    if _BUGGY_PATTERN not in pairing_source:
        return PatchResult(
            PatchStatus.UNSUPPORTED,
            version,
            f"aiohomekit {version} looks like it may contain the fix, but this has not been verified",
        )
    changed = [name for name, digest in digests.items() if digest != BASE_FILES[name]]
    detail = f"changed: {', '.join(changed)}" if changed else "same files, new version"
    return PatchResult(
        PatchStatus.UNSUPPORTED,
        version,
        f"aiohomekit {version} has not been verified; PR #615 applies to {BASE_VERSION} ({detail})",
    )


def _instances_of(cls: Any) -> list[Any]:
    # Instances of heap types reference their type, so they are referrers.
    return [obj for obj in gc.get_referrers(cls) if type(obj) is cls]


def install(result: PatchResult) -> PatchResult:
    """Apply PR #615 after :func:`check` returned PATCHED. Idempotent.

    Runs on the event loop: it swaps module globals and instance classes of
    already imported code, so nothing may run concurrently. Returns the
    result, which is UNSUPPORTED if applying failed (nothing is changed then).
    """
    if result.status is not PatchStatus.PATCHED or is_applied():
        return result

    import aiohomekit.controller.ble as ble_pkg
    from aiohomekit.controller.ble import client as client_mod
    from aiohomekit.controller.ble import controller as controller_mod
    from aiohomekit.controller.ble import discovery as discovery_mod
    from aiohomekit.controller.ble import pairing as pairing_mod

    pairing_globals = dict(pairing_mod.__dict__)
    client_func = client_mod.disconnect_on_missing_services
    old_cls = pairing_mod.BlePairing
    try:
        client_ns: dict[str, Any] = {
            "__name__": client_mod.__name__,
            "__package__": client_mod.__package__,
            "__file__": client_mod.__file__,
            "__builtins__": builtins,
        }
        exec(result.code["client.py"], client_ns)  # noqa: S102 - verified PR #615 code
        client_mod.disconnect_on_missing_services = client_ns["disconnect_on_missing_services"]
        exec(result.code["pairing.py"], pairing_mod.__dict__)  # noqa: S102 - verified PR #615 code
        new_cls = pairing_mod.BlePairing
    except Exception as err:
        _restore_module(pairing_mod, pairing_globals)
        client_mod.disconnect_on_missing_services = client_func
        _LOGGER.exception("Applying aiohomekit PR #615 failed; aiohomekit left unchanged")
        return PatchResult(PatchStatus.UNSUPPORTED, result.version, f"applying PR #615 failed: {err!r}")

    rebound = []
    for module in (ble_pkg, controller_mod, discovery_mod):
        if getattr(module, "BlePairing", None) is old_cls:
            module.BlePairing = new_cls
            rebound.append(module)
    migrated = 0
    for obj in _instances_of(old_cls):
        obj.__class__ = new_cls
        if "_client_lock" not in vars(obj):
            obj._client_lock = pairing_mod._ClientLock()
        migrated += 1

    _state.result = result
    _state.pairing_globals = pairing_globals
    _state.client_func = client_func
    _state.old_cls = old_cls
    _state.new_cls = new_cls
    _state.rebound = rebound
    _LOGGER.info(
        "Applied aiohomekit PR #615 to aiohomekit %s (%s existing pairing(s) switched): "
        "BLE sessions now always release their D-Bus connection",
        result.version,
        migrated,
    )
    return result


def _restore_module(module: Any, saved: dict[str, Any]) -> None:
    for name in [name for name in module.__dict__ if name not in saved]:
        del module.__dict__[name]
    module.__dict__.update(saved)


def remove() -> None:
    """Restore the original aiohomekit code. Pairings switch back too."""
    if not is_applied():
        _state.result = None
        return
    from aiohomekit.controller.ble import client as client_mod
    from aiohomekit.controller.ble import pairing as pairing_mod

    for obj in _instances_of(_state.new_cls):
        obj.__class__ = _state.old_cls
    for module in _state.rebound:
        module.BlePairing = _state.old_cls
    _restore_module(pairing_mod, _state.pairing_globals)
    client_mod.disconnect_on_missing_services = _state.client_func
    _state.__init__()


def apply() -> PatchResult:
    """check() + install(). Convenience for tests and scripts (not for HA's loop)."""
    return install(check())
