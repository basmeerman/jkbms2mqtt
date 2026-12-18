"""Generate the Battery Bank dashboard (BBC spec v1.3, contract C6).

Titled "Battery Bank" since 3.1 (formerly "Battery Bank Compact"); the url
path ``battery-bank-compact``, the routes and the file name stay unchanged so
existing links and ``lovelace:`` blocks keep working.

A YAML-mode Lovelace dashboard, written as ``<config>/jkbms2mqtt/battery_bank_compact.yaml``
when ``install_dashboard`` is on (the only dashboard the add-on writes since 3.2; the old
JK-BMS ``dashboard.yaml`` of earlier versions is never touched).

Views, in order (spec §2, NAV-01/02): ``bank``, ``overview``, ``capacity``,
then one ``pack-<pack_id>`` view per pack of the bank (``active_packs``: not
archived, expected) in catalog order. Pack pages are ordinary visible views,
never ``subview``. The only custom cards are the add-on's own ``custom:bbc-*``
elements (OPS-01); everything else is a native card.

Every view is a ``panel`` view holding one native ``vertical-stack``:

- the custom cards get the full view width their container queries are
  written for (Overview switches to two pack cards per row at >= 900 px, the
  bank header to five tiles), which a masonry or sections column would cap;
- the page is one vertical column at every width, so settings and
  diagnostics can never be laid out side by side (SET-06);
- the last card of the stack is the view's Color legend (VIS-07).

Entity ids are derived with ``entity_ids.device_ent`` / ``device_setting`` /
``device_packed_bit`` from
the entity table and the pack's device name, so ``BMS_0`` yields
``…bms_0_…`` (DISC-02). ``dashboards/check_entities.py`` verifies every id.

The dashboard follows the bridge's one protocol (OWNER_DECISIONS_V3 D1/D2,
``protocol``): ``serial`` and ``tcp`` give exactly the RS485 dashboard;
``bluetooth`` adds what only Bluetooth reads, and nothing else changes:

- a pack's tab gets the D3 priority fields as a ``custom:bbc-charge-card``
  right under the pack card — actual charge status and balancer status, the
  *measured* time in the charge status, and the charge setpoints (RCV, RFV,
  SoC 100 %, RCV time, RFV time) as read back with the age of that read;
- every BLE-only setting in its settings group (tier from the catalog,
  read-only with a reason where the bridge never writes it), every BLE-only
  diagnostic in a diagnostics group, the BLE link and read times;
- the Bank card a compact charge-status comparison of all packs;
- Capacity the O12 charge timeline of all packs (native history graphs).

Fields a protocol does not read are not on its dashboard, never shown as 0.
Every RS485 field has a Bluetooth source (``jk_ble`` ``existing``), so the
bluetooth dashboard is a strict superset. The add-on regenerates the file at
start, so a protocol switch rewrites it for the new protocol (``.prev`` kept).

The module needs PyYAML and the standard library only, so it imports without
the bridge's runtime dependencies (issue #24).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

import yaml

from jkbms2mqtt import entity_ids
from jkbms2mqtt.bank_entities import BANK_ENTITIES
from jkbms2mqtt.entities import (
    BRIDGE_DEVICE_NAME,
    BRIDGE_SENSORS,
    CELL_STATS_SENSORS,
    FIXED_SENSORS,
    LIVE_BINARY_SENSORS,
    LIVE_SENSORS,
    PACKED_BIT_ENTITIES,
    WRITABLE_ENTITIES,
)
from jkbms2mqtt.protocol.jk_ble import FIELDS as BLE_FIELDS
from jkbms2mqtt.protocol.jk_ble import FRAME_DEVICE_INFO, BleField, field_by_key
from jkbms2mqtt.protocol.jk_modbus import MAX_CELLS, RT_FIELDS_BEYOND_NATIVE_FRAME
from jkbms2mqtt.protocol.jk_settings import WriteTier
from jkbms2mqtt.settings_meta import (
    BLE_SETTINGS_META,
    DIAGNOSTICS_META,
    PRIORITY_SETPOINTS,
    SETTINGS_META,
    BleSettingMeta,
    DiagnosticMeta,
    SettingMeta,
    ble_setting_meta,
    setting_meta,
)
from jkbms2mqtt.usage_entities import BANK_USAGE_ENTITIES, PACK_USAGE_ENTITIES, pack_entity_id

Card = dict[str, Any]


class _Block(str):
    """A string emitted as a YAML literal block scalar (``|``)."""


def _block_representer(dumper: yaml.Dumper, data: _Block) -> yaml.ScalarNode:
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(data), style="|")


yaml.add_representer(_Block, _block_representer)


def dump_yaml(data: object) -> str:
    """Clean static YAML: source order, unicode kept, block scalars for ``_Block``."""
    return yaml.dump(data, sort_keys=False, allow_unicode=True, width=100)

TITLE: Final = "Battery Bank"
URL_PATH: Final = "battery-bank-compact"
FILE_NAME: Final = "battery_bank_compact.yaml"
PREV_SUFFIX: Final = ".prev"
# What an add-on before 3.2 wrote next to it (the old JK-BMS dashboard and the
# deprecated bank template package). Never written, changed or deleted since:
# a ``lovelace:`` / ``packages:`` include may still point at them.
LEGACY_FILES: Final = ("dashboard.yaml", "packages/jkbms_aggregates.yaml")

logger = logging.getLogger(__name__)
# Native history-graph entity limit in the current HA documentation (spec §6, HIST-02).
MAX_HISTORY_ENTITIES: Final = 8
DEFAULT_STALE_AFTER_S: Final = 15
# Backend default for "Not seen for a long time": max(300 s, 10·T) (contract C1).
DEFAULT_NOT_SEEN_AFTER_S: Final = 300
CUSTOM_PREFIX: Final = "custom:bbc-"
NOT_VERIFIED: Final = "Not verified"
HISTORY_TITLE: Final = "History"
SETTINGS_TITLE: Final = "BMS settings and details"
CHARGE_TITLE: Final = "Charging"
TIMELINE_TITLE: Final = "Charge timeline (all packs)"
TIMELINE_NOTE: Final = (
    "Source: Bluetooth frames from the BLE gateway, one sample per fresh frame. All graphs "
    "share one time axis; times are when Home Assistant recorded each value."
)

# The bridge's one data source (config ``connection.protocol``).
PROTOCOLS: Final[tuple[str, ...]] = ("serial", "tcp", "bluetooth")
BLUETOOTH: Final = "bluetooth"
DEFAULT_PROTOCOL: Final = "serial"


@dataclass(frozen=True, slots=True)
class DashboardNominal:
    """Nominal reference of a pack (contract C1 manifest ``nominal``)."""

    capacity_ah: float
    voltage_v: float
    energy_kwh: float
    source: str = "bms"


@dataclass(frozen=True, slots=True)
class DashboardPack:
    """What the generator needs of a catalog pack (contract C1).

    Kept local so the generator does not depend on the catalog's runtime
    module; the add-on maps ``catalog.Pack`` (+ its record's cell count and
    nominal) onto this.
    """

    pack_id: str
    name: str
    bus_address: int
    bms_name: str
    role: Literal["master", "slave"]
    archived: bool = False
    expected: bool = True
    sort_key: int = 0
    cell_count: int | None = None
    nominal: DashboardNominal | None = None
    # The backend's effective per-pack freshness limits (catalog manifest
    # ``stale_after_s`` / ``not_seen_after_s``); ``None`` = generator defaults.
    stale_after_s: int | None = None
    not_seen_after_s: int | None = None

    @property
    def view_path(self) -> str:
        return f"pack-{self.pack_id}"

    @property
    def route(self) -> str:
        return f"/{URL_PATH}/{self.view_path}"

    @property
    def cells(self) -> int:
        """Cells to show: the pack's count, capped to what the bridge publishes."""
        if not self.cell_count or self.cell_count < 1:
            return MAX_CELLS
        return min(self.cell_count, MAX_CELLS)


def packs_from_ids(ids: Iterable[int], cells: Mapping[int, int] | int = MAX_CELLS) -> list[DashboardPack]:
    """Packs ``p001…`` in ascending bus-address order, named ``BMS <addr>``, with
    ``sort_key`` = address; for the CLI, the committed sample and tests.

    This is what the catalog produces when every address is known at the first
    start (seeded from ``bms_ids`` / remembered packs) or heard within a fresh
    install's discovery window (``catalog`` module docstring). Packs added
    later get the next free ``pack_id``, so a real catalog may differ.
    """
    out: list[DashboardPack] = []
    for i, addr in enumerate(sorted(set(ids)), start=1):
        count = cells if isinstance(cells, int) else cells.get(addr, MAX_CELLS)
        out.append(DashboardPack(
            pack_id=f"p{i:03d}", name=f"BMS {addr}", bus_address=addr, bms_name=f"BMS_{addr}",
            role="master" if addr == 0 else "slave", sort_key=addr, cell_count=count,
        ))
    return out


def active_packs(packs: Iterable[DashboardPack]) -> list[DashboardPack]:
    """The packs the dashboard shows, in stable catalog order (``sort_key``, then ``pack_id``).

    Every pack of the bank: not archived and expected. A pack configured out of an
    explicit ``bms_ids`` is not expected (``Catalog.restrict_expected``) and leaves the
    dashboard with the next regeneration; the catalog keeps it, so listing its address
    again brings it back under the same ``pack_id``. A pack that merely stops reporting
    stays expected, and so stays on the dashboard as not current (spec §8, DATA-02).
    """
    return sorted((p for p in packs if p.expected and not p.archived),
                  key=lambda p: (p.sort_key, p.pack_id))


# --------------------------------------------------------------------------- #
# Entity ids.
# --------------------------------------------------------------------------- #

MODE_ENTITY: Final = entity_ids.MODE_SENSOR
BASIC_WRITES_ENTITY: Final = entity_ids.tier_sensor(WriteTier.BASIC)
SAFETY_WRITES_ENTITY: Final = entity_ids.tier_sensor(WriteTier.SAFETY)


def bank_entity(object_id: str) -> str:
    """``sensor.jkbms2mqtt_<slug of name>`` of a bridge-device bank sensor (C3 and C8).

    HA derives the id from the bridge device name and the discovery ``name``,
    exactly as ``bank.py`` / ``usage_mqtt.py`` publish them.
    """
    names = {e.object_id: e.name for e in BANK_ENTITIES}
    names.update({e.object_id: e.name for e in BANK_USAGE_ENTITIES})
    return f"sensor.{BRIDGE_DEVICE_NAME}_{entity_ids.ha_slugify(names[object_id])}"


def usage_entity(pack: DashboardPack, object_id: str) -> str:
    """``sensor.jkbms2mqtt_<pack_id>_<object id>`` of a pack's usage/capacity sensor (C8).

    Keyed by the pack identity, not the bus address: ``usage_mqtt`` sends this
    id as the discovery ``default_entity_id`` (``usage_entities.pack_entity_id``).
    """
    if object_id not in {e.object_id for e in PACK_USAGE_ENTITIES}:
        raise KeyError(object_id)
    return pack_entity_id(pack.pack_id, object_id)


# bbc-bank-card ``bank`` key -> bank sensor object id.
BANK_CARD_KEYS: Final[dict[str, str]] = {
    "soc": "bank_state_of_charge",
    "current": "bank_current",
    "voltage": "bank_voltage",
    "soc_spread": "bank_soc_spread",
    "nominal_energy": "bank_nominal_energy",
    "packs_current": "bank_packs_current",
    "alarm_packs": "bank_alarm_packs",
    "direction": "bank_direction",
}

# Capacity card keys (``bank`` block in bank mode, ``pack.entities`` per pack) ->
# C8 object id. On the bridge device the object ids carry a ``bank_`` prefix.
CAPACITY_KEYS: Final[tuple[str, ...]] = (
    "capacity_estimate", "usage_24h", "charged_energy", "discharged_energy",
)

# Read-only object id -> HA domain, from the entity table.
_READ_ONLY_DOMAIN: Final[dict[str, str]] = {
    e.object_id: e.component.value
    for e in (*LIVE_SENSORS, *LIVE_BINARY_SENSORS, *CELL_STATS_SENSORS, *FIXED_SENSORS,
              *BRIDGE_SENSORS)
}
_TIERS: Final[dict[str, WriteTier]] = {
    **{w.object_id: w.register.tier for w in WRITABLE_ENTITIES},
    **{p.object_id: p.bit.tier for p in PACKED_BIT_ENTITIES},
}
_PACKED_BIT_KEYS: Final = frozenset(p.object_id for p in PACKED_BIT_ENTITIES)
_PROBE_KEYS: Final = tuple(f"probe_{i}_temp" for i in range(1, 6))
# Fields a JK master never requests over the bus it shares with us: absent in
# passive listening (spec §6 "Not received from this source").
_PASSIVE_ABSENT_TEMPS: Final = tuple(
    e.object_id for e in LIVE_SENSORS if e.source_field in RT_FIELDS_BEYOND_NATIVE_FRAME
)
_PASSIVE_ABSENT_NAMEPLATE: Final = tuple(e.object_id for e in FIXED_SENSORS)


def readonly_entity(pack: DashboardPack, key: str) -> str:
    """Entity id of a read-only field (``cell_<n>_…`` included) of ``pack``."""
    domain = _READ_ONLY_DOMAIN.get(key, "sensor")
    return entity_ids.device_ent(domain, pack.bms_name, key)


def setting_entities(pack: DashboardPack, source_key: str) -> tuple[str, str]:
    """``(read-only twin, control)`` entity ids of one setting of ``pack``."""
    if source_key in _PACKED_BIT_KEYS:
        return (entity_ids.device_packed_bit(pack.bms_name, source_key, writable=False),
                entity_ids.device_packed_bit(pack.bms_name, source_key, writable=True))
    return (entity_ids.device_setting(pack.bms_name, source_key, writable=False),
            entity_ids.device_setting(pack.bms_name, source_key, writable=True))


def ble_entity(pack: DashboardPack, key: str, part: str = "state") -> str:
    """Entity id of a BLE-only field of ``pack`` (``entity_ids.ble_field_entity``)."""
    return entity_ids.ble_field_entity(pack.bms_name, key, part=part)


def ble_link(pack: DashboardPack, object_id: str) -> str:
    """Entity id of a pack's BLE link / read time / unsupported-settings sensor."""
    return entity_ids.ble_link_entity(pack.bms_name, object_id)


def _charge_entities(pack: DashboardPack) -> Card:
    """The D3 status fields of a pack (bluetooth): texts, not the raw enum ids."""
    return {
        "charge_status": ble_entity(pack, "charge_status_id", "text"),
        "charge_elapsed": ble_entity(pack, "charge_status_elapsed_s"),
        "balancer_status": ble_entity(pack, "balancer_status_id", "text"),
        # Configured durations of the charge / float voltage request (Bank row timers).
        "rcv_time": ble_entity(pack, "cell_request_charge_voltage_time"),
        "rfv_time": ble_entity(pack, "cell_request_float_voltage_time"),
    }


def pack_entities(pack: DashboardPack, *, protocol: str = DEFAULT_PROTOCOL) -> Card:
    """The ``entities`` block of a pack config (contract C5); bluetooth adds
    the charge and balancer status (``_charge_entities``)."""
    block = _rs485_pack_entities(pack)
    if protocol == BLUETOOTH:
        block.update(_charge_entities(pack))
    return block


def _rs485_pack_entities(pack: DashboardPack) -> Card:
    def s(key: str) -> str:
        return readonly_entity(pack, key)

    cells = range(1, pack.cells + 1)
    return {
        # Pack availability is read from the entity states themselves.
        "availability": None,
        "soc": s("soc_percentage"),
        "voltage": s("total_voltage"),
        "current": s("total_current"),
        "balance_current": s("balance_current"),
        "cell_delta": s("cell_voltage_delta"),
        # BMS cell statistics: lowest / highest cell voltage and cell number
        # (Bank header and pack rows, 3.1).
        "cell_min": s("cell_voltage_min_value"),
        "cell_max": s("cell_voltage_max_value"),
        "cell_min_no": s("cell_voltage_min_number"),
        "cell_max_no": s("cell_voltage_max_number"),
        "cycles": s("cycle_count"),
        "remaining_ah": s("remaining_capacity_ah"),
        "nominal_ah": s("nominal_capacity_ah"),
        "runtime": s("total_runtime"),
        "last_seen": s("last_seen"),
        "charge": s("switch_charge"),                       # charge MOSFET state
        "discharge": s("switch_discharge"),                 # discharge MOSFET state
        "balance": setting_entities(pack, "balance_switch")[0],  # the balance *switch*
        "balancing": s("switch_balance"),                   # live balancing activity
        # The bridge publishes no per-pack alarm binary sensor; the card shows
        # the alarm status from ``alarm_bits`` / ``alarms_text`` instead.
        "alarm": None,
        "alarm_bits": s("alarm_bits"),
        "alarms_text": s("alarms"),
        "mos_temp": s("mos_temp"),
        "probes": [s(k) for k in _PROBE_KEYS],
        "cells": [s(f"cell_{k}_volt") for k in cells],
        "wire_resistance": [s(f"cell_{k}_ohm") for k in cells],
        # Usage and capacity (contract C8) and the BMS-reported SoH (spec §5).
        **{key: usage_entity(pack, key) for key in CAPACITY_KEYS},
        "soh": s("soh_percentage"),
    }


def pack_config(pack: DashboardPack, *, stale_after_s: int = DEFAULT_STALE_AFTER_S,
                protocol: str = DEFAULT_PROTOCOL) -> Card:
    """The ``pack`` block shared by every card that shows ``pack`` (contract C5)."""
    block: Card = {
        "pack_id": pack.pack_id,
        "name": pack.name,
        "role": pack.role,
        "bus_address": pack.bus_address,
        "bms_name": pack.bms_name,
        "expected": pack.expected,
        "route": pack.route,
        "cell_count": pack.cells,
        "stale_after_s": stale_after_s if pack.stale_after_s is None else pack.stale_after_s,
        "not_seen_after_s": (DEFAULT_NOT_SEEN_AFTER_S if pack.not_seen_after_s is None
                             else pack.not_seen_after_s),
        "entities": pack_entities(pack, protocol=protocol),
    }
    if pack.nominal is not None:
        n = pack.nominal
        block["nominal"] = {"capacity_ah": n.capacity_ah, "voltage_v": n.voltage_v,
                            "energy_kwh": n.energy_kwh, "source": n.source}
    return block


# --------------------------------------------------------------------------- #
# Cards.
# --------------------------------------------------------------------------- #


def legend(variant: str, fields: Sequence[str] | None = None, *, charge: bool = False,
           timeline: bool = False) -> Card:
    """The tab's legend; ``charge`` / ``timeline`` add the definitions of the
    bluetooth charge fields / charge timeline, only on tabs that show them."""
    card: Card = {"type": "custom:bbc-legend-card", "variant": variant}
    if fields is not None:
        card["fields"] = list(fields)
    if charge:
        card["charge"] = True
    if timeline:
        card["timeline"] = True
    return card


def _markdown(text: str) -> Card:
    return {"type": "markdown", "content": _Block(text if text.endswith("\n") else text + "\n")}


def _history_group(title: str, rows: Sequence[tuple[str, str]]) -> Card:
    """One graph of the history card; refuses more entities than HA's limit (HIST-02)."""
    if len(rows) > MAX_HISTORY_ENTITIES:
        raise ValueError(f"history group {title!r}: {len(rows)} > {MAX_HISTORY_ENTITIES} entities")
    return {"title": title, "entities": [{"entity": e, "name": name} for e, name in rows]}


def history_card(pack: DashboardPack, *, protocol: str = DEFAULT_PROTOCOL) -> Card:
    """Spec §6 history as one ``custom:bbc-history-card`` (HIST-01/02).

    The card draws each group with a native ``history-graph`` and drives them
    all from one ``6 hours / 24 hours / 7 days`` selector, so Current and
    Voltage always share the window; it also states that older data may be
    aggregated statistics. Bluetooth adds the charge and balancer status as a
    state timeline (D3: every transition is recorded).
    """
    def s(key: str) -> str:
        return readonly_entity(pack, key)

    status: list[Card] = []
    if protocol == BLUETOOTH:
        status.append(_history_group("Charge and balancer status", [
            (ble_entity(pack, "charge_status_id", "text"), "Charge status"),
            (ble_entity(pack, "balancer_status_id", "text"), "Balancer status"),
        ]))
    return {
        "type": "custom:bbc-history-card",
        "title": HISTORY_TITLE,
        "groups": [
            *status,
            _history_group("Current", [(s("total_current"), "Current")]),
            _history_group("Voltage", [(s("total_voltage"), "Voltage")]),
            _history_group("State of charge", [(s("soc_percentage"), "State of charge")]),
            # Delta (~mV) on its own axis: next to ~3.3 V min/max it would be a flat line.
            _history_group("Cell voltages", [
                (s("cell_voltage_min_value"), "Minimum cell voltage"),
                (s("cell_voltage_max_value"), "Maximum cell voltage"),
            ]),
            _history_group("Cell voltage delta", [(s("cell_voltage_delta"), "Cell voltage delta")]),
            _history_group("Temperatures", [
                *[(s(k), f"Probe {i} temperature") for i, k in enumerate(_PROBE_KEYS, start=1)],
                (s("mos_temp"), "MOSFET temperature"),
            ]),
        ],
    }


def _write_context(pack: DashboardPack, protocol: str) -> Card:
    """The entities a setting row decides writability from."""
    ctx: Card = {
        "mode_entity": MODE_ENTITY,
        "basic_writes_entity": BASIC_WRITES_ENTITY,
        "safety_writes_entity": SAFETY_WRITES_ENTITY,
        "pack_entity": readonly_entity(pack, "total_voltage"),
    }
    if protocol == BLUETOOTH:
        # Settings this BMS does not support (bitmask) / a JK02_24S pack: read-only
        # with the bridge's reason (owner decision 2026-12-17).
        ctx["support_entity"] = ble_link(pack, "unsupported_settings")
    return ctx


def setting_row(pack: DashboardPack, meta: SettingMeta, *,
                protocol: str = DEFAULT_PROTOCOL) -> Card:
    """One ``custom:bbc-setting-row`` (contract C5) for ``meta`` on ``pack``."""
    readonly, control = setting_entities(pack, meta.source_key)
    row: Card = {
        "type": "custom:bbc-setting-row",
        "source_key": meta.source_key,
        "label": meta.label,
        "bms_label": meta.bms_label,
        "bms_label_source": meta.bms_label_source,
        "bms_label_profile": meta.bms_label_profile,
        "tier": _TIERS[meta.source_key].value,
        "readonly_entity": readonly,
    }
    if meta.verified:
        row["control_entity"] = control
    else:
        # Decoding unverified (PLAN §2 A1): show the row, offer no control.
        row["verified"] = False
        row["note"] = NOT_VERIFIED
    if meta.unit is not None:
        row["unit"] = meta.unit
    row.update(_write_context(pack, protocol))
    return row


def ble_setting_row(pack: DashboardPack, meta: BleSettingMeta) -> Card:
    """A ``custom:bbc-setting-row`` for a BLE-only setting (bluetooth only).

    No verified JK app label exists for these (``settings_meta``), so the row
    says "BMS label not verified". The tier is the catalog's; a setting the
    bridge never writes is read-only with ``note`` as the reason.
    """
    f = field_by_key(meta.key)
    row: Card = {
        "type": "custom:bbc-setting-row",
        "source_key": meta.key,
        "label": meta.label,
        "readonly_entity": ble_entity(pack, meta.key),
    }
    if meta.read_only is not None:
        row["read_only"] = True
        row["note"] = meta.read_only
    else:
        assert f.write is not None, meta.key
        row["tier"] = f.write.tier.value
        row["control_entity"] = ble_entity(pack, meta.key, "control")
    if meta.unit is not None:
        row["unit"] = meta.unit
    row.update(_write_context(pack, BLUETOOTH))
    return row


def _groups[T: (SettingMeta, DiagnosticMeta)](metas: Sequence[T]) -> dict[str, list[T]]:
    out: dict[str, list[T]] = {}
    for m in metas:
        out.setdefault(m.group, []).append(m)
    return out


def _section(label: str) -> Card:
    """A native ``section`` row: subsection label inside the settings card."""
    return {"type": "section", "label": label}


def _note(text: str, *, lead: str | None = None, when_mode: str | None = None) -> Card:
    """A small ``custom:bbc-note-row`` line inside the settings card (no extra card)."""
    row: Card = {"type": "custom:bbc-note-row", "kind": "text", "text": text}
    if lead is not None:
        row["lead"] = lead
    if when_mode is not None:
        row["when_mode"] = when_mode
        row["mode_entity"] = MODE_ENTITY
    return row


def _writes_note() -> Card:
    """The section-wide write note (passive listening / writes off), computed in the browser."""
    return {"type": "custom:bbc-note-row", "kind": "writes", "mode_entity": MODE_ENTITY,
            "basic_writes_entity": BASIC_WRITES_ENTITY,
            "safety_writes_entity": SAFETY_WRITES_ENTITY}


def status_rows(pack: DashboardPack) -> list[Card]:
    """Mode, Basic writes, Safety writes and Last seen (spec §6)."""
    return [
        _section("Status"),
        {"entity": MODE_ENTITY, "name": "Mode"},
        {"entity": BASIC_WRITES_ENTITY, "name": "Basic writes"},
        {"entity": SAFETY_WRITES_ENTITY, "name": "Safety writes"},
        {"entity": readonly_entity(pack, "last_seen"), "name": "Last seen"},
    ]


def settings_rows(pack: DashboardPack, *, protocol: str = DEFAULT_PROTOCOL) -> list[Card]:
    """Every settings group as a subsection, in spec §6 order; with bluetooth
    each group also lists its BLE-only settings, after the shared ones."""
    ble = protocol == BLUETOOTH
    rows: list[Card] = []
    for group, metas in _groups(SETTINGS_META).items():
        rows.append(_section(group))
        unverified = [m for m in metas if not m.verified]
        if unverified and not ble:
            rows.append(_note(
                "the bridge's decoding of these switches is not confirmed on hardware, so they "
                "are read-only here.", lead=f"{NOT_VERIFIED}:"))
        elif unverified:
            # The group also holds BLE-only switches that are not affected.
            names = ", ".join(m.label for m in unverified)
            rows.append(_note(
                f"{names}: the bridge's decoding of these switches is not confirmed on "
                "hardware, so they are read-only here.", lead=f"{NOT_VERIFIED}:"))
        rows.extend(setting_row(pack, m, protocol=protocol) for m in metas)
        if ble:
            rows.extend(ble_setting_row(pack, b) for b in BLE_SETTINGS_META if b.group == group)
    return rows


def _diagnostic_rows(pack: DashboardPack, meta: DiagnosticMeta) -> list[Card]:
    if not meta.verified:
        # Hidden by the bridge unless debug_unverified_fields is on.
        return [_note(f"{meta.label} · {NOT_VERIFIED}")]
    if meta.per_cell:
        return [
            {"entity": readonly_entity(pack, meta.source_key.format(n=k)),
             "name": f"Cell {k} {meta.label.lower()}"}
            for k in range(1, pack.cells + 1)
        ]
    return [{"entity": readonly_entity(pack, meta.source_key), "name": meta.label}]


def _labels(keys: Iterable[str]) -> str:
    by_key = {m.source_key: m.label for m in DIAGNOSTICS_META}
    return ", ".join(by_key[k] for k in keys)


# BLE-only fields the charge card shows (not repeated in the diagnostics).
CHARGE_CARD_KEYS: Final = frozenset({"charge_status_id", "charge_status_elapsed_s",
                                     "balancer_status_id"})
# ``jk_ble`` group of a BLE-only diagnostic -> diagnostics subsection.
_BLE_DIAGNOSTIC_GROUP: Final[dict[str, str]] = {
    "Status": "Diagnostics",
    "Identity": "Nameplate",
    "Protection countdowns": "Protection countdowns",
    "Communication": "Communication",
}
BLE_LINK_GROUP: Final = "Bluetooth link"
_BLE_LINK_ROWS: Final = ("ble_link", "ble_gateway", "ble_rssi", "ble_reconnects", "settings_last_read",
                         "device_info_last_read", "unsupported_settings")


def ble_diagnostic_fields() -> list[BleField]:
    """BLE-only read-only fields with an entity, not a setting and not on the
    charge card, one row per key in catalog order."""
    settings = {m.key for m in BLE_SETTINGS_META}
    seen: dict[str, BleField] = {}
    for f in BLE_FIELDS:
        if (f.existing is None and f.ha is not None and not f.setting
                and f.key not in settings and f.key not in CHARGE_CARD_KEYS):
            seen.setdefault(f.key, f)
    return list(seen.values())


def _ble_diagnostic_rows(pack: DashboardPack) -> dict[str, list[Card]]:
    out: dict[str, list[Card]] = {}
    for f in ble_diagnostic_fields():
        entity = ble_entity(pack, f.key, "text" if f.text_key else "state")
        out.setdefault(_BLE_DIAGNOSTIC_GROUP[f.group], []).append(
            {"entity": entity, "name": f.label})
    out[BLE_LINK_GROUP] = [
        {"entity": ble_link(pack, k), "name": entity_ids.BLE_LINK_NAMES[k]} for k in _BLE_LINK_ROWS
    ]
    return out


def diagnostics_rows(pack: DashboardPack, *, protocol: str = DEFAULT_PROTOCOL) -> list[Card]:
    """Every diagnostic field, one subsection per group (SET-01); with bluetooth
    the BLE-only ones too (in their group, new groups at the end)."""
    passive_notes = {
        "Nameplate": _PASSIVE_ABSENT_NAMEPLATE,
        "Temperatures": _PASSIVE_ABSENT_TEMPS,
    }
    extra = _ble_diagnostic_rows(pack) if protocol == BLUETOOTH else {}
    rows: list[Card] = []
    for group, metas in _groups(DIAGNOSTICS_META).items():
        rows.append(_section(group))
        rows.extend(row for m in metas if m.source_key != "last_seen"
                    for row in _diagnostic_rows(pack, m))
        rows.extend(extra.pop(group, []))
        if group in passive_notes:
            rows.append(_note(
                f"in passive listening: {_labels(passive_notes[group])}. The JK master does not "
                "request these over the bus; the bridge does not switch to active polling to "
                "fill them.", lead="Not received from this source", when_mode="passive_listening"))
    for group, group_rows in extra.items():
        rows.append(_section(group))
        rows.extend(group_rows)
    return rows


def settings_card(pack: DashboardPack, *, protocol: str = DEFAULT_PROTOCOL) -> Card:
    """"BMS settings and details" as ONE native ``entities`` card (3.1).

    Status, the settings groups and the diagnostics groups are native
    ``section`` rows (subsection labels) inside it, so the page keeps one
    vertical column of native controls (SET-06). The write note at the top
    states the section-wide read-only reason once; the passive-listening
    "Not received from this source" notes are small note rows, not cards.
    """
    return {"type": "entities", "title": SETTINGS_TITLE, "entities": [
        _writes_note(),
        *status_rows(pack),
        *settings_rows(pack, protocol=protocol),
        *diagnostics_rows(pack, protocol=protocol),
    ]}


def _setpoint(pack: DashboardPack, key: str) -> Card:
    """One D3 setpoint as read back, with the sensor of when its frame was read."""
    f = field_by_key(key)
    read = "device_info_last_read" if f.frame == FRAME_DEVICE_INFO else "settings_last_read"
    row: Card = {"key": key}
    if f.existing is None:
        b = ble_setting_meta(key)
        row.update(label=b.label, entity=ble_entity(pack, key), unit=b.unit)
    else:
        m = setting_meta(key)
        row.update(label=m.label, bms_label=m.bms_label,
                   entity=setting_entities(pack, key)[0], unit=m.unit)
    row["read_entity"] = ble_link(pack, read)
    return row


def charge_card(pack: DashboardPack, *, stale_after_s: int) -> Card:
    """D3 priority fields of one pack (bluetooth): ``custom:bbc-charge-card``.

    Three kinds, never mixed: the actual state (charge status, balancer status
    with balancing current and the balance switch), the *measured* time in the
    charge status, and the configured setpoints as read back from the BMS with
    the age of that read. Writes stay in the settings section below.
    """
    return {
        "type": "custom:bbc-charge-card",
        "title": CHARGE_TITLE,
        "pack": pack_config(pack, stale_after_s=stale_after_s, protocol=BLUETOOTH),
        "setpoints": [_setpoint(pack, k) for k in PRIORITY_SETPOINTS],
    }


def _parts(title: str, rows: Sequence[tuple[str, str]]) -> list[Card]:
    """History groups of at most ``MAX_HISTORY_ENTITIES`` (numbered when split)."""
    chunks = [rows[i:i + MAX_HISTORY_ENTITIES] for i in range(0, len(rows), MAX_HISTORY_ENTITIES)]
    if len(chunks) == 1:
        return [_history_group(title, chunks[0])]
    return [_history_group(f"{title} (part {i} of {len(chunks)})", c)
            for i, c in enumerate(chunks, start=1)]


def timeline_card(packs: Sequence[DashboardPack]) -> Card:
    """O12 (OWNER_DECISIONS_V3 D3): every pack's charge phase and its drivers on
    one time axis — native history graphs, one column, one window selector."""
    def each(key: str, part: str = "state") -> list[tuple[str, str]]:
        return [(ble_entity(p, key, part), p.name) for p in packs]

    def rs(key: str) -> list[tuple[str, str]]:
        return [(readonly_entity(p, key), p.name) for p in packs]

    groups = [
        ("Charge status", each("charge_status_id", "text")),
        ("Time in charge status", each("charge_status_elapsed_s")),
        ("State of charge", rs("soc_percentage")),
        ("Remaining capacity", rs("remaining_capacity_ah")),
        ("Pack voltage", rs("total_voltage")),
        ("Lowest cell voltage", rs("cell_voltage_min_value")),
        ("Highest cell voltage", rs("cell_voltage_max_value")),
    ]
    return {
        "type": "custom:bbc-history-card",
        "title": TIMELINE_TITLE,
        "layout": "column",
        "note": TIMELINE_NOTE,
        "groups": [g for title, rows in groups for g in _parts(title, rows)],
    }


# --------------------------------------------------------------------------- #
# Views.
# --------------------------------------------------------------------------- #


def _view(title: str, path: str, cards: list[Card]) -> Card:
    return {"title": title, "path": path, "type": "panel",
            "cards": [{"type": "vertical-stack", "cards": cards}]}


def bank_view(packs: Sequence[DashboardPack], *, stale_after_s: int,
              protocol: str = DEFAULT_PROTOCOL) -> Card:
    """Bank card + legend; with bluetooth every pack row also shows its charge
    status and RCV / RFV timers (``charge_status: true``)."""
    ble = protocol == BLUETOOTH and bool(packs)
    bank_card: Card = {
        "type": "custom:bbc-bank-card",
        "bank": {key: bank_entity(oid) for key, oid in BANK_CARD_KEYS.items()},
        "packs": [pack_config(p, stale_after_s=stale_after_s, protocol=protocol) for p in packs],
    }
    if ble:
        bank_card["charge_status"] = True
    return _view("Bank", "bank", [bank_card, legend("bank", charge=ble)])


def overview_view(packs: Sequence[DashboardPack], *, stale_after_s: int,
                  protocol: str = DEFAULT_PROTOCOL) -> Card:
    card: Card = {"type": "custom:bbc-overview-card",
                  "packs": [pack_config(p, stale_after_s=stale_after_s, protocol=protocol)
                            for p in packs]}
    return _view("Overview", "overview", [card, legend("overview")])


def capacity_card(pack: DashboardPack, *, navigate: bool, stale_after_s: int,
                  detail: bool = False, protocol: str = DEFAULT_PROTOCOL) -> Card:
    """Per-pack capacity card; ``detail`` on the pack's own page (spec §6)."""
    card: Card = {"type": "custom:bbc-capacity-card",
                  "pack": pack_config(pack, stale_after_s=stale_after_s, protocol=protocol),
                  "navigate": navigate}
    if detail:
        card["detail"] = True
    return card


def bank_capacity_card() -> Card:
    """"Battery bank capacity" aggregation on top of Capacity (spec §5, CAP-08)."""
    return {"type": "custom:bbc-capacity-card", "mode": "bank",
            "bank": {key: bank_entity(f"bank_{key}") for key in CAPACITY_KEYS}}


def capacity_view(packs: Sequence[DashboardPack], *, stale_after_s: int,
                  protocol: str = DEFAULT_PROTOCOL) -> Card:
    """Spec §5 order: bank aggregation, pack cards, Field + Color legend; with
    bluetooth the O12 charge timeline of all packs before the legend.

    The timeline sits here, not on a pack tab: it compares all packs on one
    time axis (one instance instead of six copies), and Capacity is the tab
    for bank-wide behaviour over time; a pack tab keeps that pack's own
    charge-status history.
    """
    cards: list[Card] = [capacity_card(p, navigate=True, stale_after_s=stale_after_s,
                                       protocol=protocol) for p in packs]
    timeline = protocol == BLUETOOTH and bool(packs)
    field_legend = legend("capacity", timeline=timeline)
    if not cards:
        cards.append(_markdown(
            "No packs discovered yet. Packs appear here after the bridge has confirmed them."
        ))
        # Without pack cards the Field legend explains only the bank fields (CAP-10).
        field_legend["bank_only"] = True
    if timeline:
        cards.append(timeline_card(packs))
    # Otherwise no ``fields`` filter: the legend's default is the Capacity page's field set.
    return _view("Capacity", "capacity", [bank_capacity_card(), *cards, field_legend])


def pack_view(pack: DashboardPack, *, stale_after_s: int,
              protocol: str = DEFAULT_PROTOCOL) -> Card:
    """Spec §6 binding order: card, history, capacity, settings + details, legend;
    with bluetooth the D3 charge card right under the pack card."""
    ble = protocol == BLUETOOTH
    charge = [charge_card(pack, stale_after_s=stale_after_s)] if ble else []
    cards: list[Card] = [
        {"type": "custom:bbc-pack-card",
         "pack": pack_config(pack, stale_after_s=stale_after_s, protocol=protocol),
         "navigate": False},
        *charge,
        history_card(pack, protocol=protocol),
        capacity_card(pack, navigate=False, stale_after_s=stale_after_s, detail=True,
                      protocol=protocol),
        settings_card(pack, protocol=protocol),
        legend("pack", charge=ble),
    ]
    return _view(pack.name, pack.view_path, cards)


def _check_protocol(protocol: str) -> None:
    if protocol not in PROTOCOLS:
        raise ValueError(f"unknown protocol {protocol!r}; one of {', '.join(PROTOCOLS)}")


def build_bbc(packs: Iterable[DashboardPack], *, stale_after_s: int = DEFAULT_STALE_AFTER_S,
              protocol: str = DEFAULT_PROTOCOL) -> Card:
    """The whole dashboard (contract C6) for the bridge's protocol."""
    _check_protocol(protocol)
    active = active_packs(packs)
    views = [
        bank_view(active, stale_after_s=stale_after_s, protocol=protocol),
        overview_view(active, stale_after_s=stale_after_s, protocol=protocol),
        capacity_view(active, stale_after_s=stale_after_s, protocol=protocol),
        *[pack_view(p, stale_after_s=stale_after_s, protocol=protocol) for p in active],
    ]
    return {"title": TITLE, "views": views}


def _header(packs: Sequence[DashboardPack], protocol: str = DEFAULT_PROTOCOL) -> str:
    listed = ", ".join(f"{p.pack_id}=BMS_{p.bus_address}" for p in packs) or "none"
    # serial / tcp: the 3.2 header, unchanged.
    proto = f"# protocol: {protocol}\n" if protocol == BLUETOOTH else ""
    return (
        "# Generated by jkbms2mqtt (dashboard_bbc.py) — do not edit by hand.\n"
        f"# {TITLE}: YAML-mode dashboard, url path /{URL_PATH}.\n"
        f"# packs: {listed}\n"
        f"{proto}"
    )


def render_bbc(packs: Iterable[DashboardPack], *, stale_after_s: int = DEFAULT_STALE_AFTER_S,
               protocol: str = DEFAULT_PROTOCOL) -> str:
    packs = list(packs)
    return _header(active_packs(packs), protocol) + dump_yaml(
        build_bbc(packs, stale_after_s=stale_after_s, protocol=protocol))


# --------------------------------------------------------------------------- #
# Files.
# --------------------------------------------------------------------------- #


def _replace_atomically(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_bbc(path: Path, packs: Iterable[DashboardPack], *, keep_prev: bool = False,
              stale_after_s: int = DEFAULT_STALE_AFTER_S,
              protocol: str = DEFAULT_PROTOCOL) -> bool:
    """Write the dashboard atomically; returns False if the file was already current.

    With ``keep_prev`` the file it replaces is kept as ``<name>.prev`` (rollback).
    """
    text = render_bbc(packs, stale_after_s=stale_after_s, protocol=protocol)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        old = path.read_text(encoding="utf-8")
        if old == text:
            return False
        if keep_prev:
            _replace_atomically(path.with_name(path.name + PREV_SUFFIX), old)
    _replace_atomically(path, text)
    return True


def install_bbc(config_dir: Path, packs: Iterable[DashboardPack], *,
                stale_after_s: int = DEFAULT_STALE_AFTER_S,
                protocol: str = DEFAULT_PROTOCOL) -> Path:
    """Write ``<config>/jkbms2mqtt/battery_bank_compact.yaml`` (C6), keeping ``.prev``.

    Leaves every other file there alone, including the ``dashboard.yaml`` and
    ``packages/`` an add-on before 3.2 wrote (MIGRATION.md "3.1 → 3.2").
    """
    path = Path(config_dir) / "jkbms2mqtt" / FILE_NAME
    write_bbc(path, packs, keep_prev=True, stale_after_s=stale_after_s, protocol=protocol)
    return path


def note_legacy_files(config_dir: Path) -> list[Path]:
    """Log once which pre-3.2 dashboard files are still there; returns them.

    The add-on leaves them alone (deleting one would break a Home Assistant
    configuration that still includes it); MIGRATION.md says how to remove them.
    """
    base = Path(config_dir) / "jkbms2mqtt"
    found = [base / name for name in LEGACY_FILES if (base / name).exists()]
    if found:
        logger.info(
            "install_dashboard: the old JK-BMS dashboard is no longer generated; %s "
            "left untouched — see MIGRATION.md \"3.1 → 3.2\" to remove it",
            ", ".join(str(p) for p in found),
        )
    return found
