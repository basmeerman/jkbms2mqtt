"""Declarative entity table — single source of truth for every MQTT entity.

Consumed by:

- ``mqtt.py`` for HA Discovery payload generation
- ``mqtt.py`` for state publishing
- Tests for invariant checks

Each ``ReadOnlyEntity`` maps a JkRealtime / JkStaticInfo attribute to a topic
suffix appended to ``<bms_name>/``. Each ``WritableEntity`` references a
``RegisterDef`` (or ``PackedBitDef``) and inherits its tier from there.

Topic suffixes follow the convention used by the Jean-Luc-style HA add-on
that users may be migrating from (e.g. ``Total_Voltage_V``, ``Cell_1_volt``,
``Mos_temp``) so existing dashboards and automations work unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, unique
from typing import Final

from jkbms2mqtt.protocol.jk_settings import (
    BASIC_REGISTERS,
    PACKED_BITS,
    SAFETY_REGISTERS,
    Encoding,
    PackedBitDef,
    RegisterDef,
    WriteTier,
)


@unique
class Component(str, Enum):
    SENSOR = "sensor"
    BINARY_SENSOR = "binary_sensor"
    NUMBER = "number"
    SWITCH = "switch"


def writable_component(*, is_bool: bool, writable: bool) -> Component:
    """The component a settable parameter is published as.

    A write tier that is on makes the parameter a control (``number`` /
    ``switch``); off publishes the same parameter read-only (``sensor`` /
    ``binary_sensor``).

    It lives here, next to ``Component``, so that tooling needing only the
    entity table — the dashboard generator, ``scripts/rename_entities.py`` —
    does not import the MQTT layer and, through it, pydantic.
    """
    if writable:
        return Component.SWITCH if is_bool else Component.NUMBER
    return Component.BINARY_SENSOR if is_bool else Component.SENSOR


def control_object_id(object_id: str) -> str:
    """Object id of the *control* twin of a writable setting.

    Every setting is published twice: a read-only ``sensor`` /
    ``binary_sensor`` that always exists, and — only while its write tier is
    on — this control. They need separate object ids so their unique_ids, and
    therefore their Home Assistant entities, stay distinct.
    """
    return f"{object_id}_control"


def control_name(name: str) -> str:
    """Entity name of that control twin.

    HA derives the entity id from the device name plus this, so the control
    lands next to its read-only twin: "Maximum charge current" becomes
    ``sensor.bms_1_maximum_charge_current`` and "Maximum charge current
    control" becomes ``number.bms_1_maximum_charge_current_control``.
    """
    return f"{name} control"


@dataclass(frozen=True, slots=True)
class ReadOnlyEntity:
    """A telemetry entity. ``source_field`` is the attribute name on the decoded
    dataclass (``JkRealtime`` or ``JkStaticInfo``).

    ``decimals`` matches the source resolution of the BMS field:

    - 3 for voltages (1 mV) and currents (1 mA).
    - 1 for temperatures (0.1 °C).
    - 0 for percentages, counts, and seconds.
    - ``None`` for non-numeric entities (binary sensors, strings).

    The value is both used to format the MQTT payload (so we don't publish
    misleading trailing zeros) and surfaced in HA Discovery as
    ``suggested_display_precision`` so the frontend renders at full precision
    instead of falling back to its default 1-decimal rounding.

    ``verified`` is ``True`` for entities whose Modbus offset has been
    confirmed against a real-hardware capture. Unverified entities are hidden
    by default; they only appear when ``debug_unverified_fields`` is enabled
    in the add-on configuration.
    """

    object_id: str               # snake_case
    topic_suffix: str            # appended to `<bms_name>/`
    source_field: str
    component: Component
    device_class: str | None
    state_class: str | None
    unit_of_measurement: str | None
    decimals: int | None
    description: str
    verified: bool = True
    # HA entity_category. None = primary entity (lands in Sensors / Controls).
    # "diagnostic" = read-only debug / lifetime / static info (lands in
    # Diagnostics). "config" is reserved for writable settings — read-only
    # entities should not use it. See https://developers.home-assistant.io/docs/core/entity/
    entity_category: str | None = None
    # When True the discovery payload carries the bridge LWT as
    # ``availability_topic``, so HA marks the entity unavailable while the
    # bridge process is down. ``last_seen`` opts out: it must keep showing the
    # last successful poll time precisely when everything else is stale.
    follows_bridge_availability: bool = True


@dataclass(frozen=True, slots=True)
class WritableEntity:
    """A writable parameter backed by a single 32-bit register (function 0x10).

    Published as two Home Assistant entities: a read-only ``sensor`` /
    ``binary_sensor`` that always exists, and — only while the write tier is
    on — a ``number`` / ``switch`` control (see ``control_object_id``).

    ``entity_category`` is the control's: "config", since a settable threshold
    belongs in HA's Configuration section. The read-only twin downgrades it to
    "diagnostic", because HA rejects "config" on sensors — see
    ``mqtt._read_only_category``.
    """

    object_id: str
    topic_suffix: str            # always `control/<name>`
    register: RegisterDef
    component: Component
    description: str
    verified: bool = True
    entity_category: str | None = "config"


@dataclass(frozen=True, slots=True)
class PackedBitEntity:
    """A writable boolean stored as one bit inside the packed register 0x1114.

    Same reasoning as ``WritableEntity``: a device-mode toggle is always a
    configuration entity, so default ``entity_category`` to "config" (again
    "diagnostic" on the read-only twin), and it is likewise published as a
    permanent ``binary_sensor`` plus a ``switch`` control while its tier is on.
    """

    object_id: str
    topic_suffix: str            # always `control/<name>`
    bit: PackedBitDef
    component: Component = Component.SWITCH
    verified: bool = True
    entity_category: str | None = "config"


# -- Read-only sensors from JkRealtime -------------------------------------------------

LIVE_SENSORS: Final[tuple[ReadOnlyEntity, ...]] = (
    ReadOnlyEntity(
        object_id="total_voltage",
        topic_suffix="Total_Voltage_V",
        source_field="total_voltage_v",
        component=Component.SENSOR,
        device_class="voltage",
        state_class="measurement",
        unit_of_measurement="V",
        decimals=3,
        description="Total voltage",
    ),
    ReadOnlyEntity(
        object_id="total_current",
        topic_suffix="Total_Current_A",
        source_field="total_current_a",
        component=Component.SENSOR,
        device_class="current",
        state_class="measurement",
        unit_of_measurement="A",
        decimals=3,
        description="Total current",
    ),
    ReadOnlyEntity(
        object_id="total_power",
        topic_suffix="Total_Power_W",
        source_field="total_power_w",
        component=Component.SENSOR,
        device_class="power",
        state_class="measurement",
        unit_of_measurement="W",
        decimals=1,
        description="Total power",
    ),
    ReadOnlyEntity(
        object_id="soc_percentage",
        topic_suffix="SOC_percentage",
        source_field="soc_percentage",
        component=Component.SENSOR,
        device_class="battery",
        state_class="measurement",
        unit_of_measurement="%",
        decimals=0,
        description="State of charge",
    ),
    ReadOnlyEntity(
        object_id="soh_percentage",
        topic_suffix="SOH_percentage",
        source_field="soh_percentage",
        component=Component.SENSOR,
        device_class=None,
        state_class="measurement",
        unit_of_measurement="%",
        decimals=0,
        description="State of health",
        entity_category="diagnostic",
    ),
    ReadOnlyEntity(
        object_id="remaining_capacity_ah",
        topic_suffix="Remaining_Capacity_Ah",
        source_field="remaining_capacity_ah",
        component=Component.SENSOR,
        device_class=None,
        state_class="measurement",
        unit_of_measurement="Ah",
        decimals=2,
        description="Remaining capacity",
    ),
    ReadOnlyEntity(
        object_id="nominal_capacity_ah",
        topic_suffix="Battery_Capacity_Ah",
        source_field="nominal_capacity_ah",
        component=Component.SENSOR,
        device_class=None,
        state_class="measurement",
        unit_of_measurement="Ah",
        decimals=2,
        description="Nominal capacity",
    ),
    ReadOnlyEntity(
        object_id="cycle_count",
        topic_suffix="Cycle_Count",
        source_field="cycle_count",
        component=Component.SENSOR,
        device_class=None,
        state_class="total_increasing",
        unit_of_measurement=None,
        decimals=0,
        description="Cycle count",
        entity_category="diagnostic",
    ),
    ReadOnlyEntity(
        object_id="balance_current",
        topic_suffix="Balance_current",
        source_field="balance_current_a",
        component=Component.SENSOR,
        device_class="current",
        state_class="measurement",
        unit_of_measurement="A",
        decimals=3,
        description="Balance current",
    ),
    ReadOnlyEntity(
        object_id="mos_temp",
        topic_suffix="Mos_temp",
        source_field="mos_temp_c",
        component=Component.SENSOR,
        device_class="temperature",
        state_class="measurement",
        unit_of_measurement="°C",
        decimals=1,
        description="MOSFET temperature",
    ),
    ReadOnlyEntity(
        object_id="probe_1_temp",
        topic_suffix="Probe_1_temp",
        source_field="probe_1_temp_c",
        component=Component.SENSOR,
        device_class="temperature",
        state_class="measurement",
        unit_of_measurement="°C",
        decimals=1,
        description="Probe 1 temperature",
    ),
    ReadOnlyEntity(
        object_id="probe_2_temp",
        topic_suffix="Probe_2_temp",
        source_field="probe_2_temp_c",
        component=Component.SENSOR,
        device_class="temperature",
        state_class="measurement",
        unit_of_measurement="°C",
        decimals=1,
        description="Probe 2 temperature",
    ),
    ReadOnlyEntity(
        object_id="probe_3_temp",
        topic_suffix="Probe_3_temp",
        source_field="probe_3_temp_c",
        component=Component.SENSOR,
        device_class="temperature",
        state_class="measurement",
        unit_of_measurement="°C",
        decimals=1,
        description="Probe 3 temperature",
    ),
    ReadOnlyEntity(
        object_id="probe_4_temp",
        topic_suffix="Probe_4_temp",
        source_field="probe_4_temp_c",
        component=Component.SENSOR,
        device_class="temperature",
        state_class="measurement",
        unit_of_measurement="°C",
        decimals=1,
        description="Probe 4 temperature",
    ),
    ReadOnlyEntity(
        object_id="probe_5_temp",
        topic_suffix="Probe_5_temp",
        source_field="probe_5_temp_c",
        component=Component.SENSOR,
        device_class="temperature",
        state_class="measurement",
        unit_of_measurement="°C",
        decimals=1,
        description="Probe 5 temperature",
    ),
    ReadOnlyEntity(
        object_id="total_runtime",
        topic_suffix="Total_runtime",
        source_field="runtime_s",
        component=Component.SENSOR,
        device_class="duration",
        state_class="total_increasing",
        unit_of_measurement="s",
        decimals=0,
        description="Runtime",
        entity_category="diagnostic",
    ),
    ReadOnlyEntity(
        object_id="total_cycle_capacity_ah",
        topic_suffix="Cycle_Capacity_Ah",
        source_field="total_cycle_capacity_ah",
        component=Component.SENSOR,
        device_class=None,
        state_class="total_increasing",
        unit_of_measurement="Ah",
        decimals=2,
        description="Cycle capacity",
        entity_category="diagnostic",
    ),
    ReadOnlyEntity(
        object_id="heating_current",
        topic_suffix="Heating_Current",
        source_field="heating_current_a",
        component=Component.SENSOR,
        device_class="current",
        state_class="measurement",
        unit_of_measurement="A",
        decimals=3,
        description="Heating current",
        verified=False,
        entity_category="diagnostic",
    ),
    # charge_status / charge_status_time removed: not present in V1.0/V1.1 spec.
    # The BMS app's "Bulk/Float" state comes from the BLE protocol, not Modbus.
    ReadOnlyEntity(
        object_id="alarm_bits",
        topic_suffix="alarm_bits",
        source_field="alarm_bits",
        component=Component.SENSOR,
        device_class=None,
        state_class=None,
        unit_of_measurement=None,
        decimals=0,
        description="Alarm bits",
        entity_category="diagnostic",
    ),
    ReadOnlyEntity(
        object_id="alarms",
        topic_suffix="alarms",
        source_field="alarms_csv",
        component=Component.SENSOR,
        device_class=None,
        state_class=None,
        unit_of_measurement=None,
        decimals=None,
        description="Alarms",
    ),
)


# -- Binary sensors -------------------------------------------------------------------

LIVE_BINARY_SENSORS: Final[tuple[ReadOnlyEntity, ...]] = (
    ReadOnlyEntity(
        object_id="switch_charge",
        topic_suffix="Switch_Charge",
        source_field="charge_enabled",
        component=Component.BINARY_SENSOR,
        device_class="power",
        state_class=None,
        unit_of_measurement=None,
        decimals=None,
        description="Charge MOSFET state",
    ),
    ReadOnlyEntity(
        object_id="switch_discharge",
        topic_suffix="Switch_Discharge",
        source_field="discharge_enabled",
        component=Component.BINARY_SENSOR,
        device_class="power",
        state_class=None,
        unit_of_measurement=None,
        decimals=None,
        description="Discharge MOSFET state",
    ),
    ReadOnlyEntity(
        object_id="switch_balance",
        topic_suffix="Switch_Balance",
        source_field="balance_active",
        component=Component.BINARY_SENSOR,
        device_class=None,
        state_class=None,
        unit_of_measurement=None,
        decimals=None,
        description="Balancing state",
    ),
    ReadOnlyEntity(
        object_id="heating",
        topic_suffix="Heating",
        source_field="heating_active",
        component=Component.BINARY_SENSOR,
        device_class="heat",
        state_class=None,
        unit_of_measurement=None,
        decimals=None,
        description="Heating",
        verified=False,
    ),
)


# -- Cell-statistics sensors derived from JkRealtime ----------------------------------

CELL_STATS_SENSORS: Final[tuple[ReadOnlyEntity, ...]] = (
    ReadOnlyEntity(
        object_id="cell_voltage_average",
        topic_suffix="cell_voltage_average",
        source_field="cell_voltage_avg_v",
        component=Component.SENSOR,
        device_class="voltage",
        state_class="measurement",
        unit_of_measurement="V",
        decimals=3,
        description="Average cell voltage",
    ),
    ReadOnlyEntity(
        object_id="cell_voltage_delta",
        topic_suffix="cell_voltage_delta",
        source_field="cell_voltage_delta_v",
        component=Component.SENSOR,
        device_class="voltage",
        state_class="measurement",
        unit_of_measurement="V",
        decimals=3,
        description="Cell voltage delta",
    ),
    ReadOnlyEntity(
        object_id="cell_voltage_max_value",
        topic_suffix="cell_voltage_max_value",
        source_field="cell_voltage_max_v",
        component=Component.SENSOR,
        device_class="voltage",
        state_class="measurement",
        unit_of_measurement="V",
        decimals=3,
        description="Maximum cell voltage",
    ),
    ReadOnlyEntity(
        object_id="cell_voltage_min_value",
        topic_suffix="cell_voltage_min_value",
        source_field="cell_voltage_min_v",
        component=Component.SENSOR,
        device_class="voltage",
        state_class="measurement",
        unit_of_measurement="V",
        decimals=3,
        description="Minimum cell voltage",
    ),
    ReadOnlyEntity(
        object_id="cell_voltage_max_number",
        topic_suffix="cell_voltage_max_number",
        source_field="cell_voltage_max_number",
        component=Component.SENSOR,
        device_class=None,
        state_class="measurement",
        unit_of_measurement=None,
        decimals=0,
        description="Highest cell number",
    ),
    ReadOnlyEntity(
        object_id="cell_voltage_min_number",
        topic_suffix="cell_voltage_min_number",
        source_field="cell_voltage_min_number",
        component=Component.SENSOR,
        device_class=None,
        state_class="measurement",
        unit_of_measurement=None,
        decimals=0,
        description="Lowest cell number",
    ),
    ReadOnlyEntity(
        # Renamed from `cell_count` to avoid clashing with the writable
        # `cell_count` setting (which is the user-configured cell count).
        object_id="present_cell_count",
        topic_suffix="present_cell_count",
        source_field="cell_count",
        component=Component.SENSOR,
        device_class=None,
        state_class="measurement",
        unit_of_measurement=None,
        decimals=0,
        description="Cells present",
        entity_category="diagnostic",
    ),
)


# -- Per-cell entities (1-indexed) ----------------------------------------------------


def expand_cell_entities(cell_count: int) -> tuple[ReadOnlyEntity, ...]:
    """Return one voltage entity and one resistance entity per populated cell."""
    out: list[ReadOnlyEntity] = []
    for n in range(1, cell_count + 1):
        out.append(
            ReadOnlyEntity(
                object_id=f"cell_{n}_volt",
                topic_suffix=f"Cell_{n}_volt",
                source_field=f"cell_voltages_v[{n - 1}]",
                component=Component.SENSOR,
                device_class="voltage",
                state_class="measurement",
                unit_of_measurement="V",
                decimals=3,
                description=f"Cell {n} voltage",
            )
        )
    for n in range(1, cell_count + 1):
        out.append(
            ReadOnlyEntity(
                object_id=f"cell_{n}_ohm",
                topic_suffix=f"Cell_{n}_ohm",
                source_field=f"cell_resistances_ohm[{n - 1}]",
                component=Component.SENSOR,
                device_class=None,
                state_class="measurement",
                unit_of_measurement="Ω",
                decimals=3,
                description=f"Cell {n} resistance",
                entity_category="diagnostic",
            )
        )
    return tuple(out)


# -- Static-info sensors from JkStaticInfo --------------------------------------------

FIXED_SENSORS: Final[tuple[ReadOnlyEntity, ...]] = (
    ReadOnlyEntity(
        object_id="bms_model",
        topic_suffix="bms",
        source_field="model",
        component=Component.SENSOR,
        device_class=None,
        state_class=None,
        unit_of_measurement=None,
        decimals=None,
        description="Model",
        entity_category="diagnostic",
    ),
    ReadOnlyEntity(
        object_id="hw_version",
        topic_suffix="fw",
        source_field="hw_version",
        component=Component.SENSOR,
        device_class=None,
        state_class=None,
        unit_of_measurement=None,
        decimals=None,
        description="Hardware version",
        entity_category="diagnostic",
    ),
    ReadOnlyEntity(
        object_id="sw_version",
        topic_suffix="sw",
        source_field="sw_version",
        component=Component.SENSOR,
        device_class=None,
        state_class=None,
        unit_of_measurement=None,
        decimals=None,
        description="Software version",
        entity_category="diagnostic",
    ),
    ReadOnlyEntity(
        object_id="serial_number",
        topic_suffix="serialnb",
        source_field="serial_number",
        component=Component.SENSOR,
        device_class=None,
        state_class=None,
        unit_of_measurement=None,
        decimals=None,
        description="Serial number",
        entity_category="diagnostic",
    ),
)


# -- Bridge-generated sensors (not decoded from the BMS) ------------------------------

BRIDGE_SENSORS: Final[tuple[ReadOnlyEntity, ...]] = (
    ReadOnlyEntity(
        object_id="last_seen",
        topic_suffix="Last_seen",
        source_field="",  # bridge wall clock at the last successful realtime poll
        component=Component.SENSOR,
        device_class="timestamp",
        state_class=None,
        unit_of_measurement=None,
        decimals=None,
        description="Last seen",
        follows_bridge_availability=False,
    ),
)


# -- Bridge-level write-tier sensors --------------------------------------------------

# The bridge's own HA device, carrying the write-tier sensors. Separate from the
# per-pack BMS_<n> devices: the tiers are a property of the add-on, not of a
# battery. It also has no area, so HA does not prefix its entity ids with one
# (issue #29). Defined here rather than in ``mqtt`` so that the dashboard
# generator can name the tier sensors without importing the MQTT layer — and
# with it pydantic (issue #24).
BRIDGE_DEVICE_ID: Final = "jkbms2mqtt_bridge"
BRIDGE_DEVICE_NAME: Final = "jkbms2mqtt"


@dataclass(frozen=True, slots=True)
class BridgeTierSensor:
    """A binary sensor reflecting one write tier of the add-on's configuration.

    Unlike everything else in this module these belong to the bridge, not to a
    pack: there is one pair for the whole add-on, on its own device. Their
    state comes from ``Settings``, never from a BMS, and the same retained
    topic gates the availability of that tier's controls — so "is this tier
    on" has exactly one source of truth.

    A dashboard uses them to show the read-only twin or the ``…_control``
    entity per row, without being regenerated when a tier changes (issue #30).
    """

    object_id: str
    name: str
    tier: WriteTier


BRIDGE_TIER_SENSORS: Final[tuple[BridgeTierSensor, ...]] = (
    BridgeTierSensor(object_id="basic_writes", name="Basic writes", tier=WriteTier.BASIC),
    BridgeTierSensor(object_id="safety_writes", name="Safety writes", tier=WriteTier.SAFETY),
)

# The bridge's operating mode (``active_polling`` / ``passive_listening``), as
# a sensor on the bridge device: ``sensor.jkbms2mqtt_mode``. The dashboard uses
# it to explain why every control is read-only in passive listening.
BRIDGE_MODE_OBJECT_ID: Final = "mode"
BRIDGE_MODE_NAME: Final = "Mode"


# -- Writable entities -----------------------------------------------------------------


def _writable_from_register(reg: RegisterDef) -> WritableEntity:
    component = Component.SWITCH if reg.encoding is Encoding.BOOL32 else Component.NUMBER
    return WritableEntity(
        object_id=reg.name,
        topic_suffix=f"control/{reg.name}",
        register=reg,
        component=component,
        description=reg.description,
    )


def _writable_from_packed_bit(bit: PackedBitDef) -> PackedBitEntity:
    # The bit positions for disable_pcl_module_switch / smart_sleep_switch /
    # timed_stored_data_switch were not confirmed by the BMS_1 capture
    # (register read 0x3200, none of our bit masks matched). Hidden by default.
    return PackedBitEntity(
        object_id=bit.name,
        topic_suffix=f"control/{bit.name}",
        bit=bit,
        verified=False,
    )


WRITABLE_ENTITIES: Final[tuple[WritableEntity, ...]] = tuple(
    _writable_from_register(r) for r in BASIC_REGISTERS + SAFETY_REGISTERS
)

PACKED_BIT_ENTITIES: Final[tuple[PackedBitEntity, ...]] = tuple(
    _writable_from_packed_bit(b) for b in PACKED_BITS
)


def all_read_only_entities(cell_count: int) -> tuple[ReadOnlyEntity, ...]:
    """Return every read-only entity, expanded for the given cell_count."""
    return (
        LIVE_SENSORS
        + LIVE_BINARY_SENSORS
        + CELL_STATS_SENSORS
        + expand_cell_entities(cell_count)
        + FIXED_SENSORS
        + BRIDGE_SENSORS
    )


def writable_by_command_topic_suffix() -> dict[str, WritableEntity | PackedBitEntity]:
    """Lookup table: ``control/<name>/set`` → entity, for the MQTT write router."""
    out: dict[str, WritableEntity | PackedBitEntity] = {}
    for w in WRITABLE_ENTITIES:
        out[f"{w.topic_suffix}/set"] = w
    for p in PACKED_BIT_ENTITIES:
        out[f"{p.topic_suffix}/set"] = p
    return out
