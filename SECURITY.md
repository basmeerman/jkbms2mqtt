# Security policy

## Reporting a vulnerability

Please report security problems privately: on GitHub, open the **Security** tab of this repository and choose **Report a
vulnerability**. Do not open a public issue for them. Only the latest release gets fixes.

## Before you share logs, captures or screenshots

JK BMS dumps can contain secrets in plain text. Remove these before posting them anywhere:

- **BMS passwords**: the device password, passcode and settings password in the device-info block (RS485 `0x1400`
  block, BLE frame type `0x03`). See [`jkbms2mqtt/scripts/captures/README.md`](jkbms2mqtt/scripts/captures/README.md)
  for the byte ranges. The add-on and the Bluetooth gateway never publish them.
- MQTT username and password, Home Assistant tokens and the Bluetooth `command_key`.
- BMS serial numbers and full Bluetooth MAC addresses.

## Security model

- Writes are off by default and enabled per tier (`enable_basic_writes`, `enable_safety_writes`).
- JK BMS have no authentication on RS485, and Bluetooth LE needs no pairing: anyone on the bus or in radio range can
  talk to the BMS.
- Bluetooth writes additionally need an HMAC key shared by add-on and gateway:
  [`CONTRACT_V2.md`](jkbms2mqtt/esphome/CONTRACT_V2.md) §4. Gateway security notes:
  [`GATEWAY_SETUP.md`](jkbms2mqtt/esphome/GATEWAY_SETUP.md) §9.
- MQTT and the gateway's web pages use plain connections on the LAN. Keep them on a trusted network.
