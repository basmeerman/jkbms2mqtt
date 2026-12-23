"""Home Assistant entities that only the bluetooth protocol has.

Fields the bridge already publishes (``BleField.existing``) keep their entity and
topic: a pack looks the same whether serial, tcp or bluetooth feeds it. The
fields below are new, each with a stable topic under ``<bms_name>/`` and a
unique id ``<bms_name>_device_<key>`` on the same device as every other entity
of the pack:

- BLE-only measurements and statuses (charge status, its elapsed time, the
  balancer status text, recovery countdowns, …): ``<bms_name>/<key>``;
- BLE-only settings: a read-only twin at ``<bms_name>/control/<key>`` and, when
  the setting is writable over BLE, a ``…_control`` number / switch gated by
  its write tier, exactly like the RS485 settings (``mqtt.discovery_for_control``);
- the BLE link of each pack (state, RSSI, reconnects), when its settings and
  device info were last read, the settings the bridge will not write to it
  (``unsupported_settings``), and the gateway's health on
  the bridge device.

All built from ``protocol.jk_ble.FIELDS``; nothing here decodes.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, Final

from jkbms2mqtt.entities import Component, control_name, control_object_id
from jkbms2mqtt.entity_ids import BLE_LINK_NAMES
from jkbms2mqtt.mqtt import (
    BRIDGE_AVAILABILITY_TOPIC,
    DiscoveryMessage,
    _base_payload,
    _discovery_topic,
    _gate_on_tier,
    bridge_device_info,
)
from jkbms2mqtt.protocol.jk_ble import (
    FIELDS,
    FRAME_DEVICE_INFO,
    FRAME_SETTINGS,
    BleField,
    Value,
    Variant,
    bms_clock_utc,
    command_supported,
    writable_fields,
)

# One gateway: these topics and ids. With more, each gateway's own
# (``gateway_status_topic`` …, keyed by its gateway id).
GATEWAY_STATUS_TOPIC: Final = "jkbms2mqtt/ble_gateway/status"
GATEWAY_HEALTH_TOPIC: Final = "jkbms2mqtt/ble_gateway/health"
GATEWAY_DEVICE_PREFIX: Final = "jkbms2mqtt_bridge_ble_gateway"


def gateway_status_topic(gateway_id: str | None = None) -> str:
    """The gateway's retained status; ``None``: the one gateway of a single-gateway setup."""
    return GATEWAY_STATUS_TOPIC if gateway_id is None else f"jkbms2mqtt/ble_gateway/{gateway_id}/status"


def gateway_health_topic(gateway_id: str | None = None) -> str:
    """The gateway's health; ``None`` as ``gateway_status_topic``."""
    return GATEWAY_HEALTH_TOPIC if gateway_id is None else f"jkbms2mqtt/ble_gateway/{gateway_id}/health"


def new_fields() -> tuple[BleField, ...]:
    """One row per BLE-only key that has an entity, in catalog order."""
    seen: dict[str, BleField] = {}
    for f in FIELDS:
        if f.existing is None and f.ha is not None and f.key not in seen:
            seen[f.key] = f
    return tuple(seen.values())


def topic_suffix(f: BleField) -> str:
    return f"control/{f.key}" if f.setting else f.key


def _component(f: BleField) -> Component:
    return Component.BINARY_SENSOR if f.ha == "binary_sensor" else Component.SENSOR


def _read_only(f: BleField, bms_name: str, prefix: str) -> DiscoveryMessage:
    component = _component(f)
    payload = _base_payload(
        bms_name, component=component, object_id=f.key, name=f.label,
        topic_suffix=topic_suffix(f),
        entity_category="diagnostic" if (f.setting or f.category) else None,
    )
    if f.unit and component is Component.SENSOR and f.kind == "number":
        payload["unit_of_measurement"] = f.unit
        payload["suggested_display_precision"] = f.decimals
    if f.device_class:
        payload["device_class"] = f.device_class
    if f.state_class:
        payload["state_class"] = f.state_class
    if component is Component.BINARY_SENSOR:
        payload["payload_on"] = "ON"
        payload["payload_off"] = "OFF"
    return DiscoveryMessage(_discovery_topic(prefix, component, bms_name, f.key), payload)


def _text(f: BleField, bms_name: str, prefix: str) -> DiscoveryMessage:
    assert f.text_key is not None
    payload = _base_payload(
        bms_name, component=Component.SENSOR, object_id=f.text_key, name=f"{f.label} text",
        topic_suffix=f.text_key, entity_category=f.category,
    )
    return DiscoveryMessage(_discovery_topic(prefix, Component.SENSOR, bms_name, f.text_key), payload)


def _control(f: BleField, bms_name: str, prefix: str) -> DiscoveryMessage:
    w = f.write
    assert w is not None
    is_bool = f.kind in ("bool", "flag")
    component = Component.SWITCH if is_bool else Component.NUMBER
    object_id = control_object_id(f.key)
    payload = _base_payload(
        bms_name, component=component, object_id=object_id, name=control_name(f.label),
        topic_suffix=topic_suffix(f), entity_category="config",
    )
    payload["command_topic"] = f"{bms_name}/{topic_suffix(f)}/set"
    _gate_on_tier(payload, w.tier)
    if is_bool:
        payload.update(payload_on="ON", payload_off="OFF", state_on="ON", state_off="OFF")
    else:
        payload.update(min=w.minimum, max=w.maximum, step=w.step, mode="box")
        if f.unit:
            payload["unit_of_measurement"] = f.unit
    return DiscoveryMessage(_discovery_topic(prefix, component, bms_name, object_id), payload)


# When the bridge last received a settings / device-info frame of the pack: the
# age of every setting read back from that frame (a retained setting is only
# republished when it changes, so its own state says nothing about the read).
READ_TIME_KEYS: Final[dict[int, str]] = {
    FRAME_SETTINGS: "settings_last_read",
    FRAME_DEVICE_INFO: "device_info_last_read",
}
# Writable settings the bridge refuses for this pack (OWNER_DECISIONS_V3
# "Owner decisions 2026-12-17"): commands absent from the BMS's
# supported-commands bitmask, or every setting of a JK02_24S pack (no write
# table ported). State = how many; attributes ``keys`` + ``reason``.
UNSUPPORTED_KEY: Final = "unsupported_settings"
NOT_SUPPORTED_REASON: Final = "Not supported by this BMS"
LAYOUT_READ_ONLY_REASON: Final = "Read-only: writes are not supported for the JK02_24S frame layout"

# The gateway that serves the pack now (its gateway id).
GATEWAY_KEY: Final = "ble_gateway"

_LINK_ENTITIES: Final = (
    ("ble_link", None, None, None),
    ("ble_rssi", "signal_strength", "dBm", "measurement"),
    ("ble_reconnects", None, None, "total_increasing"),
    (GATEWAY_KEY, None, None, None),
    (READ_TIME_KEYS[FRAME_SETTINGS], "timestamp", None, None),
    (READ_TIME_KEYS[FRAME_DEVICE_INFO], "timestamp", None, None),
    (UNSUPPORTED_KEY, None, None, None),
)


def unsupported_attributes_topic(bms_name: str) -> str:
    return f"{bms_name}/{UNSUPPORTED_KEY}/attributes"


def ble_discovery_messages(bms_name: str, *, discovery_prefix: str) -> list[DiscoveryMessage]:
    """Discovery of every BLE-only entity of one pack."""
    out: list[DiscoveryMessage] = []
    for f in new_fields():
        out.append(_read_only(f, bms_name, discovery_prefix))
        if f.text_key is not None:
            out.append(_text(f, bms_name, discovery_prefix))
        if f.write is not None:
            out.append(_control(f, bms_name, discovery_prefix))
    for object_id, device_class, unit, state_class in _LINK_ENTITIES:
        name = BLE_LINK_NAMES[object_id]
        payload = _base_payload(
            bms_name, component=Component.SENSOR, object_id=object_id, name=name,
            topic_suffix=object_id, entity_category="diagnostic",
        )
        # Link entities stay available while the pack is not: they explain why.
        payload["availability"] = [{"topic": BRIDGE_AVAILABILITY_TOPIC}]
        for key, value in (("device_class", device_class), ("unit_of_measurement", unit),
                           ("state_class", state_class)):
            if value is not None:
                payload[key] = value
        if object_id == UNSUPPORTED_KEY:
            payload["json_attributes_topic"] = unsupported_attributes_topic(bms_name)
        out.append(DiscoveryMessage(
            _discovery_topic(discovery_prefix, Component.SENSOR, bms_name, object_id), payload))
    return out


def read_time_message(bms_name: str, frame_type: int, when: datetime) -> tuple[str, str]:
    """``(topic, payload)``: the bridge received a settings / device-info frame at ``when``."""
    return f"{bms_name}/{READ_TIME_KEYS[frame_type]}", when.isoformat(timespec="seconds")


def unsupported_messages(
    bms_name: str, variant: Variant, supported_commands: str | None
) -> list[tuple[str, str]]:
    """The writable settings the bridge refuses for this pack, and why.

    Mirrors the gate of ``ble_writes``: JK02_24S -> every setting; JK02_32S -> the
    settings whose command the BMS does not list (``jk_ble.command_supported``).
    """
    if variant is not Variant.JK02_32S:
        keys = [f.key for f in writable_fields()]
        reason = LAYOUT_READ_ONLY_REASON
    else:
        keys = [f.key for f in writable_fields()
                if f.write is not None and not command_supported(supported_commands, f.write.command)]
        reason = NOT_SUPPORTED_REASON
    attributes = json.dumps({"keys": keys, "reason": reason}, separators=(",", ":"))
    return [(f"{bms_name}/{UNSUPPORTED_KEY}", str(len(keys))),
            (unsupported_attributes_topic(bms_name), attributes)]


def link_unknown_messages(bms_name: str) -> list[tuple[str, str]]:
    """Retained unknown for the read times and the unsupported list (until a frame)."""
    return [
        *((f"{bms_name}/{key}", "None") for key in READ_TIME_KEYS.values()),
        (f"{bms_name}/{UNSUPPORTED_KEY}", "None"),
        (unsupported_attributes_topic(bms_name), "{}"),
        (f"{bms_name}/{GATEWAY_KEY}", "None"),
    ]


def gateway_message(bms_name: str, gateway_id: str) -> tuple[str, str]:
    """``(topic, payload)``: the gateway that serves the pack."""
    return f"{bms_name}/{GATEWAY_KEY}", gateway_id


_GATEWAY_SENSORS: Final = (
    ("uptime_ms", "BLE gateway uptime", "duration", "ms", None),
    ("heap_internal_free", "BLE gateway heap free", "data_size", "B", "measurement"),
    ("heap_internal_min", "BLE gateway heap minimum", "data_size", "B", "measurement"),
    ("heap_internal_block", "BLE gateway largest heap block", "data_size", "B", "measurement"),
    ("psram_free", "BLE gateway PSRAM free", "data_size", "B", "measurement"),
    ("links_connected", "BLE gateway links connected", None, None, "measurement"),
    ("crc_errors", "BLE gateway CRC errors", None, None, "total_increasing"),
    ("frames_published", "BLE gateway frames published", None, None, "total_increasing"),
    ("commands_rejected", "BLE gateway commands rejected", None, None, "total_increasing"),
    ("fw", "BLE gateway firmware", None, None, None),
)


def gateway_discovery_messages(
    *, discovery_prefix: str, gateway_id: str | None = None
) -> list[DiscoveryMessage]:
    """The gateway's status and health, as diagnostics of the bridge device.

    ``gateway_id`` ``None``: the one gateway, with the ids of a single-gateway
    setup. Otherwise ids, names and topics carry the gateway id, one set per gateway.
    """
    out: list[DiscoveryMessage] = []
    prefix, label = GATEWAY_DEVICE_PREFIX, "BLE gateway"
    if gateway_id is not None:
        prefix, label = f"{GATEWAY_DEVICE_PREFIX}_{gateway_id}", f"BLE gateway {gateway_id}"
    status_topic, health_topic = gateway_status_topic(gateway_id), gateway_health_topic(gateway_id)
    status_id = f"{prefix}_status"
    out.append(DiscoveryMessage(
        f"{discovery_prefix}/{Component.BINARY_SENSOR.value}/{status_id}/config",
        {"name": label, "state_topic": status_topic, "unique_id": status_id,
         "device": bridge_device_info(), "availability_topic": BRIDGE_AVAILABILITY_TOPIC,
         "entity_category": "diagnostic", "device_class": "connectivity",
         "payload_on": "online", "payload_off": "offline"},
    ))
    for key, name, device_class, unit, state_class in _GATEWAY_SENSORS:
        unique_id = f"{prefix}_{key}"
        payload: dict[str, Any] = {
            "name": name.replace("BLE gateway", label, 1), "state_topic": health_topic,
            "unique_id": unique_id,
            "value_template": f"{{{{ value_json.{key} }}}}", "device": bridge_device_info(),
            "availability_topic": BRIDGE_AVAILABILITY_TOPIC, "entity_category": "diagnostic",
        }
        for k, v in (("device_class", device_class), ("unit_of_measurement", unit),
                     ("state_class", state_class)):
            if v is not None:
                payload[k] = v
        out.append(DiscoveryMessage(
            f"{discovery_prefix}/{Component.SENSOR.value}/{unique_id}/config", payload))
    return out


def gateway_health_payload(values: dict[str, int | bool | str]) -> str:
    return json.dumps(values, separators=(",", ":"), sort_keys=True)


def format_value(f: BleField, value: Value) -> str:
    """The MQTT payload of a BLE-only field's value."""
    if isinstance(value, bool):
        return "ON" if value else "OFF"
    if f.device_class == "timestamp" and isinstance(value, int):
        when = bms_clock_utc(value)
        return "None" if when is None else when.isoformat(timespec="seconds")
    if isinstance(value, float):
        return f"{value:.{f.decimals}f}"
    return str(value)


def state_messages(
    values: Mapping[str, Value], bms_name: str, frame_type: int
) -> list[tuple[str, str, bool]]:
    """``(topic, payload, retain)`` for the BLE-only fields of one decoded frame.

    Settings are retained like the RS485 settings; measurements are not.
    """
    out: list[tuple[str, str, bool]] = []
    for f in new_fields():
        if f.frame != frame_type or f.key not in values:
            continue
        retain = f.setting or f.frame != 2
        out.append((f"{bms_name}/{topic_suffix(f)}", format_value(f, values[f.key]), retain))
        if f.text_key is not None and f.text_key in values:
            out.append((f"{bms_name}/{f.text_key}", str(values[f.text_key]), retain))
    return out


def unknown_messages(bms_name: str, keys: Iterable[str]) -> list[tuple[str, str]]:
    """Retained ``None`` (Home Assistant: unknown) for BLE-only fields by key."""
    by_key = {f.key: f for f in new_fields()}
    out: list[tuple[str, str]] = []
    for key in keys:
        f = by_key[key]
        out.append((f"{bms_name}/{topic_suffix(f)}", "None"))
        if f.text_key is not None:
            out.append((f"{bms_name}/{f.text_key}", "None"))
    return out


def link_state_messages(bms_name: str, state: str, rssi: int | None,
                        reconnects: int) -> list[tuple[str, str]]:
    return [
        (f"{bms_name}/ble_link", state),
        (f"{bms_name}/ble_rssi", "None" if rssi is None else str(rssi)),
        (f"{bms_name}/ble_reconnects", str(reconnects)),
    ]
