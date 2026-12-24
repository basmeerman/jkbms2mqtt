#!/usr/bin/env python3
"""CI guard: the Battery Bank dashboard must reference exactly the bridge's entities.

The bridge's entity table (``jkbms2mqtt.entities``) is the source of truth for
what gets published. This script enumerates that table, then every entity id
anywhere in the generated Battery Bank dashboard (``dashboard_bbc``), and fails
the build on any drift, per pack:

- each pack-device id must name an entity the bridge publishes for that pack,
  each bridge-device id (``*.jkbms2mqtt_*``) one of the bridge's own entities
  (mode, write tiers, bank sensors, bank usage and capacity);
- every verified pack entity and every per-pack usage/capacity entity
  (contract C8) must appear on every pack page, every bank usage/capacity
  entity on the Capacity page, and DC power must not appear at all (spec UI-01).

So if someone adds, removes, or renames an entity in ``entities.py`` /
``jk_settings.py`` without updating the dashboard, the build goes red.

Every setting is published twice — a read-only ``sensor`` / ``binary_sensor``
twin and a ``number`` / ``switch`` control — and both exist whatever the write
tiers are set to: a tier gates the control's *availability*, not its existence.
The pack page shows both, so the check is tier-free.

Entity ids come from the entity names via Home Assistant's slug rule
(``jkbms2mqtt.entity_ids``), so a description edit changes an id. This check
works on object ids and therefore catches *set* drift, not slug drift.

The dashboard is generated for packs at addresses 0..6, so BMS_0 is covered
(DISC-02). The per-pack C8 entities belong to the pack identity, not the
address: ``sensor.jkbms2mqtt_<pack_id>_<object_id>`` (the discovery
``default_entity_id``, ``jkbms2mqtt.usage_entities.pack_entity_id``); each pack
page must show its own pack's and no other pack's.

Both protocol variants are checked: ``serial`` (= ``tcp``) and ``bluetooth``.
The bluetooth dashboard must additionally show every bluetooth-only entity of
each pack (``ble_entities``, ids from the discovery names) on its page — an
enum's text twin stands in for the raw enum id.

Exit code 0 = in sync, 1 = drift (prints the offending entities).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from jkbms2mqtt import dashboard_bbc, entity_ids
from jkbms2mqtt.bank_entities import BANK_ENTITIES
from jkbms2mqtt.ble_entities import ble_discovery_messages
from jkbms2mqtt.entities import (
    BRIDGE_DEVICE_NAME,
    BRIDGE_MODE_NAME,
    BRIDGE_SENSORS,
    BRIDGE_TIER_SENSORS,
    CELL_STATS_SENSORS,
    FIXED_SENSORS,
    LIVE_BINARY_SENSORS,
    LIVE_SENSORS,
    PACKED_BIT_ENTITIES,
    WRITABLE_ENTITIES,
    control_object_id,
    expand_cell_entities,
    writable_component,
)
from jkbms2mqtt.protocol import jk_ble
from jkbms2mqtt.protocol.jk_settings import Encoding
from jkbms2mqtt.settings_meta import UI_EXCLUDED_KEYS
from jkbms2mqtt.usage_entities import BANK_USAGE_ENTITIES, PACK_USAGE_ENTITIES, pack_entity_id

HERE = Path(__file__).parent
# Cell count the committed sample is generated with (see the header of the YAML).
CELLS = 16
# Published per-pack entities the Battery Bank pack page intentionally
# leaves out: the lifetime Ah counters. Spec §5 shows energy in kWh and Ah only
# for separately named BMS capacity data; the kWh twins are on the page.
BBC_ALLOW_MISSING: set[tuple[str, str]] = {
    ("sensor", "charged_capacity"),
    ("sensor", "discharged_capacity"),
}

_DOMAINS = "sensor|binary_sensor|number|switch"
# A pack-device entity id: <domain>.bms_<address>_<slug>.
_REF = re.compile(rf"\b({_DOMAINS})\.bms_(\d+)_([a-z0-9_]+)")
_ENTITY_ID = re.compile(rf"^({_DOMAINS})\.[a-z0-9_]+$")
# A pack identity's usage/capacity entity id (C8): sensor.jkbms2mqtt_<pack_id>_<object_id>.
_IDENTITY_REF = re.compile(r"^sensor\.jkbms2mqtt_p\d{3,}_[a-z0-9_]+$")
# Addresses the Battery Bank check generates (BMS_0 included).
BBC_IDS = tuple(range(0, 7))
# entity-id slug -> object_id, the reverse of the slug table.
_BY_SLUG = {slug: object_id for object_id, slug in entity_ids.SLUG.items()}


def bridge_entities() -> set[tuple[str, str]]:
    """The (domain, object_id) set the bridge publishes (verified only).

    Unverified entities (heating / heating_current / packed bits) are hidden by
    default on both sides, so they are excluded here too.
    """
    out: set[tuple[str, str]] = set()
    read_only = (
        *LIVE_SENSORS,
        *LIVE_BINARY_SENSORS,
        *CELL_STATS_SENSORS,
        *FIXED_SENSORS,
        *BRIDGE_SENSORS,
        *expand_cell_entities(CELLS),
    )
    for e in read_only:
        if e.verified:
            out.add((e.component.value, e.object_id))
    for w in WRITABLE_ENTITIES:
        if w.verified:
            is_bool = w.register.encoding is Encoding.BOOL32
            # Both twins exist whatever the tier; the tier gates availability.
            out.add((writable_component(is_bool=is_bool, writable=False).value, w.object_id))
            out.add(
                (
                    writable_component(is_bool=is_bool, writable=True).value,
                    control_object_id(w.object_id),
                )
            )
    return out


def identity_entities(pack_id: str) -> set[str]:
    """Entity ids of one pack identity's usage/capacity sensors (C8), as published."""
    return {pack_entity_id(pack_id, e.object_id) for e in PACK_USAGE_ENTITIES}


def bank_usage_entities() -> set[str]:
    """Entity ids of the bank usage/capacity sensors on the bridge device (C8)."""
    slug = entity_ids.ha_slugify
    return {f"sensor.{BRIDGE_DEVICE_NAME}_{slug(e.name)}" for e in BANK_USAGE_ENTITIES}


def unverified_twins() -> set[tuple[str, str]]:
    """Read-only twins of the unverified packed-bit switches.

    Published only with ``debug_unverified_fields``; the BBC pack page lists
    them as "Not verified" rows without a control (PLAN §2 A1).
    """
    return {("binary_sensor", p.object_id) for p in PACKED_BIT_ENTITIES if not p.verified}


def bridge_device_entities() -> set[str]:
    """Entity ids on the bridge's own device: mode, write tiers, bank sensors (C3, C8)."""
    slug = entity_ids.ha_slugify
    out = {f"sensor.{BRIDGE_DEVICE_NAME}_{slug(BRIDGE_MODE_NAME)}"}
    out |= {f"binary_sensor.{BRIDGE_DEVICE_NAME}_{slug(t.name)}" for t in BRIDGE_TIER_SENSORS}
    out |= {f"sensor.{BRIDGE_DEVICE_NAME}_{slug(e.name)}" for e in BANK_ENTITIES}
    out |= bank_usage_entities()
    return out


def _entity_ids(node: object) -> set[str]:
    """Every string in the YAML tree that has the shape of an entity id."""
    if isinstance(node, dict):
        return set().union(*(_entity_ids(v) for v in node.values()))
    if isinstance(node, list):
        return set().union(*(_entity_ids(v) for v in node))
    if isinstance(node, str) and _ENTITY_ID.match(node):
        return {node}
    return set()


def ble_entities_of(bms_name: str) -> tuple[set[str], set[str]]:
    """Entity ids of a pack's bluetooth-only entities, as ``ble_entities`` publishes
    them (ids from the discovery names, HA's slug rule), and the raw enum ids among
    them (the dashboard shows their text twin instead)."""
    device = entity_ids.ha_slugify(bms_name)
    ids: set[str] = set()
    raw_enums: set[str] = set()
    enum_uids = {f"{bms_name}_device_{f.key}" for f in jk_ble.FIELDS if f.text_key}
    for message in ble_discovery_messages(bms_name, discovery_prefix="homeassistant"):
        if message.payload is None:
            continue
        component = message.topic.split("/")[1]
        eid = f"{component}.{device}_{entity_ids.ha_slugify(str(message.payload['name']))}"
        ids.add(eid)
        if message.payload["unique_id"] in enum_uids:
            raw_enums.add(eid)
    return ids, raw_enums


def _check_bbc(protocol: str = dashboard_bbc.DEFAULT_PROTOCOL) -> bool:
    packs = dashboard_bbc.packs_from_ids(BBC_IDS, CELLS)
    tree = dashboard_bbc.build_bbc(packs, protocol=protocol)
    published = bridge_entities()
    known = published | unverified_twins()
    identities = {p.pack_id: identity_entities(p.pack_id) for p in packs}
    shown_anywhere = set().union(*identities.values())
    excluded = {(d, o) for d, o in bridge_entities() if o in UI_EXCLUDED_KEYS}
    bridge_ids = bridge_device_entities()
    problems: list[str] = []
    ble = {p.bms_name: ble_entities_of(p.bms_name) for p in packs} if protocol == "bluetooth" else {}
    ble_ids = set().union(*(ids for ids, _ in ble.values()))

    for eid in sorted(_entity_ids(tree)):
        if eid in ble_ids:
            continue
        if _IDENTITY_REF.fullmatch(eid) is not None:
            if eid not in shown_anywhere:
                problems.append(f"    - {eid} — no such pack identity sensor (C8)")
            continue
        m = _REF.fullmatch(eid)
        if m is None:
            if eid not in bridge_ids:
                problems.append(f"    - {eid} — not a pack or bridge entity")
            continue
        domain, n, slug = m.groups()
        ref = (domain, _BY_SLUG.get(slug, slug))
        if int(n) not in BBC_IDS:
            problems.append(f"    - {eid} — no pack at address {n}")
        elif ref in excluded:
            problems.append(f"    - {eid} — never shown in the UI (spec UI-01)")
        elif ref not in known:
            problems.append(f"    - {eid} — on the dashboard, not published")

    on_capacity = _entity_ids(tree["views"][2])
    for eid in sorted(bank_usage_entities() - on_capacity):
        problems.append(f"    + {eid} — published, not on the Capacity page")

    for pack, view in zip(packs, tree["views"][3:], strict=True):
        shown = {
            (m.group(1), _BY_SLUG.get(m.group(3), m.group(3)))
            for eid in _entity_ids(view) if (m := _REF.fullmatch(eid)) and m.group(2) == str(pack.bus_address)
        }
        for domain, oid in sorted(published - excluded - BBC_ALLOW_MISSING - shown):
            problems.append(f"    + {domain}.<bms>_{oid} — published, not on page {view['path']}")
        if pack.bms_name in ble:
            ids, raw_enums = ble[pack.bms_name]
            for eid in sorted(ids - raw_enums - _entity_ids(view)):
                problems.append(f"    + {eid} — published (bluetooth), not on page {view['path']}")
        on_page = {eid for eid in _entity_ids(view) if _IDENTITY_REF.fullmatch(eid)}
        allowed_missing = {pack_entity_id(pack.pack_id, o) for _, o in BBC_ALLOW_MISSING}
        for eid in sorted(identities[pack.pack_id] - allowed_missing - on_page):
            problems.append(f"    + {eid} — published, not on page {view['path']}")
        for eid in sorted(on_page - identities[pack.pack_id]):
            problems.append(f"    - {eid} — another pack's sensor on page {view['path']}")

    if not problems:
        print(f"OK ({protocol}): Battery Bank references only published entities "
              f"({len(packs)} packs, every verified pack entity on each pack page).")
        return True
    print(f"BATTERY BANK COMPACT DRIFT ({protocol}):")
    print("\n".join(problems))
    return False


def main() -> int:
    # serial and tcp render the same dashboard; bluetooth adds its own entities.
    results = [_check_bbc(p) for p in ("serial", "bluetooth")]
    if all(results):
        return 0
    print(
        "\nFix: update the generator (jkbms2mqtt/dashboard_bbc.py) to match the "
        "bridge's entity table, regenerate, and commit. If an omission is "
        "intentional, add it to BBC_ALLOW_MISSING with a reason."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
