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
from jkbms2mqtt.protocol.jk_modbus import MAX_CELLS, RT_FIELDS_BEYOND_NATIVE_FRAME
from jkbms2mqtt.protocol.jk_settings import WriteTier
from jkbms2mqtt.settings_meta import (
    DIAGNOSTICS_META,
    SETTINGS_META,
    DiagnosticMeta,
    SettingMeta,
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


def pack_entities(pack: DashboardPack) -> Card:
    """The ``entities`` block of a pack config (contract C5)."""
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


def pack_config(pack: DashboardPack, *, stale_after_s: int = DEFAULT_STALE_AFTER_S) -> Card:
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
        "entities": pack_entities(pack),
    }
    if pack.nominal is not None:
        n = pack.nominal
        block["nominal"] = {"capacity_ah": n.capacity_ah, "voltage_v": n.voltage_v,
                            "energy_kwh": n.energy_kwh, "source": n.source}
    return block


# --------------------------------------------------------------------------- #
# Cards.
# --------------------------------------------------------------------------- #


def legend(variant: str, fields: Sequence[str] | None = None) -> Card:
    card: Card = {"type": "custom:bbc-legend-card", "variant": variant}
    if fields is not None:
        card["fields"] = list(fields)
    return card


def _markdown(text: str) -> Card:
    return {"type": "markdown", "content": _Block(text if text.endswith("\n") else text + "\n")}


def _history_group(title: str, rows: Sequence[tuple[str, str]]) -> Card:
    """One graph of the history card; refuses more entities than HA's limit (HIST-02)."""
    if len(rows) > MAX_HISTORY_ENTITIES:
        raise ValueError(f"history group {title!r}: {len(rows)} > {MAX_HISTORY_ENTITIES} entities")
    return {"title": title, "entities": [{"entity": e, "name": name} for e, name in rows]}


def history_card(pack: DashboardPack) -> Card:
    """Spec §6 history as one ``custom:bbc-history-card`` (HIST-01/02).

    The card draws each group with a native ``history-graph`` and drives them
    all from one ``6 hours / 24 hours / 7 days`` selector, so Current and
    Voltage always share the window; it also states that older data may be
    aggregated statistics.
    """
    def s(key: str) -> str:
        return readonly_entity(pack, key)

    return {
        "type": "custom:bbc-history-card",
        "title": HISTORY_TITLE,
        "groups": [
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


def setting_row(pack: DashboardPack, meta: SettingMeta) -> Card:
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
    row.update({
        "mode_entity": MODE_ENTITY,
        "basic_writes_entity": BASIC_WRITES_ENTITY,
        "safety_writes_entity": SAFETY_WRITES_ENTITY,
        "pack_entity": readonly_entity(pack, "total_voltage"),
    })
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


def settings_rows(pack: DashboardPack) -> list[Card]:
    """Every settings group as a subsection, in spec §6 order."""
    rows: list[Card] = []
    for group, metas in _groups(SETTINGS_META).items():
        rows.append(_section(group))
        if any(not m.verified for m in metas):
            rows.append(_note(
                "the bridge's decoding of these switches is not confirmed on hardware, so they "
                "are read-only here.", lead=f"{NOT_VERIFIED}:"))
        rows.extend(setting_row(pack, m) for m in metas)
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


def diagnostics_rows(pack: DashboardPack) -> list[Card]:
    """Every diagnostic field, one subsection per group (SET-01)."""
    passive_notes = {
        "Nameplate": _PASSIVE_ABSENT_NAMEPLATE,
        "Temperatures": _PASSIVE_ABSENT_TEMPS,
    }
    rows: list[Card] = []
    for group, metas in _groups(DIAGNOSTICS_META).items():
        rows.append(_section(group))
        rows.extend(row for m in metas if m.source_key != "last_seen"
                    for row in _diagnostic_rows(pack, m))
        if group in passive_notes:
            rows.append(_note(
                f"in passive listening: {_labels(passive_notes[group])}. The JK master does not "
                "request these over the bus; the bridge does not switch to active polling to "
                "fill them.", lead="Not received from this source", when_mode="passive_listening"))
    return rows


def settings_card(pack: DashboardPack) -> Card:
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
        *settings_rows(pack),
        *diagnostics_rows(pack),
    ]}


# --------------------------------------------------------------------------- #
# Views.
# --------------------------------------------------------------------------- #


def _view(title: str, path: str, cards: list[Card]) -> Card:
    return {"title": title, "path": path, "type": "panel",
            "cards": [{"type": "vertical-stack", "cards": cards}]}


def bank_view(packs: Sequence[DashboardPack], *, stale_after_s: int) -> Card:
    bank_card: Card = {
        "type": "custom:bbc-bank-card",
        "bank": {key: bank_entity(oid) for key, oid in BANK_CARD_KEYS.items()},
        "packs": [pack_config(p, stale_after_s=stale_after_s) for p in packs],
    }
    return _view("Bank", "bank", [bank_card, legend("bank")])


def overview_view(packs: Sequence[DashboardPack], *, stale_after_s: int) -> Card:
    card: Card = {"type": "custom:bbc-overview-card",
                  "packs": [pack_config(p, stale_after_s=stale_after_s) for p in packs]}
    return _view("Overview", "overview", [card, legend("overview")])


def capacity_card(pack: DashboardPack, *, navigate: bool, stale_after_s: int,
                  detail: bool = False) -> Card:
    """Per-pack capacity card; ``detail`` on the pack's own page (spec §6)."""
    card: Card = {"type": "custom:bbc-capacity-card",
                  "pack": pack_config(pack, stale_after_s=stale_after_s), "navigate": navigate}
    if detail:
        card["detail"] = True
    return card


def bank_capacity_card() -> Card:
    """"Battery bank capacity" aggregation on top of Capacity (spec §5, CAP-08)."""
    return {"type": "custom:bbc-capacity-card", "mode": "bank",
            "bank": {key: bank_entity(f"bank_{key}") for key in CAPACITY_KEYS}}


def capacity_view(packs: Sequence[DashboardPack], *, stale_after_s: int) -> Card:
    """Spec §5 order: bank aggregation, pack cards, Field + Color legend."""
    cards: list[Card] = [capacity_card(p, navigate=True, stale_after_s=stale_after_s) for p in packs]
    field_legend = legend("capacity")
    if not cards:
        cards.append(_markdown(
            "No packs discovered yet. Packs appear here after the bridge has confirmed them."
        ))
        # Without pack cards the Field legend explains only the bank fields (CAP-10).
        field_legend["bank_only"] = True
    # Otherwise no ``fields`` filter: the legend's default is the Capacity page's field set.
    return _view("Capacity", "capacity", [bank_capacity_card(), *cards, field_legend])


def pack_view(pack: DashboardPack, *, stale_after_s: int) -> Card:
    """Spec §6 binding order: card, history, capacity, settings + details, legend."""
    cards: list[Card] = [
        {"type": "custom:bbc-pack-card", "pack": pack_config(pack, stale_after_s=stale_after_s),
         "navigate": False},
        history_card(pack),
        capacity_card(pack, navigate=False, stale_after_s=stale_after_s, detail=True),
        settings_card(pack),
        legend("pack"),
    ]
    return _view(pack.name, pack.view_path, cards)


def build_bbc(packs: Iterable[DashboardPack], *, stale_after_s: int = DEFAULT_STALE_AFTER_S) -> Card:
    """The whole dashboard (contract C6)."""
    active = active_packs(packs)
    views = [
        bank_view(active, stale_after_s=stale_after_s),
        overview_view(active, stale_after_s=stale_after_s),
        capacity_view(active, stale_after_s=stale_after_s),
        *[pack_view(p, stale_after_s=stale_after_s) for p in active],
    ]
    return {"title": TITLE, "views": views}


def _header(packs: Sequence[DashboardPack]) -> str:
    listed = ", ".join(f"{p.pack_id}=BMS_{p.bus_address}" for p in packs) or "none"
    return (
        "# Generated by jkbms2mqtt (dashboard_bbc.py) — do not edit by hand.\n"
        f"# {TITLE}: YAML-mode dashboard, url path /{URL_PATH}.\n"
        f"# packs: {listed}\n"
    )


def render_bbc(packs: Iterable[DashboardPack], *, stale_after_s: int = DEFAULT_STALE_AFTER_S) -> str:
    packs = list(packs)
    return _header(active_packs(packs)) + dump_yaml(build_bbc(packs, stale_after_s=stale_after_s))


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
              stale_after_s: int = DEFAULT_STALE_AFTER_S) -> bool:
    """Write the dashboard atomically; returns False if the file was already current.

    With ``keep_prev`` the file it replaces is kept as ``<name>.prev`` (rollback).
    """
    text = render_bbc(packs, stale_after_s=stale_after_s)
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
                stale_after_s: int = DEFAULT_STALE_AFTER_S) -> Path:
    """Write ``<config>/jkbms2mqtt/battery_bank_compact.yaml`` (C6), keeping ``.prev``.

    Leaves every other file there alone, including the ``dashboard.yaml`` and
    ``packages/`` an add-on before 3.2 wrote (MIGRATION.md "3.1 → 3.2").
    """
    path = Path(config_dir) / "jkbms2mqtt" / FILE_NAME
    write_bbc(path, packs, keep_prev=True, stale_after_s=stale_after_s)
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
