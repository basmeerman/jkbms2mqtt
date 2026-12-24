# Battery Bank Compact — implementation plan

> **Historical.** Carried out in releases 3.0.0 to 3.2.0. "Now", "missing" and "Code does" describe release
> 2.6.1, and module names are the planned ones. Current behaviour: [`CONTRACTS.md`](CONTRACTS.md) and the
> [add-on manual](../../jkbms2mqtt/DOCS.md).

Plan for [`SPEC_v1.3.md`](SPEC_v1.3.md) (1 December 2026), drawn up against
checkout `a93f53b` (release 2.6.1). The spec is normative; this document describes how and in which
order we build it, where the spec differs from the code and which decisions are still open.

Analysis carried out by three independent read-only agents (backend, frontend, verification of the
spec claims against the code) plus our own reading of the spec, README and reference screenshots.

## 1 Summary

The spec describes three layers that are now largely missing:

| Layer | Exists now | Missing |
|---|---|---|
| Backend source | Frames, discovery, availability (passive), write tiers | Lasting pack catalog, freshness in active mode, bank aggregation in the backend |
| Backend storage | Only `/data/known_packs.json` (list of addresses) | SQLite store, energy integration, capacity estimator, segments, import |
| Frontend | YAML dashboard with 3 HACS cards, pack detail as a subview | Local JS module, native views per pack, Capacity, legends, settings with BMS sublabel |

Size: large. User decision (1 December 2026): everything in **one release 3.0.0**. Major, because
active-mode availability changes, the bank sensors move to the backend and the add-on gets
`homeassistant_api`. Internally we still build in the order Live → Usage → Capacity (§4), each
work package as its own PR to a feature branch `feat/battery-bank-compact`; only when everything is
finished and verified does that branch go to `main` and does the release follow.

## 2 Differences between the spec and the current code

Verified against `a93f53b`. On delivery the spec is updated on these points as errata.

| # | Spec says | Code does | Consequence |
|---|---|---|---|
| A1 | 3 Additional BMS switches are "Not received" in passive | Correct, but they are *also* hidden in active mode: `verified=False` (`entities.py:706-715`), bit positions in `0x1114` not confirmed on hardware | Row shows `Not verified` unless `debug_unverified_fields`; offer no write control |
| A2 | Groups Basic switches / Basic settings / Safety thresholds | Current dashboard: only Basic settings (switches at the top) and Safety thresholds | New grouping per the spec; no functional difference |
| A3 | Balance switch not received → UNKNOWN | It *is* received in passive: charging/discharging/balance_switch are 32-bit settings in the settings frame | Charge/Discharge/Balance ON/OFF works in both modes |
| A4 | Availability of the source is leading | Only in passive (`stale_after_s`). Active always publishes `online` (`bms_runner.py announce_discovery`) | Add freshness in active mode (decision B2) |
| A5 | Wire resistance | Exists as `cell_{n}_ohm`, but is called "Cell n resistance"; the register comment says wire resistance, the dataclass says internal resistance | Rename to Wire resistance (label), entity id stays |
| A6 | Diagnostics table (12 fields) | Code has more: alarm text, probes 1–5 + MOS temperature, cell statistics (avg/delta/min/max + cell number), `last_seen`, `total_power` (forbidden in the UI), heating (unverified) | Include all fields that are not forbidden in the coverage list (SET-01) |
| A7 | BMS app sublabels from profile `jk_pb_app_onvolt_2025_06` | Repo contains no app labels, only protocol names (`VolCellOVPR`) | Labels come from an external source; mark as profile-based until confirmed against our own JK app (decision B6) |
| A8 | — | Bug with respect to SET-03: `_conditional_row` (`dashboard.py:664-681`) shows no row when the tier is `unknown/unavailable` | Solved in the new settings row; repair the old dashboard too |
| A9 | Pack does not disappear | `FORGET_AFTER_S=3600` (`passive_listener.py:69`) removes a silent pack from the dashboard after 1 hour | Catalog separate from the transport set; the catalog never forgets |
| A10 | Serial number as identity | Passive never receives device info (0 type-0x03 frames in fixtures) | Identity in passive = address binding + explicit user actions |

Measured from the recordings of 30 November: cycle T passive = 4.84 s median (4.74–4.94) for all 6 packs; SoC is
a whole percent and steps about every 250–300 s at 35–50 A; current sign + = charging, − = discharging (matches the spec).

## 3 Architecture

### Backend (Python, existing add-on)

| Module | Task |
|---|---|
| `catalog.py` | Packs with opaque `pack_id` (`p001…`), address↔pack bindings with validity interval, states known/expected/current/archived, actions archive / register_replacement / migrate; seed from `known_packs.json` |
| `freshness.py` | T per mode (passive: measured median; active: poll interval + bus time, measured), current / stale / not-seen; active-mode availability |
| `bank.py` | §9 pure: weighted SoC, sum of currents, median voltage, spreads, N/M subtotals; offline pack stays in the denominator |
| `energy.py` | Trapezoid integration, split at sign change, gaps > 3·T, restart = gap, no extrapolation |
| `capacity.py` | `soc_dc_estimate_v1` as a frozen, versioned profile; runs accepted/rejected with reason |
| `store.py` | SQLite (stdlib) in `/data/bbc.sqlite3`, `user_version` migrations, WAL, one writer task, checkpoint per minute |
| `results_publisher.py` | Compact MQTT sensors + export to HA long-term statistics |

One sample sink `on_sample(address, t_mono, t_utc, JkRealtime, source)` fed by `PassiveListener._publish_status`
and `BmsRunner._poll_once`, so that both modes integrate identically.

Schema v1 (sketch): `meta`, `packs`, `bindings`, `config_segments`, `counters`, `minute_agg` (48 h), `day_agg`,
`month_agg`, `runs`, `imports`. Details in WP-B1.

MQTT publication:
- fast, not retained, at most 1×/min: per pack charged/discharged Ah/kWh (`total_increasing`), coverage 24 h; bank SoC, current, spreads, `packs_current N/M`;
- slow, retained, only on change: per pack `capacity_estimate_kwh` with small attributes (status, last 3 runs, range, profile); `bridge/catalog` manifest;
- full history (day/month/runs) as HA external statistics (`jkbms2mqtt:p001_…`), read by the card through the supported `recorder/statistics_during_period` WS call with HA authentication. Not via `/local` (unprotected), not via ingress (admin-only).

### Frontend (one local module, no build step)

- Plain JS web components with shadow DOM, no Lit (only reachable through private import paths), no HACS, no CDN.
- Source in `src/jkbms2mqtt/frontend/`; the add-on copies atomically to `/homeassistant/www/jkbms2mqtt/bbc-<version>-<hash>/`; the previous version stays as rollback.
- Resource registration through the `lovelace/resources` WS API (requires `homeassistant_api: true`); fallback: a one-time manual resource pointing at a fixed `loader.js`.
- Dashboard stays YAML-mode, generated by the existing generator as a second file `battery_bank_compact.yaml` next to the current one. Views: Bank, Overview, Capacity, `pack-<pack_id>` (no subviews).
- Custom: bank header/rows, pack card (shared by Overview and detail), Capacity, legends, period selection, `bbc-setting-row` (label + `BMS: <app-label>`, control via `hass.callService` on the existing number/switch entities; read-only with reason when passive / tier ≠ on / pack not current).
- Native: tab strip, `history-graph` (≤ 8 entities; Current, Voltage, SoC each separate; cell min/max/delta; temperatures), entities cards for diagnostics/nameplate/Mode/tiers.
- Theme: `--bbc-*` tokens on `:host` mapped to HA tokens with fallback; dark via `hass.themes.darkMode`, never `prefers-color-scheme`.

## 4 Work packages

Each package: its own PR, ruff + mypy strict + 100 % branch coverage, review by a second agent, replay tests on
`tests/fixtures/passive/` where it touches message processing.

### Phase 1 — Live

| WP | Content | Size | Evidence (§13) |
|---|---|---|---|
| B2 | `catalog.py` + seed + bindings + manifest; catalog separate from FORGET | M | DISC-01/02/03 via replay (6 packs, BMS_0 stays) |
| B3 | Freshness per mode, active-mode availability | S–M | DATA-01, replay T ≈ 4.84 s, fake clock |
| B5 | `bank.py` + bank MQTT sensors | S | DATA-02/03 table tests |
| B9 | Write condition 4 (no write to a pack that is not current) | S | SET-02..04 |
| F2 | Settings metadata: label, bms_label, source, profile for 37 keys | S | SET-01/07/08 |
| F1 | Generator `dashboard_bbc.py`: views, routes, manifest, history, legends; extend `check_entities.py` | M | NAV-01/02/03, HIST-02, OPS-01, UI-01 |
| F4 | JS tooling: `package.json` + lockfile, Node test runner + happy-dom, CI job `frontend` | S | UI-02, DATA-01 |
| F3 | Asset installation, version hash, rollback, resource registration | M | OPS-02 |
| F5 | Pack card (shared), Bank, legend | L | VIS-01/07, DATA-04 (8/16/24 cells, equal extremes, missing cell) |
| F6 | Setting row | M | SET-02/03/05/06 |
| F8 | History period adapter (card helpers, fallback 24 h) | S | HIST-01 |
| F9 | Playwright against Docker HA (min + stable) + mosquitto, seed via fixture replay, screenshots light/dark/mobile/offline | M | VIS-02..05, VIS-08 — nightly/manual, not PR-blocking |
| F10 | Docs: one-time steps, choice of variant, rollback | S | OPS-02 |

### Phase 2 — Usage

| WP | Content | Size | Evidence |
|---|---|---|---|
| B1 | `store.py` schema v1, migrations, WAL, checkpoint, purge, backup hook | M | crash simulation, migration empty→v1 |
| B4 | `energy.py` + minute/day/month with daylight-saving time + sample sink | M | CAP-01/02, hypothesis properties |
| B7 | Export to HA statistics | M | mocked WS |
| F7a | Capacity: usage, coverage, EFC, lifetime energy, field legend | M | CAP-07/10/12 (usage part) |

### Phase 3 — Capacity

| WP | Content | Size | Evidence |
|---|---|---|---|
| B6 | `capacity.py` `soc_dc_estimate_v1`, runs, median of 3, segments | M | CAP-03/04/05/13 synthetic |
| F7b | Capacity: bank aggregation, trends, period filter, annual overview, results list | M | CAP-08/09/11/12/14 |
| B8 | Recorder import: dry run, confirmation, idempotent | L | CAP-15 |

## 5 Risks

- **The capacity estimate can stay empty for a long time.** The profile requires a natural discharge from ≥ 95 % to ≤ 15 %. If the Cerbo/ESS never discharges the bank that deeply, it stays at `No valid run yet` — that is the specified behaviour, but the usefulness of phase 3 depends on it. Measure first (see §7).
- **Integer SoC** gives about ±1.25 % uncertainty over 80 pp.
- **Recorder history stays tied to the address** (`sensor.bms_<address>_*`). After a replacement on the same address the dashboard shows history only within the binding interval; older history as "not linked".
- **YAML dashboard and new packs:** HA reads the file again, but an open browser only after a refresh. Documented, not promised as live.
- **Playwright against a real HA** is heavy; therefore not PR-blocking.
- **Maintenance:** our own JS module means our own maintenance when the HA frontend changes (spec §12 acknowledges this).

## 6 Decisions (taken 1 December 2026)

| # | Decision | Outcome |
|---|---|---|
| B1 | Source of nominal Ah/V per pack | **BMS value** (`nominal_capacity_ah`; nominal voltage = cell count × 3.2 V for LFP), visibly labelled `BMS configured`. No extra add-on option |
| B2 | Active-mode availability follows freshness | **Yes**, for controls too |
| B3 | `homeassistant_api: true` | **Yes** (resource registration, statistics, import) |
| B4 | Catalog actions archive / replacement / migrate | **Yes**, as MQTT buttons on the bridge device + JSON command topic |
| B5 | Bank sensors to the backend | **Yes**; the template package still exists next to the backend sensors in 3.0, with a deprecation notice |
| B6 | BMS app sublabels | **Take over from the documentation** that the spec names (profile `jk_pb_app_onvolt_2025_06`), with the source recorded per label |
| B7 | Backup | **Yes**, worked out in §8 |
| B8 | Releases | **One release 3.0.0** |

## 7 Measurements before phase 3

1. Active-mode T with 6 packs (one short active run or a calculation from the poll interval).
2. SoC update behaviour over a full discharge: interval, jumps at 100 %/calibration.
3. Deepest natural discharge per season from existing HA history (`sensor.bms_*_state_of_charge`): does ≥ 95 → ≤ 15 % occur?

## 8 Storage, update, backup and reinstallation

### What Home Assistant itself takes care of (verified in source, 1 December 2026)

- `/data` is the persistent volume of an add-on and is always mapped and writable
  (developers.home-assistant, `docs/apps/configuration.md`). An **update** replaces only the
  container; `/data` stays.
- An **uninstall** always deletes `/data` (Supervisor `apps/app.py`, `unload()` →
  `remove_data(self.path_data)`). The `app_config` folder is deleted only if the user explicitly
  chooses "also delete configuration" when uninstalling (`uninstall(remove_config=...)`).
- An **HA backup** (full, or partial with this add-on) contains `/data`. Options: `backup: hot|cold`,
  `backup_pre`, `backup_post`, `backup_exclude`. The official MariaDB add-on uses exactly this
  pattern: `backup_pre: lock-tables-for-backup` / `backup_post: unlock-tables-for-backup`.
- There is no separate HA guide "database in an add-on". The official line is: own data in
  `/data`, made consistent through `backup_pre`/`backup_post` or `cold`.

### Can it not simply be done in Home Assistant itself?

| HA storage | Suitable for | Not suitable for |
|---|---|---|
| Recorder states | Detail graphs (deleted after `purge_keep_days`) | Lifetime data |
| Long-term statistics | Hourly energy/Ah totals per pack, kept indefinitely, also through a purge | Capacity runs, rejection reasons, catalog, bindings, segments, minute windows |
| `.storage` | Only for integrations in HA Core, not for an add-on | — |
| MQTT retained | Last state | Durable history (not a database) |

Conclusion: **SQLite in `/data` stays the source**; hourly energy totals are also mirrored as HA
long-term statistics. That is at the same time the source for the graphs in the card and a
second copy of the usage that survives a reinstallation.

### Design

| Situation | Mechanism |
|---|---|
| Normal operation | `/data/bbc.sqlite3`, WAL, one writer, one transaction per completed minute |
| Update | Nothing needed: `/data` stays. At start: schema migration (`PRAGMA user_version`) within one transaction; before the migration a copy `bbc.pre-v<N>.sqlite3` (rollback when going back to an old version) |
| HA backup | `backup_pre`: consistent snapshot through the SQLite online backup API to `/data/bbc.snapshot.sqlite3`; `backup_exclude`: the live `bbc.sqlite3`, `-wal`, `-shm`. This way every backup contains one consistent file without stopping the add-on |
| Restoring an HA backup | Supervisor restores `/data`. At start: no live database but a snapshot → the snapshot becomes the live database. Integration restarts with a marked measurement gap (no double counting) |
| Uninstall + reinstallation without backup | Daily snapshot also to `app_config` (`map: app_config:rw`, visible as `/addon_configs/<slug>/`), which survives an uninstall unless explicitly deleted. At start with an empty `/data`: restore from that snapshot, with a message in the log |
| Everything lost | Usage totals can be read back from the HA long-term statistics (same import route as WP-B8). Capacity runs cannot; the documentation says so |

Tests: snapshot during writing, restart after a restore (no double counting), restore from
`app_config`, migration with rollback copy, `backup_exclude` in `config.yaml` checked by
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
| 1 | `install_dashboard` installs only the Battery Bank dashboard (`battery_bank_compact.yaml`, the frontend module and its Lovelace resource). The old JK-BMS generator (`dashboard.py`: `dashboard.yaml`, `packages/jkbms_aggregates.yaml`, `verify-entities.jinja`, its CLI, sample, plan, test plan and screenshots) is removed. No separate legacy option. Url path `battery-bank-compact`, file name and `bbc-*` element names unchanged. | §3 "second file next to the current one"; B5 (template package kept in 3.x) |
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
