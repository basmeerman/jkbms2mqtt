# Battery Bank Compact — interface contracts

Binding for every work package on `feat/battery-bank-compact`. The spec is `docs/bbc/SPEC_v1.3.md`
(Dutch, normative), the plan `docs/bbc/PLAN.md` (decisions in §6, storage in §8). If a contract
below turns out wrong, stop and report — do not silently diverge; other packages build against it.

General rules (all packages):
- Python: ruff (`jkbms2mqtt/pyproject.toml`), `mypy --strict src`, pytest with **100 % branch
  coverage** (`pytest --cov --cov-branch --cov-fail-under=100` from `jkbms2mqtt/`). Use the repo
  venv `../.venv/bin/…` from `jkbms2mqtt/`; never `uv run` (it creates a stray venv).
- Pure logic in pure modules (no I/O, injectable clocks); I/O glue thin.
- Tests prove behaviour against the spec's acceptance IDs (§13); name the ID in the test docstring.
- Where message processing is involved, replay the real recordings
  (`jkbms2mqtt/tests/passive_replay.py`, fixtures `tests/fixtures/passive/*.jsonl.gz`: bank with
  master at address 0 and slaves 2–6, status + settings frame per pack every ≈ 4.84 s).
- Current sign: **+ = charging, − = discharging** (`JkRealtime.current_a`). SoC is integer %.
- Never show DC power (W/kW) in any UI. A backend-internal V×I is allowed.
- All dashboard/UI text English.

## C1 Pack identity and catalog (`catalog.py`, persisted by `store.py`)

```python
@dataclass(frozen=True)
class Pack:
    pack_id: str            # "p001", "p002", … allocated once, never reused, never derived from address/name
    name: str               # display name, default f"BMS {bus_address}"; user-renamable
    bus_address: int        # current binding's address (0..15)
    bms_name: str           # f"{bms_name_prefix}_{bus_address}" — MQTT/HA naming of the *current*
                            # binding; a changed prefix re-opens open bindings under the new name
                            # at start (same pack_id, reason "prefix")
    role: Literal["master", "slave"]   # master ⇔ bus_address == 0
    expected: bool          # counts in bank totals / denominators
    archived: bool          # removed from the active bank, history kept
    created_utc: datetime
    serial: str | None      # evidence only (active polling); passive never receives it
    sort_key: int           # stable display order: bus address at creation (master first) unless user-set

class Freshness(str, Enum):
    CURRENT = "current"     # data newer than stale_after
    STALE = "stale"         # older than stale_after, younger than not_seen_after
    NOT_SEEN = "not_seen"   # older than max(300 s, 10·T)  (UI label "Not seen for a long time")
    NEVER = "never"
```

- Lifecycle: a pack is created when first *confirmed* (passive: `CONFIRM_FRAMES` good frames;
  active: first good block-A read). Seeding: on first start of 3.0 every address in
  `/data/known_packs.json` and every address in `bms_ids` becomes a pack (order: ascending address).
  A fresh catalog in passive listening holds confirmations for a discovery window of
  `DISCOVERY_WINDOW_CYCLES · 4.84 s` (≈ 9.7 s) and then creates every pack heard, `pack_id`
  ascending with the address, in one structure change (`confirm` returns `None` meanwhile;
  readings of a deferred address are ignored). Packs known before traffic are created at once.
- `pack_id` numbers are never reused: allocation starts above `max(db next_pack_number, highest
  number in /config/bbc_highwater.json + 1)`; every allocation is written to that file (C2).
- Expected: with an explicit `bms_ids` (`restrict_expected`; active polling, and since 3.2 passive
  listening too), a pack whose open binding's address is not listed is `expected = false`,
  `archived = false` (history kept, not in bank totals, its usage sensors not announced again, not
  on the dashboard — C6 shows expected, non-archived packs only, PLAN §10.5); `auto`: unchanged.
- The catalog **never forgets**. `FORGET_AFTER_S` keeps affecting only the transport set (which
  packs get discovery republished), never catalog membership.
- Actions (B4): `archive(pack_id)`, `unarchive(pack_id)`, `rename(pack_id, name)`,
  `register_replacement(bus_address)` (closes the binding, archives the old pack, creates a new
  pack_id on the same address), `migrate(pack_id, new_address)` (same pack_id, new binding).
- If active polling reads a serial that differs from the stored one on the same binding:
  `identity_conflict` → stop integrating energy for that binding, log a warning, expose it in the
  manifest; never merge automatically.
- Nominal reference (B1): `nominal_ah` = BMS `nominal_capacity_ah` (latest received),
  `nominal_v` = `cell_count × 3.2` (LFP), `nominal_kwh = nominal_ah × nominal_v / 1000`,
  `nominal_source = "bms"`. Missing → `None` (never silently equal weighting).

### Freshness / cycle time T
- `T` per pack: passive = median of the last 20 status-frame intervals (seed 4.84 s until 5
  intervals exist); active = median observed interval between *consecutive* successful block-A
  reads (`Catalog.read_failed` drops an interval that spans a failed read, so failing reads never
  inflate T, stale or the 3·T gap limit).
- `stale_after = settings.stale_after_s` (default 15). `not_seen_after = max(300, 10·T)`.
- Energy integration gap limit = `3·T` (used by `energy.py`).
- Active polling now publishes pack availability from freshness (B2): `online` while CURRENT,
  `offline` otherwise — same topic as passive (`mqtt.pack_availability_topic`).

### Manifest (MQTT, retained)
Topic `jkbms2mqtt/catalog`, retained, published on change and at start. Exposed in HA as
`sensor.jkbms2mqtt_catalog` on the bridge device (state = number of expected packs, attributes =
the JSON via `json_attributes_topic`). JSON:

```json
{"schema_version": 1, "generated_utc": "2026-12-01T12:00:00Z", "topology": "passive_listening",
 "stale_after_s": 15,
 "packs": [{"pack_id": "p001", "name": "BMS 0", "bus_address": 0, "bms_name": "BMS_0",
            "role": "master", "expected": true, "archived": false, "freshness": "current",
            "last_seen_utc": "…", "cycle_s": 4.84, "cell_count": 16,
            "nominal": {"capacity_ah": 314.0, "voltage_v": 51.2, "energy_kwh": 16.077, "source": "bms"},
            "serial": null, "identity_conflict": false}]}
```

### Commands
- HA buttons on the bridge device per pack: `Archive <name>` / `Unarchive <name>`.
- JSON command topic `jkbms2mqtt/catalog/set` accepting
  `{"action": "rename"|"archive"|"unarchive"|"register_replacement"|"migrate", …}`. Invalid → logged
  and ignored. Allowed in both topologies (it never touches the BMS bus).

## C2 Storage (`store.py`)
- SQLite via stdlib `sqlite3`, file `/data/bbc.sqlite3`, WAL, `PRAGMA user_version` = schema
  version, migrations in code, each in one transaction, pre-migration copy
  `/data/bbc.pre-v<N>.sqlite3`.
- Single writer task; callers use `asyncio.to_thread` or a queue. Reads may use a second connection.
- Schema v1 contains all tables of PLAN §3 (packs, bindings, config_segments, counters,
  minute_agg, day_agg, month_agg, runs, imports, meta), so phases 2–3 need no migration.
- Every reader and writer uses `Store` methods, never raw SQL. Keys: `minute_utc` ISO UTC
  (`+00:00`), `day` `YYYY-MM-DD` (`day_key`), `month` `YYYY-MM` (`month_key`), both in the HA time
  zone; `config_segments.pack_ids` a JSON list. Minute/day/month rows are only ever *added to*
  (`save_usage`, `add_aggregates`), by the live writer and the history import alike; an import
  writes only days without a row, before the pack's monitoring start, and never `counters`.
  `runs.energy_kwh` = net discharged kWh, `charge_ah` = Ah charged within the run, `details` =
  the run result JSON (`usage.run_row`); `run_id` is assigned by the store.
- Backup (PLAN §8): `python -m jkbms2mqtt.store snapshot` → online-backup-API copy to
  `/data/bbc.snapshot.sqlite3` (run by `backup_pre`); `backup_exclude` the live db, `-wal`, `-shm`.
  Daily snapshot also to `/config/bbc.snapshot.sqlite3` (add-on's `addon_config`, mapped
  `addon_config:rw`). Start-up restore order: live db → `/data` snapshot → `/config` snapshot →
  empty. A restore inserts a gap marker so integration never bridges it.
- High-water marks outside the restorable db (`highwater.py`): `/config/bbc_highwater.json`
  (atomic temp file + `os.replace`) holds per pack the highest *published* lifetime counters
  (kWh/Ah, with checkpoint and monitoring start), the bank kWh counters and `max_pack_number`;
  each MQTT session also reads the retained counter states back (`jkbms2mqtt/pack/+/+`,
  `jkbms2mqtt/bank/+`). At start (and after that read-back) restored counters of catalog packs
  that fall short by more than the published resolution are raised to the mark, written, and the
  shortfall stored as a gap with reason `restore_shortfall`; a payload is never below its mark.
  Stored usage that cannot be read: no lifetime counters are published at all.

## C3 Bank aggregation (`bank.py`, pure)

```python
@dataclass(frozen=True)
class PackSnapshot:
    pack_id: str; name: str; expected: bool; freshness: Freshness
    soc_pct: float | None; current_a: float | None; voltage_v: float | None
    cell_delta_mv: float | None; max_probe_temp_c: float | None   # external probes only, not MOSFET
    nominal_kwh: float | None
    charge_on: bool | None; discharge_on: bool | None; balance_on: bool | None
    alarm_active: bool | None
```

`aggregate(packs, *, bus_voltage_v=None, idle_threshold_a=0.5) -> BankSummary` per spec §9.
Only CURRENT, expected packs contribute; a complete total requires all expected packs → otherwise
the total is `None` and a subtotal with `n_contributing / n_expected` is given. Fields: `soc_pct`
(nominal-energy weighted), `current_a` (sum), `voltage_v` + `voltage_source` ("bus_sensor" |
"median_of_packs"), `soc_spread_pp`, `max_cell_delta_mv` + `pack_id`, `max_temp_c` + `pack_id`,
`nominal_kwh`, `packs_current`, `packs_expected`, `alarm_packs` (None if any expected pack's alarm
is unknown), `direction` ("charging" | "discharging" | "idle" | "mixed").

HA entities on the bridge device (object ids, entity ids `sensor.jkbms2mqtt_bank_<x>`):
`bank_state_of_charge` (%), `bank_current` (A), `bank_voltage` (V, attribute `source`),
`bank_soc_spread` (pp), `bank_max_cell_delta` (mV, attr `pack_id`,`pack_name`),
`bank_max_temperature` (°C, attr pack), `bank_nominal_energy` (kWh), `bank_packs_current`
(count, attr `expected`), `bank_alarm_packs` (count), `bank_direction` (enum). Unknown → payload
`None`. Subtotals as attributes (`subtotal`, `subtotal_packs`). Published at most once per 5 s,
not retained. Legacy HA template package stayed (deprecated) in 3.0-3.1; no longer written since 3.2.

## C4 Settings metadata (`settings_meta.py`, pure data)

```python
@dataclass(frozen=True)
class SettingMeta:
    source_key: str          # == entities.WritableEntity.object_id
    group: Literal["Basic switches", "Basic settings", "Safety thresholds", "Additional BMS switches"]
    label: str               # English main label (spec §6 table)
    bms_label: str | None    # e.g. "Cell OVPR"; None ⇒ UI shows "BMS label not verified"
    bms_label_source: str | None    # citation, e.g. "OnVOLT JK Inverter BMS manual p.6"
    bms_label_profile: str | None   # "jk_pb_app_onvolt_2025_06"
    unit: str | None
SETTINGS_META: Final[tuple[SettingMeta, ...]]   # spec §6 order, 37 entries
DIAGNOSTICS_META: Final[tuple[DiagnosticMeta, ...]]  # 12 + extra fields (PLAN §2 A6)
```
Test: every `WRITABLE_ENTITIES` + `PACKED_BIT_ENTITIES` object id has exactly one entry and vice
versa; protection/recovery pairs have distinct labels.

## C5 Frontend (`jkbms2mqtt/src/jkbms2mqtt/frontend/`)
- Plain ES modules, custom elements with shadow DOM, no framework, no build step, no network.
  Entry `battery-bank-compact.js` registers: `bbc-bank-card`, `bbc-overview-card` (wraps pack
  cards), `bbc-pack-card`, `bbc-capacity-card`, `bbc-legend-card`, `bbc-setting-row`,
  `bbc-history-card`.
- Node tooling: `package.json` + `package-lock.json` in `jkbms2mqtt/` next to `pyproject.toml`
  (dev-only; the add-on image never needs Node), tests in `jkbms2mqtt/tests/frontend/*.test.mjs`,
  run with `node --test` + happy-dom (exact pinned version). New CI job `frontend`.
- Card config (emitted by the generator, YAML):

```yaml
type: custom:bbc-pack-card
pack:
  pack_id: p001
  name: BMS 0
  role: master
  bus_address: 0
  route: /battery-bank-compact/pack-p001
  cell_count: 16
  stale_after_s: 15             # the backend's effective per-pack limits (catalog manifest)
  not_seen_after_s: 300         # "current" = entities available (backend decides) and age <= not_seen_after_s (backstop)
  entities:
    availability: null          # pack availability is read from the entity states themselves
    soc: sensor.bms_0_state_of_charge
    voltage: sensor.bms_0_total_voltage
    current: sensor.bms_0_total_current
    balance_current: sensor.bms_0_balance_current
    cell_delta: sensor.bms_0_cell_delta
    cycles: sensor.bms_0_cycle_count
    remaining_ah: sensor.bms_0_remaining_capacity
    nominal_ah: sensor.bms_0_nominal_capacity
    last_seen: sensor.bms_0_last_seen
    charge: binary_sensor.bms_0_switch_charge          # MOSFET state
    discharge: binary_sensor.bms_0_switch_discharge
    balance: binary_sensor.bms_0_balance_switch        # the *setting*, not balancing state
    balancing: binary_sensor.bms_0_switch_balance      # live activity
    alarm: binary_sensor.bms_0_alarm                   # whatever the generator resolves
    alarms_text: sensor.bms_0_alarms
    mos_temp: sensor.bms_0_mos_temp
    probes: [sensor.bms_0_temp_1, sensor.bms_0_temp_2]
    cells: [sensor.bms_0_cell_1_voltage, …]
    wire_resistance: [sensor.bms_0_cell_1_resistance, …]
navigate: true                  # false on the pack's own detail page
```
  (Entity ids above are illustrative; the generator resolves real ids with `dashboard.ent()` etc.
  and `check_entities.py` verifies them.)
- Values: `unknown`/`unavailable`/missing → "—" with state text, never 0, never OFF, never
  "healthy". A binary that is unknown renders `UNKNOWN`.
- Navigation: real `<a href="/battery-bank-compact/pack-p001">`; click handler does
  `history.pushState(null, "", href)` + `window.dispatchEvent(new CustomEvent("location-changed"))`.
- Theme: `--bbc-*` tokens on `:host` mapped to HA variables (spec §7 table), dark detection from
  `hass.themes.darkMode`, never `prefers-color-scheme`.
- Re-render only when one of the card's own entity state objects changed.
- `bbc-setting-row` config: `{type: custom:bbc-setting-row, source_key, label, bms_label,
  bms_label_source, readonly_entity, control_entity, tier: basic|safety, unit}` plus global
  `mode_entity: sensor.jkbms2mqtt_mode`, tier entities `binary_sensor.jkbms2mqtt_basic_writes` /
  `…_safety_writes` (generator resolves real ids). Editable only if mode == active_polling AND
  tier == on AND control entity available AND pack fresh; otherwise read-only value + reason
  (`Passive listening — read-only`, `Basic writes off`, `Write permission unknown`,
  `Pack not current`). Writes only via `hass.callService("number", "set_value", …)` /
  `switch.turn_on|turn_off` on the existing control entity.

## C6 Dashboard (`dashboard_bbc.py`)
- File `/homeassistant/jkbms2mqtt/battery_bank_compact.yaml`, YAML-mode dashboard, title
  "Battery Bank" (3.1; was "Battery Bank Compact"), url path `battery-bank-compact`. Views in order: `bank`, `overview`,
  `capacity`, then `pack-<pack_id>` for every non-archived, expected pack in catalog order (3.2:
  a pack configured out of an explicit `bms_ids` is left out; PLAN §10.5). No subviews.
- Only `custom:bbc-*` custom cards; everything else native (`history-graph` ≤ 8 entities,
  `entities`, `markdown`, `vertical-stack`, `grid`). Never a mushroom/stack-in/entity-progress card.
- Regenerated on catalog change. Written atomically; previous file kept as `.prev`.
- 3.2: the only dashboard `install_dashboard` writes. The pre-3.2 `dashboard.yaml` and
  `packages/jkbms_aggregates.yaml` are never written, changed or deleted (PLAN §10.1-2).

## C7 Energy and capacity (phase 2/3, pure modules)
- `energy.py`: `Sample(t_utc, t_mono, voltage_v, current_a, soc_pct, source_seq)`;
  integrator splits at sign change (zero crossing interpolated), trapezoid on V·I and I, rejects
  non-increasing time, gap > 3·T or restart/source switch = gap (no extrapolation). Outputs
  charged/discharged Ah and kWh, covered_s, gap_s. Minute buckets in UTC; day/month buckets in the
  HA time zone (DST-aware, 23/25 h days).
- `capacity.py`: profile `soc_dc_estimate_v1` (frozen dataclass with every tolerance), per spec
  §10 steps 1–8. Run results accepted/rejected with reason. Median of ≤ 3 latest accepted of the
  same profile; status `Estimated` / `Provisional · n/3` / `No valid run yet`.

## C8 Usage and capacity publication (backend → frontend)

Per pack *identity* (not per bus address; spec §8): HA device identifiers
`jkbms2mqtt_pack_<pack_id>`, device name = the pack's display name (`via_device` the bridge);
per object id `<x>`: unique id `jkbms2mqtt_<pack_id>_<x>`, state topic
`jkbms2mqtt/pack/<pack_id>/<x>`, entity id `sensor.jkbms2mqtt_<pack_id>_<x>` sent as discovery
`default_entity_id` (HA ≥ 2025.10: `mqtt/entity.py` `_init_entity_registry`; the registry keeps
the id afterwards, so a rename never changes it). Published for expected and archived packs.
Each session clears the address-keyed copies of 3.0 dev builds (`<prefix>/sensor/<bms_name>_device_<x>/config`,
retained `<bms_name>/<x>`) for every binding, closed ones included.

| object id | unit / class | retained | cadence | state |
|---|---|---|---|---|
| `charged_energy` | kWh, `energy`, `total_increasing` | yes | ≤ 1/min | lifetime recorded DC kWh in |
| `discharged_energy` | kWh, `energy`, `total_increasing` | yes | ≤ 1/min | lifetime recorded DC kWh out |
| `charged_capacity` | Ah, `total_increasing` | yes | ≤ 1/min | lifetime Ah in |
| `discharged_capacity` | Ah, `total_increasing` | yes | ≤ 1/min | lifetime Ah out |
| `usage_24h` | kWh (discharged, last 24 h to the last complete minute) | no | ≤ 1/min | attributes below |
| `capacity_estimate` | kWh, no state_class | yes | on change | median estimate or `None` |

`usage_24h` attributes: `charged_kwh`, `discharged_kwh`, `charged_ah`, `discharged_ah`, `coverage` (0..1),
`gap_s`, `window_start_utc`, `window_end_utc`. The window is the last 24 h to the last complete
minute, starting no earlier than the pack's monitoring start: `window_start_utc` =
`max(end − 24 h, monitoring start)` (bank: the earliest of its expected packs), and `coverage` is
recorded / expected seconds over that monitored part (spec §5 "Data coverage", §9 per expected
pack-time interval).

`capacity_estimate` attributes (JSON, bounded < 12 kB; Recorder exclusion is the user's opt-in, see
DOCS "Recorder (optional)" — no package sets recorder options):
```json
{"profile": "soc_dc_estimate_v1", "status": "Provisional · 1/3", "accepted_runs": 1, "max_runs": 3,
 "result_range_kwh": [15.6, 15.8], "last_result_utc": "…", "nominal_kwh": 16.077, "nominal_ah": 314,
 "nominal_source": "bms", "pct_of_nominal": 98.0,
 "monitoring_since_utc": "…", "first_valid": {"kwh": 16.0, "utc": "…"},
 "lifetime_change_pct": -1.2, "lifetime_change_provisional": true,
 "lifetime_accepted_runs": 3, "efc_since_monitoring": 8.6,
 "segment": {"id": 1, "start_utc": "…", "profile": "soc_dc_estimate_v1"},
 "runs": [{"start_utc": "…", "end_utc": "…", "soc_start": 97, "soc_end": 14, "net_kwh": 12.9,
           "est_full_kwh": 15.7, "accepted": true, "reason": null, "temp_min_c": 11.0,
           "temp_max_c": 14.0, "current_mean_a": -32.1, "coverage": 1.0, "profile": "…",
           "segment": 1}],
 "runs_truncated": false,
 "annual": [{"year": 2026, "segment": 1, "first_kwh": 16.0, "last_kwh": 15.8, "change_pct": -1.25,
             "results": 4, "first_utc": "…", "last_utc": "…", "label": null}]}
```
`runs` = latest 50 (accepted + rejected), newest first; `runs_truncated` true when more exist.
The estimate's runs: accepted runs of the current profile within the pack's comparable period;
imported runs (`segment` null) count when their profile is the current one and the comparable
period reaches back to the pack's first segment (`capacity` docstring "Imported runs").
Configuration segments: catalog changes within `SEGMENT_COALESCE_S` (30 s) open one segment,
started at the first change.

Bank, on the bridge device (`sensor.jkbms2mqtt_bank_capacity_estimate`, `sensor.jkbms2mqtt_bank_usage_24h`,
`sensor.jkbms2mqtt_bank_charged_energy`, `sensor.jkbms2mqtt_bank_discharged_energy`): same shapes;
`bank_capacity_estimate` attributes add `status` (`Estimated` | `Provisional` | `Incomplete`),
`availability` (`"5/6"`), `subtotal_kwh`, `subtotal_nominal_kwh`, `subtotal_label`, `result_date_range`,
`trend` (≤ 200 points `{utc, kwh, segment}`), `segments` (list with start/end/members/nominal/profile),
and the same lifetime fields. Bank lifetime energy = sum over expected packs per interval, including
later-archived packs.

Long periods (30 d / 90 d / 1 y / lifetime usage): **hourly** HA external statistics (`has_sum`,
cumulative `sum`, `ha_statistics.py`), derived from `minute_agg` and sent ≈ 3 min after each UTC
hour by one export task per process (needs `SUPERVISOR_TOKEN`): per pack
`jkbms2mqtt:<pack_id>_charged_energy` / `_discharged_energy` (kWh) and `_charged_capacity` /
`_discharged_capacity` (Ah), bank `jkbms2mqtt:bank_charged_energy` / `_discharged_energy` (kWh, packs
of the hour's configuration segment). An hour without data keeps the sum; while the export keeps up
(minute rows are kept 48 h) a pack's sums track its `counters`. The card reads them with `recorder/statistics_during_period` (`period: "day"|"month"`,
`types: ["change"]`). Imported history (`history_import.py`) goes to the store's day/month rows only,
not to these statistics.

History import (bridge device): `sensor.jkbms2mqtt_history_import` (state + report attributes,
retained `jkbms2mqtt/import/report`), `button.jkbms2mqtt_history_import_dry_run` /
`_confirm`; commands on `jkbms2mqtt/import/set`, both topologies. Not on the dashboard.
