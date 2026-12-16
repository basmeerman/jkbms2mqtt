# Implementation status — PR #44 / `feature/esphome-ble-ingest`

**Assessed:** 2026-12-15. **Step 0 (sync) done 2026-12-15:** remote docs merged, `main` merged, `ble_ingest.py` lint/type/coverage fixed, legacy-contract snapshot generated (BLE code not yet active, so it captures the pre-BLE contract), full suite green; pushed to `feature/esphome-ble-ingest`. **Authoritative requirements:** [`OWNER_DECISIONS_V3.md`](OWNER_DECISIONS_V3.md)
(on `origin/feature/esphome-ble-ingest`), which supersedes conflicting text in
`PLAN.md`, `SPEC.md`, `MANAGEMENT_SPEC.md` and `TRANSPORT_SECURITY_AND_BLE_TOPOLOGY.md`.

Legend: **[V]** verified fact (command output or code read in this assessment) ·
**[A]** assumption · **[HW]** needs hardware evidence that does not exist yet.

## Update 2026-12-16 — bridge side of BLE (branch `ble/bridge`, not pushed)

Implemented per [CONTRACT_V2.md](CONTRACT_V2.md); **nothing is hardware-verified [HW]**.

| WP | What | Files | Evidence |
|---|---|---|---|
| WP1 | `connection.protocol` = `serial`\|`tcp`\|`bluetooth` (one source per bridge); 3.2 `transport` migrated (`tcp_gateway`->`tcp`, `usb_serial`->`serial`) via the Supervisor like the 2.6 migration; `bus.topology` stays the serial/tcp sub-choice; new `bluetooth` group (`gateway_id`, `command_key` password, `frame_stale_s`) | `config.py`, `options_migration.py`, `config.yaml`, `translations/en.yaml`, `DOCS.md` | `test_protocol_option.py`; legacy snapshot unchanged [V] |
| WP3 | Canonical BLE field catalog + decoder, ported from syssi @ `aeb83c2` with a citation per row; 0x01/0x02 (24S + 32S)/0x03; variant from device-info software version (cpp:1999-2004); passwords never decoded | `protocol/jk_ble.py`, `ble_field_docs.py`, `scripts/build_ble_field_table.py`, generated `web/field_table.js` + `BLE_FIELD_MATRIX.md` | `test_jk_ble.py`: 15 upstream example frames (incl. a real V15.37 device-info frame, syssi #681), synthetic frames, and agreement of every mapped field with the HW-verified native RS485 frame decoder [V, code-level] |
| WP3 | v2 ingest: strict validation, seq/boot ordering, stale by gateway clock, one frame = one sample, same topics / unique ids, missing fields unknown, settings readback, identity, link/health diagnostics | `ble_ingest.py`, `ble_source.py`, `ble_entities.py`, `app.py` | `test_ble_ingest.py`, `test_ble_source.py`, `test_ble_entities.py` |
| WP4 | Signed writes: tier gate, key, JK02_32S only, one pending per pack, fresh readback, supported-command bitmask, ack, read-after-write -> VERIFIED/FAILED/UNKNOWN_OUTCOME, drift block, audit | `ble_writes.py`, `write_executor.py` (shared gate) | `test_ble_writes.py`; HMAC vectors in [CONTRACT_V2_TEST_VECTORS.md](CONTRACT_V2_TEST_VECTORS.md) (checked with openssl) |

Open: tiers of BLE-only settings are *proposed* (see matrix); probe 3/5 order vs RS485 spec;
`charge_status_elapsed_s` unit; JK02_24S write table not ported (writes refused); audit is MQTT +
log only (not persisted in the store); BLE-only retained states remain on the broker after
switching back to serial/tcp; dashboard (WP5) not yet extended.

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
