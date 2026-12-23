# Contributing & developer guide

The single entry point for working *on* jkbms2mqtt. Using it instead? See the
[repository README](README.md) and the [add-on manual](jkbms2mqtt/DOCS.md).

## Repository layout

```
.
├── README.md            # front door (users)
├── CONTRIBUTING.md      # this file
├── SECURITY.md          # reporting, and what to redact from captures
├── MIGRATION.md         # per-version upgrade notes, topic naming, write tiers
├── repository.yaml      # Home Assistant add-on repository manifest
├── docs/bbc/            # Battery Bank dashboard: spec, plan, contracts, screenshots
├── dashboards/          # Battery Bank sample output + CI entity-drift guard
└── jkbms2mqtt/          # the add-on + the Python package
    ├── config.yaml      # add-on options schema (HA Supervisor)
    ├── Dockerfile       # supervisor builds this image locally
    ├── build.yaml       # per-arch base images
    ├── run.sh           # container entrypoint
    ├── DOCS.md          # add-on manual (shown in the HA UI)
    ├── README.md        # add-on internals / architecture
    ├── pyproject.toml   # Python package + tool config
    ├── src/jkbms2mqtt/  # source
    ├── tests/           # unit + property + integration; 100% branch coverage
    ├── esphome/         # ESP32-S3 Bluetooth gateway firmware + its docs
    ├── scripts/         # dev/verification helpers + hardware captures
    └── docs/            # entity reference + protocol-verification docs
```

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

Bluetooth gateway: `esphome/components/jk_ble_gateway/tests/run_tests.sh` (C++ and
Node host tests; no hardware). Build the firmware with ESPHome 2026.11.x, see
[`GATEWAY_SETUP.md`](jkbms2mqtt/esphome/GATEWAY_SETUP.md).

CI jobs: **lint** (ruff + mypy), **test** (pytest + 100% coverage),
**frontend** (dashboard cards), **esp-gateway** (gateway host tests),
**dashboards** (lint the generator, assert the committed sample is in sync, and
the entity-drift check), and
**docker-build** (validates the supervisor's local-build path).

## Architecture

See [`jkbms2mqtt/README.md`](jkbms2mqtt/README.md) for the data-flow diagram,
the `pymodbus` transport model, and the source-tree map.

## Dashboards

The Battery Bank dashboard is generated, not hand-maintained. The generator
lives in the package (`src/jkbms2mqtt/dashboard_bbc.py`, entity ids from
`entity_ids.py`); the add-on regenerates it from the pack catalog
(`dashboard_sync.py`), and `dashboards/generate.py` writes the committed sample.

- [`dashboards/README.md`](dashboards/README.md) — sample, CI guard, entity ids.
- [`docs/bbc/`](docs/bbc/) — design record. `CONTRACTS.md` is current; the spec and
  plan are historical.
- `dashboards/check_entities.py` — reconciles the dashboard's entity references
  against the bridge's entity table, per pack page, so any
  added/removed/renamed entity fails the build.

Entity ids are derived, not written down: Home Assistant slugifies the device
name plus each entity's `name`, so renaming an entity in `entities.py` /
`jk_settings.py` changes its entity id. That is a breaking change for existing
installs — pair it with a note in `MIGRATION.md`, since only
`scripts/rename_entities.py` can migrate them.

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
  [`PASSIVE_LISTENING_DESIGN.md`](jkbms2mqtt/docs/PASSIVE_LISTENING_DESIGN.md) —
  recording a JK master bus; design of passive listening.
- [`jkbms2mqtt/esphome/BLE_FIELD_MATRIX.md`](jkbms2mqtt/esphome/BLE_FIELD_MATRIX.md)
  — every BLE field and its source (generated).
- `jkbms2mqtt/scripts/` — `dump_registers.py`, `dump_full_sweep.py`,
  `build_field_matrix.py`, and the real-hardware captures under
  `scripts/captures/` used as test fixtures.

## Sources & licensing

Facts only (register addresses, encodings, topic names) were drawn from the
reference projects credited in [`jkbms2mqtt/README.md`](jkbms2mqtt/README.md);
no source code was copied. Code is MIT ([`LICENSE`](LICENSE)); the phinix-org
wiring images under `jkbms2mqtt/docs/wiring/` are Apache-2.0.
