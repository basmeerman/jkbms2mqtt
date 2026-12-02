# Battery Bank dashboard: sample and CI guard

The add-on's dashboard is **Battery Bank** (Bank, Overview, Capacity and one
page per pack). The add-on writes it to
`<config>/jkbms2mqtt/battery_bank_compact.yaml` when `install_dashboard` is on,
and rewrites it whenever the pack catalog changes. Setup and behaviour are in
the [add-on manual](../jkbms2mqtt/DOCS.md#battery-bank-dashboard); the design is
in [`docs/bbc/`](../docs/bbc/).

The generator is `jkbms2mqtt.dashboard_bbc` (in the add-on package). This folder
only holds:

- `generate.py` — renders the dashboard for a fixed set of bus addresses
  (packs `p001…` in address order) into `out/battery_bank_compact.yaml`, the
  committed sample:

  ```sh
  python dashboards/generate.py --bms-ids 1,2,3,4,5,6 --cells 16
  python dashboards/generate.py --bms-ids 0,2,3 --cells 0=16,2=8,3=24
  ```

- `check_entities.py` — reconciles every entity id in the generated dashboard
  with the bridge's entity table (`jkbms2mqtt.entities`), per pack page, and
  fails on any drift.

Up to 3.1 the add-on also generated an older *JK-BMS* dashboard
(`dashboard.yaml`, Mushroom cards) and a bank template package
(`packages/jkbms_aggregates.yaml`). Both were removed in 3.2; see
[MIGRATION.md](../MIGRATION.md) "3.1 → 3.2".

## Entity ids

Home Assistant builds each id from the device name plus the entity name, so
`BMS_1` + "Total voltage" gives `sensor.bms_1_total_voltage`.
`jkbms2mqtt.entity_ids` derives the same ids from the bridge's entity table, so
both always agree. Installs from before 2.2.0 keep the ids they registered back
then; run `scripts/rename_entities.py` once (see
[MIGRATION.md](../MIGRATION.md#entity-ids)).

## CI drift guard

The `dashboards` CI job (`.github/workflows/ci.yml`) runs on every push/PR:

1. **Lint** `generate.py` + `check_entities.py` with the repo's ruff config.
2. **Sync** — regenerates the sample and fails if the committed `out/`
   differs (the generator changed but the sample was not regenerated).
3. **Entity drift** — `check_entities.py`.

Run it locally:

```sh
python dashboards/generate.py --bms-ids 1,2,3,4,5,6 --cells 16  # then check it's unchanged
python dashboards/check_entities.py
```

It catches *set* drift (added/removed/renamed entities), not a description
change that only alters an entity id slug.
