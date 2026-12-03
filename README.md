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
| `binary_sensor.homekit_ble_d_bus_leak_fix_status` (problem) | **OK** when the fix is active and D-Bus usage is healthy. **Problem** when the patch is not applied (unverified aiohomekit), when Home Assistant's user holds ≥ 200 system D-Bus connections (dbus-daemon's default per-user limit is 256), or when the system bus refuses or stops answering after it had worked (typically: limit reached). The `problem` attribute says which. |
| `sensor` **D-Bus connections** | System D-Bus connections held by the Home Assistant process, polled every 5 minutes. With the leak this keeps rising; with the fix it stays flat (typically a handful). |
| `sensor` **D-Bus connections of user** | Same, for every process running as Home Assistant's user (on HA OS: root). This is what the per-user limit applies to. |
| `sensor` **Stale clients released** | Cleanup attempts since HA started: how often the patch called `disconnect()` on a client that was no longer connected (the calls aiohomekit skips without the fix). An activity indicator, not an exact leak count: clients on Bluetooth proxies and clients aiohomekit had already disconnected itself are counted too. |
| `sensor` **Patch status** (diagnostic) | `patched`, `already_fixed` or `unsupported`, with the aiohomekit version and reason as attributes. |

The counts come from dbus-daemon itself (`ListNames` + `GetConnectionCredentials`),
compared with the process ID and user ID that dbus-daemon reports for the
integration's own query connection. That works inside containers (HA OS,
Docker) too. The query uses one persistent connection, which is not counted;
a sample is bounded to 30 seconds. If there is no system bus at all (no
socket), the count sensors are unavailable and the status stays OK. If the bus
exists but has never answered since startup, the status is *unknown*; if it
stops answering after it had worked (two samples in a row), or reports
`LimitsExceeded`, the status is *Problem*.

A useful automation: notify when `binary_sensor.homekit_ble_d_bus_leak_fix_status` turns on.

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

### Safety: only verified aiohomekit sources are patched

The patch only applies if the SHA-256 of the source of every method it touches
matches a verified buggy release (`BUGGY_SOURCES` in
[`patch.py`](custom_components/homekit_dbusfix/patch.py); currently aiohomekit
4.0.0 and 4.0.1, i.e. HA 2026.8 and later). Missing methods, unreadable source
or any other combination leave aiohomekit untouched. The integration only says
the fix is no longer needed for sources verified to contain the complete fix
(`FIXED_SOURCES`; currently the schellevis/aiohomekit fork, e.g. when combined
with the home-assistant-dbusfix image).

| Repair | Meaning |
|---|---|
| *HomeKit D-Bus leak fix not applied* | HA ships an aiohomekit this release hasn't verified (possibly one that already contains the fix). Update this integration via HACS. |
| *HomeKit D-Bus leak fix no longer needed* | The installed aiohomekit is verified to contain the fix. Remove this integration. |

## Supporting a new aiohomekit version

The `compat.yml` workflow checks daily which aiohomekit version the newest
stable HA (and `dev`, as early warning) pins, and fails if it is not verified.
GitHub disables scheduled workflows after 60 days without repository activity;
re-enable it under Actions when you get that email. To add a version:

1. Diff `aiohomekit/controller/ble/pairing.py` and `discovery.py` against the
   previous version. If `_ensure_connected`, `_close_while_locked` or `_close`
   changed, re-check the patched copies in `patch.py`.
2. If the methods are still buggy and the patch still fits, add the version
   (and the fingerprints, if they changed) to `BUGGY_SOURCES`; a new version is
   never patched automatically, even with identical methods. If upstream
   contains the **complete** fix (both close paths, both stale-client
   replacements and the helpers they call), add a `FIXED_SOURCES` entry
   instead, fingerprinting those helpers too. Compute fingerprints with:
   ```sh
   pip install aiohomekit==X.Y.Z
   python -c "import hashlib,inspect,textwrap; from aiohomekit.controller.ble.pairing import BlePairing as P; from aiohomekit.controller.ble.discovery import BleDiscovery as D
   for n,f in [('BlePairing._ensure_connected',P._ensure_connected),('BlePairing._close_while_locked',P._close_while_locked),('BleDiscovery._ensure_connected',D._ensure_connected),('BleDiscovery._close',D._close)]: print(n, hashlib.sha256(textwrap.dedent(inspect.getsource(f)).encode()).hexdigest())"
   ```
3. Add the version to the test matrix in `validate.yml`, run the tests, bump
   `version` in `manifest.json` and create a GitHub release (HACS offers
   releases as updates).

## Development

```sh
python3.14 -m venv .venv && .venv/bin/pip install -r requirements_test.txt
.venv/bin/python -m pytest   # optionally: pip install aiohomekit==4.0.0 and rerun
```

`tests/` exercises the patch against the real aiohomekit (including a guard that
the unpatched version really leaks) and the D-Bus counter against a fake bus;
`tests_ha/` loads the integration and its entities in a real Home Assistant instance.

## Retiring

Once an HA release ships an aiohomekit with the fix, the integration reports
*no longer needed*. Remove it from HA and HACS, then archive this repository.

## License

Apache License 2.0, see [LICENSE](LICENSE). Contains code adapted from
[aiohomekit](https://github.com/Jc2k/aiohomekit) (Apache-2.0), see [NOTICE](NOTICE).
