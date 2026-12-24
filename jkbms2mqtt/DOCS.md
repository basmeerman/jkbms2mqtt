# jkbms2mqtt — add-on manual

The operating manual for the add-on (also shown in Home Assistant's add-on
**Documentation** tab). New here? Start with the [repository README](../README.md)
for the quick get-started; this manual is the full reference.

A Python service that publishes the telemetry of one or more JK-BMS battery
packs to MQTT with Home Assistant auto-discovery. It runs in one of three modes:

- **Active polling** (`active_polling`) — the add-on is the bus master. It polls
  every pack over RS485 using the standard **JK BMS RS485 Modbus V1.0 / V1.1**
  protocol and can write settings.
- **Passive listening** (`passive_listening`) — a JK master pack (bus address 0)
  already polls its slaves, typically to feed a Victron Cerbo GX over CAN. The
  add-on only listens to that traffic on the master's RS485-2 bus and **never
  transmits**; settings are read-only. See [Passive listening](#passive-listening).
- **Bluetooth** (`protocol: bluetooth`) — one or more ESP32 gateways read the
  packs over Bluetooth LE and forward the frames over MQTT. No RS485 wiring. See
  [Bluetooth](#bluetooth-esp32-gateway).

## Before you start

**One add-on instance per Home Assistant and MQTT broker.** Run a single
jkbms2mqtt that serves the whole bank. Two instances on one broker are not
supported: the bridge's own topics and entities (`jkbms2mqtt/…`, bank totals,
per-pack usage and capacity, the pack catalog and its `p001`-style pack ids) are
fixed names, so a second instance would overwrite the first one's.

Active polling:

- **UART1 protocol** on every BMS: set to `001 — JK BMS RS485 Modbus V1.0` via
  the BMS display or BLE app. The BMS must offer this protocol. Tested with
  PB2A16S20P, firmware 15.41.
- **DIP switches**: each BMS gets a *unique* address 1..15 on its DIP-switch
  bank. Address 0 makes a pack a JK master; that needs passive listening.
- **Termination**: a 120 Ω resistor at each end of the RS485 bus.
- **Common ground**: all BMS GND pins tied together, and to the RS485 adapter
  / gateway GND.

Passive listening: the packs keep their JK master/slave setup (master at
address 0, slaves 1..15 on RS485-2). Only the gateway is added — see
[Passive listening](#passive-listening).

Bluetooth: an ESP32-S3-ETH gateway within radio range of the packs, on the same
MQTT broker — see the [gateway guide](https://github.com/basmeerman/jkbms2mqtt/blob/main/jkbms2mqtt/esphome/GATEWAY_SETUP.md).
A JK BMS accepts one Bluetooth connection: the JK app cannot connect to a pack
while the gateway holds it.

## Wiring

For RS485 only; Bluetooth needs no wiring to the BMS.

The relevant connectors are on the JK-BMS communication board. Use **UART1**
(the RJ45 jack) for daisy-chaining multiple BMSes.

| | |
|-|-|
| Comm-board overview | ![](docs/wiring/JK_communication_connectors.jpg) |
| Comm-board pinout   | ![](docs/wiring/JK_communication_board.png) |
| UART1 RJ45 cable    | ![](docs/wiring/jk_RJ45_cable_en.png) |
| Main-board layout   | ![](docs/wiring/JK_main_board.png) |
| Daisy-chain wiring  | ![](docs/wiring/JK_wiring.png) |

The add-on uses **exactly one protocol** (`connection.protocol`): `serial` or
`tcp` for the RS485 bus described here, or `bluetooth` for an ESP32 BLE
gateway (see [Bluetooth](#bluetooth-esp32-gateway)). Data from two protocols is
never mixed in one add-on.

Two supported RS485 links between the bus and this add-on:

- **TCP gateway** (`protocol: tcp`) — a serial-over-IP bridge (Elfin EW10/EW11, USR-W630,
  Waveshare, ser2net, etc.) connected to the same network as Home Assistant.
  Set the gateway to *transparent* mode (NOT Modbus-TCP); this add-on speaks
  RTU and the gateway just passes bytes through.
- **USB serial** (`protocol: serial`) — a USB-to-RS485 adapter (FT232, CH340, CP2102) plugged into
  the HA host. The add-on opens it as a serial port.

## Add-on configuration

The options are grouped. Each group and option has a label and a description
in the Configuration tab. Upgrading from 2.5.x moves your existing values into
the groups automatically on the first start (logged as `options migration`).
Upgrading from 3.2 or earlier turns `transport` into `protocol` the same way
(`tcp_gateway` → `tcp`, `usb_serial` → `serial`); the operating mode, the MQTT
topics, the Home Assistant entities and the pack history do not change.

**Connection**

| Option | Default | Notes |
|---|---|---|
| `protocol` | `tcp` | `serial`, `tcp` or `bluetooth` — the one data source of this add-on. Was `transport` (`usb_serial` / `tcp_gateway`) up to 3.2. |
| `gateway_host` | `192.168.1.100` | IP / hostname of the TCP-RS485 gateway (`tcp`). |
| `gateway_port` | `502` | TCP port of the gateway (`tcp`). |
| `serial_device` | `/dev/ttyUSB0` | Serial device path (`serial`; was `jkbms_path`). |

**BMS bus**

| Option | Default | Notes |
|---|---|---|
| `topology` | `active_polling` | `serial` / `tcp` only: `active_polling` or `passive_listening` (see above). 2.5.x's `master_poll` becomes `active_polling`. Ignored for `bluetooth`. |
| `bms_ids` | `auto` | `auto` finds the packs: active polling scans addresses 1..15 at startup, passive listening adds every pack it hears (after two valid frames). Or a comma-separated list of bus addresses, e.g. `1,2,3` or `0,2,3,4,5,6`; then only those are served. Address 0 is only valid in passive listening and bluetooth. With `bluetooth` the list is required: one address per BLE link of the gateway. A pack missed by the active scan is found at the next start — list the packs for a bank that must always be complete. |
| `bms_name_prefix` | `BMS` | Devices appear as `BMS_<address>`, e.g. `BMS_0`. A changed prefix is applied to the existing packs at the next start; their pack ids and history stay. |

**Active polling and writes** (the polling options apply to active polling only; the two write tiers to active polling and bluetooth)

| Option | Default | Notes |
|---|---|---|
| `poll_interval_s` | `5.0` | Seconds between poll cycles. |
| `min_frame_gap_ms` | `50` | Minimum silent interval between Modbus frames. RS485 RTU needs a quiet period between requests; without one the BMS ignores the request and only pymodbus's retry succeeds, turning a ~25 ms read into a ~3 s one — invisibly, because the retry works and nothing is logged as failed. Measured threshold on a PB2A16S20P is 35 ms; `50` leaves margin. |
| `enable_basic_writes` | `false` | Allow writes to operational settings (charge/discharge/balance switches, balance thresholds, etc.). |
| `enable_safety_writes` | `false` | Allow writes to safety-critical thresholds (OVP/UVP, max charge/discharge current, OTP/UTP). A wrong value here can damage cells. |

**Passive listening** (ignored in active polling)

| Option | Default | Notes |
|---|---|---|
| `stale_after_s` | `15` | A pack that sends nothing valid for this long becomes *unavailable* in Home Assistant; the others stay current. The JK master polls each pack about every 4.8 s, so 15 s allows three missed cycles. |

**Bluetooth** (`protocol: bluetooth` only)

| Option | Default | Notes |
|---|---|---|
| `gateway_id` | empty | The gateway id set on the gateway's setup page; its topics are `jkbms2mqtt/ble/v2/<gateway_id>/…`. Required for `bluetooth`. More gateways: their ids separated by `;` (`jk-ble-gateway; jk-ble-gateway-2`), or each with its packs (`jk-ble-gateway: 0,2,3; jk-ble-gateway-2: 4,5,6`) — see [More than one gateway](#more-than-one-gateway). |
| `command_key` | empty | 32-byte key shared with the gateway(s), as 64 hex characters, used to sign setting writes (HMAC-SHA256). Empty: no setting is ever written over Bluetooth and the write tiers show *off*. Never logged or published. |
| `frame_stale_s` | `30` | A frame older than this by the gateway's own clock is not used; a pack without a fresh frame for this long becomes *unavailable*. |

**MQTT**

| Option | Default | Notes |
|---|---|---|
| `host` | `core-mosquitto.local.hass.io` | The HA Mosquitto broker. |
| `port` | `1883` | |
| `user` / `password` | empty | Only needed if your broker requires auth. |
| `discovery_prefix` | `homeassistant` | HA MQTT discovery prefix. |
| `ha_status_topic` | `homeassistant/status` | Home Assistant's birth/will topic. When HA publishes `online` there — i.e. it has just restarted — the bridge re-announces discovery and re-sends every retained value. A separate setting inside Home Assistant from the discovery prefix; set to empty to disable. |

**Home Assistant**

| Option | Default | Notes |
|---|---|---|
| `install_dashboard` | `true` | Install the Battery Bank dashboard (`<config>/jkbms2mqtt/battery_bank_compact.yaml` + its cards) and keep it in step with the packs. See [Battery Bank dashboard](#battery-bank-dashboard). |
| `clean_orphaned_discovery` | `false` | On startup, clear retained discovery configs of packs this add-on no longer serves. See [Removing a pack](#removing-a-pack). |

**Capacity estimate** (`capacity_profile`)

| Option | Default | Notes |
|---|---|---|
| `start_soc_min` | `95` | A capacity run starts at a state of charge of at least this value. |
| `end_soc_max` | `15` | A run must reach a state of charge of at most this value. Must be below `start_soc_min`. |
| `min_drop_pp` | `80` | Smallest start-to-end drop, in percentage points, that counts. At most `start_soc_min - end_soc_max`. |

See [Measured usage and capacity estimate](#measured-usage-and-capacity-estimate).

**Diagnostics**

| Option | Default | Notes |
|---|---|---|
| `log_level` | `info` | `debug`, `info`, `warning`, `error`. |
| `debug_unverified_fields` | `false` | Also publish fields not yet confirmed on real hardware. |
| `recording_enabled` | `false` | Log every Modbus transaction at DEBUG (active polling only). |

## Verifying it works

After Start, the log names the mode. In active polling it shows one `INFO`
line per BMS with its model / FW version / serial, then steady-state polling
output. In passive listening it shows `passive: connected … (receive only)`;
packs it discovers itself (`bms_ids: auto`, first run) log `passive: found pack
at bus address N` within about ten seconds. Listed or remembered packs are
announced at start and turn available as soon as their first frame arrives.

From any host with `mosquitto_sub` (the HA Mosquitto add-on includes it):

```bash
mosquitto_sub -h <broker> -t 'BMS_+/Total_Voltage_V'
```

You should see a value (e.g. `53.250`) within roughly one `poll_interval_s`
(or one JK master cycle, or one cell-info interval of the Bluetooth gateway) for every BMS that's responding.

Devices appear under **Settings → Devices** as `BMS_<address>` — `BMS_1`,
`BMS_2`, …, or `BMS_0` for a JK master — one per pack. The bridge's own device
`jkbms2mqtt` shows the mode (`sensor.jkbms2mqtt_mode`) and the two write tiers. Each device exposes the full set of entities
documented in [docs/ENTITIES.md](docs/ENTITIES.md).

## Battery Bank dashboard

With `install_dashboard: true` (the default) the add-on installs **Battery
Bank**, its dashboard: Bank, Overview, Capacity and one page per pack. (Called
*Battery Bank Compact* before 3.1; its url path `battery-bank-compact` and
file name are unchanged. Up to 3.1 the add-on also wrote an older *JK-BMS*
dashboard; see [MIGRATION.md](https://github.com/basmeerman/jkbms2mqtt/blob/main/MIGRATION.md)
"3.1 → 3.2" to remove it.) Its cards are a small JavaScript module that ships
inside the add-on — **no HACS cards, no CDN, nothing downloaded**.

### What the add-on does automatically, on every start

- Copies the module to
  `<config>/www/jkbms2mqtt/bbc-<version>-<hash>/battery-bank-compact.js`.
  The folder name changes whenever the module's content changes, so browsers
  never keep running an old copy (Home Assistant serves `/local` files with a
  one-month cache). The previous folder is kept for rollback; older ones are
  removed. Nothing else in `<config>/www` is touched.
- Registers that file as a Lovelace resource (**Settings → Dashboards → ⋮ →
  Resources**), or points the existing `/local/jkbms2mqtt/…` entry at the new
  folder. Other resources are never changed. This uses the Home Assistant API
  access the add-on asks for (`homeassistant_api`).
- Writes `<config>/jkbms2mqtt/battery_bank_compact.yaml`, the dashboard
  itself, and rewrites it about five seconds after the pack catalog changes
  (a pack added, renamed, archived, replaced or moved; its cell count or
  nominal capacity first read). An unchanged dashboard is not rewritten; the
  file it replaces is kept as `battery_bank_compact.yaml.prev`. Refresh the
  browser to see a change.

All of this follows `install_dashboard`; with `install_dashboard: false` the
add-on writes neither the dashboard nor the module. Files an add-on before 3.2
wrote (`dashboard.yaml`, `packages/jkbms_aggregates.yaml`) are never changed or
deleted; while they exist the log says so once at start.

### Which packs it shows

The dashboard shows every pack of the bank: each pack in the
[catalog](#pack-catalog) that is *expected* and not archived, in bus-address
order (the master first), on the Bank rows, the Overview and Capacity cards
and as its own page.

- **A pack is added** — a new address heard in passive listening, found by
  the active scan, or listed in `bms_ids` and read: it gets the next pack id
  and, about five seconds later, its row, cards and page.
- **A pack is taken out of `bms_ids`** (an explicit list, either topology): at
  the next start it is *not expected* and leaves the dashboard and the bank
  totals. The catalog keeps it with its history; list the address again and it
  comes back under the same pack id.
- **A pack stops reporting** (a listed pack, or any pack with `bms_ids: auto`):
  it stays, marked *stale* and later *not seen for a long time*, and the bank
  totals show a subtotal (`5/6`) rather than silently counting fewer packs.
  To retire a pack for good, **Archive** it (see *Pack catalog*); it then
  leaves the dashboard.

Its entity ids follow the pack's device name (`BMS_<address>`); the cell rows
follow each pack's own cell count.

### One-time steps

Home Assistant can't let an add-on register a YAML dashboard for you, so there
is a small one-time setup.

**1. Add the dashboard to `configuration.yaml`**, then restart Home Assistant:

```yaml
lovelace:
  dashboards:
    battery-bank-compact:
      mode: yaml
      title: Battery Bank
      icon: mdi:home-battery
      show_in_sidebar: true
      filename: jkbms2mqtt/battery_bank_compact.yaml
```

**2. Restart Home Assistant once if the add-on created `<config>/www`.**
Home Assistant only serves `/local` when that folder existed when it started.
The add-on log says so (`created /homeassistant/www — restart Home Assistant
once`) on the start that created it. Without the restart the cards show
"Custom element doesn't exist".

**3. Only if the log asks for it: add one resource by hand.** When the add-on
cannot register the resource — your resources are defined in YAML
(`lovelace: resource_mode: yaml`), or Home Assistant refused — the log shows
`the dashboard resource could not be registered automatically` with the
reason. Add this one resource once; it never needs to change again, because
it always loads the module version the add-on installed last:

- UI: **Settings → Dashboards → ⋮ → Resources → Add resource**, URL
  `/local/jkbms2mqtt/loader.js`, type **JavaScript module**.
- YAML resource mode, in `configuration.yaml`:

  ```yaml
  lovelace:
    resource_mode: yaml
    resources:
      - url: /local/jkbms2mqtt/loader.js
        type: module
  ```

The message stops once the resource is present. After an add-on update with
this loader, refresh the browser twice (the first load may come from the
browser's offline cache).

### Rollback

The previous module version stays in `<config>/www/jkbms2mqtt/`. To go back
to it by hand:

1. Look up the older `bbc-<version>-<hash>` folder name in
   `<config>/www/jkbms2mqtt/` (with the File editor or Samba add-on).
2. **Settings → Dashboards → ⋮ → Resources**, open the
   `/local/jkbms2mqtt/bbc-…/battery-bank-compact.js` entry and change the
   folder part to the older name. With the manual `loader.js` resource,
   edit `<config>/www/jkbms2mqtt/current.json` instead:
   `{"entry": "bbc-<version>-<hash>/battery-bank-compact.js"}`.
3. Refresh the browser.

This lasts until the add-on restarts, which installs its own version again.
To stay on an older version, restore the add-on backup Home Assistant made
before the update (**Settings → System → Backups**); that version then
installs its own module on start.

## Passive listening

Use this when a JK master pack (address 0) already polls the other packs on
its RS485-2 bus — for example because it feeds a Victron Cerbo GX over CAN. The
add-on must not poll that bus itself: two masters collide, and the master's
data to the Cerbo suffers. Passive listening reads the master's own traffic
instead and never sends a byte.

**Gateway.** Connect an RS485-to-Ethernet gateway (or a USB adapter) to the
master's RS485-2 port. For a Waveshare RS485 TO ETH (B):

| Setting | Value |
|---|---|
| Work Mode | TCP Server |
| Device Port | e.g. `502` |
| Baud Rate / Databits / Parity / Stopbits | `115200` / `8` / `None` / `1` |
| Flow control | `None` |
| Protocol | `None` (transparent — **not** Modbus TCP to RTU) |
| Enable Multi-host | `No` |
| No-Data-Restart | `Disable` |

Watch the gateway's TX LED the first time: it must never light. The full
procedure, with the evidence behind each setting, is in
[docs/PASSIVE_CAPTURE.md](docs/PASSIVE_CAPTURE.md).

**What you get.** Per pack, every live value and every setting the master
reads — the same entities as active polling. Not available, because the master
never asks for them or they lie outside its frames: model, hardware/software
version and serial number (*Nameplate*), temperature probes 3–5, and the
packed-bit switches (smart sleep, PCL module, timed stored data; hidden unless
`debug_unverified_fields`). The add-on publishes these as *unknown*, replacing
any value active polling left behind; nothing is filled in with zeros.

**USB adapter.** If you listen through a USB RS485 adapter instead of a
gateway, use one with automatic direction control. The add-on opens the port
with RTS and DTR low, but an adapter whose transmitter follows RTS could still
drive the bus if its driver behaves differently.

**Settings are read-only.** Both write tiers are forced off: every control is
greyed out, the dashboard says why, and a command sent over MQTT anyway is
answered on `<BMS>/error` and never reaches a bus. The add-on refuses to start
if `passive_listening` is combined with `enable_basic_writes` or
`enable_safety_writes`.

**Freshness.** Each pack has its own availability: a pack that stops sending
for `stale_after_s` goes *unavailable* while the others stay current. After a
restart every pack starts unavailable until its first frame (a few seconds),
so a pack that died while the add-on was down never shows old values as
current. The bank totals go unknown while a pack is missing (with a `5/6`
subtotal), rather than silently totalling fewer packs.

**Remembered packs.** With `bms_ids: auto` the packs found are remembered, so
every pack is announced straight after a restart. A remembered pack that
stays silent for an hour while the other packs keep reporting is forgotten by
the listener — its discovery is no longer republished — and comes back by
itself when it is heard again. Its entities stay (unavailable) until
`clean_orphaned_discovery` removes them. A pack listed in `bms_ids` is never
forgotten. The pack catalog keeps a forgotten pack, so it stays on the Battery
Bank dashboard and in the bank totals as not reporting until you archive it
(see *Pack catalog*).

## Bluetooth (ESP32 gateway)

**Status: reading is in use on hardware; writing settings over Bluetooth is
implemented but not yet verified on hardware.** With `protocol: bluetooth` the
add-on reads nothing from RS485. An ESP32 gateway holds one BLE link per pack
(permanent for up to five packs) and forwards each complete, checksum-valid
JK BLE frame unchanged over MQTT (`esphome/CONTRACT_V2.md`); the add-on decodes
every frame itself and publishes the packs exactly like serial / tcp: the same
`BMS_<address>/…` topics, the same Home Assistant devices and entity ids, the
same pack catalog and history.

Gateway hardware, flashing and setup:
[esphome/README.md](https://github.com/basmeerman/jkbms2mqtt/blob/main/jkbms2mqtt/esphome/README.md).

Setup: set `protocol: bluetooth`, `bluetooth.gateway_id` to the gateway id
from the gateway's setup page and `bms_ids` to the bus addresses its links are configured
for (e.g. `0,2,3,4,5,6`). `topology` is ignored.

What you get:

- Every entity serial / tcp has, fed from the BLE frames (field by field in
  `esphome/BLE_FIELD_MATRIX.md`), plus BLE-only entities on the same device:
  charge status (`sensor.bms_<n>_charge_status`) and its elapsed time, balancer
  status text, RCV / RFV time, Re-Bulk SoC, protection recovery countdowns,
  dry contacts, the BLE-only settings and the link (state, RSSI, reconnects).
  The gateway's own health appears on the `jkbms2mqtt` bridge device.
- One fresh cell-info frame is one sample for the bank, usage and capacity
  estimates. A field a frame does not carry (e.g. an unconnected probe) is
  *unknown*, never 0. A pack without a fresh frame for `frame_stale_s`, or
  whose BLE link is down, is *unavailable*.
- The frame layout (JK02_24S / JK02_32S) is taken from the pack's device info
  (software major 11 and later = JK02_32S); until it has arrived the pack's
  other frames are not decoded.

### More than one gateway

The ESP32-S3's radio keeps at most five BLE links and refuses the sixth. With six
packs one gateway rotates its links, so each pack is offline part of the time; use
two gateways to keep all six connected. Give each gateway its own gateway id on its setup
page, pick there which packs it connects to, and list the gateways in the
add-on:

```yaml
bluetooth:
  gateway_id: "jk-ble-gateway; jk-ble-gateway-2"
bus:
  bms_ids: 0,2,3,4,5,6
```

The add-on learns which gateway serves which pack from the frames it receives,
so moving a pack to the other gateway needs no change here. For the packs,
Home Assistant and the Battery Bank dashboard nothing depends on the split:
same devices, entities, history and bank totals. Each pack's *BLE gateway*
diagnostic shows which gateway serves it now.

- At any time one gateway serves a pack, and only its frames are used: a pack is
  never counted twice. Another gateway takes over only once the current one can
  no longer be serving it (offline, its link to the pack not connected, or no
  frame of the pack for `frame_stale_s`); the log says
  `BMS_4 moved from gateway … to …`. A JK BMS accepts one Bluetooth connection at
  a time, so normally only one gateway can reach it anyway.
- To pin the split instead, give each gateway its packs:
  `jk-ble-gateway: 0,2,3; jk-ble-gateway-2: 4,5,6` (every pack of `bms_ids` on
  exactly one gateway; checked at startup). Frames of a pack from the other gateway are then
  refused. The two forms are not mixed.
- Ordering and freshness are checked per gateway (each ESP has its own boot id,
  sequence and clock); a gateway going offline makes only the packs it serves
  *unavailable*. Writes are sent to the pack's gateway. All gateways share the
  one `command_key`.
- Each gateway's status and health appear on the `jkbms2mqtt` bridge device as
  *BLE gateway &lt;gateway id&gt; …*. With a single gateway they keep their names and
  ids (*BLE gateway …*); going from one gateway to several gives them new ones,
  and the old diagnostics stay unavailable until removed in Home Assistant.

**Writes over Bluetooth** use the same two tiers and the same `…_control`
entities as active polling, and additionally need `bluetooth.command_key`
(the same key as on the gateway's `/admin` page). Each write is signed,
sent once (never retried), and checked against the next settings readback:
`<bms_name>/write_result` reports `VERIFIED`, `FAILED` or `UNKNOWN_OUTCOME`
(no acknowledgement, or no readback in time). After `UNKNOWN_OUTCOME`, a
rejection, or a setting changed outside the add-on (e.g. in the JK app), the
pack accepts no further write until a fresh readback has arrived. A write is
also refused when the last settings readback is older than 120 s. The gateway
reads the settings on connect, after a write and once an hour by default (the BMS
beeps at every read), so most writes are refused with that default. One write at a
time per pack; only the JK02_32S layout is written. Every step is published on
`<bms_name>/write_audit`. Actions that are not settings (factory reset,
shutdown, restart, emergency, passwords, presets, calibration) and the
communication-protocol settings are never offered.

## Moving a pack to another address

The bus address is the pack's identity: a pack at address 0 is `BMS_0`. When a
pack changes address — typically slave 1 becoming the JK master at address 0 —
Home Assistant gets a new device. To keep the old device's history:

1. Stop the add-on.
2. Run `scripts/migrate_bms_address.py --from 1 --to 0` (dry run), then again
   with `--apply`. It renames every `bms_1_*` entity to its `bms_0_*` id;
   Home Assistant moves history and statistics with a rename. It also lists
   dashboard cards that still use `bms_1_` ids. Usage is in the script.
3. Set `topology: passive_listening`, `bms_ids: 0,2,3,4,5,6` and
   `clean_orphaned_discovery: true`, then start the add-on. It removes the old
   `BMS_1` device; the new `BMS_0` entities take over the renamed ids and their
   history.
4. Check the history graph of e.g. `sensor.bms_0_total_voltage`.
5. Only then assign an area to the `BMS_0` device (an area set earlier ends up
   in new entity ids, issue #29).

## Removing a pack

Home Assistant learns about entities from *retained* MQTT discovery messages.
Those survive on the broker until someone clears them, so a pack you remove
from `bms_ids` — decommissioned, or its DIP-switch address changed — leaves
about a hundred dead entities behind. They show as unavailable and come back
after every Home Assistant restart. The same happens to every pack if you
change `bms_name_prefix`.

Set `clean_orphaned_discovery: true` and restart the add-on. On startup it
reads the retained discovery configs on the broker and clears the ones that
belong to this bridge (its `discovery_prefix` and `bms_name_prefix`) for
addresses it no longer serves — not in `bms_ids`, or, with `bms_ids: auto` in
passive listening, not among the packs it remembers. It runs before any pack is
announced. Every cleared topic is logged. The packs you still poll are
untouched. With `bms_ids: auto` the cleanup is careful: in active polling it is
skipped altogether (one startup scan is no proof that a pack is gone), and in
passive listening it waits until packs have been found once. List the packs in
`bms_ids` to make it run.

> **Why it is off by default.** Clearing a config deletes that pack's entities —
> with their device, area and names — from Home Assistant. A pack that is only
> temporarily left out of `bms_ids` would lose them. Turn the option on
> deliberately, check the log, and turn it off again if you like — the cleanup
> only needs to run once.

Prefer to do it by hand? Publish an empty retained message to each stale topic:

```sh
mosquitto_pub -r -n -t 'homeassistant/sensor/BMS_7_device_total_voltage/config'
```

## Pack catalog

Next to the packs it currently serves, the add-on keeps a lasting **catalog**
of every pack it has ever known. Each pack gets a fixed id (`p001`, `p002`, …)
when it is first confirmed — after two good frames in passive listening, after
the first good read in active polling — and keeps it for life. On the first
start of this version, every pack in `bms_ids` and every remembered pack
becomes a catalog entry, in address order. A new installation that finds its
packs by listening (`bms_ids: auto`, nothing remembered) waits about ten
seconds (two bus cycles) and then creates every pack heard so far at once, in
address order, so `p001` is the master and the order never depends on which
pack happened to send first. Packs are shown by bus address (the master
first); a pack added later takes its place by address.

With an explicit `bms_ids` (active polling and, since 3.2, passive listening),
a pack whose address is no longer listed is *not expected*: it stays in the
catalog with its history, is left out of the bank totals and off the Battery
Bank dashboard, and its usage sensors are not announced again. Listing the
address again makes it expected again, under the same pack id.

The catalog **never forgets** a pack. A pack that goes silent stays, marked as
*stale* (no data for `stale_after_s`) and later *not seen for a long time*
(after 5 minutes, or 10 cycles if that is longer). Forgetting a silent pack
after an hour (see *Remembered packs*) only affects which packs get their
discovery republished; the catalog keeps the pack.

**Availability.** In every mode a pack is *available* while its data is
current, and *unavailable* otherwise. Its controls follow it, so a setting
cannot be changed on a pack whose data is not current. In active polling a
pack is unavailable until its first good read after a start, and goes
unavailable after `stale_after_s` or three poll cycles without a good read,
whichever is longer. (Before 3.0, active polling always showed every pack as
available.) When the add-on stops, it marks the bridge and every pack
unavailable before it disconnects. Should the bridge still disappear without
doing so, the Battery Bank cards show a pack whose last data is older
than the *not seen* limit as *Not seen for a long time*, even while its
entities still read available.

**In Home Assistant.** The bridge device shows `sensor.jkbms2mqtt_catalog`:
its state is the number of packs that count in the bank, and its attributes
hold the whole catalog (the retained JSON on `jkbms2mqtt/catalog`). Per pack
there are **Archive** and **Unarchive** buttons.

**Actions.** A bus address alone does not prove which physical pack answers
there, so the catalog never decides by itself that a pack was replaced or
moved. You tell it, with a button or a JSON message on
`jkbms2mqtt/catalog/set`. These commands never touch the BMS bus and work in
every mode:

| Action | Message | Effect |
|---|---|---|
| Rename | `{"action": "rename", "pack_id": "p001", "name": "Rack top"}` | Display name only; ids stay |
| Archive | `{"action": "archive", "pack_id": "p003"}` | Leaves the bank totals; history kept |
| Unarchive | `{"action": "unarchive", "pack_id": "p003"}` | Back in the bank |
| Replacement | `{"action": "register_replacement", "bus_address": 3}` | The pack at address 3 is archived; a new pack id starts there |
| Address change | `{"action": "migrate", "pack_id": "p002", "bus_address": 7}` | Same pack id, now at address 7 |

When a pack has moved, the bridge has usually already created a new catalog
entry for the address where it now answers. Archive that entry first, then
migrate the original pack to the new address. The catalog refuses to migrate
onto an address that belongs to a pack that is not archived. Moving the Home
Assistant entities and their history is a separate step (*Moving a pack to
another address*).

In active polling the serial number is read once per start. If it differs
from the serial stored for that address, the catalog marks an *identity
conflict*: it logs a warning, shows `identity_conflict: true` in the catalog,
and stops counting energy for that pack until you register the replacement or
migrate the pack. Passive listening never receives serial numbers.

Invalid messages are logged and ignored.

## Measured usage and capacity estimate

From every real-time reading the add-on integrates, per pack, the DC current
and the product voltage × current (trapezoid rule; charge and discharge are
split at the zero crossing, so they never cancel). It does this itself, in
every mode, whether or not a browser is open; the BMS's own
counters are not used, so a BMS counter reset changes nothing.

An interval longer than three cycles of that pack (3·T, ≈ 15 s on a JK master
bus), a reconnect of MQTT or of the bus, and every add-on restart are **gaps**:
nothing is filled in, and the gap is recorded with its reason and counted as
missing coverage. Energy is saved once a minute per pack; a crash loses at most
the open minute, which the restart then counts as part of the gap — never
twice. Calendar days and months follow Home Assistant's time zone (read from
Home Assistant at start; if that fails, the add-on's `TZ`; otherwise UTC), so a
daylight-saving day has 23 or 25 hours.

These sensors belong to the **pack**, not to its bus address: each pack in
the catalog is a Home Assistant device of its own, named after the pack
(`BMS 0` until you rename it), with entity ids built from its pack id
(`p001`, `p002`, …). A pack moved to another address (*migrate*) keeps its
counters; a replacement on the same address starts its own. Renaming a pack
renames the device, never the entity ids.

| Entity | Meaning |
|---|---|
| `sensor.jkbms2mqtt_<pack_id>_charged_energy` / `_discharged_energy` | Lifetime recorded DC energy in / out (kWh, `total_increasing`), updated once a minute |
| `sensor.jkbms2mqtt_<pack_id>_charged_capacity` / `_discharged_capacity` | The same in Ah |
| `sensor.jkbms2mqtt_<pack_id>_usage_24h` | Discharged kWh over the last 24 h up to the last complete minute; attributes: charged/discharged kWh and Ah, `coverage` (0–1), `gap_s`, window |
| `sensor.jkbms2mqtt_<pack_id>_capacity_estimate` | Estimated full capacity (kWh) or unknown; attributes: status, runs, range, nominal, lifetime change, EFC, yearly development |

The catalog (`sensor.jkbms2mqtt_catalog`, attribute `packs`) lists which pack
id is at which address. In the first 24 hours of monitoring the usage window
starts at the monitoring start: `window_start_utc` says so, and `coverage` is
the share of that shorter window that was recorded. A lifetime counter never
goes down: see *Data storage, backup and restore*. If the stored usage cannot
be read at start, the lifetime counters are not published at all (rather than
starting again from 0) until the next start that can read it.

On the bridge device: `sensor.jkbms2mqtt_bank_charged_energy`,
`_bank_discharged_energy`, `_bank_usage_24h` and `_bank_capacity_estimate`,
plus the live bank sensors (`sensor.jkbms2mqtt_bank_state_of_charge`,
`_bank_current`, `_bank_voltage`, …), which are computed by the add-on from
the packs whose data is current: a missing pack makes a bank total unknown and
shows the subtotal with `5/6`-style coverage. They replace the template
sensors of the `jkbms_aggregates.yaml` package that add-ons before 3.2 wrote
(see MIGRATION.md "3.1 → 3.2").

**Recorder (optional).** The `capacity_estimate` sensors carry their run list
and trend as attributes (bounded, under 12 kB; they change only when a result
changes). The dashboard reads them from the current state, never from the
recorder, and these sensors keep no long-term statistics. The add-on does not
change your recorder settings: Home Assistant's `recorder: exclude:` can only
leave out whole entities, not single attributes, and your recorder setup is
yours. To keep these attributes out of the database, add this to the
`recorder:` block of `configuration.yaml` yourself (merge it with an
existing `exclude:`) and restart Home Assistant. Their state history is then
not recorded either; the dashboard does not need it.

```yaml
recorder:
  exclude:
    entities:
      - sensor.jkbms2mqtt_bank_capacity_estimate
    entity_globs:
      - sensor.jkbms2mqtt_p*_capacity_estimate
```

**Capacity estimate.** The add-on watches natural discharges; it never starts
one. A run starts at a state of charge of at least `start_soc_min` (default
95 %), ends at the lowest point before the bank charges again (at most
`end_soc_max`, default 15 %), must drop at least `min_drop_pp` (default 80
points) and may not contain a gap, a SoC jump or more than 0.5 % of nominal
energy of recharging. The estimate is `net discharged kWh / (drop / 100)`; the
value shown is the median of the last three accepted runs (`Provisional · 1/3`
and `· 2/3` before that). Without a qualifying run the status is
`No valid run yet` — never a made-up 100 %.

*Choosing the run criteria.* If your bank never goes from 95 % to 15 % (an
ESS that keeps a reserve, for example), no run ever qualifies. Lowering the
criteria (say `end_soc_max: 40`, `min_drop_pp: 50`) makes runs possible, at a
cost in accuracy: the BMS reports whole percent, so the measured drop is
uncertain by about one point (±1 pp). Over an 80-point drop that is about
±1.25 % of the estimate; over 50 points ±2 %, over 30 points more than ±3 %. A changed
criterion starts a new result series (its profile id, e.g.
`soc_dc_estimate_v1[s95,e40,d50]`, names the values): earlier results stay
stored with their own profile and are not mixed into the new estimate.

## Data storage, backup and restore

The catalog, the measured energy (lifetime counters, minute totals of the last
48 hours, daily and monthly totals) and the capacity runs are kept in a
SQLite database in the add-on's own storage, `/data/bbc.sqlite3`.
SQLite is part of Python, so nothing extra is installed and no database server
runs.

| Situation | What happens |
|---|---|
| Normal operation | One writer; the catalog is saved on every change and its last-seen times once a minute; energy once per completed minute per pack. |
| Add-on update | `/data` stays. On start the database is migrated to the new schema if needed, in one transaction, after copying it to `/data/bbc.pre-v<N>.sqlite3`. |
| Home Assistant backup | Before the backup, the add-on writes a consistent copy to `/data/bbc.snapshot.sqlite3` with SQLite's online backup API (`backup_pre`), without stopping. The live database files are excluded, so the backup holds exactly that one copy. |
| Backup restored | The restored `/data` has the snapshot but no live database. On start the snapshot becomes the live database. The time between the snapshot and the restore is recorded as a gap, never filled in. |
| Uninstall and reinstall | An uninstall deletes `/data`. Once a day the add-on also writes the snapshot to its own config folder, which Home Assistant keeps unless you choose to delete the add-on's data when uninstalling. On the host it is `bbc.snapshot.sqlite3` in the folder under `/addon_configs/` whose name ends in `jkbms2mqtt` (`/config` inside the add-on). If `/data` is empty, that copy is restored, and the log says so. |
| Everything lost | The add-on starts with an empty catalog and rebuilds it from the packs it hears. Usage totals can be imported back from Home Assistant's statistics (*Importing existing Home Assistant history*); capacity runs cannot. |

**Counters never go backwards.** A restored snapshot is older than what Home
Assistant has already seen. So the add-on also remembers the highest lifetime
counters it has published, and the highest pack id it has handed out, in
`bbc_highwater.json` in the same config folder (`/config` inside the add-on;
rewritten atomically when a value grows), and reads the counters back from
the broker's retained states at every connect. After a restore a counter that
fell short continues from the published value; the difference is logged and
recorded as a `restore_shortfall` gap. A pack id is never handed out twice,
even after restoring a snapshot made before it existed.

At start the add-on uses the first usable database in this order: the live
database, the `/data` snapshot, the config-folder snapshot, and finally a new
empty one. A live database that cannot be opened is renamed to
`bbc.unusable-<time>.sqlite3` and kept for inspection. If the database cannot
be opened at all, the add-on logs an error and keeps working without saving
the catalog.

**Rolling back to an older add-on version.** An older version refuses a
database with a newer schema and runs without it. Its log names the file to
restore. To go back, stop the add-on, replace `/data/bbc.sqlite3` with
`/data/bbc.pre-v<N>.sqlite3`, and delete `bbc.sqlite3-wal` and
`bbc.sqlite3-shm`. Changes made since the upgrade are lost.

**A snapshot by hand** (for example before experimenting), from the add-on's
container:

```sh
python3 -m jkbms2mqtt.store snapshot --out /config/bbc.manual.sqlite3
```

### Usage totals in Home Assistant statistics

Every complete hour of measured usage is also written to Home Assistant's
long-term statistics, which Home Assistant keeps indefinitely (a Recorder
purge does not remove them):

| Statistic id | Unit |
|---|---|
| `jkbms2mqtt:<pack_id>_charged_energy`, `…_discharged_energy` | kWh |
| `jkbms2mqtt:<pack_id>_charged_capacity`, `…_discharged_capacity` | Ah |
| `jkbms2mqtt:bank_charged_energy`, `…_discharged_energy` | kWh |

Each value is a running total: the change over a day, month or year is that
period's usage (the Capacity tab reads them this way). An hour is written
about three minutes after it ends, and never again; after a restart the
add-on continues after the last hour Home Assistant already has. An hour
without measurements (the add-on was stopped, a pack was silent) is written
with an unchanged total — a gap is never shown as measured zero use. If Home
Assistant was unreachable for more than 48 hours, those older hours are not
written; their usage is still in the add-on's own daily totals. The bank
totals add up the packs that belonged to the bank in each hour, including
packs archived later.

Because these statistics survive an uninstall, they are also the way back
when the add-on's own data is gone: see the next section.

## Importing existing Home Assistant history

Optionally, usage and capacity history from before this add-on version (or
after its data was lost) can be imported from what Home Assistant already
recorded. It is a two-step action: a **dry run** shows what would be
imported; nothing is stored until you **confirm** it. It never changes a BMS
setting and does not interrupt monitoring.

**Start a dry run** by publishing to `jkbms2mqtt/import/set` (Developer tools →
Actions → `mqtt.publish`), with times in ISO 8601 including the UTC offset:

```json
{"action": "dry_run", "pack_id": "p001",
 "start": "2026-10-01T00:00:00+02:00", "end": "2026-12-01T00:00:00+01:00"}
```

The window is rounded inward to whole days in Home Assistant's time zone and
never includes today. By default the import reads the pack's current entities
(`sensor.bms_0_total_voltage`, `sensor.bms_0_total_current`,
`sensor.bms_0_state_of_charge` for a pack at address 0) and the add-on's own
statistics of that pack. Other entities or statistics can be named with
`"entities": {"voltage": …, "current": …, "soc": …}` and
`"statistics": {"charged_kwh": …, "discharged_kwh": …, "charged_ah": …,
"discharged_ah": …}`; `"cycle_s"` sets the sample interval the history was
recorded with (default: the pack's current one).

**Read the report** in the attributes of `sensor.jkbms2mqtt_history_import`
on the jkbms2mqtt device (also retained on `jkbms2mqtt/import/report`). Its
state is `idle`, `dry_run_ready`, `importing`, `done` or `failed`. The report
lists, per interval, which source would be used, the coverage, the overlap
with data the add-on already has, the usage that would be added, the
capacity runs that would be accepted or rejected (with reasons), and every
excluded interval with its reason.

**Confirm** with the *History import confirm* button
(`button.jkbms2mqtt_history_import_confirm`), or `{"action": "confirm"}`.
Cancel with `{"action": "cancel"}`. The *History import dry run* button
(`button.jkbms2mqtt_history_import_dry_run`) repeats the last requested dry
run. These entities are on the jkbms2mqtt device only, not on the dashboard.

What gets imported, and what not:

- **Recorded states** of voltage, current and state of charge are treated
  exactly like live data: the same integration, the same gap limit (three
  sample intervals) and the same capacity rules. Only states recorded often
  enough can produce capacity runs; coarser history gives no capacity result
  and no usage for its gaps — nothing is filled in.
- **Hourly statistics** with running totals (the add-on's own statistics
  above) are imported as usage only. An hour of totals is not a measurement
  series, so it never produces a capacity result. Hourly averages of voltage
  or current are never used. Usage from statistics is used only when charged
  and discharged energy and capacity are all available for that hour.
- **Live data wins.** Days on or after the day this pack's live monitoring
  started, and days that already hold data, are left out and reported as
  excluded. Importing the same period again adds nothing.
- **Identity.** History behind an address only belongs to a pack while that
  pack was bound to it. Periods when another pack was at that address are
  excluded; history from before the add-on knew the address is imported
  under the pack you chose, and the report says so.
- Everything is stored in one transaction, with the source, import time,
  original period, entities, statistics, profile and coverage recorded.
  Lifetime counters and the monitoring start are not changed.

What it cannot bring back: capacity runs whose history Home Assistant no
longer has (states are kept for the Recorder's `purge_keep_days`, 10 days by
default), and anything Home Assistant never recorded.

## Writes

Every BMS setting is **always visible** in Home Assistant as a status sensor
showing its current value from the BMS. The tier toggles only control whether
the control next to each sensor is operable:

- `enable_basic_writes: true` enables the `number` / `switch` **control** of
  each basic-tier setting (charge / discharge / balance switches, balance
  thresholds, smart-sleep voltage, etc.).
- `enable_safety_writes: true` does the same for the safety-tier settings (OVP / UVP,
  max charge / discharge current, OCP delays, OTP / UTP thresholds, cell
  count). **A wrong value here can damage the cells or pose a fire risk** —
  leave off unless you know exactly what you're changing.

Any write to a parameter whose tier is *off* is rejected by the bridge with a
structured JSON error on `<bms_name>/error`. So is a write to a pack whose data
is not current (no good read within its stale limit): the bridge never writes
to a pack it is not hearing from. This is the default safe state:
HA users can see what every setting is, but cannot accidentally change a
safety-critical threshold.

Every setting is published as **two** entities, so its id never changes:

| | Entity | Exists |
|---|---|---|
| Read-only twin | `sensor.bms_1_maximum_charge_current` | always |
| Control | `number.bms_1_maximum_charge_current_control` | always; operable only while its tier is on |

The twin always shows the BMS's current value; the control is what you edit.
**Neither entity ever appears or disappears.** A write tier decides whether the
control is *available*: with the tier off Home Assistant greys it out and
refuses to operate it, and turning the tier on (plus an add-on restart) makes
the same entity editable again. Nothing is re-registered, so ids never change.

Two entities on the bridge's own device report the tiers, so a dashboard can
follow them without being regenerated:

| Entity | State |
|---|---|
| `binary_sensor.jkbms2mqtt_basic_writes` | on when `enable_basic_writes` |
| `binary_sensor.jkbms2mqtt_safety_writes` | on when `enable_safety_writes` |

The generated dashboard uses them already: a settings row is editable while its
tier is on and shows the read-only value while it is off.

Home Assistant cannot render a read-only `number` or `switch` (`command_topic`
is required for both), which is why the control is a separate entity rather
than the same one changing shape.

Example rejected write (basic tier off):

```json
{"param": "charging_switch", "reason": "write rejected: enable_basic_writes is off; enable it in the add-on configuration to modify this parameter"}
```

Example rejected write (value out of range):

```json
{"param": "max_charge_current", "reason": "max_charge_current: value 700.0 outside [0, 600]"}
```

See [docs/ENTITIES.md](docs/ENTITIES.md) for the full list of entities, their
units, decimals, and the tier required to write them.

## Troubleshooting

- **No data, only one BMS responding** — usually means UART1 protocol is set
  to something other than `001`, or the DIP-switch ID conflicts between two
  BMSes. Set `recording_enabled: true` and look for Modbus exception responses
  in the log.
- **`Connect attempt N failed: …`** — the TCP gateway IP / port is wrong, or
  the gateway is in Modbus-TCP mode instead of transparent.
- **`block A returned Modbus error`** — the BMS rejected the read. Most often
  this is the protocol-001 setting; sometimes a fresh BMS hasn't finished
  booting yet.
- **Passive listening: no pack found** — the log shows `passive: connected` but
  no `found pack`. The gateway is not transparent (Protocol must be `None`), the
  baud rate is not 115200, or it is not on the master's RS485-2 port. Never
  "wake up" the bus by sending something: run `scripts/passive_capture.py` and
  `scripts/passive_analyze.py` to see what arrives (docs/PASSIVE_CAPTURE.md).
- **Passive listening: `sent nothing for … s; marked unavailable`** — that pack
  dropped off the master's bus, or the master stopped polling it.
- **Bluetooth: a pack is unavailable** — open the gateway's page
  (`http://<gateway_id>.local/`) and check the link state and frame age. Close the
  JK app: a BMS accepts one connection. Check that `gateway_id` matches the id on
  the gateway and that the address is in `bms_ids`. More in the
  [gateway guide](https://github.com/basmeerman/jkbms2mqtt/blob/main/jkbms2mqtt/esphome/GATEWAY_SETUP.md).
- **`block B / block C` debug-level errors** — non-fatal. Some BMS firmware
  versions have a memory hole at `0x1278..0x12EF` so block B reads fail; the
  bridge fills in zeros and the add-on still publishes everything in block A.

## Protocol reference

Primary-source register maps used to calibrate the bridge are in
[`docs/specifications/`](docs/specifications/) — JIKONG's RS485 Modbus
V1.0 and V1.1 PDFs plus the CAN reference. The implementation-vs-spec audit
lives in [`docs/FIELD_AUDIT.md`](docs/FIELD_AUDIT.md).

## License

MIT. Wiring images included under Apache 2.0 from
[phinix-org/Multiple-JK-BMS-by-Modbus-RS485](https://github.com/phinix-org/Multiple-JK-BMS-by-Modbus-RS485).
