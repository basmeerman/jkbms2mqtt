# Implementation status — PR #44 / `feature/esphome-ble-ingest`

**Assessed:** 2026-12-15. **Step 0 (sync) done 2026-12-15:** remote docs merged, `main` merged, `ble_ingest.py` lint/type/coverage fixed, legacy-contract snapshot generated (BLE code not yet active, so it captures the pre-BLE contract), full suite green; pushed to `feature/esphome-ble-ingest`. **Authoritative requirements:** [`OWNER_DECISIONS_V3.md`](OWNER_DECISIONS_V3.md)
(on `origin/feature/esphome-ble-ingest`), which supersedes conflicting text in
`PLAN.md`, `SPEC.md`, `MANAGEMENT_SPEC.md` and `TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md`.

Legend: **[V]** verified fact (command output or code read in this assessment) ·
**[A]** assumption · **[HW]** needs hardware evidence that does not exist yet.

## Update 2026-12-21 — fewer BMS beeps: firmware 1.2.1, add-on 3.4.1

- **[V]** Owner reported frequent (double) beeps from the packs. Cause: the BMS beeps on every received
  command (syssi/esphome-jk-bms #119, #440, #664) and firmware 1.2.0 sent `0x97` + `0x96` to every pack
  every 60 s (`info_interval`), i.e. two beeps per pack per minute.
- **Firmware 1.2.1:** `0x97` only on connect (and for a write's readback); periodic `0x96` every
  `info_interval`, now default and YAML `1h` (`0s` = only on connect). Settings and device info are
  re-published from the cache every 60 s without a BLE command, with their original `t_ms`.
- **Add-on 3.4.1:** freshness is enforced for cell-info frames only; settings / device info carry their read
  time (`now - age`), so a cached frame never verifies a write, lifts a write block, or moves
  `*_last_read`; a frame of unknown age (before the gateway clock is known) does not count as a read.
- **Known limit [A]:** a BLE write needs a settings read younger than 120 s (`READBACK_MAX_AGE_S`); with a 1 h
  refresh writes are refused most of the time. Writes are off today; revisit before enabling them.
- Built with ESPHome 2026.11.3 (2026.12 / ESP-IDF 6.1 lacks `mbedtls/pkcs5.h`).

## Update 2026-12-18 — two gateways on hardware, released as 3.3.0

- Both gateways run firmware `jk_ble_gateway/1.2.0` [V `/diag.json`]. S3 `jk-ble-gateway`: packs 0, 2, 3
  (no rotation needed). LOLIN D32 `jk-ble-gateway-2` (Wi-Fi, garden house): packs 4, 5, 6. All six links
  connected and streaming all three frame types; no reconnects [V `/frames.json`].
- D32 with Wi-Fi + three links, first minute: `heap_internal_free` 67.7 KB, `heap_min` 64.9 KB, largest block
  41 KB [V `/diag.json`]. Four links on the D32 still [HW]. S3 RSSI to pack 2 is weak (-90 dBm).
- Branch merged to `main` as 3.3.0 (frontend module version bumped with it). Full local CI green: 1744 pytest
  at 100 % branch coverage, ruff, mypy, dashboards in sync, 153 frontend tests.

## Update 2026-12-18 — several BLE gateways in the add-on (branch `ble/multi-gateway`)

Owner 2026-12-18: build multi-gateway support into the add-on now (firmware
1.1.9 found five stable links per ESP on the tested board), still working with
one gateway; one shared `command_key`. Supersedes D5's "one LOLIN D32" for the
add-on side only; the firmware is unchanged.

- `bluetooth.gateway_id`: a plain node name (one gateway, every pack of
  `bms_ids`, unchanged) or `<node>: <addresses>` per gateway separated by `;`
  (`config.parse_gateways`). Every pack on exactly one gateway; the union must
  equal `bms_ids`; checked at startup. [V unit]
- `BleBridge`: a pack's messages only from its own gateway (SPEC "two gateways
  claiming same address": deterministic configured owner, never merged);
  `GatewayStream` (boot id / seq / clock) per gateway; a gateway's status only
  for its own packs; writes to the pack's gateway (`ble_writes`). [V unit]
- Gateway diagnostics: one gateway keeps `jkbms2mqtt/ble_gateway/{status,health}`
  and the `jkbms2mqtt_bridge_ble_gateway_*` ids; with more, each gateway's
  carry its node name. Pack entities never change. [V unit]
- Learnt split (owner 2026-12-18): `gateway_id: "jk-ble-a; jk-ble-b"` lets every
  gateway serve every pack; the bridge takes a pack's frames from one gateway at
  a time (its owner, set by the first frames) and lets another take over only
  when the owner is offline, its link to the pack is down, or it sent no frame
  for `frame_stale_s`. Retained link messages claim nothing. Per-pack diagnostic
  `BLE gateway`. The fixed form above still pins it. [V unit]
- `jk-ble-gateway-d32.yaml`: LOLIN D32 as a temporary second gateway, up to four
  links, Wi-Fi via Improv serial (no credentials in the build). Compiled with
  ESPHome 2026.11.3: static RAM 75,188 of 124,580 B (60.4 %), flash 72.4 % [V compile].
  Runtime heap with Wi-Fi + four links [HW].
- Not verified: two real ESPs on one broker (MLT-08).

## Update 2026-12-17 — owner decisions + WP5 dashboard (branch `ble/wp5-dashboard`, not pushed)

Owner decisions of 2026-12-17 are recorded in [OWNER_DECISIONS_V3.md](OWNER_DECISIONS_V3.md) "Owner decisions 2026-12-17". Status per decision; **nothing is hardware-verified [HW]**.

| # | Decision | Implementation | Evidence |
|---|---|---|---|
| 1 | Tiers of the 16 BLE-only settings as proposed; comm protocols / port mode / emergency / GPS locks read-only | Code already matched; `Write.tier_source` `proposed` -> `owner`, matrix regenerated | `test_jk_ble.py::test_ble_only_setting_tiers_match_the_owner_decision` [V] |
| 2 | Refuse commands absent from the supported-commands bitmask; UI read-only "Not supported by this BMS" | Gate unchanged (`ble_writes._gate`); new per-pack `sensor.<bms>_unsupported_settings` (count, attributes `keys` + `reason`); setting rows read it (`support_entity`) | `test_ble_wp5.py`, `tests/frontend/ble-wp5.test.mjs` [V]; HA registry dump in local E2E [V] |
| 3 | JK02_24S read-only | Unchanged (writes refused); the same sensor lists every setting with reason "Read-only: writes are not supported for the JK02_24S frame layout" | `test_ble_wp5.py::test_24s_pack_lists_every_setting_as_read_only` [V] |
| 4 | Write audit not persisted in the store | Unchanged (MQTT + log). Note: item 6 keeps a separate tiny journal of *in-flight* writes only (`/data/ble_pending_writes.json`, emptied on each outcome) | docstring `ble_writes.py` |
| 5 | Protocol switch: keep BLE retained states; regenerate dashboard for the protocol | `dashboard_bbc` takes `protocol`; `DashboardSync.protocol = settings.protocol`; the add-on's start-up sync rewrites the file when the protocol changed (`.prev` kept). serial/tcp output byte-identical to before; bluetooth = superset (every RS485 field has a BLE source) | `test_dashboard_ble.py::test_protocol_switch_regenerates_the_dashboard`, committed `dashboards/out/*.yaml`, `check_entities.py` both variants [V] |
| 6 | Pending write lost by broker reconnect / bridge restart -> explicit UNKNOWN_OUTCOME | `PendingJournal` (entry before the command is published, removed after the outcome is out); shared by all sessions of a run and backed by a file for restarts; `BleWriteManager.recover()` at each session start publishes `write_result` + `write_audit` UNKNOWN_OUTCOME and blocks the pack until a fresh read of the setting's frame type | `test_ble_wp5.py` (reconnect, restart from file, device-info setting, unknown pack/param, unreadable file) [V] |

WP5 dashboard (protocol `bluetooth` only; serial/tcp unchanged):

- **Pack tab:** new `custom:bbc-charge-card` under the pack card with three separate kinds — actual state (charge status, balancer status, balancing current, Balance switch), *measured* time in charge status, and setpoints RCV / RFV / SoC 100 % / RCV time / RFV time as read back, each with "read Ns ago" from the new `settings_last_read` / `device_info_last_read` sensors. History card gains a "Charge and balancer status" state timeline.
- **Settings / diagnostics:** every BLE-only setting in its existing group (tier from the catalog; read-only rows with reason), BLE-only diagnostics in Diagnostics / Nameplate plus new groups Protection countdowns, Communication, Bluetooth link. No duplicates (raw enum ids replaced by their text twins; charge-card fields not repeated). JK app labels of BLE-only settings: none verified -> "BMS label not verified".
- **Bank tab:** compact per-pack charge-status tiles (linked to the pack tab).
- **Capacity tab:** O12 "Charge timeline (all packs)" — native history graphs in one column (aligned time axes), one window selector: charge status (state timeline), time in charge status, SoC, remaining Ah, pack voltage, lowest / highest cell voltage. Placed on Capacity because it compares all packs (one instance instead of six copies on pack tabs).
- Legends list the charge / timeline definitions only where shown; colours unchanged. `base.js` now counts each entity id once (cards no longer re-render on unrelated updates).
- Local E2E (127.0.0.1 only: mosquitto, HA 2026.2.3, bridge on `bluetooth`, fake gateway publishing the syssi fixture frames for addresses 0,2,3,4,5,6): every BLE entity id the dashboard references exists in the HA entity registry; screenshots light/dark at 1440 and 390 px. The only registry misses are the unverified packed-bit twins, as on serial (hidden unless `debug_unverified_fields`).

Open: JK app labels for the BLE-only settings need a primary source (screenshot) before they can replace "BMS label not verified"; `charge_status_elapsed_s` unit still unverified on hardware; BLE label "Heating" (setting) and the RS485 live "Heating" would share an entity id only with `debug_unverified_fields` on; frontend module version bumped to 3.3.0 at release.

## Update 2026-12-16 — bridge side of BLE (branch `ble/bridge`, not pushed)

Implemented per [CONTRACT_V2.md](CONTRACT_V2.md); **nothing is hardware-verified [HW]**.

| WP | What | Files | Evidence |
|---|---|---|---|
| WP1 | `connection.protocol` = `serial`\|`tcp`\|`bluetooth` (one source per bridge); 3.2 `transport` migrated (`tcp_gateway`->`tcp`, `usb_serial`->`serial`) via the Supervisor like the 2.6 migration; `bus.topology` stays the serial/tcp sub-choice; new `bluetooth` group (`gateway_id`, `command_key` password, `frame_stale_s`) | `config.py`, `options_migration.py`, `config.yaml`, `translations/en.yaml`, `DOCS.md` | `test_protocol_option.py`; legacy snapshot unchanged [V] |
| WP3 | Canonical BLE field catalog + decoder, ported from syssi @ `aeb83c2` with a citation per row; 0x01/0x02 (24S + 32S)/0x03; variant from device-info software version (cpp:1999-2004); passwords never decoded | `protocol/jk_ble.py`, `ble_field_docs.py`, `scripts/build_ble_field_table.py`, generated `web/field_table.js` + `BLE_FIELD_MATRIX.md` | `test_jk_ble.py`: 15 upstream example frames (incl. a real V15.37 device-info frame, syssi #681), synthetic frames, and agreement of every mapped field with the HW-verified native RS485 frame decoder [V, code-level] |
| WP3 | v2 ingest: strict validation, seq/boot ordering, stale by gateway clock, one frame = one sample, same topics / unique ids, missing fields unknown, settings readback, identity, link/health diagnostics | `ble_ingest.py`, `ble_source.py`, `ble_entities.py`, `app.py` | `test_ble_ingest.py`, `test_ble_source.py`, `test_ble_entities.py` |
| WP4 | Signed writes: tier gate, key, JK02_32S only, one pending per pack, fresh readback, supported-command bitmask, ack, read-after-write -> VERIFIED/FAILED/UNKNOWN_OUTCOME, drift block, audit | `ble_writes.py`, `write_executor.py` (shared gate) | `test_ble_writes.py`; HMAC vectors in [CONTRACT_V2_TEST_VECTORS.md](CONTRACT_V2_TEST_VECTORS.md) (checked with openssl) |

Open (as of 2026-12-16; tiers, 24S, audit, retained states and WP5 settled on 2026-12-17, see above):
probe 3/5 order vs RS485 spec; `charge_status_elapsed_s` unit.

## 0. Repository and branch state

| Item | State |
|---|---|
| `main` | `2ff4c1b` (v3.2.1) [V] |
| `origin/feature/esphome-ble-ingest` | 25 commits ahead of main's merge-base `d9e8a24` (v3.2.0); 1 behind main (`2ff4c1b`). Latest 11 commits are docs only (OWNER_DECISIONS_V3, TRANSPORT_SECURITY_AND_BLE_TOPOLOGY, PLAN/SPEC/MANAGEMENT_SPEC revisions) [V] |
| Local working branch (agent worktree) | `feature/esphome-ble-ingest` at `34268de` = old remote tip `443e0d7` + merge of `origin/main` (`573c48b`) + one WIP commit `34268de` (`tests/unit/test_legacy_snapshot.py`, preserved from a stopped agent, **unreviewed**). Not pushed [V] |
| Divergence local ↔ remote | Local lacks the 11 new remote docs commits; remote lacks the `main` merge and the WIP test. `git merge-tree` shows a **clean** merge (no conflicts) [V]. Not merged yet, per instruction |
| PR #44 CI (remote tip) | **red**: `lint` fail, `test` fail (coverage < 100 %), `docker-build` skipped; `dashboards`, `frontend` pass [V] |

## 1. Implemented and tested

| What | Files | Evidence |
|---|---|---|
| Nothing BLE-related is implemented *and* fully tested end-to-end. | — | — |
| v1 BLE ingest JSON parser — contract tests pass | `src/jkbms2mqtt/ble_ingest.py`, `tests/unit/test_ble_ingest.py` | 19/19 pass locally [V]; but see §2 (lint/type/coverage fail) |
| Existing serial/TCP active + passive stack, Battery Bank dashboard (v3.2.1) | whole `src/` | main CI green; local: 1425 passed [V] |

## 2. Implemented but not yet (properly) tested / not CI-clean

| What | Problem | Files |
|---|---|---|
| `ble_ingest.py` v1 parser | ruff: UP035 + F401 (line 14); mypy --strict: 2 errors (line ~95 union operands); branch coverage 90 % (lines 54, 60, 79, 90, 93) → repo-wide 99 %, CI gate is 100 % [V] | `ble_ingest.py`, `test_ble_ingest.py` |
| ESPHome producer YAMLs (1-BMS, six-client `max_connections: 6`) | Never compiled or flashed; external component pinned to `syssi/esphome-jk-bms@main` (not a commit); uses `uptime_ms` at publish time, not fresh-frame time [V] / [HW] | `esphome/jk-pb-v15-ble-ingest.yaml`, `esphome/jk-pb-v15-ble-six-experimental.yaml` |
| Legacy-contract snapshot test (WIP) | Fails: snapshot fixture `tests/fixtures/snapshots/legacy_contract_ble_off.json` was never generated; content unreviewed [V] | `tests/unit/test_legacy_snapshot.py` |

## 3. Partially implemented

| Requirement | Present | Missing |
|---|---|---|
| D1 protocol selection | `Transport` (`tcp_gateway`/`usb_serial`) × `Topology` (`active_polling`/`passive_listening`) in `config.py` [V] | Owner-facing `serial` / `tcp` / `bluetooth` choice + migration; `bluetooth` path absent |
| D2 field catalog | Split across `entities.py`, `settings_meta.py` (labels + JK app names), `protocol/jk_settings.py` (RegisterDef + tiers), `docs/FIELD_MATRIX.md` (RS485 V1.0/V1.1 vs repo vs phinix, generated by `scripts/build_field_matrix.py`) [V] | One canonical catalog with per-protocol availability, read/write support, tier incl. `critical`, HA type, dashboard section; BLE side absent |
| D3 priority fields | RCV, RFV, SOC100 voltage settings exist (`jk_settings.py:95–96`, `settings_meta.py:78–81`) with read-only twins; balancing switch + `balance_current` + balancing state [V] | RCV Time / RFV Time (RS485 info block); `charge_status`, `charge_status_elapsed_s` (BLE only); balancer status details; O12 six-pack timeline |
| D4 write tiers | `basic` / `safety` tiers, `write_executor.py` + `write_ledger.py` (Modbus), byte-offset settings addressing proven on HW for 32 numerics on BMS 1 (`jk_settings.py:200–222`) [V] | `critical` tier; transport-neutral central management layer (state machine, per-pack queue, readback, audit) usable by BLE |
| D6 extra RS485 fields | All D6 fields located in `docs/FIELD_MATRIX.md` with V1.1 byte offsets [V] | Decoders, chunked info-block reads beyond `INFO_BLOCK_WORDS = 0x50` (`jk_modbus.py:104`), metadata, publishing, dashboard, HW verification |

## 4. Not implemented

- WP1: `serial|tcp|bluetooth` option, migration, tests for stable HA IDs across switches.
- WP2: RS485 expansion (D6 list), chunked `0x1400` info reads, passive-frame availability rules.
- WP3: BLE v2 ingress (`telemetry/settings/capabilities/ack`), MQTT receiver wired into `app.py`, normalization into Catalog/bank/usage, freshness/sequence/boot-epoch, source allowlist, `BLE_FIELD_MATRIX.md` from a pinned syssi commit, six persistent links YAML with heap/link metrics.
- WP4: bridge-owned BLE command path (`jkbms2mqtt/control/ble/v2/<address>/request`), ESPHome allowlisted command dispatcher (C++/lambda), credential provisioning, ack + read-after-write, audit, drift detection, `critical` workflow.
- WP5: Pack-detail rework (priority fields, per-row provenance/pending/result, compare-and-commit), O12 timeline, Recorder-friendly text states.
- WP6: E2E tests with a simulated BLE producer, CI ESPHome compile, 24 h / 7 d soak, CAN/RS485 coexistence, rollback.
- Deliverables named in the specs: `BLE_FIELD_MATRIX.md`, `CAPABILITY_MATRIX.md`, `BLE_CONNECTION_BENCHMARK.md`, `CONTRACT_V2` documentation.

## 5. Conflicts with the updated requirements

| # | Conflict | Where | Resolution proposed |
|---|---|---|---|
| C1 | BLE **sidecar** / mixed sources | `PLAN.md` D3/D4/WP3, `SPEC.md` §3/§8 (T04), `MANAGEMENT_SPEC.md` M17, `TRANSPORT_SECURITY…` §2 | Superseded by D1: one protocol per bridge instance. Drop sidecar from code plan and tests; keep docs as historical with a banner |
| C2 | Separate `enable_ble_management` "mode" | `SPEC.md` §6.3, `MANAGEMENT_SPEC.md` | D4: no separate management *mode*; normal tier gates + optional independent backend enable flag (defense-in-depth). Implement as flag, default off |
| C3 | Rotating BLE connections / 3+3 gateways as recommendation | `TRANSPORT_SECURITY…` §4.3–4.5 | D5: six **persistent** links on one LOLIN D32 is the target; rotation/second ESP only by later owner decision after a reported blocker |
| C4 | RCVTime register address | D6 text says spec byte `0x104` = "register `0x1482` under byte-offset convention" | Repo evidence says the info block is byte-addressed: wire address = `0x1400 + 0x104 = 0x1504` (BMS_1 sweep capture; jean-luc1203 writes RCVTime at `0x1504`; `jk_settings.py:200–222`). `0x1482` is the *word*-offset convention. **Needs owner confirmation + HW capture before coding** [HW] |
| C5 | My earlier phase-1 agent brief (this session) included sidecar mode | agent was stopped before writing BLE code; only the WIP snapshot test exists | Discard the sidecar parts; re-brief per D1 |
| C7 | `critical` tier (OWNER_DECISIONS_V3 D4, MANAGEMENT_SPEC M13) | owner 2026-12-15 | Superseded: only `basic` / `safety`; non-setting actions not offered — see [ESP_GATEWAY_DESIGN.md](ESP_GATEWAY_DESIGN.md) §4 |
| C8 | Broker ACL per ESP principal (TRANSPORT_SECURITY §3, SPEC §6.4) | owner 2026-12-15: no ACLs | Proposed: ESPHome native API with encryption key for telemetry + commands (option A), see ESP_GATEWAY_DESIGN §2 |
| C9 | C4 resolved by research | `RESEARCH_RCVTIME_AND_BLE_PASSWORD.md` | RCV/RFV Time at `0x1504` (byte-addressed), FC16 read-modify-write; `0x1482` is wrong |
| C6 | Local branch vs remote | local has `main` merge, remote has new docs | Clean merge available; perform only after approval (§7 step 0) |

## 6. Dependencies, risks, open technical questions

**Dependencies**
- Hardware: LOLIN D32 + six JK-PB (HW V15A / FW 15.41) for W01–W03, W05, W08, MLT-01…12. Nothing in this branch is HW-verified [HW].
- Pinned `syssi/esphome-jk-bms` commit + ESPHome version; local ESPHome compile toolchain (large download) [A: feasible on macOS].
- Broker ACL per ESP principal (HA Mosquitto add-on supports ACL via customize) [A].

**Risks**
- Six persistent BLE links on a no-PSRAM WROOM exceed ESPHome's recommended ≤ 5 slots → instability/OOM [HW].
- The user's live bus is **passive** (JK master on RS485-2): info-block fields (RCV/RFV time, PWROnTimes, …) are only available if those frames appear on the bus; active reads there are forbidden. Serial/TCP verification of D6 fields needs a dedicated maintenance window in active mode or a bench pack [HW].
- BLE settings writes while JK master + CAN→Cerbo run: coexistence unproven [HW].
- JK app writes cannot be locked out → drift detection only.

**Open questions (owner / evidence)**
1. C4 answered by research (`0x1504`); a read-only capture FC03 `0x14E4`×18 on the six packs will confirm (expected `0x0A3C`).
2. Answered by research: no protocol-level password; JK app checks it locally. To verify once on V15.41 hardware (benign basic write + readback).
3. Is the LOLIN D32 available now for compile/flash/read-only tests, and may it connect to all six packs (read-only) while the bank runs?
4. `charge_status_elapsed_s` unit and phase encoding on slaves (spec says verify vs JK app).
5. Recorder: keep new numeric/text entities in default recorder, or exclude high-rate ones?

## 7. Prioritized remaining work (proposed)

| P | Step | Main files | Tests |
|---|---|---|---|
| 0 | **Sync**: merge `origin/feature/esphome-ble-ingest` (docs) into local; push; make PR #44 CI green (fix `ble_ingest.py` lint/type/coverage; generate or drop WIP snapshot fixture after review); banner superseded doc sections | `ble_ingest.py`, `tests/unit/test_ble_ingest.py`, `tests/unit/test_legacy_snapshot.py`, `esphome/*.md` | full suite, 100 % branch |
| 1 | **WP1 protocol selection**: `protocol: serial|tcp|bluetooth` (+ active/passive sub-choice for serial/tcp), migration from `transport`/`topology`, invalid combos rejected, stable `pack_id`/unique IDs; legacy discovery snapshot guard | `config.py`, `config.yaml`, `translations/en.yaml`, `options_migration`, `app.py` | migration + snapshot tests |
| 2 | **Canonical field catalog (D2)**: one module with per-protocol availability, R/W, tier (`basic`/`safety`/`critical`/`blocked`), HA type, section, JK app label; generated `CAPABILITY_MATRIX.md`; review tiers for every field (unknown ≠ basic) | new `field_catalog.py`, `settings_meta.py`, `entities.py`, `jk_settings.py`, `scripts/` | catalog/doc consistency tests |
| 3 | **WP2 RS485 priority fields**: RCV Time / RFV Time first (after C4 decision), then D6 list; bounded chunked `0x1400` reads (active only); passive availability from frames; read-only twins, unavailable when absent | `jk_modbus.py`, `jk_settings.py`, `bms_runner.py`, `passive_listener.py`, `entities.py`, `mqtt.py` | fixture decode tests; HW capture later |
| 4 | **WP3 BLE ingress** (transport per ESP_GATEWAY_DESIGN §2, option A pending owner): pin syssi SHA (`aeb83c2…`); `BLE_FIELD_MATRIX.md` + machine-readable module with source citations; trimmed entity set (RAM); fresh-frame provenance; receiver in `app.py` (`aioesphomeapi` for option A); normalization (one frame → one sample; no fake zeros); six persistent link YAML with heap/link metrics; local ESPHome compile | `ble_ingest.py`, `ble_fields.py`, `app.py`, `catalog.py`, `esphome/*.yaml` | negative/security tests, simulated producer E2E |
| 5 | **WP4 central management layer**: transport-neutral command state machine, per-pack queue, read-before/after, audit, drift block; Modbus path migrated onto it; BLE request/ack path; one validated ESPHome API action as the only write entry (write entities `internal`); no JK password needed (protocol has none); tiers `basic`/`safety` only; non-setting actions not offered; ESP read-only matrix web page (ESP_GATEWAY_DESIGN §3) | `write_executor.py`, `write_ledger.py`, new `management.py`, `esphome/*` | W04, W06, W07, W11 as automated tests |
| 6 | **WP5 dashboard**: priority fields, per-row provenance/freshness/pending/result, compare-and-commit, O12 six-pack timeline, protocol-driven visibility | `frontend/*.js`, `dashboard_bbc.py` | npm tests, E2E screenshots |
| 7 | **WP6 verification** (owner-gated): compile in CI, read-only six-link soak, coexistence with JK master + Cerbo, then low-risk write tests in a maintenance window | — | MLT/W tests |

No deployment, no BMS setting changes and no merge of PR #44 without explicit owner authorization.
