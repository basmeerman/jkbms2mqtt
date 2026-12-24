# ESP BLE gateway — design proposal (owner input 2026-12-15)

**Status:** first proposal, kept as background. Option B (MQTT with signed messages) was chosen and the ESP forwards raw
frames: [CONTRACT_V2.md](../CONTRACT_V2.md) is what was built. Builds on [OWNER_DECISIONS_V3.md](OWNER_DECISIONS_V3.md) and
[RESEARCH_RCVTIME_AND_BLE_PASSWORD.md](RESEARCH_RCVTIME_AND_BLE_PASSWORD.md). Where this document and
earlier decisions conflict on the items below, this document reflects the newer owner input.

## 1. Owner input (2026-12-15)

| # | Input |
|---|---|
| O1 | The ESP needs no JK password. |
| O2 | The ESP serves a **read-only web page**: one table, **a column per BMS, a row per field**, all BMS values and settings, refreshed automatically when new data is read, **without scrolling** when values change. Purpose: browse the ESP and check the last-read settings. |
| O3 | **Only the existing bridge tiers `basic` and `safety`** — no separate `critical` tier. |
| O4 | **No broker ACLs** (too much configuration work). Security must be solved another way. |
| O5 | The ESP may always connect with write capability; the bridge decides whether a write is allowed. |

## 2. Security without broker ACLs — options

Threat model: anyone who can publish to the broker (any LAN client with the shared MQTT credentials)
or reach the ESP on the network. The JK BLE protocol itself has no authentication (see research), so
BLE range is out of scope here; protection is: the ESP only obeys the bridge.

| Option | How | Pros | Cons |
|---|---|---|---|
| **A (recommended): ESPHome native API with encryption key** between bridge and ESP, for **both telemetry and commands**; no MQTT on the ESP | Bridge connects as API client (`aioesphomeapi`, the library HA itself uses) with the ESP's Noise PSK (`api: encryption: key`). Telemetry = entity state stream. Commands = one user-defined API action (`set_setting(address, field, value, command_id, expected_value, expires_at)`) that validates and calls the internal `jk_bms_ble` number/switch/select | Authenticated + encrypted channel without any broker config; nobody without the key can send commands or forge telemetry; dropping the ESP's MQTT client saves RAM; standard, maintained library | New Python dependency; ESP API allows a limited number of clients; HA may *discover* the ESP via mDNS (must be ignored — without the key HA cannot connect); an MQTT ingress contract becomes unnecessary |
| B: MQTT with **HMAC-signed messages** | Shared key in ESP `secrets.yaml` and add-on option; every command (and telemetry) carries `HMAC-SHA256`, timestamp, monotonic counter; ESP/bridge reject bad MAC, expired or replayed messages | Keeps the MQTT ingress design | Custom crypto code in a lambda/C++ (mbedtls) on both sides; key rotation by hand; still plaintext on the network |
| C: network isolation only (VLAN) | Rely on the IoT VLAN | Zero work | Anyone on that VLAN or broker can spoof — not sufficient for writes |

**Recommendation: A.** It replaces broker ACLs with the ESP's own encryption key, which ESPHome
generates and checks. Commands never cross the broker, so a client on the broker cannot write to a BMS.

Additional measures (all options): OTA password; no `web_server` control endpoints (see §3); all
`jk_bms_ble` write entities `internal: true` (not reachable via API, web or HA, only via the
validated action); password text entities and passcode text sensors not configured.

## 3. Read-only web page on the ESP (O2)

ESPHome's stock `web_server` lists entities one by one and **offers controls** (switches, numbers) —
not read-only and not a matrix. Proposal: a small custom component on `web_server_base`:

- `GET /` — static HTML+JS (served from flash): table, columns `BMS 0, 2, 3, 4, 5, 6`, rows grouped
  (Identity, Live, Cells, Temperatures, Status/alarms, Charging, Basic settings, Safety settings,
  Advanced), per-column "last frame" age.
- `GET /bms.json` — snapshot of the current states, read from the (internal) entities in C++.
- JS polls `/bms.json` every few seconds and updates **only cell text** in place (stable row/column
  structure, fixed row heights, no re-render) → no scroll jump; changed cells briefly highlighted.
- No POST/PUT handlers at all → nothing on the page can change anything. Optional HTTP basic auth.
- Password-related fields never included.

## 4. Tier model (O3)

- Settings keep the bridge's existing classification: **`basic`** or **`safety`** (as in
  `protocol/jk_settings.py` / `settings_meta.py`). BLE-only settings get a reviewed `basic` or `safety`
  label in the field catalog (unknown is never `basic`).
- Settings the bridge already has keep their tier unchanged — e.g. `charging_switch`,
  `discharging_switch`, `balance_switch` are `basic` today (`protocol/jk_settings.py:111–113`).
- Settings the earlier specs called "critical" that the bridge does not have yet (communication
  protocol, calibration values, BMS address) get **`safety`** — **to confirm with owner per field**, see §6.
- **Actions** that are not settings (factory reset, shutdown, restart, emergency start, password change,
  "load preset") are **not offered** by the bridge at all; they stay in the JK app.

## 5. Findings and considerations

1. **RAM is the main risk.** The pinned syssi V15 example declares ~183 entities per BMS
   (83 sensors, 42 numbers, 15 switches, 15 text sensors, 11 binary sensors, 6 buttons, 6 texts,
   2 selects) → **~1,100 entities for six packs**, next to six BLE
   connections. ESPHome recommends ≤ 5 BLE slots. Mitigation: only declare entities the
   bridge or page actually uses (buttons/texts/password entities dropped), Option A (no MQTT client),
   page served from flash with a compact JSON writer. Compile output (static RAM) and on-device
   `heap_free` / `largest_free_block` decide; if six links do not fit, that is reported as a blocker
   (OWNER_DECISIONS D5), not silently changed.
2. **A permanently connected ESP blocks the JK app.** A JK BMS accepts one BLE central; while the ESP
   holds the link the BMS stops advertising, so the phone app cannot connect. Proposal: a bridge-side
   "release Bluetooth for N minutes" action per pack (ESP disconnects that client, reconnects after the
   timer). Needs owner decision.
3. **No BLE authentication in the JK protocol** — any BLE central in range can write. The ESP holding
   the link reduces exposure but is not a security control.
4. **RCV/RFV Time address** is `0x1504` (byte-addressed), not `0x1482` as OWNER_DECISIONS_V3 §D6 states;
   see research. Writes only via FC16 with read-modify-write of the own byte; never `0x1506`.
5. **Bridge RS485 info read** currently fetches the password bytes (`0x1400` × 80); split the read so
   they are never fetched (WP2).
6. **HA discovery of the ESP:** HA will offer to add the ESPHome device. Do not add it (or add it without
   the key — it cannot connect). Otherwise HA would show a second, unmanaged device tree.
7. Option A changes the ingress transport from MQTT to the ESPHome API; the bridge-owned output
   (`BMS_<address>/...`, HA discovery, Battery Bank) is unchanged.

## 6. Owner decisions needed

1. Security option A (native API + encryption key), B (MQTT + HMAC) or other?
2. Formerly "critical" settings not yet in the bridge (CAN/UART protocol, calibration, BMS address):
   `safety`, or read-only only? (Charge/discharge/balance switches stay `basic` as today.)
3. "Release Bluetooth for the JK app" action: yes/no, default duration?
4. Web page: HTTP basic auth on or off?
