"""Home Assistant entity ids of the bridge's entities, derived from the entity table.

Standard library only, so the dashboard generator, ``ha-dashboards/check_entities.py`` and
the history import can name entities without the bridge's runtime dependencies
(issue #24).

## Entity-id naming

The bridge suggests no entity id for a pack's entities. MQTT entities carry
``has_entity_name``, so Home Assistant derives ``<domain>.<device name>_<entity name>``
by slugifying the device name (``BMS_<n>``) and the discovery ``name``. Every id here
is therefore ``<domain>.bms_<n>_<name slug>``, computed from the entity table — the
single source of truth.

An install that registered its entities under an older build keeps those ids (HA
never renames an existing entity); ``scripts/rename_entities.py`` migrates such an
install to this scheme.

(Split from the pre-3.2 ``dashboard.py`` generator, which was removed with the old
JK-BMS dashboard.)
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from jkbms2mqtt.entities import (
    BRIDGE_DEVICE_NAME,
    BRIDGE_MODE_NAME,
    BRIDGE_SENSORS,
    CELL_STATS_SENSORS,
    FIXED_SENSORS,
    LIVE_BINARY_SENSORS,
    LIVE_SENSORS,
    PACKED_BIT_ENTITIES,
    WRITABLE_ENTITIES,
    control_name,
    control_object_id,
    expand_cell_entities,
    writable_component,
)
from jkbms2mqtt.protocol.jk_ble import field_by_key
from jkbms2mqtt.protocol.jk_modbus import MAX_CELLS
from jkbms2mqtt.protocol.jk_settings import Encoding, WriteTier


def ha_slugify(text: str) -> str:
    """Slugify a name the way Home Assistant builds an entity id from it."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", ascii_text.lower()).strip("_")


def _slug_table() -> dict[str, str]:
    """``object_id`` -> entity-id slug, for every entity the bridge publishes."""
    read_only = (
        *LIVE_SENSORS, *LIVE_BINARY_SENSORS, *CELL_STATS_SENSORS,
        *FIXED_SENSORS, *BRIDGE_SENSORS, *expand_cell_entities(MAX_CELLS),
    )
    table = {e.object_id: ha_slugify(e.description) for e in read_only}
    table.update({w.object_id: ha_slugify(w.description) for w in WRITABLE_ENTITIES})
    table.update({p.object_id: ha_slugify(p.bit.description) for p in PACKED_BIT_ENTITIES})
    # Each setting also has a control twin, published while its write tier is
    # on, with its own name and therefore its own entity id.
    table.update(
        {
            control_object_id(w.object_id): ha_slugify(control_name(w.description))
            for w in WRITABLE_ENTITIES
        }
    )
    table.update(
        {
            control_object_id(p.object_id): ha_slugify(control_name(p.bit.description))
            for p in PACKED_BIT_ENTITIES
        }
    )
    return table


SLUG: Final[dict[str, str]] = _slug_table()


def device_ent(domain: str, device_name: str, key: str) -> str:
    """Entity id of ``key`` on the HA device named ``device_name`` (e.g. ``BMS_0``)."""
    return f"{domain}.{ha_slugify(device_name)}_{SLUG[key]}"


def sensor(n: int, key: str) -> str:
    """``device_ent`` of a ``sensor`` on the default device name ``BMS_<n>``."""
    return device_ent("sensor", f"BMS_{n}", key)


def binsensor(n: int, key: str) -> str:
    """``device_ent`` of a ``binary_sensor`` on the default device name ``BMS_<n>``."""
    return device_ent("binary_sensor", f"BMS_{n}", key)


_WRITABLES = {w.object_id: w for w in WRITABLE_ENTITIES}


def setting(n: int, object_id: str, *, writable: bool) -> str:
    """``device_setting`` for the default device name ``BMS_<n>``."""
    return device_setting(f"BMS_{n}", object_id, writable=writable)


def device_setting(device_name: str, object_id: str, *, writable: bool) -> str:
    """Entity id of a writable setting: its read-only twin or its control.

    The bridge publishes two entities per setting: a read-only ``sensor`` /
    ``binary_sensor`` that always exists, and a ``number`` / ``switch``
    control. Both exist permanently; the write tier gates only whether the
    control is available. Callers pick which id a row should carry.
    """
    w = _WRITABLES[object_id]
    is_bool = w.register.encoding is Encoding.BOOL32
    domain = writable_component(is_bool=is_bool, writable=writable).value
    key = control_object_id(object_id) if writable else object_id
    return device_ent(domain, device_name, key)


_PACKED_BITS = {p.object_id: p for p in PACKED_BIT_ENTITIES}


def device_packed_bit(device_name: str, object_id: str, *, writable: bool) -> str:
    """Entity id of a packed-bit toggle: ``binary_sensor`` twin or ``switch`` control."""
    if object_id not in _PACKED_BITS:
        raise KeyError(object_id)
    domain = writable_component(is_bool=True, writable=writable).value
    key = control_object_id(object_id) if writable else object_id
    return device_ent(domain, device_name, key)


# The bridge's operating-mode sensor: device "jkbms2mqtt" + entity "Mode".
MODE_SENSOR: Final = f"sensor.{BRIDGE_DEVICE_NAME}_{ha_slugify(BRIDGE_MODE_NAME)}"


def tier_sensor(tier: WriteTier) -> str:
    """Entity id of the bridge sensor reporting whether a write tier is on."""
    return f"binary_sensor.{BRIDGE_DEVICE_NAME}_{tier.value}_writes"


# -- bluetooth-only entities (``ble_entities``) ------------------------------------------------
# Same naming rule: ``<domain>.<device slug>_<slug of the discovery name>``; the
# names come from the ``jk_ble`` catalog labels and the table below, which
# ``ble_entities`` publishes. tests/unit/test_dashboard_ble.py checks every id
# against the discovery payloads.

BLE_LINK_NAMES: Final[dict[str, str]] = {
    "ble_link": "BLE link",
    "ble_rssi": "BLE RSSI",
    "ble_reconnects": "BLE reconnects",
    "ble_gateway": "BLE gateway",
    "settings_last_read": "Settings last read",
    "device_info_last_read": "Device info last read",
    "unsupported_settings": "Unsupported settings",
}


def ble_link_entity(device_name: str, object_id: str) -> str:
    """``sensor`` id of a pack's BLE link / read-time / unsupported-settings entity."""
    return f"sensor.{ha_slugify(device_name)}_{ha_slugify(BLE_LINK_NAMES[object_id])}"


def ble_field_entity(device_name: str, key: str, *, part: str = "state") -> str:
    """Entity id of a BLE-only catalog field (``jk_ble.FIELDS`` row with ``ha``).

    ``part``: ``state`` — its sensor / binary_sensor (a setting's read-only
    twin); ``text`` — the text sensor of an enum (``text_key``); ``control`` —
    the number / switch of a writable setting.
    """
    f = field_by_key(key)
    if f.existing is not None or f.ha is None:
        raise KeyError(key)
    device = ha_slugify(device_name)
    if part == "text":
        if f.text_key is None:
            raise KeyError(key)
        return f"sensor.{device}_{ha_slugify(f'{f.label} text')}"
    if part == "control":
        if f.write is None:
            raise KeyError(key)
        domain = "switch" if f.kind in ("bool", "flag") else "number"
        return f"{domain}.{device}_{ha_slugify(control_name(f.label))}"
    return f"{f.ha}.{device}_{ha_slugify(f.label)}"
