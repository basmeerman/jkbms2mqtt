# jkbms2mqtt — JK-BMS battery monitoring for Home Assistant

![Battery Bank dashboard — bank page](ha-dashboards/screenshots/Bank_light.png)

Bring your **JK-BMS battery bank into Home Assistant**. This add-on reads every
pack over RS485 (Modbus) or Bluetooth and publishes live data to MQTT with auto-discovery —
per-cell voltages and resistances, temperatures, state of charge / health,
balancing, cycle counts and alarms — for a single pack or a whole multi-pack
array. It ships a **ready-made dashboard** (the one above) that the add-on
installs for you, and optional, safety-gated controls to change BMS settings
from Home Assistant.

## Three parts

| Part | Folder | What it is |
|---|---|---|
| 1. **Bridge** | [`jkbms2mqtt/`](jkbms2mqtt/README.md) | Home Assistant add-on that reads the packs and publishes them over MQTT |
| 2. **Bluetooth gateway** | [`jk-ble-gateway/`](jk-ble-gateway/README.md) | ESP32-S3 firmware; only if you read the packs over Bluetooth |
| 3. **Dashboard** | [`ha-dashboards/`](ha-dashboards/README.md) | The Battery Bank dashboard; installed by the bridge |

**Building a battery bank?** Start with the [build guide](docs/BUILD_GUIDE.md): which
link to choose, parts, wiring and order of work. How the parts connect:
[architecture](docs/ARCHITECTURE.md).

## What you get

- **Every pack as a Home Assistant device** — all entities auto-discovered, no
  YAML to write.
- **The Battery Bank dashboard**, written and kept in sync by the add-on: Bank,
  Overview, Capacity and one page per pack, with cells, temperatures, settings
  and history. Its cards ship inside the add-on — no HACS cards, no CDN. It
  follows the add-on's pack catalog, so a new pack gets its page without any
  YAML.
- **Bank figures, measured usage and capacity estimate** — the add-on computes
  bank SoC, current and spreads itself, integrates charged / discharged energy
  per pack, and estimates each pack's capacity from natural discharges, stored
  in its own database (included in Home Assistant backups).
- **Safe by default** — every BMS setting is *visible*; you opt in (per tier) to
  make basic or safety-critical settings *editable*.
- **Multi-pack** — up to 15 packs on one RS485 bus, over a TCP gateway or USB-RS485.
- **Bluetooth without wiring to the BMS** — one or more ESP32-S3 gateways with
  the [firmware in this repository](jk-ble-gateway/README.md).

|  |  |
|---|---|
| ![Overview](ha-dashboards/screenshots/Overview_light.png) | ![Pack page](ha-dashboards/screenshots/Pack_03_light.png) |

## Requirements

- **Home Assistant** with an MQTT broker (the *Mosquitto broker* add-on is the
  easy choice).
- For RS485: one or more **JK-BMS** packs with **UART1 protocol set to `001 — JK BMS RS485
  Modbus V1.0`** and unique DIP-switch addresses (`1..15`; `0` is a JK master, for passive listening).
- For RS485: a transparent **RS485-to-Ethernet gateway**, here the
  [Waveshare RS485 TO POE ETH (B)](docs/hardware/rs485-gateway.md), **or** a
  **USB-to-RS485 adapter** between the bus and Home Assistant.
- For Bluetooth instead of RS485: a
  [Waveshare ESP32-S3-ETH with PoE](docs/hardware/ble-gateway.md) per group of up to
  five packs.

See the [add-on manual](jkbms2mqtt/DOCS.md) for wiring diagrams and the full
hardware checklist.

## Get started

### 1. Add the repository to Home Assistant

1. **Settings → Add-ons → Add-on Store → ⋮ → Repositories**.
2. Paste `https://github.com/basmeerman/jkbms2mqtt` and click **Add**.
3. The **jkbms2mqtt** add-on appears in the store — install it.

### 2. Configure and start

In the add-on **Configuration** (options are grouped, each with a description):

- **Connection** — TCP gateway: `protocol: tcp` + `gateway_host` /
  `gateway_port` (gateway in *transparent* mode, not Modbus-TCP). USB:
  `protocol: serial` + `serial_device`. Bluetooth: `protocol: bluetooth` +
  `bluetooth.gateway_id` and `bms_ids` (`topology` is then ignored).
- **BMS bus** — `topology`:
  - `active_polling` (default): the add-on polls the packs itself and can
    write settings. For packs on their own bus, addresses 1..15.
  - `passive_listening`: a JK master pack (address 0) already polls its slaves,
    e.g. for a Victron Cerbo GX. The add-on only listens on the master's RS485-2
    bus and never transmits; settings are read-only. See the
    [manual](jkbms2mqtt/DOCS.md#passive-listening).

  `bms_ids: auto` (default) finds the packs; or list the bus addresses, e.g.
  `1,2,3,4,5,6` or `0,2,3,4,5,6`.
- **Home Assistant** — leave `install_dashboard: true` (default).

**Start** the add-on. Within a poll cycle, **Settings → Devices** lists
`BMS_<address>` for every pack with all their entities — no dashboard YAML
needed for this.

### 3. Show the dashboard (one-time config block)

The add-on has already written `<config>/jkbms2mqtt/battery_bank_compact.yaml`
and installed its cards. Add this to `configuration.yaml` and restart HA:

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

A **Battery Bank** dashboard appears in the sidebar. It follows the packs the
add-on knows: a new pack gets its page by itself, a pack you take out of
`bms_ids` leaves it at the next start, and a pack that stops reporting stays,
marked as not reporting. Refresh the browser to see a change. See the
[manual](jkbms2mqtt/DOCS.md#battery-bank-dashboard) for the rare extra steps.

That's it. To make settings editable, enable `enable_basic_writes` /
`enable_safety_writes` (⚠️ safety thresholds can damage cells — see the
[add-on manual](jkbms2mqtt/DOCS.md#writes)).

## Documentation

**Building and using it**
- [Build guide](docs/BUILD_GUIDE.md) — from bare packs to a working dashboard.
- [Hardware](docs/hardware/README.md) — RS485 gateway, Bluetooth gateway and case,
  JK connector images.
- [Add-on manual](jkbms2mqtt/DOCS.md) — every option, the dashboard, writes,
  troubleshooting. Also in Home Assistant's add-on *Documentation* tab.
- [Bluetooth gateway setup](jk-ble-gateway/GATEWAY_SETUP.md) — flashing, setup,
  several gateways, replacing one.

**Reference**
- [Architecture](docs/ARCHITECTURE.md) — the three parts and their interfaces.
- [Entity reference](jkbms2mqtt/docs/ENTITIES.md) — every entity, its MQTT topic,
  unit and write tier.

**For contributors**
- [Contributing & developer guide](CONTRIBUTING.md) — repository layout, dev setup,
  tests/CI, and the protocol-verification docs.

## License

MIT — see [`LICENSE`](LICENSE); its scope is in [`NOTICE`](NOTICE). The wiring images under
[`docs/hardware/wiring/`](docs/hardware/wiring/README.md) are reused from
[phinix-org/Multiple-JK-BMS-by-Modbus-RS485](https://github.com/phinix-org/Multiple-JK-BMS-by-Modbus-RS485)
under the Apache License 2.0. The printable
[gateway case](docs/hardware/case/LICENSE.md) is an adaptation of a design by pb-tec under
CC BY-NC-SA 4.0 (no commercial use).
