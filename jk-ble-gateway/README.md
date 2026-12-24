# Bluetooth gateway for JK BMS (ESP32-S3)

Part 2 of three, next to the [bridge](../jkbms2mqtt/README.md) and the [dashboard](../ha-dashboards/README.md)
([how they connect](../docs/ARCHITECTURE.md)).

ESPHome firmware that connects a Waveshare **ESP32-S3-ETH** to JK BMS packs over Bluetooth LE and forwards their raw
frames over MQTT to the jkbms2mqtt add-on (`protocol: bluetooth`). The add-on decodes the frames and publishes the same
Home Assistant devices, entities and history as with RS485.

```text
JK BMS packs ──BLE──▶ gateway A (ESP32-S3-ETH) ─┐
                                                ├─Ethernet─▶ MQTT broker ─▶ jkbms2mqtt add-on ─▶ Home Assistant
JK BMS packs ──BLE──▶ gateway B (ESP32-S3-ETH) ─┘
```

- **Generic firmware.** No MAC, broker, password or key in the YAML. Everything is set in the browser and kept in the
  gateway's flash.
- **Up to five packs per gateway with a permanent link.** The S3's radio refuses a sixth streaming link; with six
  configured the gateway rotates. For a larger bank, or packs far apart, use several gateways, e.g. packs 0, 2, 3 on
  one and 4, 5, 6 on the other.
- **Read-only by default.** A gateway only sends a setting to a BMS when the command is signed with the key it shares
  with the add-on. Without a command key nothing is ever written.
- **One connection per BMS.** While the gateway holds the link, the JK phone app cannot connect to that pack.

## Hardware

| Part | Notes |
|---|---|
| [Waveshare ESP32-S3-ETH with PoE](https://www.waveshare.com/esp32-s3-eth.htm?sku=28771), SKU 28771 (ESP32-S3R8, 8 MB PSRAM, 16 MB flash, W5500 Ethernet) | One per group of up to five packs. The PoE version needs only a network cable. The firmware has no Wi-Fi. |
| USB-C cable | First flash only |
| External 2.4 GHz antenna (IPEX) | Optional; for a metal cabinet or a weak signal. Needs the board's 0 Ω antenna resistor moved |

Product links, printed case and photos: [gateway hardware](../docs/hardware/ble-gateway.md).

## Start here

1. **[GATEWAY_SETUP.md](GATEWAY_SETUP.md)**: build, flash, set up, add a second gateway, replace a gateway, update,
   troubleshoot.
2. **[Add-on manual, Bluetooth](../jkbms2mqtt/DOCS.md#bluetooth-esp32-gateway)**: the add-on options.

## Status

| What | State |
|---|---|
| Reading: live data, settings, device info | In use on hardware: two gateways, six JK-PB packs (HW V15A, FW V15.41) |
| Several gateways on one add-on | In use on hardware |
| Browser setup, USB flash, browser firmware update | In use on hardware |
| Writing settings over Bluetooth | Implemented and tested in software only; **not verified on hardware**. A write needs a settings read younger than 120 s, so with the default hourly refresh most writes are refused |
| ESPHome 2026.12 / ESP-IDF 6.1 | Not supported yet; build with ESPHome 2026.11.x |

## Files

| File | Content |
|---|---|
| [`jk-ble-gateway-s3-eth.yaml`](jk-ble-gateway-s3-eth.yaml) | The firmware configuration |
| [`components/jk_ble_gateway/`](components/jk_ble_gateway/) | The ESPHome component and its [host tests](components/jk_ble_gateway/tests/README.md) |
| [`web/`](web/) | The status page and the setup/admin page |
| [GATEWAY_SETUP.md](GATEWAY_SETUP.md) | User guide |
| [CONTRACT_V2.md](CONTRACT_V2.md), [test vectors](CONTRACT_V2_TEST_VECTORS.md) | MQTT contract between gateway and add-on |
| [BLE_FIELD_MATRIX.md](BLE_FIELD_MATRIX.md) | Every BLE field, its source and its entity |

Background, for contributors: [OWNER_DECISIONS_V3.md](design/OWNER_DECISIONS_V3.md) (requirements),
[ESP_GATEWAY_DESIGN.md](design/ESP_GATEWAY_DESIGN.md) (first proposal, partly superseded by the contract),
[ESP_MEMORY_BUDGET_S3.md](design/ESP_MEMORY_BUDGET_S3.md) (memory and radio measurements),
[RESEARCH_MULTI_BMS_BLE.md](design/RESEARCH_MULTI_BMS_BLE.md) and
[RESEARCH_RCVTIME_AND_BLE_PASSWORD.md](design/RESEARCH_RCVTIME_AND_BLE_PASSWORD.md) (research).

The BLE protocol facts come from [syssi/esphome-jk-bms](https://github.com/syssi/esphome-jk-bms); see the component's
[NOTICE](components/jk_ble_gateway/NOTICE.md).
