# Contributing & developer guide

The single entry point for working *on* jkbms2mqtt. Using it instead? See the
[repository README](README.md) and the [add-on manual](jkbms2mqtt/DOCS.md).

## Repository layout

```
.
├── README.md            # front door (users)
├── CONTRIBUTING.md      # this file
├── SECURITY.md          # reporting, and what to redact from captures
├── repository.yaml      # Home Assistant add-on repository manifest
├── docs/                # for the builder: build guide, architecture, hardware
│   └── hardware/        # RS485 gateway, Bluetooth gateway + case, JK wiring images
├── jkbms2mqtt/          # 1. bridge: the add-on + the Python package
│   ├── config.yaml      # add-on options schema (HA Supervisor)
│   ├── Dockerfile       # supervisor builds this image locally
│   ├── build.yaml       # per-arch base images
│   ├── run.sh           # container entrypoint
│   ├── DOCS.md          # add-on manual (shown in the HA UI)
│   ├── README.md        # bridge internals
│   ├── pyproject.toml   # Python package + tool config
│   ├── src/jkbms2mqtt/  # source, including the dashboard generator and its cards
│   ├── tests/           # unit + property + integration; 100% branch coverage
│   ├── scripts/         # dev/verification helpers + hardware captures
│   └── docs/            # entity reference, protocol verification, design/
├── jk-ble-gateway/      # 2. Bluetooth gateway: ESP32-S3 firmware, setup, contract, design/
└── ha-dashboards/       # 3. dashboard: guide, samples, CI entity-drift guard, design/
```

The dashboard's generator and cards live in the bridge package because the
add-on image is built from `jkbms2mqtt/` alone and installs them.

The supervisor builds the add-on locally from `jkbms2mqtt/Dockerfile` — no
pre-built images are published.

## Development setup

```bash
cd jkbms2mqtt
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Quality gates (see `.github/workflows/`):

```bash
.venv/bin/pytest --cov --cov-branch --cov-fail-under=100   # 100% branch coverage
.venv/bin/ruff check src tests scripts
.venv/bin/mypy src
.venv/bin/mutmut run        # nightly in CI (mutate.yml), not per PR
```

Bluetooth gateway: `sh ../jk-ble-gateway/components/jk_ble_gateway/tests/run_tests.sh` (C++ and
Node host tests; no hardware). Build the firmware with ESPHome 2026.11.x, see
[`GATEWAY_SETUP.md`](jk-ble-gateway/GATEWAY_SETUP.md).

CI jobs: **lint** (ruff + mypy), **test** (pytest + 100% coverage),
**frontend** (dashboard cards), **esp-gateway** (gateway host tests),
**dashboards** (lint the generator, assert the committed sample is in sync, and
the entity-drift check), and
**docker-build** (validates the supervisor's local-build path).

## Architecture

[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) shows how the three parts connect.
See [`jkbms2mqtt/README.md`](jkbms2mqtt/README.md) for the data-flow diagram,
the `pymodbus` transport model, and the source-tree map.

## Dashboards

The Battery Bank dashboard is generated, not hand-maintained. The generator
lives in the package (`src/jkbms2mqtt/dashboard_bbc.py`, entity ids from
`entity_ids.py`); the add-on regenerates it from the pack catalog
(`dashboard_sync.py`), and `ha-dashboards/generate.py` writes the committed sample.

- [`ha-dashboards/README.md`](ha-dashboards/README.md) — sample, CI guard, entity ids.
- [`ha-dashboards/CONTRACTS.md`](ha-dashboards/CONTRACTS.md) — current contracts;
  [`ha-dashboards/design/`](ha-dashboards/design/) — historical spec and plan.
- `ha-dashboards/check_entities.py` — reconciles the dashboard's entity references
  against the bridge's entity table, per pack page, so any
  added/removed/renamed entity fails the build.

Entity ids are derived, not written down: Home Assistant slugifies the device
name plus each entity's `name`, so renaming an entity in `entities.py` /
`jk_settings.py` changes its entity id. That breaks existing installs, because
Home Assistant never renames a registered entity; `scripts/rename_entities.py`
renames them there.

## Protocol & verification

Every register offset and encoding is grounded in primary sources and audited:

- [`jkbms2mqtt/docs/ENTITIES.md`](jkbms2mqtt/docs/ENTITIES.md) — the full
  published-entity reference.
- [`jkbms2mqtt/docs/specifications/`](jkbms2mqtt/docs/specifications/) — JIKONG's
  RS485 Modbus V1.0 / V1.1 + CAN PDFs (primary sources).
- [`jkbms2mqtt/docs/FIELD_AUDIT.md`](jkbms2mqtt/docs/FIELD_AUDIT.md) — spec vs
  implementation vs hardware, field by field.
- [`jkbms2mqtt/docs/FIELD_MATRIX.md`](jkbms2mqtt/docs/FIELD_MATRIX.md) — spec vs
  other implementations, by register address.
- [`jkbms2mqtt/docs/VERIFICATION_RUNBOOK.md`](jkbms2mqtt/docs/VERIFICATION_RUNBOOK.md)
  — the full-block sweep + BLE cross-check procedure.
- [`jkbms2mqtt/docs/HW_TESTBENCH.md`](jkbms2mqtt/docs/HW_TESTBENCH.md) — write
  test on a real pack.
- [`jkbms2mqtt/docs/PASSIVE_CAPTURE.md`](jkbms2mqtt/docs/PASSIVE_CAPTURE.md) and
  [`PASSIVE_LISTENING_DESIGN.md`](jkbms2mqtt/docs/design/PASSIVE_LISTENING_DESIGN.md) —
  recording a JK master bus; design of passive listening.
- [`jk-ble-gateway/BLE_FIELD_MATRIX.md`](jk-ble-gateway/BLE_FIELD_MATRIX.md)
  — every BLE field and its source (generated).
- `jkbms2mqtt/scripts/` — `dump_registers.py`, `dump_full_sweep.py`,
  `build_field_matrix.py`, and the real-hardware captures under
  `scripts/captures/` used as test fixtures.

## Sources & licensing

Facts only (register addresses, encodings, topic names) were drawn from the
reference projects credited in [`jkbms2mqtt/README.md`](jkbms2mqtt/README.md);
no source code was copied. Code is MIT ([`LICENSE`](LICENSE)); the phinix-org
wiring images under `docs/hardware/wiring/` are Apache-2.0 and the case
models under `docs/hardware/case/` are CC BY-NC-SA 4.0.
