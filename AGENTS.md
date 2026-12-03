# AGENTS.md

Instructies en achtergrond voor AI-agents en mensen die aan deze repo werken.
Lees dit helemaal voordat je iets aan `patch.py` of `dbus_stats.py` verandert.

## Doel en scope

Tijdelijke HACS-integratie (`homekit_dbusfix`) die de upstream-fix
[aiohomekit PR #615](https://github.com/Jc2k/aiohomekit/pull/615) **1-op-1**
tijdens runtime toepast op de aiohomekit 4.0.1 van Home Assistant, tegen een
D-Bus-verbindingslek bij HomeKit over Bluetooth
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
- Oorzaak gevonden door Billiadis in het HA-issue (26-09-2026); de eigenaar
  maakte daarop de fork [schellevis/aiohomekit@c4faacb](https://github.com/schellevis/aiohomekit/commit/c4faacbb3a9a42ec8f3e2e6aca9eb22b619d297a)
  en de Docker-image. v0.1.x van deze integratie paste de fork-fix toe.
- Upstream-fix: [Jc2k/aiohomekit#615](https://github.com/Jc2k/aiohomekit/pull/615)
  van andry-paris (open sinds 14-10-2026, nog geen maintainer-review). Repareert
  `BlePairing` grondiger dan de fork (o.a. een task-reentrant `_ClientLock`,
  per-request clientcontrole, late callbacks van oude clients negeren), maar
  laat `BleDiscovery` bewust ongemoeid. Sinds v0.2.0 gebruikt deze integratie
  de PR-code 1-op-1 (keuze van de eigenaar), en accepteert het kleinere lek in
  `BleDiscovery` (alleen bij koppelen/Identify van een nieuw accessoire).

## Hoe de patch werkt (`patch.py`)

- De PR-bestanden staan **ongewijzigd** in `custom_components/homekit_dbusfix/pr615/`
  (`pairing.py`, `client.py`, van PR-commit `d76453f`). Ook de BLE-tests van de PR
  staan ongewijzigd in `tests_pr615/`.
- `pr615/pairing.py` wordt uitgevoerd in de `__dict__` van de al geïmporteerde
  module `aiohomekit.controller.ble.pairing` (zoals `importlib.reload` met het
  PR-bestand). Module-globals blijven dus de echte module; patches in tests op
  `aiohomekit.controller.ble.pairing.X` werken.
- Uit `pr615/client.py` wordt alleen `disconnect_on_missing_services`
  overgenomen (de enige wijziging van de PR in `client.py`). `BleDiscovery` houdt
  de functie die het bij import binnenhaalde, zoals de PR bedoelt. `client.py`
  wordt **niet** in de echte module uitgevoerd, anders ontstaan nieuwe
  klasse-objecten (bijv. `PDUStatusError`) naast de oude.
- `BlePairing` in `aiohomekit.controller.ble`, `.controller` en `.discovery`
  wordt naar de nieuwe klasse omgezet. Bestaande instanties (gevonden via
  `gc.get_referrers(oude_klasse)`) krijgen `__class__ = nieuwe_klasse` en een
  `_client_lock`; dat attribuut maakt de PR in `__init__` aan. Dit is de enige
  toevoeging aan de PR-code.
- `remove()` zet alles terug: instanties, namen, de module-`__dict__` (namen die
  de PR toevoegde worden verwijderd) en de functie in `client`.
- Mislukt het uitvoeren halverwege, dan wordt alles teruggezet en wordt de
  status `UNSUPPORTED` ("applying PR #615 failed").

### Veiligheidspoort

- `check()` (blokkerend: imports, bestanden lezen en compileren, dus in de executor):
  - `ALREADY_FIXED`: SHA-256 van de geïnstalleerde `pairing.py` staat in
    `FIXED_PAIRING_FILES` (de PR zelf en de fork);
  - `PATCHED`: versie is `BASE_VERSION` (4.0.1) **én** SHA-256 van de hele
    geïnstalleerde `pairing.py` en `client.py` is gelijk aan `BASE_FILES`
    (= PR-basis 562b382), **én** de meegeleverde PR-bestanden matchen `PR_FILES`;
  - anders `UNSUPPORTED`, met reden.
- `install()` draait op de event loop (wisselt globals en klassen van draaiende
  code). `__init__.py` registreert `patch.remove` direct daarna met
  `entry.async_on_unload`, zodat een mislukte setup de patch ook weer weghaalt.
- Bekend overgangseffect: een BLE-bewerking die al liep vóór de patch, maakt
  zijn lopende stap af met de oude code; alles daarna gebruikt de PR-code.

Geverifieerde versies:

| HA-release | aiohomekit | Status |
|---|---|---|
| ≤ 2026.8 | 3.2.20 / 4.0.0 | niet ondersteund (PR-basis is 4.0.1) |
| 2026.9 – 2026.12 | 4.0.1 | PR #615 toegepast |
| PR #615-branch / fork c4faacb | 4.0.1 | `already_fixed` |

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

- De PR-code blijft **1-op-1**: bestanden in `pr615/` en `tests_pr615/test_*.py`
  nooit aanpassen of formatteren (staan in ruff `extend-exclude`). Alleen
  vervangen door een nieuwe PR-versie, met nieuwe `PR_COMMIT`/`PR_FILES`.
- Alleen toepassen op de exacte PR-basis: versie én SHA-256 van de hele
  `pairing.py` en `client.py`. Geen versie-wildcards of "best effort".
- "Already fixed" alleen via `FIXED_PAIRING_FILES` (geverifieerde
  `pairing.py`); nooit afleiden uit een heuristiek.
- `check()` in de executor, `install()` op de event loop, `patch.remove` direct
  registreren via `entry.async_on_unload`.
- `patch.py` blijft vrij van Home Assistant-imports (wordt los getest en door `compat.yml` geladen).
- `tests_pr615` draait in een eigen pytest-run (past de patch toe voor de hele sessie).
- De D-Bus-teller mag zelf nooit verbindingen lekken.
- Geen `requirements` in `manifest.json` (aiohomekit en dbus-fast komen uit HA zelf).
- `hacs.json` `homeassistant` = eerste HA-release met `BASE_VERSION` (nu 2026.9.0).
- Apache-2.0-attributie van de PR-code en aiohomekit in `NOTICE` houden.
- Geen secrets, geen persoonlijke gegevens (e-mailadressen, hostnamen, IP-adressen,
  lokale paden) in code, docs, commits of issues. Commits met het GitHub-noreply-adres.
- Het enige schedule is `compat.yml`; voeg geen andere toe zonder expliciete vraag van de eigenaar.

## Veelvoorkomende taken

**`compat.yml` faalt** (dagelijks, nieuwste stabiele HA; `dev` alleen als waarschuwing):
HA pint een andere aiohomekit dan 4.0.1. Zie README, *Supporting a new aiohomekit
version or PR update*: bevat die de fix → SHA-256 van zijn `pairing.py` in
`FIXED_PAIRING_FILES` en met pensioen; zo niet → de PR moet eerst op die versie
gerebased zijn (dan PR-bestanden, `BASE_*` en `PR_FILES` bijwerken).

**PR #615 is bijgewerkt:** nieuwe PR-bestanden en -tests 1-op-1 kopiëren,
`PR_COMMIT`/`PR_FILES` bijwerken, `pytest tests_pr615` moet slagen.

**Release:** `version` in `manifest.json` ophogen, committen, GitHub-release met
tag `vX.Y.Z` (HACS biedt releases als updates aan).

**Testen:** Python 3.14, `pip install -r requirements_test.txt`, dan
`python -m pytest` (`tests/` + `tests_ha/`) en apart `python -m pytest tests_pr615`.
De PR-tests slagen met de patch (34/34) en falen zonder (18 failed, 4 errors):
dat is het bewijs dat de runtime-patch zich als de PR gedraagt.

**Hashes berekenen:** `sha256sum aiohomekit/controller/ble/pairing.py` (hele bestanden).

## Bekende beperkingen en open punten

- v0.1.x (fork-fix) is getest op een echte HA 2026.12.0-installatie (officiële
  image) met een echte dbus-daemon: config flow, tellingen per proces en per
  gebruiker, limietdetectie en herstel. Niet getest met echte BLE-clients.
- `BleDiscovery` lekt nog (geaccepteerd, zie *Het probleem*).
- Geen timeout op `disconnect()` in de PR; een hangende disconnect blokkeert
  onder de `_ClientLock` alle bewerkingen van dat apparaat.
- De drempel van 200 is absoluut: op een systeem met een lagere
  `max_connections_per_user` dan ~200 waarschuwt alleen de limietdetectie.
- CI test tegen de HA-versie van `pytest-homeassistant-custom-component`
  (nu 2026.10.x), niet tegen het minimum 2026.9.0.
- GitHub schakelt geplande workflows uit na 60 dagen zonder activiteit; dan
  `compat.yml` opnieuw aanzetten onder Actions.
- De limiet van 256 is de dbus-daemon-default; wat HA OS precies afdwingt is niet geverifieerd.

## Geschiedenis

De eerste versie is onafhankelijk gereviewd door twee andere modellen. Daaruit
volgden onder meer: de strikte versie- en vingerafdrukpoort, de fork-volgorde
in discovery, het verwijderen van de patch bij een mislukte setup,
`pipefail` in `compat.yml`, de per-user-telling, de timeout, de
`Hello`-weigeringsdetectie en de Apache-2.0-attributie.

v0.2.0 (december 2026): op verzoek van de eigenaar omgebouwd van de fork-fix
naar 1-op-1 PR #615. De teller "stale clients released" is daarbij vervallen
(de PR-code heeft geen haakje daarvoor en wordt niet aangepast); de oude entiteit
wordt bij setup uit het entity-register verwijderd.

## Opruimen

Zodra een HA-release een aiohomekit met de fix bevat: SHA-256 van zijn
`pairing.py` in `FIXED_PAIRING_FILES` toevoegen en releasen (gebruikers krijgen dan de repair
"no longer needed"), daarna de repo archiveren. Gebruikers verwijderen de
integratie in HA en in HACS; er blijft niets achter.
