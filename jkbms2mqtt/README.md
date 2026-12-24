# jkbms2mqtt — the bridge

The Home Assistant add-on + Python package: part 1 of three, next to the
[Bluetooth gateway](../jk-ble-gateway/README.md) and the
[dashboard](../ha-dashboards/README.md) ([how they connect](../docs/ARCHITECTURE.md)).
**Setting it up?** Start at the [build guide](../docs/BUILD_GUIDE.md); operating it is covered by the
[add-on manual](DOCS.md). This file is the developer/architecture reference.

A lightweight, fully-tested JK-BMS → MQTT bridge: Python 3.12 + asyncio on
`pymodbus`. Runs as a Home Assistant add-on **or** a standalone Docker
container. One data source per bridge (`connection.protocol`):

- `serial` / `tcp`, active polling: the official **JK BMS RS485 Modbus V1.0 /
  V1.1** protocol, plain Modbus RTU on UART1. Function 0x03 reads the settings
  (`0x1000`), real-time (`0x1200`) and info (`0x1400`) blocks; function 0x10
  writes settings.
- `serial` / `tcp`, passive listening: receive-only decoding of a JK master's own
  bus traffic ([design](docs/design/PASSIVE_LISTENING_DESIGN.md)).
- `bluetooth`: raw BLE frames from ESP32-S3 gateways over MQTT
  ([contract](../jk-ble-gateway/CONTRACT_V2.md)).

## Architecture

Active polling:

```
JK-BMS ─ RS485 ─ TCP gateway ─ TCP ─┐
            (or USB serial)         │
                                    │
                       ┌────────────▼──────────┐
                       │  pymodbus Async client │
                       │  (FramerType.RTU)      │
                       └────────────┬──────────┘
                                    │
                       ┌────────────▼──────────┐
                       │  BmsRunner per slave  │  reads three register
                       │  (0x1200, 0x1278,     │  blocks per cycle
                       │   0x12F0)             │
                       └────────────┬──────────┘
                                    │
                       ┌────────────▼──────────┐
                       │  jk_modbus decoder    │  pure functions on
                       │  → JkRealtime         │  register lists
                       └────────────┬──────────┘
                                    │
                       ┌────────────▼──────────┐
                       │  aiomqtt + HA         │
                       │  Discovery            │
                       └───────────────────────┘
```

With `protocol: bluetooth` the Modbus part is replaced: ESP32-S3 gateways send raw BLE frames over MQTT
([gateway docs](../jk-ble-gateway/README.md)), `ble_ingest.py` validates them, `protocol/jk_ble.py` decodes them, and
`ble_source.py` publishes the same topics and entities. `ble_writes.py` signs setting writes.

`pymodbus` handles framing, CRC, timeout, transaction serialisation, and the
RTU-over-TCP pass-through pattern — so the add-on itself has no `BusArbiter`,
no `FrameScanner`, no hand-rolled CRC. The MQTT topics are documented in
[`docs/ENTITIES.md`](docs/ENTITIES.md#mqtt-topic-naming), the two write tiers in the
[manual](DOCS.md#writes).

## Project layout

```
src/jkbms2mqtt/
├── app.py             # orchestrator: active polling, passive listening or bluetooth
├── bms_runner.py      # per-BMS read/decode/publish loop (active polling)
├── config.py          # pydantic Settings, option groups, load_settings()
├── options_migration.py # one-time 2.5.x flat → grouped options migration
├── packs.py           # remembered pack set + active-mode bus scan
├── passive_listener.py # native-bus frames → MQTT state (passive listening)
├── passive_source.py  # receive-only TCP / serial byte sources
├── ble_*.py           # bluetooth: ingest, source, entities, writes, field docs
├── catalog*.py        # lasting pack catalog + its MQTT topics
├── bank*.py           # bank totals + their entities and MQTT topics
├── energy.py, usage*.py, capacity.py  # measured usage, capacity estimate
├── store.py, highwater.py  # SQLite storage, backup, counter high-water marks
├── ha_ws.py, ha_statistics.py  # Home Assistant API, long-term statistics
├── history_import.py, import_mqtt.py  # import of existing HA history
├── dashboard_bbc.py   # Battery Bank dashboard generator
├── dashboard_sync.py  # regenerates it when the pack catalog changes
├── frontend/          # the dashboard's cards (JavaScript, no build step)
├── frontend_install.py # installs them in <config>/www
├── settings_meta.py   # labels and groups of the settings
├── entity_ids.py      # Home Assistant entity ids from the entity table
├── entities.py        # declarative entity table → MQTT topic suffixes
├── mqtt.py            # HA Discovery payload + state-message builders
├── transport.py       # pymodbus client factory + connect-with-backoff
├── write_executor.py  # /set MQTT command consumer; write tier gating
├── write_ledger.py    # drops settings reads that a write has superseded
└── protocol/
    ├── jk_ble.py      # BLE frame decoder, field table, write commands
    ├── jk_modbus.py   # register-offset decoder for blocks 0x1200, 0x1400
    ├── jk_native.py   # JK master/slave bus framer + frame → register words
    └── jk_settings.py # writable register table + value→words encoder
```

## Development

```bash
cd jkbms2mqtt
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest --cov --cov-branch --cov-fail-under=100   # 100% branch coverage gate
.venv/bin/ruff check src tests scripts
.venv/bin/mypy src
.venv/bin/mutmut run   # scope: [tool.mutmut] in pyproject.toml
```

Property tests use `hypothesis`; mutation testing uses `mutmut`. The full
contributor guide — CI jobs, the dashboard generator/drift checks, and the
protocol-verification docs — is in [`../CONTRIBUTING.md`](../CONTRIBUTING.md).

## Running standalone (without Home Assistant)

```bash
docker run --rm \
  -e JKBMS2MQTT_PROTOCOL=tcp \
  -e JKBMS2MQTT_GATEWAY_HOST=192.168.1.100 \
  -e JKBMS2MQTT_GATEWAY_PORT=502 \
  -e JKBMS2MQTT_BMS_IDS=1,2,3,4,5,6 \
  -e JKBMS2MQTT_MQTT_HOST=mqtt.example.com \
  -e JKBMS2MQTT_MQTT_USER=hass \
  -e JKBMS2MQTT_MQTT_PASSWORD=secret \
  $(docker build -q .)
```

Every option accepts an env override `JKBMS2MQTT_<FIELD>`, where `<FIELD>` is the
upper-case `Settings` field name (mapping: `OPTION_GROUPS` in
[`config.py`](src/jkbms2mqtt/config.py)). `BMS_IDS` is comma-separated.

## Sources & acknowledgements

Independent implementation, cross-checked against — and standing on the work
of — several projects:

- **JIKONG (JK BMS) RS485 Modbus protocol, V1.0 / V1.1** — the protocol this
  add-on speaks. Every register address and encoding is grounded in JIKONG's
  official spec PDFs, mirrored for reference from
  [ciciban/jkbms-PB2A16S20P](https://github.com/ciciban/jkbms-PB2A16S20P) and
  [syssi/esphome-jk-bms](https://github.com/syssi/esphome-jk-bms) (Apache-2.0).
  The PDFs are © JIKONG Electronic Technology Co., Ltd.; see
  [`docs/specifications/README.md`](docs/specifications/README.md).
- **[phinix-org/Multiple-JK-BMS-by-Modbus-RS485](https://github.com/phinix-org/Multiple-JK-BMS-by-Modbus-RS485)**
  (Apache-2.0) — the wiring photos/diagrams under [`docs/hardware/wiring/`](../docs/hardware/wiring/)
  are reused unmodified, and its YAML register definitions were one cross-check
  column in [`docs/FIELD_MATRIX.md`](docs/FIELD_MATRIX.md).
- **"JK-BMS wired management" add-on** by smartphoton
  ([domosimple.eu](https://domosimple.eu/forum/thread-917.html)) — the MQTT
  topic-naming convention follows this widely-used add-on so existing dashboards
  keep working (see [entity reference](docs/ENTITIES.md#mqtt-topic-naming)). No code included.
- **[syssi/esphome-jk-bms](https://github.com/syssi/esphome-jk-bms)**
  (Apache-2.0) — general JK-BMS protocol reference.

Only **facts** (register addresses, encodings, topic names) were drawn from the
references above — no source code was copied. The sole copied artifacts are the
phinix-org wiring images.

## License

MIT — see [`../LICENSE`](../LICENSE). The wiring photos/diagrams under
[`docs/hardware/wiring/`](../docs/hardware/wiring/) are **not** MIT: reused from
[phinix-org/Multiple-JK-BMS-by-Modbus-RS485](https://github.com/phinix-org/Multiple-JK-BMS-by-Modbus-RS485)
(Copyright 2025 Radek) under the **Apache License 2.0**; a copy travels with
them in [`docs/hardware/wiring/LICENSE-Apache-2.0`](../docs/hardware/wiring/LICENSE-Apache-2.0).
