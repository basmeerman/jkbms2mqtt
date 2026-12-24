# Architecture

Three parts, each in its own folder, joined by MQTT and Home Assistant.

```text
 JK BMS packs
   │                         │
   │ RS485                   │ Bluetooth LE
   ▼                         ▼
 RS485 gateway             jk-ble-gateway (2)
 (bought, transparent)     ESP32-S3, up to 5 packs each
   │                         │
   │ TCP                     │ MQTT: raw frames
   │                         ▼
   │                       MQTT broker ◀──────────────┐
   │                         │                        │
   ▼                         ▼                        │ MQTT: values, discovery
 ┌──────────────────────────────────────┐             │
 │ jkbms2mqtt bridge (1)                │─────────────┤
 │ decode · bank totals · usage · writes│             │
 └──────────────────────────────────────┘             ▼
   │                                        Home Assistant entities
   │ installs dashboard file + cards                  │
   └────────────────────────────▶ ha-dashboards (3) ◀─┘
```

One bridge uses one source: RS485 **or** Bluetooth, never both.

| # | Part | Folder | Runs on | Job |
|---|---|---|---|---|
| 1 | Bridge | [`jkbms2mqtt/`](../jkbms2mqtt/README.md) | Home Assistant add-on or Docker | Reads and decodes every pack, publishes entities, computes bank totals, usage and capacity, checks and sends setting writes |
| 2 | Bluetooth gateway | [`jk-ble-gateway/`](../jk-ble-gateway/README.md) | ESP32-S3 board | Holds the Bluetooth links and forwards raw frames; decodes only for its own status page. Not needed with RS485 |
| 3 | Dashboard | [`ha-dashboards/`](../ha-dashboards/README.md) | Browser, through Home Assistant | Shows the bank and each pack; edits settings when writes are enabled |

## Interfaces

| Between | Interface | Documented in |
|---|---|---|
| BMS and bridge, active polling | Modbus RTU, 115200 8N1, through a transparent TCP gateway or USB adapter | [JIKONG specifications](../jkbms2mqtt/docs/specifications/README.md) |
| BMS and bridge, passive listening | The JK master's own bus traffic, receive only | [Passive capture](../jkbms2mqtt/docs/PASSIVE_CAPTURE.md) |
| Bluetooth gateway and bridge | MQTT topics `jkbms2mqtt/ble/v2/<gateway_id>/…` | [Contract v2](../jk-ble-gateway/CONTRACT_V2.md) |
| Bridge and Home Assistant | MQTT topics `BMS_<address>/…` with auto-discovery | [Entity reference](../jkbms2mqtt/docs/ENTITIES.md) |
| Bridge and dashboard | Entity ids, pack catalog, generated YAML | [Dashboard contracts](../ha-dashboards/CONTRACTS.md) |

## Design rules

- **The bridge owns the data.** It alone turns frames into entities, so a pack
  has the same entities and history over RS485 and Bluetooth.
- **The gateways are replaceable.** The RS485 gateway only passes bytes. The
  Bluetooth gateway holds its connection settings, no battery data.
- **The dashboard ships with the bridge.** Its generator and cards live in
  `jkbms2mqtt/src/`, because the add-on image is built from that folder and
  installs them in Home Assistant.
- **Writes are off by default.** Two add-on options enable them; Bluetooth also
  needs a signing key. See [Writes](../jkbms2mqtt/DOCS.md#writes).
- **Monitoring is not protection.** The BMS protects the cells by itself. Do not
  make safety depend on this software, the network or Home Assistant.
