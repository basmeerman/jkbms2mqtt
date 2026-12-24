# Battery Bank dashboard

Part 3 of three, next to the [bridge](../jkbms2mqtt/README.md) and the
[Bluetooth gateway](../jk-ble-gateway/README.md)
([how they connect](../docs/ARCHITECTURE.md)).

A ready-made Home Assistant dashboard for the whole bank: Bank, Overview, Capacity
and one page per pack. The bridge installs it and updates it when packs change. No
HACS cards, nothing downloaded.

![Bank page](screenshots/Bank_light.png)

| | |
|---|---|
| ![Overview](screenshots/Overview_light.png) | ![Pack page](screenshots/Pack_03_light.png) |
| ![Capacity](screenshots/Capacity_light.png) | ![Settings](screenshots/Settings_light.png) |

## Install

Keep the add-on option `install_dashboard` on (default). Add this once to
`configuration.yaml` and restart Home Assistant:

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

Which packs it shows, the rare extra steps and rollback are in the
[manual](../jkbms2mqtt/DOCS.md#battery-bank-dashboard).

## Architecture

```text
pack catalog ─▶ dashboard_bbc.py ─▶ <config>/jkbms2mqtt/battery_bank_compact.yaml ─┐
(bridge)        (generator)                                                       ├─▶ browser
frontend/*.js ─▶ frontend_install.py ─▶ <config>/www/jkbms2mqtt/bbc-…/ ────────────┘
(cards)
```

The code lives in the bridge package, because the add-on image is built from
`jkbms2mqtt/` alone:

| What | Where |
|---|---|
| Generator | [`dashboard_bbc.py`](../jkbms2mqtt/src/jkbms2mqtt/dashboard_bbc.py) |
| Update when packs change | [`dashboard_sync.py`](../jkbms2mqtt/src/jkbms2mqtt/dashboard_sync.py) |
| Cards | [`frontend/`](../jkbms2mqtt/src/jkbms2mqtt/frontend/) |
| Entity ids | [`entity_ids.py`](../jkbms2mqtt/src/jkbms2mqtt/entity_ids.py) |

This folder holds:

| What | Purpose |
|---|---|
| [`out/`](out/) | Generated samples: RS485 and Bluetooth |
| [`generate.py`](generate.py) | Writes the samples |
| [`check_entities.py`](check_entities.py) | Fails when the dashboard and the bridge's entities differ |
| [`CONTRACTS.md`](CONTRACTS.md) | Current contracts between bridge and dashboard |
| [`design/`](design/) | Original specification and plan (historical) |

## For contributors

From the repository root, with the bridge package installed:

```sh
python ha-dashboards/generate.py --bms-ids 1,2,3,4,5,6 --cells 16
python ha-dashboards/generate.py --bms-ids 0,2,3,4,5,6 --cells 16 --protocol bluetooth
python ha-dashboards/check_entities.py
```

The `dashboards` CI job runs these, and fails when the committed samples differ from
the generator's output or an entity was added, removed or renamed on one side only.
It does not catch a changed description that only alters an entity id slug.
