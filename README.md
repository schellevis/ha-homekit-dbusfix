# HomeKit BLE D-Bus leak fix

A temporary Home Assistant custom integration (installable via HACS) that fixes
a leak in `aiohomekit`: HomeKit-over-Bluetooth sessions (e.g. Eve Energy) leave
one system D-Bus connection open per session, until the per-user D-Bus
connection limit is reached and Bluetooth stops working
([home-assistant/core#179152](https://github.com/home-assistant/core/issues/179152)).

Unlike [home-assistant-dbusfix](https://github.com/schellevis/home-assistant-dbusfix)
(a custom Docker image), this works on **every** installation type: HA OS,
Supervised, Container and Core.

## Installation

1. HACS → ⋮ → *Custom repositories* → add `https://github.com/schellevis/ha-homekit-dbusfix`,
   category **Integration**.
2. Install *HomeKit BLE D-Bus leak fix* and restart Home Assistant.
3. Settings → Devices & services → *Add integration* → **HomeKit BLE D-Bus leak fix** → Submit.

There is nothing to configure. When it is active the log shows
`Patched aiohomekit 4.0.1: BLE sessions now always release their D-Bus connection`.

## Entities

The integration adds one service device, *HomeKit BLE D-Bus leak fix*, with:

| Entity | What it shows |
|---|---|
| `binary_sensor` **D-Bus leak fix** (problem) | **OK** when the fix is active and Home Assistant's D-Bus usage is healthy. **Problem** when the patch could not be applied (unverified aiohomekit) or when Home Assistant holds ≥ 200 system D-Bus connections (dbus-daemon's default per-user limit is 256). The `problem` attribute says which. |
| `sensor` **D-Bus connections** | Number of system D-Bus connections held by the Home Assistant process, polled every 5 minutes. With the leak this keeps rising; with the fix it stays flat (typically a handful). Unavailable if the system bus can't be queried (`dbus_error` attribute on the binary sensor). |
| `sensor` **Leaks prevented** | How often (since HA started) the patch disconnected a client the accessory had already dropped, i.e. a D-Bus connection that would have leaked without the fix. |
| `sensor` **Patch status** (diagnostic) | `patched`, `already_fixed` or `unsupported`, with the aiohomekit version and reason as attributes. |

The connection count asks dbus-daemon for the credentials of every connection
(`ListNames` + `GetConnectionCredentials`) and counts those with Home
Assistant's process ID, as dbus-daemon sees it. That works inside containers
too. The query uses one persistent connection, which is not counted.

A useful automation: notify when `binary_sensor.…_d_bus_leak_fix` turns on.

To uninstall: remove the integration under Devices & services, then remove it in HACS
and restart. Your HomeKit configuration is not touched.

## What it does

At startup it patches the installed `aiohomekit` in memory with the fix from
[schellevis/aiohomekit@c4faacb](https://github.com/schellevis/aiohomekit/commit/c4faacbb3a9a42ec8f3e2e6aca9eb22b619d297a):

- `BlePairing._close_while_locked` and `BleDiscovery._close` call `disconnect()`
  whenever there is a client, even if the accessory has already dropped the
  connection. bleak only releases its D-Bus connection in `disconnect()`.
- Before `_ensure_connected` replaces a client the accessory has disconnected,
  the stale client is disconnected first (via a wrapper around the
  module-level `establish_connection`, which runs at that exact point under
  the connection lock).

Nothing is installed or written to disk; the core `homekit_controller`
integration is not replaced.

### Safety: only verified aiohomekit versions are patched

The patch only applies if the installed aiohomekit version is listed in
`SUPPORTED_SOURCES` in [`patch.py`](custom_components/homekit_dbusfix/patch.py)
**and** the source of every method it touches matches that release exactly
(SHA-256). Otherwise nothing is changed and you get a repair notice:

| Repair | Meaning |
|---|---|
| *HomeKit D-Bus leak fix not applied* | HA ships an aiohomekit version this release hasn't verified. Update this integration via HACS. |
| *HomeKit D-Bus leak fix no longer needed* | The installed aiohomekit already contains the fix. Remove this integration. |

## Supporting a new aiohomekit version

The `compat.yml` workflow checks daily which aiohomekit version the newest
stable HA (and `dev`, as early warning) pins, and fails if it is not verified.
To add a version:

1. Diff `aiohomekit/controller/ble/pairing.py` and `discovery.py` against the
   previous version. If `_ensure_connected`, `_close_while_locked` or `_close`
   changed, re-check the patched copies in `patch.py`.
2. Compute the fingerprints and add them to `SUPPORTED_SOURCES`:
   ```sh
   pip install aiohomekit==X.Y.Z
   python -c "import hashlib,inspect,textwrap; from aiohomekit.controller.ble.pairing import BlePairing as P; from aiohomekit.controller.ble.discovery import BleDiscovery as D
   for n,f in [('BlePairing._ensure_connected',P._ensure_connected),('BlePairing._close_while_locked',P._close_while_locked),('BleDiscovery._ensure_connected',D._ensure_connected),('BleDiscovery._close',D._close)]: print(n, hashlib.sha256(textwrap.dedent(inspect.getsource(f)).encode()).hexdigest())"
   ```
3. Update `requirements_test.txt`, run the tests, bump `version` in `manifest.json`
   and create a GitHub release (HACS offers releases as updates).

## Development

```sh
python3.14 -m venv .venv && .venv/bin/pip install -r requirements_test.txt
.venv/bin/python -m pytest
```

`tests/` exercises the patch against the real aiohomekit (including a guard that
the unpatched version really leaks) and the D-Bus counter against a fake bus;
`tests_ha/` loads the integration and its entities in a real Home Assistant instance.

## Retiring

Once an HA release ships an aiohomekit with the fix, the integration reports
*no longer needed*. Remove it from HA and HACS, then archive this repository.
