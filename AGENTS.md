# AGENTS.md

Instructies en achtergrond voor AI-agents en mensen die aan deze repo werken.
Lees dit helemaal voordat je iets aan `patch.py` of `dbus_stats.py` verandert.

## Doel en scope

Tijdelijke HACS-integratie (`homekit_dbusfix`) die `aiohomekit` tijdens runtime
patcht tegen een D-Bus-verbindingslek bij HomeKit over Bluetooth
([home-assistant/core#179152](https://github.com/home-assistant/core/issues/179152)),
plus sensoren die laten zien of de fix werkt. Niets anders.

Alternatief voor de Docker-image in
[schellevis/home-assistant-dbusfix](https://github.com/schellevis/home-assistant-dbusfix)
(officiële HA-image met gepatchte aiohomekit). Deze integratie werkt ook op
HA OS en Supervised, waar een eigen Core-image niet kan.

De integratie is tijdelijk: zodra een HA-release een aiohomekit met de
volledige fix meelevert, moet hij met pensioen (zie *Opruimen*).

## Het probleem

- aiohomekit (`aiohomekit/controller/ble/pairing.py` en `discovery.py`) roept
  `BleakClient.disconnect()` alleen aan als `client.is_connected` True is.
- Verbreekt het accessoire (bijv. Eve Energy) zelf de verbinding, dan is
  `is_connected` al False en wordt `disconnect()` overgeslagen. bleak geeft zijn
  system-D-Bus-verbinding alleen vrij in `disconnect()`: één gelekte verbinding
  per sessie.
- Daarnaast overschrijft `_ensure_connected` een verbroken client zonder hem
  eerst te disconnecten (zelfde lek).
- Na genoeg sessies bereikt de HA-gebruiker de per-user-limiet van dbus-daemon
  (standaard 256 op de system bus) en werkt Bluetooth niet meer.
- De echte fix: [schellevis/aiohomekit@c4faacb](https://github.com/schellevis/aiohomekit/commit/c4faacbb3a9a42ec8f3e2e6aca9eb22b619d297a)
  (fork, nog niet upstream in Jc2k/aiohomekit).

## Hoe de patch werkt (`patch.py`)

- `BlePairing._close_while_locked` en `BleDiscovery._close` worden vervangen
  door versies die altijd `disconnect()` aanroepen als er een client is.
- `_ensure_connected` wordt **niet** vervangen. In plaats daarvan wordt de
  module-level `establish_connection` in `pairing.py` en `discovery.py`
  gewrapt. Die wordt (in 4.0.0/4.0.1) precies één keer per module aangeroepen,
  vanuit `_ensure_connected`, onder de `_connection_lock` van de eigenaar en
  direct na de check "niet verbonden". De wrapper vindt de eigenaar via
  `disconnected_callback.__self__` (de bound `_async_disconnected`) en geeft
  diens oude client vrij, op exact de plek waar de fork dat doet.
- Volgorde per module volgt de fork:
  - pairing: eerst `client = None`, dan `await disconnect()`
    (zoals `_async_release_stale_client`);
  - discovery: eerst `await disconnect()`, `client = None` in `finally`
    (zoals `_close_while_locked`). Hierdoor wacht een gelijktijdige `_close()`
    op de lock en sluit hij de nieuwe client; er is een test voor deze interleaving.
- `stats.stale_clients_released` telt opruimpogingen (geen exacte lektelling:
  ook clients op Bluetooth-proxies en clients die aiohomekit zelf al had
  verbroken tellen mee).

### Veiligheidspoort

- `check()` (blokkerend: imports + bron lezen, dus in de executor) bepaalt de status:
  - `PATCHED`: versie **én** SHA-256 van de gededente bron van de vier methodes
    in `PATCHED_METHODS` matchen een entry in `BUGGY_SOURCES`;
  - `ALREADY_FIXED`: versie én vingerafdrukken (inclusief de helpers die het
    vrijgeven doen) matchen `FIXED_SOURCES`; nu alleen de fork;
  - anders `UNSUPPORTED`, met reden (ontbrekende methode, gewijzigde bron,
    nieuwe versie met dezelfde bron, of "lijkt gefixt maar niet geverifieerd").
- `install()` wisselt alleen attributen om en draait op de event loop.
  `__init__.py` registreert `patch.remove` direct daarna met
  `entry.async_on_unload`, zodat een mislukte setup de patch ook weer weghaalt.

Geverifieerde versies:

| HA-release | aiohomekit | Status |
|---|---|---|
| ≤ 2026.7 | 3.2.20 | niet ondersteund (andere code) |
| 2026.8 | 4.0.0 | gepatcht (methodes identiek aan 4.0.1) |
| 2026.9 – 2026.12 | 4.0.1 | gepatcht |
| fork c4faacb | 4.0.1 | `already_fixed` |

## Sensoren (`dbus_stats.py`, `coordinator.py`)

- Telling via dbus-daemon zelf: `ListNames` + `GetConnectionCredentials` per
  unieke naam, vergeleken met ProcessID en UnixUserID die de daemon voor onze
  eigen queryverbinding rapporteert. Werkt daardoor ook in containers (PID-namespaces).
  De queryverbinding zelf telt niet mee. Eén persistente verbinding, batches van 32,
  hele sample begrensd op 30 s (dbus-fast `call()` heeft zelf geen timeout).
- Alleen `NameHasNoOwner` (peer verdween tussendoor) wordt overgeslagen; andere
  foutantwoorden maken de sample ongeldig. Bij elke fout wordt de verbinding
  gesloten en de volgende keer opnieuw opgezet.
- dbus-fast-eigenaardigheid: een foutantwoord op `Hello` laat `connect()`
  slagen met de fouttekst als `unique_name`. Daarom wordt een `unique_name` die
  niet met `:` begint als weigering behandeld.
- Statuslogica (`binary_sensor` met device class problem):
  - **Probleem** als de patch `UNSUPPORTED` is, bij `LimitsExceeded`, als de bus
    na eerder succes twee samples achter elkaar faalt, of als de HA-gebruiker
    ≥ 200 verbindingen heeft (limiet is per gebruiker, dus de drempel geldt
    voor de per-user-telling);
  - **unknown** als de bus bestaat maar sinds de start nooit antwoordde;
  - **OK** als er helemaal geen system bus is (geen socket).
- Live geverifieerd (HA 2026.12.0-image, dbus-fast 5.2.0, dbus-daemon met
  `max_connections_per_user` op 40): bij de limiet "slaagt" `connect()` en is
  `unique_name` de fouttekst `The maximum number of active connections for UID 0
  has been reached`. De integratie herkent dat en de status wordt Probleem;
  na het vrijkomen van verbindingen herstelt de telling vanzelf.

## Harde regels

- Patch **alleen** de methodes in `patch.py`; geen ander aiohomekit- of HA-gedrag aanpassen.
- Nooit patchen zonder exacte bronvingerafdruk: elke nieuwe aiohomekit-versie
  gaat via `BUGGY_SOURCES` (versie **én** vingerafdrukken), na handmatige diff van
  `pairing.py`/`discovery.py`, ook als de vier methodes ongewijzigd zijn
  (controleer dan ook dat `establish_connection` nog precies één aanroeper per
  module heeft, onder de lock). Geen versie-wildcards of "best effort"-patches.
- "Already fixed" alleen via `FIXED_SOURCES` (geverifieerd dat **alle** paden
  gerepareerd zijn, inclusief de helpers die het vrijgeven doen); nooit afleiden uit een heuristiek.
- Volgorde van `client = None` t.o.v. `await disconnect()` volgt de fork per module.
- `check()` in de executor, `install()` op de event loop, `patch.remove` direct
  registreren via `entry.async_on_unload`.
- `patch.py` blijft vrij van Home Assistant-imports (wordt los getest en door `compat.yml` geladen).
- De D-Bus-teller mag zelf nooit verbindingen lekken.
- Geen `requirements` in `manifest.json` (aiohomekit en dbus-fast komen uit HA zelf).
- `hacs.json` `homeassistant` = eerste HA-release met een aiohomekit uit `BUGGY_SOURCES` (nu 2026.8.0).
- Aangepaste aiohomekit-code houdt de Apache-2.0-attributie (header `patch.py`, `NOTICE`).
- Geen secrets, geen persoonlijke gegevens (e-mailadressen, hostnamen, IP-adressen,
  lokale paden) in code, docs, commits of issues.
- Het enige schedule is `compat.yml`; voeg geen andere toe zonder expliciete vraag van de eigenaar.

## Veelvoorkomende taken

**`compat.yml` faalt** (dagelijks, nieuwste stabiele HA; `dev` alleen als waarschuwing):
HA pint een aiohomekit die niet geverifieerd is. Diff `pairing.py`/`discovery.py`
met de vorige versie en volg README, *Supporting a new aiohomekit version*:
nog buggy en de patch past → versie (en zo nodig vingerafdrukken) toevoegen aan
`BUGGY_SOURCES` en aan de testmatrix in `validate.yml`; volledige fix upstream
→ entry in `FIXED_SOURCES` (inclusief helpers).

**Release:** `version` in `manifest.json` ophogen, committen, GitHub-release met
tag `vX.Y.Z` (HACS biedt releases als updates aan).

**Testen:** Python 3.14, `pip install -r requirements_test.txt`, `python -m pytest`.
`tests/` test de patch tegen de echte aiohomekit (incl. een guard dat de
ongepatchte versie echt lekt) en de teller tegen een nep-bus; `tests_ha/`
laadt de integratie in een echte HA-testinstantie. Draai ook met
`aiohomekit==4.0.0`.

**Fingerprints berekenen:** zie het commando in README.

## Bekende beperkingen en open punten

- Getest op een echte HA 2026.12.0-installatie (officiële image) met een echte
  dbus-daemon: config flow, patch op aiohomekit 4.0.1, tellingen per proces en
  per gebruiker, limietdetectie en herstel. Niet getest met echte BLE-clients;
  de eerste echte validatie daarvan is een HA-installatie met een HomeKit-BLE-apparaat.
- De drempel van 200 is absoluut: op een systeem met een lagere
  `max_connections_per_user` dan ~200 waarschuwt alleen de limietdetectie.
- CI test tegen de HA-versie van `pytest-homeassistant-custom-component`
  (nu 2026.10.x), niet tegen het minimum 2026.8.0.
- GitHub schakelt geplande workflows uit na 60 dagen zonder activiteit; dan
  `compat.yml` opnieuw aanzetten onder Actions.
- De limiet van 256 is de dbus-daemon-default; wat HA OS precies afdwingt is niet geverifieerd.

## Geschiedenis

De eerste versie is onafhankelijk gereviewd door twee andere modellen. Daaruit
volgden onder meer: de strikte versie- en vingerafdrukpoort, de fork-volgorde
in discovery, het verwijderen van de patch bij een mislukte setup,
`pipefail` in `compat.yml`, de per-user-telling, de timeout, de
`Hello`-weigeringsdetectie en de Apache-2.0-attributie.

## Opruimen

Zodra een HA-release een aiohomekit met de volledige fix bevat: entry in
`FIXED_SOURCES` toevoegen en releasen (gebruikers krijgen dan de repair
"no longer needed"), daarna de repo archiveren. Gebruikers verwijderen de
integratie in HA en in HACS; er blijft niets achter.
