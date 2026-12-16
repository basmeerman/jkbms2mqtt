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
- the BLE link of each pack (state, RSSI, reconnects) and the gateway's health on
  the bridge device.

All built from ``protocol.jk_ble.FIELDS``; nothing here decodes.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any, Final

from jkbms2mqtt.entities import Component, control_name, control_object_id
from jkbms2mqtt.mqtt import (
    BRIDGE_AVAILABILITY_TOPIC,
    DiscoveryMessage,
    _base_payload,
    _discovery_topic,
    _gate_on_tier,
    bridge_device_info,
)
from jkbms2mqtt.protocol.jk_ble import FIELDS, BleField, Value, bms_clock_utc

GATEWAY_STATUS_TOPIC: Final = "jkbms2mqtt/ble_gateway/status"
GATEWAY_HEALTH_TOPIC: Final = "jkbms2mqtt/ble_gateway/health"
GATEWAY_DEVICE_PREFIX: Final = "jkbms2mqtt_bridge_ble_gateway"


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


_LINK_ENTITIES: Final = (
    ("ble_link", "BLE link", None, None, None),
    ("ble_rssi", "BLE RSSI", "signal_strength", "dBm", "measurement"),
    ("ble_reconnects", "BLE reconnects", None, None, "total_increasing"),
)


def ble_discovery_messages(bms_name: str, *, discovery_prefix: str) -> list[DiscoveryMessage]:
    """Discovery of every BLE-only entity of one pack."""
    out: list[DiscoveryMessage] = []
    for f in new_fields():
        out.append(_read_only(f, bms_name, discovery_prefix))
        if f.text_key is not None:
            out.append(_text(f, bms_name, discovery_prefix))
        if f.write is not None:
            out.append(_control(f, bms_name, discovery_prefix))
    for object_id, name, device_class, unit, state_class in _LINK_ENTITIES:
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
        out.append(DiscoveryMessage(
            _discovery_topic(discovery_prefix, Component.SENSOR, bms_name, object_id), payload))
    return out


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


def gateway_discovery_messages(*, discovery_prefix: str) -> list[DiscoveryMessage]:
    """The gateway's status and health, as diagnostics of the bridge device."""
    out: list[DiscoveryMessage] = []
    status_id = f"{GATEWAY_DEVICE_PREFIX}_status"
    out.append(DiscoveryMessage(
        f"{discovery_prefix}/{Component.BINARY_SENSOR.value}/{status_id}/config",
        {"name": "BLE gateway", "state_topic": GATEWAY_STATUS_TOPIC, "unique_id": status_id,
         "device": bridge_device_info(), "availability_topic": BRIDGE_AVAILABILITY_TOPIC,
         "entity_category": "diagnostic", "device_class": "connectivity",
         "payload_on": "online", "payload_off": "offline"},
    ))
    for key, name, device_class, unit, state_class in _GATEWAY_SENSORS:
        unique_id = f"{GATEWAY_DEVICE_PREFIX}_{key}"
        payload: dict[str, Any] = {
            "name": name, "state_topic": GATEWAY_HEALTH_TOPIC, "unique_id": unique_id,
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
