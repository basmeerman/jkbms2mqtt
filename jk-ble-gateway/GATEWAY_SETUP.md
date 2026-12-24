# JK BLE gateway: setup, operation, rollback

Firmware: `jk-ble-gateway-s3-eth.yaml` + `components/jk_ble_gateway` (contract: [CONTRACT_V2.md](CONTRACT_V2.md)).
Hardware ([links, case, photos](../docs/hardware/ble-gateway.md)): Waveshare ESP32-S3-ETH with PoE (SKU 28771): ESP32-S3R8, 8 MB PSRAM, 16 MB flash (W25Q128)
(https://docs.waveshare.com/ESP32-S3-ETH). BLE range note: the board selects the ceramic or the IPEX antenna with a
0 Ω resistor; with the gateway in a metal cabinet, an external antenna on IPEX (resistor moved) helps. Toolchain the build was verified with: **ESPHome 2026.11.3**
(ESP-IDF 5.5.6). Use that version; newer ones may work but were not compiled.

What it does: holds up to six BLE links to JK BMS (one per bus address), publishes each checksum-valid raw frame
to MQTT (`jkbms2mqtt/ble/v2/<gateway_id>/<address>/frame`), executes only HMAC-signed write commands from the
bridge, and serves a read-only status page plus a setup/admin page. It decodes nothing itself and has no Home
Assistant entities.

**One generic firmware.** The YAML contains no MAC, broker, password or key and needs no `secrets.yaml`. You flash
it once over USB; everything else is set in the browser and stored in the gateway's NVS (flash).

## 1. Build and first flash (USB)

1. Install the pinned ESPHome: `python3 -m venv ~/esphome-2026.11.3 && ~/esphome-2026.11.3/bin/pip install esphome==2026.11.3`.
2. Connect the board's USB-C port (native USB of the ESP32-S3, GPIO19/20; no UART bridge chip), then from
   `jk-ble-gateway`: `esphome run jk-ble-gateway-s3-eth.yaml` and pick the serial port. If the port does not
   show up or flashing fails, enter download mode: hold BOOT, press and release RESET, then release BOOT
   (https://docs.waveshare.com/ESP32-S3-ETH/FAQ), and run the command again.
   (`esphome compile` alone produces `.esphome/build/jk-ble-gateway/build/firmware.factory.bin` for
   `esptool.py write_flash 0x0 firmware.factory.bin`, and `firmware.ota.bin` for later browser updates.)
3. Plug in Ethernet (PoE or USB power). The gateway gets its address by DHCP and announces itself by mDNS as
   `jk-ble-gateway-setup.local` until it is set up, then as `<gateway_id>.local`. If mDNS does not resolve on your
   network, use the address from the router's lease list.

   Firmware before 1.2.2 starts as `jk-ble-gateway.local` on every board. A new board could then make a gateway
   already in use rename itself to `jk-ble-gateway-2.local`. Use the IP addresses until every gateway runs 1.2.2, and
   reboot a renamed gateway to give it its name back.

## 2. First boot: setup mode

1. Open `http://jk-ble-gateway-setup.local/` (or `http://<gateway-ip>/`). Without settings it redirects to `/setup`.
2. **Step 1, set the admin password immediately** (at least 10 characters). Until it is set, anyone on the same
   network who opens the page first could set it (the "first-boot window"). The gateway stores only a salted
   PBKDF2-SHA256 hash.
3. **Step 2, settings** (you are logged in now):
   - MQTT broker host or IP, port, username, password.
   - Gateway id (`a-z 0-9 -`, default `jk-ble-gateway`): the MQTT topic level, the MQTT client id and the mDNS name.
     The same value goes into the add-on option `bluetooth.gateway_id`.
   - BMS links: one row per JK bus address (default 0, 2, 3, 4, 5, 6; up to 6 rows, addresses 0-15). Pick each BMS
     from the scan list (name, MAC, RSSI; "Refresh scan list") or type its MAC. An empty MAC keeps that link off. A
     BMS connected to the JK app (or to another gateway) does not advertise: close the app first. Cell layout:
     `auto` (from the software version in the device-info frame: major >= 11 means 32 cells, like syssi
     `jk02_protocol_version_for_software()`), or force `24S` / `32S`.
   - Cell-info interval (s, default 5) and, optionally, "The table page needs a login too".
4. **Command key:** press "Generate new key". The gateway creates 32 bytes with its hardware RNG and shows them
   **once**: copy the 64 hex characters into the add-on option `bluetooth.command_key` (type password). Afterwards
   the page only shows the fingerprint (first 8 hex characters of SHA-256 over the key bytes) so you can compare it
   with the add-on. Alternatively paste an existing key. Without a key the gateway refuses every command (`no_key`).
5. "Save settings", then "Reboot to apply". MQTT connects and the links are enabled one after the other (2 s, then
   every 3 s), so the BMS beep once each, not all at the same moment.

## 3. Later changes: `http://<gateway_id>.local/admin`

Log in with the admin password. Change any setting (an empty MQTT password field keeps the stored one), rotate the
command key (active immediately; update the add-on right away, or writes are refused with `bad_hmac`), change the
admin password (logs out other sessions), reboot, factory-reset, or update the firmware. Settings take effect after
a reboot. If you change the gateway id, change `bluetooth.gateway_id` in the add-on too.

Wrong passwords are rate-limited (from the 3rd failure: 1 s, 2 s, 4 s ... up to 5 min lock). Sessions end after
15 min without use (12 h at most) and on every reboot.

The admin page only answers when opened by IP address or as `<gateway_id>.local` / `jk-ble-gateway[-setup].local` (also
without `.local`): other host names get "421", a defence against DNS rebinding.

**Factory reset** (gateway settings only: admin password, MQTT, MACs, key; nothing on the BMS): on the admin page
(type `RESET`), or physically by holding the BOOT button for 10 s **while the gateway runs** (holding BOOT while
powering up enters the ROM download mode instead). The gateway reboots into setup mode. A lost admin password can
only be recovered this way (or by erasing the flash over USB: `esptool.py erase_flash`, then reflash).

## 4. Firmware updates

- Browser: `/admin` -> "Firmware update" -> choose `firmware.ota.bin` from the ESPHome build output -> "Upload".
  Needs the admin session. The gateway writes the image into the inactive OTA slot, checks it (`esp_ota_end`:
  image header, chip, SHA-256), switches the boot slot and reboots. The settings in NVS are kept.
- USB: `esphome run jk-ble-gateway-s3-eth.yaml` (serial) or `esptool.py write_flash 0x0 firmware.factory.bin`.
  Flashing does not erase NVS, so the settings survive.
- There is no ESPHome native OTA (`esphome run --device <ip>`): its password would have to be stored in plaintext.

A reflash reconnects all links, so every BMS beeps once.

**Toolchain:** build with ESPHome **2026.11.x** (ESP-IDF 5.5). ESPHome 2026.12 moves to ESP-IDF 6.1, which no
longer ships `mbedtls/pkcs5.h` (used for the admin password hash in `hmac_mbedtls.cpp`); porting is open.

**Beeps:** the BMS beeps once for every command it receives. Since firmware 1.2.1 the gateway sends commands
only on connect, after a write, when the cell-info stream stops, and every `info_interval` (default 1 h) for
a fresh settings frame; see CONTRACT_V2 §3.

## 5. The web page

`http://<gateway_id>.local/` (read-only, no controls; needs the admin login only if you ticked that option):

- Columns = configured BMS; header rows: bus address, MAC suffix, link state (+RSSI), frame age
  `cell/settings/device` and the cell layout in use.
- Rows = fields from the field table, grouped. Values are decoded in the browser from the raw frames. The page
  polls `/frames.json` every 2 s and only rewrites cells whose text changed (yellow flash); the layout never
  reflows, so it does not jump while you scroll.
- The field table is compiled in: `web/field_table.js` (generated by the bridge repo) if it exists, else the
  ~20-field `web/field_table.sample.js`. Rebuild the firmware after the table changes.
- `GET /frames.json`: last frame of each type per BMS as hex, with `age_ms` and link state. Device-info frames
  have the device password (bytes 62-77), passcode (97-101) and settings password (118-133) **zeroed** before they
  are stored, so they never reach MQTT or the page.
- `GET /scan`: the nearby-device list as JSON (also used by the setup page).

## 6. Reading health

MQTT `jkbms2mqtt/ble/v2/<gateway_id>/health` every 30 s:

| Field | Meaning / what to watch |
|---|---|
| `uptime_ms`, `boot_id` | A new `boot_id` = reboot. Unexpected reboots: check `heap_internal_min`. |
| `heap_internal_free` / `heap_internal_min` / `heap_internal_block` | Internal RAM now / lowest since boot / largest free block. Investigate if `heap_internal_min` drops below ~30 KB or `heap_internal_block` below ~10 KB. |
| `psram_free` | PSRAM left (frame buffers and Bluedroid allocations live there). |
| `links`, `links_connected` | Configured links (non-zero MAC) / currently connected. |
| `time_valid` | SNTP synced. Without it every command is rejected (`time_not_synced`). |
| `crc_errors` | Frames dropped for a bad checksum (all links). A steady rise points at a weak link. |
| `frames_published`, `frames_unpublished` | Frames sent / dropped because MQTT was down or its queue full. |
| `commands_dispatched`, `commands_rejected` | Signed commands sent to a BMS / refused (reason in the `ack`). |

Per link (retained) `…/<address>/link`: `state`, `rssi`, `mac_suffix`, `since_ms`, `reconnects`. A link that drops
retries after 5 s, 10 s, 20 s … up to 5 min (+0-25 % jitter); the history is forgotten after 60 s of stable data.
A connected link without any frame for 60 s is dropped and retried the same way. `status` is `online`/`offline`
(LWT, retained).

Commands: `…/<address>/ack` answers each `command` with `dispatched` (sent once to the BMS, never retried) or
`rejected` + reason (`bad_hmac`, `expired`, `expiry_too_far`, `issued_before_boot`, `replayed_counter`,
`address_mismatch`, `unknown_address`, `link_not_connected`, `time_not_synced`, `bad_frame*`,
`reserved_command`, `denied_command`, `write_in_progress`, `link_busy`, `link_lost`, `ble_write_failed`, parse
errors). Commands sent in the first minute after a reboot are refused (`issued_before_boot`): the replay counter
lives in RAM.

## 6b. More BMS than links: rotation

The S3 radio holds five streaming JK links (hardware 2026-12-18, [ESP_MEMORY_BUDGET_S3.md](design/ESP_MEMORY_BUDGET_S3.md)). With more links
configured than `max_active_links` (YAML, default 5), the gateway rotates: every `rotate_interval` (default 150 s,
two swaps per 5 minutes) the link that has been connected longest, once it has delivered all three frame types,
is disconnected and the link that has waited longest gets the slot. With six BMS each one is offline for about
2.5 minutes once every 15 minutes. Each swap is one BLE connect, so one BMS beep. A parked link reports
`disconnected`; a signed write to it is rejected (`link_not_connected`). `/diag.json` records each swap (event 18).

## 6c. Two or more gateways

Use a second ESP32-S3-ETH when the bank has more than five packs or the packs are too far apart. Example: packs 0, 2, 3
on `jk-ble-gateway` and packs 4, 5, 6 on `jk-ble-gateway-2`. Same firmware on every board.

1. Flash the new board (section 1) and open `http://jk-ble-gateway-setup.local/` or its IP address.
2. Do the setup of section 2, with:
   - **Gateway id**: different from every other gateway (e.g. `jk-ble-gateway-2`). Two gateways with the same id
     disconnect each other from the MQTT broker.
   - **BMS links**: only this gateway's packs. Take them off the other gateway first (clear their MAC on its
     `/admin`, save, reboot); a pack that another gateway holds is not in the scan list either.
   - **Command key**: only if you write settings over Bluetooth. The add-on has one key for all gateways: paste the
     existing one and compare the fingerprints.
3. Add-on: `bluetooth.gateway_id: "jk-ble-gateway; jk-ble-gateway-2"` and all packs in `bms_ids`. The add-on learns
   which gateway serves which pack from the frames ([add-on manual](../jkbms2mqtt/DOCS.md#more-than-one-gateway)).

Moving a pack later = change the MACs on the two gateways only; the add-on needs no change.

## 6d. Replacing a gateway

Give the new board the **same gateway id**: the add-on sees a reboot, so its options, the entities and the history stay
as they are.

1. Note the old gateway's settings on its `/admin` page: gateway id, MQTT host, port and user, and the MAC per bus
   address. The MQTT password and the command key cannot be read back; have them at hand.
2. Flash the new board and set it up (section 2) with those settings. Type the MACs, because connected packs do not
   advertise. Press "Save settings" but do **not** reboot; disconnect the board.
3. Power off the old gateway. Its packs become *unavailable*.
4. Put the new board in place and connect it. The packs connect one after the other, each with a few beeps.
5. Check the status page: every pack *connected*, cell-info age a few seconds at most.

Never run both boards at once: they share the MQTT client id and compete for the same packs. Going back = new board
off, old board on.

## 7. Rollback

- Bridge side: the add-on keeps working with its RS485 source; switch the BMS source back (no ESP needed).
- Firmware: upload the previous `firmware.ota.bin` on `/admin`, or over USB
  (`esptool.py write_flash 0x0 firmware.factory.bin`). Firmware before 1.1.0 (MACs and key in YAML) ignores the
  NVS settings; going back to it needs its old `secrets.yaml`.
- Free the BMS for the JK app: power the gateway off (or clear that link's MAC on `/admin` and reboot).
  A JK BMS accepts only one BLE central; while the gateway holds the link, the app cannot connect.

## 8. What is verified on hardware

Verified on two ESP32-S3-ETH boards with six JK-PB packs (HW V15A, FW V15.41): USB flash, W5500 Ethernet, browser setup,
MQTT, reading all three frame types, RSSI, several gateways on one add-on, up to five permanent links on one board, and
the mDNS names `<gateway_id>.local` of two configured gateways (firmware 1.2.2).

Not verified on hardware: writing settings (including whether FW V15.41 accepts writes without the settings password),
the factory reset with the BOOT button, and the mDNS name `jk-ble-gateway-setup.local` of a new board (firmware 1.2.2).

## 9. Security notes

- **First-boot window:** until the admin password is set, the first person to open `/setup` sets it. Set it right
  after the first boot, on a network you trust.
- **NVS is not encrypted.** Anyone with physical access to the board (USB, or the flash chip) can read the MQTT
  password and the command key, and can replace the admin hash. Flash encryption is not enabled in this firmware.
  The admin password itself is stored only as salted PBKDF2-SHA256 hash.
- Secrets are never returned after they are set (`/api/config` shows "set" / the key fingerprint), never logged and
  never published to MQTT. The full key is shown exactly once, in the response to "Generate new key".
- The admin app uses a session cookie (`HttpOnly`, `SameSite=Strict`) plus a CSRF token header, checks
  `Origin`/`Referer` and the `Host` header, and runs over plain HTTP on the LAN: anyone who can sniff the LAN can
  see the password at login. Keep the gateway on a trusted network segment.
- The web app cannot write BMS settings. BMS writes only happen through HMAC-signed commands from the bridge
  (CONTRACT_V2 §4).
