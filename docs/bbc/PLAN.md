# Battery Bank Compact — implementatieplan

Plan bij `Battery_Bank_Compact_ontwerpspecificatie_v1.3.md` (1 december 2026), opgesteld tegen
checkout `a93f53b` (release 2.6.1). De spec is normatief; dit document beschrijft hoe en in welke
volgorde we haar bouwen, waar de spec van de code afwijkt en welke besluiten nog openstaan.

Analyse uitgevoerd door drie onafhankelijke read-only agents (backend, frontend, verificatie van de
specclaims tegen de code) plus eigen lezing van spec, README en referentiescreenshots.

## 1 Samenvatting

De spec beschrijft drie lagen die nu grotendeels ontbreken:

| Laag | Bestaat nu | Ontbreekt |
|---|---|---|
| Backend-bron | Frames, discovery, availability (passief), schrijftiers | Blijvende packcatalogus, freshness in active mode, bankaggregatie in backend |
| Backend-opslag | Alleen `/data/known_packs.json` (lijst adressen) | SQLite-store, energie-integratie, capaciteitsschatter, segmenten, import |
| Frontend | YAML-dashboard met 3 HACS-kaarten, packdetail als subview | Lokale JS-module, native views per pack, Capacity, legenda's, instellingen met BMS-sublabel |

Omvang: groot. Besluit gebruiker (1 december 2026): alles in **één release 3.0.0**. Major, omdat
active-mode availability verandert, de banksensoren naar de backend verhuizen en de add-on
`homeassistant_api` krijgt. Intern bouwen we wel in de volgorde Live → Usage → Capacity (§4), elk
werkpakket als eigen PR naar een featurebranch `feat/battery-bank-compact`; pas als alles af en
geverifieerd is, gaat die branch naar `main` en volgt de release.

## 2 Afwijkingen tussen spec en huidige code

Geverifieerd tegen `a93f53b`. Bij oplevering wordt de spec op deze punten als errata bijgewerkt.

| # | Spec zegt | Code doet | Gevolg |
|---|---|---|---|
| A1 | 3 Additional BMS switches zijn in passive "Not received" | Klopt, maar ze zijn óók in active mode verborgen: `verified=False` (`entities.py:706-715`), bitposities in `0x1114` niet op hardware bevestigd | Rij toont `Not verified` tenzij `debug_unverified_fields`; geen write-control aanbieden |
| A2 | Groepen Basic switches / Basic settings / Safety thresholds | Huidig dashboard: alleen Basic settings (switches bovenaan) en Safety thresholds | Nieuwe indeling volgens spec; geen functioneel verschil |
| A3 | Balance switch niet ontvangen → UNKNOWN | In passive wél ontvangen: charging/discharging/balance_switch zitten als 32-bit settings in het settingsframe | Charge/Discharge/Balance ON/OFF werkt in beide modi |
| A4 | Availability van de bron is leidend | Alleen in passive (`stale_after_s`). Active publiceert altijd `online` (`bms_runner.py announce_discovery`) | Freshness in active mode toevoegen (besluit B2) |
| A5 | Wire resistance | Bestaat als `cell_{n}_ohm`, maar heet "Cell n resistance"; registercommentaar zegt draadweerstand, dataclass zegt interne weerstand | Hernoemen naar Wire resistance (label), entity-id blijft |
| A6 | Diagnostics-tabel (12 velden) | Code heeft meer: alarmtekst, probe 1–5 + MOS-temperatuur, celstatistiek (gem/delta/min/max + celnummer), `last_seen`, `total_power` (verboden in UI), heating (unverified) | Alle niet-verboden velden opnemen in dekkingslijst (SET-01) |
| A7 | BMS-app-sublabels uit profiel `jk_pb_app_onvolt_2025_06` | Repo bevat geen app-labels, alleen protocolnamen (`VolCellOVPR`) | Labels komen uit externe bron; markeren als profiel-gebaseerd tot bevestigd tegen eigen JK-app (besluit B6) |
| A8 | — | Bug t.o.v. SET-03: `_conditional_row` (`dashboard.py:664-681`) toont geen rij bij tier `unknown/unavailable` | Opgelost in nieuwe settings-row; oude dashboard ook repareren |
| A9 | Pack verdwijnt niet | `FORGET_AFTER_S=3600` (`passive_listener.py:69`) haalt stil pack na 1 uur uit dashboard | Catalogus los van transportset; catalogus vergeet nooit |
| A10 | Serienummer als identiteit | Passive ontvangt nooit device-info (0 type-0x03-frames in fixtures) | Identiteit in passive = adresbinding + expliciete gebruikersacties |

Gemeten uit de opnames van 30 november: cyclus T passief = 4,84 s mediaan (4,74–4,94) voor alle 6 packs; SoC is
een geheel procent en verspringt ca. elke 250–300 s bij 35–50 A; stroomteken + = laden, − = ontladen (klopt met spec).

## 3 Architectuur

### Backend (Python, bestaande add-on)

| Module | Taak |
|---|---|
| `catalog.py` | Packs met opaque `pack_id` (`p001…`), bindingen adres↔pack met geldigheidsinterval, toestanden known/expected/current/archived, acties archive / register_replacement / migrate; seed uit `known_packs.json` |
| `freshness.py` | T per modus (passief: gemeten mediaan; actief: poll-interval + bustijd, gemeten), current / stale / not-seen; active-mode availability |
| `bank.py` | §9 puur: gewogen SoC, stroomsom, mediaanspanning, spreidingen, N/M-subtotalen; offline pack blijft in noemer |
| `energy.py` | Trapeziumintegratie, splitsen op tekenwissel, gaten > 3·T, herstart = gat, geen extrapolatie |
| `capacity.py` | `soc_dc_estimate_v1` als bevroren, geversioneerd profiel; runs accepted/rejected met reden |
| `store.py` | SQLite (stdlib) in `/data/bbc.sqlite3`, `user_version`-migraties, WAL, één schrijftaak, checkpoint per minuut |
| `results_publisher.py` | Compacte MQTT-sensoren + export naar HA long-term statistics |

Eén sample-sink `on_sample(address, t_mono, t_utc, JkRealtime, source)` gevoed door `PassiveListener._publish_status`
en `BmsRunner._poll_once`, zodat beide modi identiek integreren.

Schema v1 (schets): `meta`, `packs`, `bindings`, `config_segments`, `counters`, `minute_agg` (48 h), `day_agg`,
`month_agg`, `runs`, `imports`. Details in WP-B1.

MQTT-publicatie:
- snel, niet-retained, max 1×/min: per pack geladen/ontladen Ah/kWh (`total_increasing`), dekking 24 h; bank-SoC, -stroom, spreidingen, `packs_current N/M`;
- traag, retained, alleen bij wijziging: per pack `capacity_estimate_kwh` met kleine attributen (status, laatste 3 runs, bereik, profiel); `bridge/catalog`-manifest;
- volledige historie (dag/maand/runs) als HA external statistics (`jkbms2mqtt:p001_…`), door de kaart gelezen via de ondersteunde `recorder/statistics_during_period`-WS-call met HA-authenticatie. Niet via `/local` (onbeveiligd), niet via ingress (admin-only).

### Frontend (één lokale module, geen build-stap)

- Plain JS web components met shadow DOM, geen Lit (alleen via private importpaden bereikbaar), geen HACS, geen CDN.
- Bron in `src/jkbms2mqtt/frontend/`; add-on kopieert atomisch naar `/homeassistant/www/jkbms2mqtt/bbc-<versie>-<hash>/`; vorige versie blijft staan als rollback.
- Resource-registratie via `lovelace/resources` WS-API (vereist `homeassistant_api: true`); fallback: eenmalige handmatige resource naar een vaste `loader.js`.
- Dashboard blijft YAML-mode, gegenereerd door de bestaande generator als tweede bestand `battery_bank_compact.yaml` naast het huidige. Views: Bank, Overview, Capacity, `pack-<pack_id>` (geen subviews).
- Custom: bankkop/-regels, packkaart (gedeeld door Overview en detail), Capacity, legenda's, periodeselectie, `bbc-setting-row` (label + `BMS: <app-label>`, control via `hass.callService` op de bestaande number/switch-entities; readonly met reden bij passive / tier ≠ on / pack niet actueel).
- Native: tabstrip, `history-graph` (≤ 8 entities; Current, Voltage, SoC elk apart; cel min/max/delta; temperaturen), entities-kaarten voor diagnostiek/naamplaat/Mode/tiers.
- Thema: `--bbc-*`-tokens op `:host` naar HA-tokens met fallback; donker via `hass.themes.darkMode`, nooit `prefers-color-scheme`.

## 4 Werkpakketten

Elk pakket: eigen PR, ruff + mypy strict + 100 % branch coverage, review door een tweede agent, replay-tests op
`tests/fixtures/passive/` waar het berichtverwerking raakt.

### Fase 1 — Live

| WP | Inhoud | Grootte | Bewijs (§13) |
|---|---|---|---|
| B2 | `catalog.py` + seed + bindingen + manifest; catalogus los van FORGET | M | DISC-01/02/03 via replay (6 packs, BMS_0 blijft) |
| B3 | Freshness per modus, active-mode availability | S–M | DATA-01, replay T ≈ 4,84 s, fake clock |
| B5 | `bank.py` + bank-MQTT-sensoren | S | DATA-02/03 tabeltests |
| B9 | Write-voorwaarde 4 (geen write naar niet-actueel pack) | S | SET-02..04 |
| F2 | Settings-metadata: label, bms_label, bron, profiel voor 37 keys | S | SET-01/07/08 |
| F1 | Generator `dashboard_bbc.py`: views, routes, manifest, historie, legenda's; `check_entities.py` uitbreiden | M | NAV-01/02/03, HIST-02, OPS-01, UI-01 |
| F4 | JS-tooling: `package.json` + lockfile, Node test runner + happy-dom, CI-job `frontend` | S | UI-02, DATA-01 |
| F3 | Asset-installatie, versie-hash, rollback, resource-registratie | M | OPS-02 |
| F5 | Packkaart (gedeeld), Bank, legenda | L | VIS-01/07, DATA-04 (8/16/24 cellen, gelijke extrema, ontbrekende cel) |
| F6 | Setting-row | M | SET-02/03/05/06 |
| F8 | Historie-periodeadapter (card helpers, fallback 24 h) | S | HIST-01 |
| F9 | Playwright tegen Docker-HA (min + stable) + mosquitto, seed via fixture-replay, screenshots licht/donker/mobiel/offline | M | VIS-02..05, VIS-08 — nightly/handmatig, niet PR-blokkerend |
| F10 | Docs: eenmalige stappen, variantkeuze, rollback | S | OPS-02 |

### Fase 2 — Usage

| WP | Inhoud | Grootte | Bewijs |
|---|---|---|---|
| B1 | `store.py` schema v1, migraties, WAL, checkpoint, purge, backup-hook | M | crash-simulatie, migratie leeg→v1 |
| B4 | `energy.py` + minuut/dag/maand met zomertijd + sample-sink | M | CAP-01/02, hypothesis-eigenschappen |
| B7 | Export naar HA-statistieken | M | gemockte WS |
| F7a | Capacity: gebruik, dekking, EFC, lifetime-energie, veldlegenda | M | CAP-07/10/12 (gebruiksdeel) |

### Fase 3 — Capacity

| WP | Inhoud | Grootte | Bewijs |
|---|---|---|---|
| B6 | `capacity.py` `soc_dc_estimate_v1`, runs, mediaan-van-3, segmenten | M | CAP-03/04/05/13 synthetisch |
| F7b | Capacity: bankaggregatie, trends, periodefilter, jaaroverzicht, resultatenlijst | M | CAP-08/09/11/12/14 |
| B8 | Recorder-import: dry-run, bevestiging, idempotent | L | CAP-15 |

## 5 Risico's

- **Capaciteitsschatting kan lang leeg blijven.** Het profiel vereist een natuurlijke ontlading van ≥ 95 % naar ≤ 15 %. Als de Cerbo/ESS de bank nooit zo diep ontlaadt, blijft het `No valid run yet` — dat is het gespecificeerde gedrag, maar het nut van fase 3 hangt ervan af. Eerst meten (zie §7).
- **Integer-SoC** geeft ca. ±1,25 % onzekerheid over 80 pp.
- **Recorder-historie blijft adresgebonden** (`sensor.bms_<adres>_*`). Bij vervanging op hetzelfde adres toont het dashboard historie alleen binnen het bindingsinterval; oudere historie als "not linked".
- **YAML-dashboard en nieuwe packs:** HA leest het bestand opnieuw, maar een geopende browser pas na verversen. Gedocumenteerd, niet als live beloofd.
- **Playwright tegen echte HA** is zwaar; daarom niet PR-blokkerend.
- **Onderhoud:** eigen JS-module betekent eigen onderhoud bij HA-frontendwijzigingen (spec §12 erkent dit).

## 6 Besluiten (genomen 1 december 2026)

| # | Besluit | Uitkomst |
|---|---|---|
| B1 | Bron van nominale Ah/V per pack | **BMS-waarde** (`nominal_capacity_ah`; nominale spanning = celaantal × 3,2 V voor LFP), zichtbaar gelabeld `BMS configured`. Geen extra add-on-optie |
| B2 | Active-mode availability volgt freshness | **Ja**, ook voor controls |
| B3 | `homeassistant_api: true` | **Ja** (resource-registratie, statistieken, import) |
| B4 | Catalogusacties archive / replacement / migrate | **Ja**, als MQTT-buttons op het bridge-device + JSON-commandotopic |
| B5 | Banksensoren naar de backend | **Ja**; templatepackage blijft in 3.0 nog naast de backendsensoren bestaan, met deprecatiemelding |
| B6 | BMS-app-sublabels | **Overnemen uit de documentatie** die de spec noemt (profiel `jk_pb_app_onvolt_2025_06`), met bron per label vastgelegd |
| B7 | Backup | **Ja**, uitgewerkt in §8 |
| B8 | Releases | **Eén release 3.0.0** |

## 7 Metingen vóór fase 3

1. Active-mode T met 6 packs (eenmalige korte active-run of berekening uit poll-interval).
2. SoC-updategedrag over een volledige ontlading: interval, sprongen bij 100 %/kalibratie.
3. Diepste natuurlijke ontlading per seizoen uit bestaande HA-historie (`sensor.bms_*_state_of_charge`): komt ≥ 95 → ≤ 15 % voor?

## 8 Opslag, update, backup en herinstallatie

### Wat Home Assistant zelf regelt (geverifieerd in bron, 1 december 2026)

- `/data` is het persistente volume van een add-on en is altijd gemapt en schrijfbaar
  (developers.home-assistant, `docs/apps/configuration.md`). Een **update** vervangt alleen de
  container; `/data` blijft staan.
- Een **uninstall** verwijdert `/data` altijd (Supervisor `apps/app.py`, `unload()` →
  `remove_data(self.path_data)`). De map `app_config` wordt alleen verwijderd als de gebruiker bij
  verwijderen expliciet "ook configuratie verwijderen" kiest (`uninstall(remove_config=...)`).
- Een **HA-backup** (volledig of partieel met deze add-on) bevat `/data`. Opties: `backup: hot|cold`,
  `backup_pre`, `backup_post`, `backup_exclude`. De officiële MariaDB-add-on gebruikt precies dit
  patroon: `backup_pre: lock-tables-for-backup` / `backup_post: unlock-tables-for-backup`.
- Er is geen aparte HA-handleiding "database in een add-on". De officiële lijn is: eigen data in
  `/data`, consistent maken via `backup_pre`/`backup_post` of `cold`.

### Kan het niet gewoon in Home Assistant zelf?

| HA-opslag | Geschikt voor | Niet geschikt voor |
|---|---|---|
| Recorder states | Detailgrafieken (worden na `purge_keep_days` verwijderd) | Lifetime-gegevens |
| Long-term statistics | Uurtotalen energie/Ah per pack, blijven onbeperkt bewaard, ook bij purge | Capaciteitsruns, afwijsredenen, catalogus, bindingen, segmenten, minuutvensters |
| `.storage` | Alleen voor integraties in HA Core, niet voor een add-on | — |
| MQTT retained | Laatste toestand | Duurzame historie (geen database) |

Conclusie: **SQLite in `/data` blijft de bron**; energie-uurtotalen worden daarnaast als HA
long-term statistics gespiegeld. Dat is tegelijk de bron voor de grafieken in de kaart en een
tweede kopie van het gebruik die een herinstallatie overleeft.

### Ontwerp

| Situatie | Mechanisme |
|---|---|
| Normaal bedrijf | `/data/bbc.sqlite3`, WAL, één schrijver, transactie per afgesloten minuut |
| Update | Niets nodig: `/data` blijft. Bij start: schema-migratie (`PRAGMA user_version`) binnen één transactie; vóór migratie een kopie `bbc.pre-v<N>.sqlite3` (rollback bij terugzetten oude versie) |
| HA-backup | `backup_pre`: consistente snapshot via de SQLite online-backup-API naar `/data/bbc.snapshot.sqlite3`; `backup_exclude`: de live `bbc.sqlite3`, `-wal`, `-shm`. Zo bevat iedere backup één consistent bestand zonder de add-on te stoppen |
| Terugzetten HA-backup | Supervisor zet `/data` terug. Bij start: geen live database maar wel snapshot → snapshot wordt de live database. Integratie herstart met een gemarkeerd meetgat (geen dubbeltelling) |
| Uninstall + herinstallatie zonder backup | Dagelijkse snapshot ook naar `app_config` (`map: app_config:rw`, zichtbaar als `/addon_configs/<slug>/`), die een uninstall overleeft tenzij expliciet gewist. Bij start met lege `/data`: herstel uit die snapshot, met melding in de log |
| Alles weg | Gebruikstotalen kunnen uit de HA long-term statistics terug worden ingelezen (zelfde importroute als WP-B8). Capaciteitsruns niet; dat staat in de documentatie |

Tests: snapshot tijdens schrijven, herstart na terugzetten (geen dubbeltelling), herstel uit
`app_config`, migratie met rollbackkopie, `backup_exclude` in `config.yaml` gecontroleerd door
`test_addon_manifest`.

## 9 User changes 3.1 (2026-12-01)

User requests for release 3.1.0. Where they conflict with `SPEC_v1.3.md` the user decision wins;
each override is listed with the spec part it replaces.

| # | Change | Overrides |
|---|---|---|
| 1 | Dashboard title "Battery Bank" (YAML `title`, card picker names, docs). Url path `battery-bank-compact`, routes, `battery_bank_compact.yaml` and the `bbc-*` element names stay (stable links). Users change `title:` in their `lovelace:` block once (MIGRATION 3.0 → 3.1). | Spec title "Battery Bank Compact" |
| 2 | Every legend shows only the colour items its tab renders (`legend.js` `VARIANT_COLORS`); proven by rendering the generated views (`tests/frontend/ui-3-1.test.mjs`). New item "Accepted run · green" (pack page runs table). | §7 / VIS-07: the full Color legend on every view |
| 3 | Bank header tiles: SoC, Bank voltage (+ source subtext), Bank current, Nominal bank capacity, Packs reporting, BMS alarms, Lowest cell voltage, Highest cell voltage, Largest cell delta. Lowest / highest / delta are computed in the browser from each pack's own cell statistics (`cell_min`/`cell_max` + `cell_min_no`/`cell_max_no`, `cell_delta`), over current expected packs only; any expected pack not current → "— Incomplete" + "Subtotal · k/n packs: …" (DATA-02 kept). The pack name links to the pack tab (`a.nav`, not nested). Footer keeps only SoC range and Latest data. The bank card no longer reads `bank_max_cell_delta` / `bank_max_temperature` (still published). | §3 header (5 figures) and context line (delta, hottest probe, voltage) |
| 4 | Bank pack rows gain Lowest cell / Highest cell tiles (V, "cell n"); six equal columns, folding to 3 / 2 columns. | §3 compact row fields |
| 5 | Lowest cell = blue border, highest = red border; no "MIN"/"MAX" text in the grid (aria-label/title "lowest"/"highest"); all-equal: no colour, no text (summary "All cells … V"). Summary reads Lowest / Average / Highest. | §4 / §7 MIN red, MAX green with text; DATA-04 "MIN = MAX" text |
| 6 | Pack card temperatures: probes 1–2 + MOSFET only; history and diagnostics keep probes 3–5. | §4 all probes on the card |
| 7 | One section heading style on every tab (`.sect-h`, the native card-title size `--ha-card-header-font-size`, 24 px default) and one subsection style (`.sub-h`, 1.1em). Pack page: capacity section "Capacity", history "History", legend "Legend". | §6 section titles (pack name on the capacity card) |
| 8 | "BMS settings and details" is one native `entities` card; Status, settings groups and diagnostics groups are native `section` rows; notes ("Not verified", passive "Not received from this source") are `custom:bbc-note-row` lines inside the card, no extra cards. | §6 one card per group + markdown heading + conditional note cards |
| 9 | Read-only reasons that follow from mode / tiers (passive, writes off, permission unknown) are stated once by a `bbc-note-row kind: writes` at the top of the section ("Passive listening — all settings are read-only"); rows show only differing reasons (Not verified, Current value not received, Pack not current, Control unavailable) and keep the full reason as tooltip. | §6 / §11 reason under every read-only row |
| 10 | Version 3.1.0. | — |

## 10 User changes 3.2 (2026-12-02)

User requests for release 3.2.0. Where they conflict with `SPEC_v1.3.md` or an earlier decision
here or in `CONTRACTS.md`, the user decision wins; each override is listed.

| # | Change | Overrides |
|---|---|---|
| 1 | `install_dashboard` installs only the Battery Bank dashboard (`battery_bank_compact.yaml`, the frontend module and its Lovelace resource). The old JK-BMS generator (`dashboard.py`: `dashboard.yaml`, `packages/jkbms_aggregates.yaml`, `verify-entities.jinja`, its CLI, sample, plan, test plan and screenshots) is removed. No separate legacy option. Url path `battery-bank-compact`, file name and `bbc-*` element names unchanged. | §3 "tweede bestand naast het huidige"; B5 (template package kept in 3.x) |
| 2 | The add-on never deletes the old files on a user's Home Assistant: a `lovelace:` / `packages:` include may still point at them, and deleting an included file breaks the configuration check. While they exist it logs one INFO line at start (`dashboard_bbc.note_legacy_files`) pointing at MIGRATION.md "3.1 → 3.2", which tells the user to remove the includes first and then the files. | — |
| 3 | The entity-id helpers move to `entity_ids.py` (standard library only); YAML emission moves into `dashboard_bbc.py`. `dashboards/generate.py` renders the Battery Bank sample only; `check_entities.py` checks Battery Bank only. CI keeps the drift check on `dashboards/out/battery_bank_compact.yaml`. | — |
| 4 | Options `dashboard_cells` and `bank_completeness` are retired: they shaped only the old dashboard and its template package (Battery Bank takes the cell count per pack from the catalog; the bank sensors always follow DATA-02). A stored value, grouped or flat (2.5.x), is dropped (`config.RETIRED_OPTIONS`), never an error. | — |
| 5 | Dynamic packs. The dashboard shows `active_packs`: not archived **and expected**. A pack configured out of an explicit `bms_ids` (not expected) leaves the bank rows, Overview, Capacity and its tab at the next regeneration; the catalog keeps it (not archived, history kept) and listing the address again restores it under the same `pack_id`. `restrict_expected` now applies to an explicit `bms_ids` in passive listening too (it already ignored unlisted addresses), so the bank's expected count follows the configuration in both topologies. A configured pack that stops reporting stays expected and visible as not current (DATA-02); the catalog still never forgets (A9): only Archive (B4) retires a pack. Tests: `test_dashboard_sync.py::test_dynamic_pack_*`, `test_dashboard_bbc.py::test_not_expected_pack_left_out_everywhere`, `test_bbc_review_fixes.py::test_7_passive_explicit_bms_ids_drop_other_packs`. | NAV-02 / §3 Overview ("every known non-archived pack") for packs configured out of `bms_ids`; CONTRACTS C1 "passive listening: unchanged" for `restrict_expected` |
| 6 | Version 3.2.0. | — |

## 11 Patch 3.2.1 (2026-12-15): iOS scroll jump

User report: in the Home Assistant iPhone app (WKWebView) every data refresh scrolled the page up; desktop browsers were fine.

| # | Change | Evidence |
|---|---|---|
| 1 | `base.js` `_render()` no longer replaces `shadowRoot.innerHTML` (and the `<style>`) on every render. The markup is parsed into a `<template>` and `morphChildren()` patches the live tree: nodes whose position, type and tag match are kept, only changed text and attributes are written, only reshaped subtrees are replaced. Unchanged output mutates nothing. `renderCount` still counts render passes. | Local harness (HA 2026.2.3, replay gateway), Playwright WebKit with iPhone 15 emulation, window is the scroller, 30 s per position (~20–30 renders/s on Bank/Overview): before, scrollY jumped once per view (Bank 1449→349, Overview 3520→21, Capacity 5811→1531, pack tab 14303→11167) while document height stayed constant; Chromium (Pixel 7) never jumped. After: WebKit drift ≤ 6 px on every view (content-height jitter of the Overview card, same in Chromium). |
| 2 | An element marked `data-bbc-keep` owns its children: the history card's `.graphs` container keeps the native `hui-history-graph-card` elements attached across renders; they are replaced only when the window (6 h / 24 h / 7 d) changes, and the old graphs stay visible until the new ones are ready. | `tests/frontend/scroll-stability.test.mjs` |
| 3 | `bbc-setting-row` uses delegated listeners attached once (patched nodes would otherwise collect duplicates) and never calls `focus()` on an input that already has focus (iOS scrolls a focused input into view); an input not being edited shows the rendered value. | `tests/frontend/scroll-stability.test.mjs` |
| 4 | Version 3.2.1. | — |
