# ESP ↔ bridge contract v2 — raw JK BLE frames over MQTT

**Status:** owner-approved architecture (2026-12-16), normative for implementation. Supersedes the
JSON-telemetry `v1` ingress and the "native API" proposal in [ESP_GATEWAY_DESIGN.md](design/ESP_GATEWAY_DESIGN.md) §2.
Protocol facts are cited against `syssi/esphome-jk-bms` @ `aeb83c249c54bd10434fc01a78d9753d385c9d04`
(`components/jk_bms_ble/jk_bms_ble.cpp`, line numbers at that commit).

## 1. Split of responsibilities

| ESP (Waveshare ESP32-S3-ETH, W5500 Ethernet, PSRAM, Wi-Fi off) | Bridge (jkbms2mqtt add-on) |
|---|---|
| Six persistent BLE links (MAC → bus address, set in the gateway's web app), bounded exponential reconnect backoff | Decodes every frame (Python port with citations), canonical field catalog shared with RS485 |
| Subscribes to notifications on service `0xFFE0` / characteristic `0xFFE1` (cpp:40–41) | Publishes `BMS_<address>/...` + HA discovery exactly as today (protocol `bluetooth`) |
| Sends the fixed read requests `0x97` device info and `0x96` cell info (cpp:43–44, 715, 762) with the 20-byte command format (preamble `AA 55 90 EB`, cpp:54; checksum byte 19, cpp:917) | Tiers `basic`/`safety`, validation, per-pack queue, read-before / read-after, audit |
| Reassembles frames (preamble `55 AA EB 90`, cpp:970; sum8 checksum over size−1, cpp:448–456) and publishes each complete, checksum-valid frame **raw** | Builds write command frames and signs them (HMAC) |
| Keeps the last frame of each type per BMS in RAM; serves the read-only web page | Generates the field table used by the ESP web page (single source of truth) |
| Executes a write frame **only** if its HMAC, expiry and counter are valid | Never forwards anything from HA directly to the ESP |

The ESP does **not** decode fields and declares **no per-field entities**.

## 2. Topics (prefix `jkbms2mqtt/ble/v2/`)

| Topic | Dir | Retain | QoS | Payload |
|---|---|---|---|---|
| `…/<gateway_id>/<address>/frame` | ESP→bridge | no | 0 | §3 |
| `…/<gateway_id>/<address>/link` | ESP→bridge | **yes** | 1 | `{"state":"connected\|connecting\|disconnected","rssi":-61,"mac_suffix":"AB:CD","since_ms":…, "reconnects":n}` (+ LWT on `…/<gateway_id>/status` = `offline`) |
| `…/<gateway_id>/status` | ESP→bridge | yes | 1 | `online`/`offline` (LWT) |
| `…/<gateway_id>/health` | ESP→bridge | no | 0 | every 30 s: `{"boot_id":…, "uptime_ms":…, "heap_internal_free":…, "heap_internal_min":…, "heap_internal_block":…, "psram_free":…, "links":6, "fw":"…"}` |
| `…/<gateway_id>/<address>/command` | bridge→ESP | **no** | 1 | §4 |
| `…/<gateway_id>/<address>/ack` | ESP→bridge | no | 1 | `{"command_id":…, "status":"dispatched\|rejected", "reason":"…"}` — `dispatched` is **not** "applied" |

`address` = configured JK bus address (0–15). `gateway_id` = set in the gateway's web app (default: ESPHome node name
`jk-ble-gateway`).
Full MAC addresses are never published (only the last two bytes for identification).

## 3. Frame message

```json
{"v":2,"boot_id":"8f3a…","seq":1234,"t_ms":5123456,"type":2,"len":300,"hex":"55aaeb9002…"}
```

- `type` = frame byte 4: `0x01` settings, `0x02` cell info, `0x03` device info (cpp:1059–1062 for the
  24S/32S variants carried in the payload; the bridge determines the variant).
- `t_ms` = ESP uptime when the **last byte of the frame arrived** (fresh-frame time, not publish time).
- `seq` = per-gateway monotonically increasing counter; `boot_id` = random per boot.
- Only checksum-valid frames are published. Rate limit per address and type: cell info at most every
  `frame_interval_s` (default 5 s); settings and device info on change (byte-compare) and at least every
  60 s, re-published from the gateway's cache when no new frame came (`t_ms` stays the time the frame was
  read, so a re-published frame is recognisably old; the bridge refuses only stale *cell-info* frames).
- Requests to the BMS (firmware 1.2.1): the BMS acknowledges every received command with a buzzer beep
  (syssi/esphome-jk-bms discussions #119 and #440, issue #664), so the gateway asks as little as it can:
  device info `0x97` and cell info `0x96` once on connect (and after a write, for the readback), `0x96` again
  only if the cell-info stream stops (at most every 10 s) and every `info_interval` (default 1 h; `0s` =
  never) for a fresh settings frame. Firmware 1.2.0 sent `0x97` + `0x96` every 60 s: two beeps per pack per
  minute.
- Device-info frames contain the JK passwords in plaintext (see research): the **ESP zeroes those byte
  ranges before publishing and before showing them on the web page**; the bridge additionally drops them.

## 4. Command message (signed)

```json
{"v":2,"command_id":"…uuid…","address":3,"counter":1842,"expires":1765900000,
 "frame":"aa5590eb…(20 bytes hex)","hmac":"…64 hex…"}
```

- `hmac` = HMAC-SHA256(`key`, canonical string `v|command_id|address|counter|expires|frame`), lowercase hex.
- Key: 32 random bytes, generated on the ESP (setup/admin page, §6) or pasted there, and the add-on option
  (type `password`). Never in MQTT, logs or HA state.
- ESP accepts only if: HMAC valid (constant-time compare); topic address = payload address = a configured
  link that is connected; `expires` > now (SNTP time) and ≤ now + 60 s; `counter` > last accepted counter
  for this gateway (kept in RAM; after reboot only commands newer than boot + valid expiry are accepted);
  frame is 20 bytes, starts with `AA 55 90 EB` and has a valid checksum; command byte is **not** a read
  request reserved for the ESP and not in the ESP's deny list (factory reset / shutdown / restart / password
  commands — exact ids from the pinned source, see the field matrix).
- Otherwise → `ack` with `rejected` and a reason; nothing is sent to the BMS.
- The ESP never retries a write. The bridge verifies by the next settings frame (read-after-write) and
  reports `VERIFIED` / `FAILED` / `UNKNOWN_OUTCOME`.

## 5. Web page (ESP)

Read-only table (unchanged behaviour):

- `GET /` — table: columns = configured BMS (address + MAC suffix + link state + frame age), rows = every
  field, grouped. Values decoded **in the browser** from `/frames.json` using `field_table.js`
  (generated by the bridge repo from the canonical catalog and compiled into the firmware).
- Polls `/frames.json` every 2 s; updates only changed cell text in place (fixed layout, no scroll jumps).
- `GET /scan` — read-only list of nearby JK devices seen by the scanner (name, MAC, RSSI); the setup page uses it
  to fill in the BMS MACs.
- No ESPHome `web_server` entities or controls. Before the gateway is set up, `/` redirects to `/setup`. If the
  owner ticked "the table page needs a login", `/`, `/frames.json`, `/scan` and the page scripts need the admin
  session (otherwise `/` redirects to `/admin`, the rest answers 401).

Setup / admin app (`/setup` = `/admin`, one page; `components/jk_ble_gateway/web_admin.cpp`):

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /api/state` | none (host check) | `setup_required`, `provisioned`, `logged_in`, the session's CSRF token if logged in |
| `GET /api/config` | session | settings **without secrets**: MQTT password and admin hash never, command key only as fingerprint |
| `POST /api/setup` | none, only while no admin password exists | first admin password (min. 10 chars) -> session |
| `POST /api/login`, `/api/logout` | password / session | session cookie (`HttpOnly; SameSite=Strict`, 15 min idle, 12 h max) |
| `POST /api/config` | session + CSRF | MQTT host/port/user/password, gateway id, frame interval, links (bus address, MAC, 24S/32S/auto), table-page login |
| `POST /api/password` | session + CSRF + current password | change admin password (logs out other sessions) |
| `POST /api/key/generate`, `/api/key/set` | session + CSRF | new key from the hardware RNG (returned **once**) or paste an existing one; active immediately |
| `POST /api/reboot`, `/api/factory-reset` | session + CSRF | reboot; erase the gateway settings (NVS namespace `jkgw`) -> setup mode |
| `POST /api/ota` | session + CSRF | `firmware.ota.bin` as `application/octet-stream` -> inactive OTA slot, verified, reboot |

Every admin request must carry a `Host` that is an IP literal or `<gateway_id|node name|node name-setup>[.local]` (DNS-rebinding
defence; otherwise 421). POSTs must be same-origin (`Origin`, else `Referer`) and send `X-CSRF-Token`. Wrong
passwords are rate-limited (after 3 failures 1 s, 2 s, 4 s ... up to 5 min). The web app never writes BMS settings:
BMS writes stay bridge-only via signed MQTT commands (§4).

## 6. Configuration

One generic firmware (`jk-ble-gateway-s3-eth.yaml`), no secrets in YAML. Everything is set in the browser and stored
in NVS (namespace `jkgw`, key `cfg`, record `JKGC` v1 with CRC-32, `config_core.h`), applied at boot:

- MQTT broker host, port, username, password; `gateway_id` (MQTT topic level, MQTT client id, mDNS host name
  `<gateway_id>.local`, or `<node name>-setup.local` until a broker is set; `[a-z0-9-]`, 1-32 chars).
- Links: up to the compiled number of `ble_client`s (6), each a JK bus address 0-15 (default 0, 2, 3, 4, 5, 6),
  a MAC (empty = link off) and the cell layout (`auto`/`24S`/`32S`).
- `frame_interval_s` (cell-info rate limit, §3).
- Command key (§4): 32 bytes from the hardware RNG (`esp_fill_random`) or pasted; shown in full once, afterwards
  only as fingerprint = first 8 hex chars of SHA-256 over the 32 key bytes (bridge side:
  `hashlib.sha256(bytes.fromhex(key)).hexdigest()[:8]`). No key = every command rejected (`no_key`).
- Admin password: PBKDF2-HMAC-SHA256, 16-byte random salt, 10 000 iterations; never stored in plaintext.

Pairing: none — JK BLE has no pairing/PIN; the ESP connects by MAC. NVS is not encrypted: physical access to the
board reveals the MQTT password and the command key (see GATEWAY_SETUP.md §9).
