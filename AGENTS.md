# AGENTS.md

Instructies voor AI-agents en mensen die aan deze repo werken.

## Doel en scope

Tijdelijke HACS-integratie die `aiohomekit` tijdens runtime patcht (BLE D-Bus
connection leak, home-assistant/core#179152). Niets anders. Opvolger van/alternatief
voor de Docker-image in schellevis/home-assistant-dbusfix.

## Harde regels

- Patch **alleen** de methodes in `patch.py`; geen andere aiohomekit- of HA-gedrag aanpassen.
- Nooit patchen zonder exacte bronvingerafdruk: elke nieuwe aiohomekit-versie
  gaat via `BUGGY_SOURCES` (versie **én** vingerafdrukken), na handmatige diff van
  `pairing.py`/`discovery.py` — ook als de vier methodes ongewijzigd zijn.
  Geen versie-wildcards of "best effort"-patches.
- "Already fixed" alleen via `FIXED_SOURCES` (geverifieerd dat **alle** paden
  gerepareerd zijn, inclusief de helpers die het vrijgeven doen); nooit afleiden uit een heuristiek.
- Volgorde van `client = None` t.o.v. `await disconnect()` volgt de fork per
  module (pairing: eerst wissen; discovery: pas na de disconnect).
- Patch installeren op de event loop, `check()` in de executor; `patch.remove`
  direct na installatie registreren via `entry.async_on_unload`.
- Aangepaste aiohomekit-code houdt de Apache-2.0-attributie (header `patch.py`, `NOTICE`).
- Geen `requirements` in `manifest.json` (aiohomekit komt uit HA zelf).
- `hacs.json` `homeassistant` = eerste HA-release met een aiohomekit uit `BUGGY_SOURCES` (nu 2026.8.0).
- `patch.py` blijft vrij van Home Assistant-imports (wordt los getest en door `compat.yml` geladen).
- Blokkerende I/O (bron lezen, imports) alleen via de executor.
- De D-Bus-teller (`dbus_stats.py`) mag zelf nooit verbindingen lekken: één
  persistente verbinding, sluiten bij fouten en bij unload.

## Veelvoorkomende taken

**`compat.yml` faalt:** nieuwe aiohomekit in HA. Zie README, *Supporting a new
aiohomekit version*. Meldt de check `already_fixed`: integratie kan met pensioen.

**Release:** `version` in `manifest.json` ophogen, GitHub-release met tag `vX.Y.Z`.

**Testen:** `python -m pytest` (Python 3.14, `requirements_test.txt`).
