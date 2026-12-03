# HomeKit BLE D-Bus leak fix

A temporary Home Assistant custom integration (installable via HACS) that fixes
a leak in `aiohomekit`: HomeKit-over-Bluetooth sessions (e.g. Eve Energy) leave
one system D-Bus connection open per session, until the per-user D-Bus
connection limit is reached and Bluetooth stops working
([home-assistant/core#179152](https://github.com/home-assistant/core/issues/179152)).

It runs the code of the upstream fix,
[aiohomekit PR #615](https://github.com/Jc2k/aiohomekit/pull/615), 1:1 on the
aiohomekit that ships with Home Assistant, until that PR is released.

Unlike [home-assistant-dbusfix](https://github.com/schellevis/home-assistant-dbusfix)
(a custom Docker image), this works on **every** installation type: HA OS,
Supervised, Container and Core. Requires Home Assistant 2026.9 or later
(aiohomekit 4.0.1, the base of the PR).

## Installation

1. HACS → ⋮ → *Custom repositories* → add `https://github.com/schellevis/ha-homekit-dbusfix`,
   category **Integration**.
2. Install *HomeKit BLE D-Bus leak fix* and restart Home Assistant.
3. Settings → Devices & services → *Add integration* → **HomeKit BLE D-Bus leak fix** → Submit.

There is nothing to configure. When it is active the log shows (at INFO level)
`Applied aiohomekit PR #615 to aiohomekit 4.0.1 (...)`.

## Entities

The integration adds one service device, *HomeKit BLE D-Bus leak fix*, with:

| Entity | What it shows |
|---|---|
| `binary_sensor.homekit_ble_d_bus_leak_fix_status` (problem) | **OK** when the fix is active and D-Bus usage is healthy. **Problem** when the patch is not applied (unverified aiohomekit), when Home Assistant's user holds ≥ 200 system D-Bus connections (dbus-daemon's default per-user limit is 256), or when the system bus refuses or stops answering after it had worked (typically: limit reached). The `problem` attribute says which. |
| `sensor` **D-Bus connections** | System D-Bus connections held by the Home Assistant process, polled every 5 minutes. With the leak this keeps rising; with the fix it stays flat (typically a handful). |
| `sensor` **D-Bus connections of user** | Same, for every process running as Home Assistant's user (on HA OS: root). This is what the per-user limit applies to. |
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

At startup it applies [aiohomekit PR #615](https://github.com/Jc2k/aiohomekit/pull/615)
("Make BLE client replacement and closure safe", commit `d76453f`) in memory. The
PR's files are shipped unmodified in
[`custom_components/homekit_dbusfix/pr615/`](custom_components/homekit_dbusfix/pr615):

- The PR's `pairing.py` is executed in the already imported
  `aiohomekit.controller.ble.pairing` module, like `importlib.reload` with the
  PR's file. Existing BLE pairings are switched to the new `BlePairing` class
  (they get the `_client_lock` the PR creates in `__init__`; that is the only
  addition).
- From the PR's `client.py` only `disconnect_on_missing_services`, the one
  function the PR changes there, is replaced.

What the PR fixes: `_close_while_locked` always calls `disconnect()` (bleak only
releases its D-Bus connection there), `_ensure_connected` closes the old client
before replacing it, and a task-reentrant client lock plus per-request client
checks make closing and replacing safe against concurrent requests and late
callbacks.

**Accepted limitation:** the PR does not change `BleDiscovery`, the object for
accessories that are not paired yet. It still leaks a connection when pairing a
new accessory or pressing *Identify* fails or is retried; paired accessories,
the source of the continuous leak, are fixed.

Nothing is installed or written to disk; the core `homekit_controller`
integration is not replaced. Removing the integration restores the original code.

### Safety: only the exact PR base is patched

The PR is only applied when aiohomekit is version 4.0.1 **and** the installed
`pairing.py` and `client.py` are byte-identical to 4.0.1 (SHA-256), and the
shipped PR files are intact. Anything else leaves aiohomekit untouched. The
integration only says the fix is no longer needed for a `pairing.py` verified
to contain it (`FIXED_PAIRING_FILES`: the PR itself and the
schellevis/aiohomekit fork).

| Repair | Meaning |
|---|---|
| *HomeKit D-Bus leak fix not applied* | HA ships an aiohomekit other than 4.0.1 (possibly one that already contains the fix). Update this integration via HACS. |
| *HomeKit D-Bus leak fix no longer needed* | The installed aiohomekit is verified to contain the fix. Remove this integration. |

## Supporting a new aiohomekit version or PR update

The `compat.yml` workflow checks daily which aiohomekit version the newest
stable HA (and `dev`, as early warning) pins, and fails if it is not 4.0.1 or a
verified fixed version. GitHub disables scheduled workflows after 60 days
without repository activity; re-enable it under Actions when you get that email.

- **HA ships an aiohomekit with PR #615 (or another complete fix of
  `BlePairing`):** add the SHA-256 of its `aiohomekit/controller/ble/pairing.py`
  to `FIXED_PAIRING_FILES`, release, and retire the integration.
- **HA ships a new aiohomekit without the fix:** the PR has to be rebased onto
  that version first. Ship the rebased `pairing.py`/`client.py` in `pr615/` and
  update `BASE_VERSION`, `BASE_FILES` and `PR_FILES` (all SHA-256 of whole files).
- **The PR changes:** copy the new PR files and tests 1:1, update `PR_COMMIT`
  and `PR_FILES`, and check that `tests_pr615` still passes.

Then run the tests, bump `version` in `manifest.json` and create a GitHub
release (HACS offers releases as updates).

## Development

```sh
python3.14 -m venv .venv && .venv/bin/pip install -r requirements_test.txt
.venv/bin/python -m pytest              # integration tests
.venv/bin/python -m pytest tests_pr615  # the PR's own BLE tests on patched 4.0.1
```

`tests/` exercises the gate, the switch-over and the rollback against the real
aiohomekit (including a guard that the unpatched version really leaks) and the
D-Bus counter against a fake bus; `tests_ha/` loads the integration and its
entities in a real Home Assistant instance. `tests_pr615/` runs the PR's own
BLE tests, copied unmodified, against an unmodified aiohomekit 4.0.1 with this
integration's patch applied: they pass with the patch (34/34) and fail without it.

## Retiring

Once an HA release ships an aiohomekit with the fix, the integration reports
*no longer needed*. Remove it from HA and HACS, then archive this repository.

## License

Apache License 2.0, see [LICENSE](LICENSE). Contains unmodified code from
[aiohomekit PR #615](https://github.com/Jc2k/aiohomekit/pull/615) (Apache-2.0),
see [NOTICE](NOTICE).
