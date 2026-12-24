# Build guide

For a DIY battery bank with JK BMS packs and Home Assistant. How the parts fit
together: [architecture](ARCHITECTURE.md).

> ⚠️ A battery bank can deliver very high currents. Isolate the packs before you
> work near the terminals. This guide covers the monitoring link only, not the
> power wiring, fusing or cell assembly.

## 1. Choose the link

| Your bank | Link | Add-on setting |
|---|---|---|
| Every pack has its own address 1–15 and no pack is a JK master | RS485, active polling | `protocol: tcp`, `topology: active_polling` |
| One pack is JK master (address 0), e.g. for a Victron Cerbo GX | RS485, passive listening: read-only | `protocol: tcp`, `topology: passive_listening` |
| No RS485 cable wanted, or RS485 already in use | Bluetooth, one gateway per five packs | `protocol: bluetooth` |

- With a JK master, never use active polling on its bus: two masters collide.
- Over Bluetooth, the JK phone app cannot connect while the gateway holds the pack.
- Writing settings is tested on hardware over RS485 only, not over Bluetooth.

## 2. Parts

**Always**

- JK BMS packs. Tested: PB2A16S20P, firmware 15.41.
- Home Assistant with an MQTT broker, e.g. the *Mosquitto broker* add-on.

**RS485** — one gateway for the whole bank:

- [Waveshare RS485 TO POE ETH (B)](https://www.waveshare.com/rs485-to-eth-b.htm?sku=23273):
  wiring and settings in [RS485 gateway](hardware/rs485-gateway.md).
- Cable for the RS485 bus, and a PoE switch or a DC supply for the gateway.

**Bluetooth** — per group of up to five packs:

- [Waveshare ESP32-S3-ETH with PoE](https://www.waveshare.com/esp32-s3-eth.htm?sku=28771):
  details, case and photos in [Bluetooth gateway](hardware/ble-gateway.md).
- A PoE switch or USB-C supply, and a USB-C cable for the first flash.

## 3. Prepare the packs

1. Give every pack a unique address with its DIP switches.
2. RS485 active polling: set UART1 to `001 — JK BMS RS485 Modbus V1.0` on the BMS
   display or in the JK app.
3. Passive listening: leave the working master/slave setup as it is.

## 4. Connect the gateway

- **RS485:** follow [RS485 gateway](hardware/rs485-gateway.md).
- **Bluetooth:** flash and set up each board with the
  [gateway setup guide](../jk-ble-gateway/GATEWAY_SETUP.md). Close the JK app first.

## 5. Install the bridge

Add this repository to Home Assistant, install **jkbms2mqtt**, set the options
from step 1 and start it: [get started](../README.md#get-started). Every option is
in the [manual](../jkbms2mqtt/DOCS.md#add-on-configuration).

Each pack appears under **Settings → Devices** as `BMS_<address>`. Compare
voltage, current and state of charge with the BMS display. If a pack is missing,
see [troubleshooting](../jkbms2mqtt/DOCS.md#troubleshooting).

## 6. Show the dashboard

Add the one-time block to `configuration.yaml` and restart Home Assistant:
[dashboard](../ha-dashboards/README.md#install).

## 7. Decide about writes

Leave both write options off until the readings are right. A wrong protection
threshold can damage cells: read [Writes](../jkbms2mqtt/DOCS.md#writes) first.
