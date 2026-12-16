"""BLE-only entities: stable ids on the pack's device, no clash with the
RS485 entities, controls only for settings (never for actions)."""

from __future__ import annotations

import json

from jkbms2mqtt.ble_entities import (
    ble_discovery_messages,
    format_value,
    gateway_discovery_messages,
    link_state_messages,
    new_fields,
    state_messages,
    unknown_messages,
)
from jkbms2mqtt.config import Settings
from jkbms2mqtt.entities import all_read_only_entities, control_object_id
from jkbms2mqtt.mqtt import build_discovery_messages, tier_topic
from jkbms2mqtt.protocol import jk_ble
from jkbms2mqtt.protocol.jk_settings import WriteTier


def _configs(bms: str = "BMS_3") -> dict[str, dict[str, object]]:
    out = {}
    for m in ble_discovery_messages(bms, discovery_prefix="homeassistant"):
        assert m.payload is not None
        out[m.topic] = m.payload
    return out


def test_ids_do_not_clash_with_existing_entities() -> None:
    existing = {
        json.loads(json.dumps(m.payload))["unique_id"]
        for m in build_discovery_messages(settings=Settings(), bms_name="BMS_3", cell_count=32)
        if m.payload is not None
    }
    existing |= {f"BMS_3_device_{e.object_id}" for e in all_read_only_entities(32)}
    ids = [p["unique_id"] for p in _configs().values()]
    assert len(ids) == len(set(ids))
    assert not set(ids) & existing


def test_same_device_as_the_pack() -> None:
    for payload in _configs().values():
        assert payload["device"] == {"identifiers": ["BMS_3_device"], "name": "BMS_3",
                                     "manufacturer": "JIKONG", "model": "JK-BMS"}


def test_priority_fields_exist() -> None:
    ids = {p["unique_id"] for p in _configs().values()}
    for key in ("charge_status", "charge_status_id", "charge_status_elapsed_s", "balancer_status",
                "balancer_status_id", "cell_request_charge_voltage_time",
                "cell_request_float_voltage_time", "re_bulk_soc", "ble_link", "ble_rssi"):
        assert f"BMS_3_device_{key}" in ids, key
    assert "BMS_3_device_cell_request_charge_voltage_time_control" in ids


def test_controls_are_tier_gated_settings_only() -> None:
    writable = {f.key: f for f in jk_ble.writable_fields()}
    controls = [p for p in _configs().values() if "command_topic" in p]
    assert controls
    for payload in controls:
        key = str(payload["unique_id"]).removeprefix("BMS_3_device_").removesuffix("_control")
        f = writable[key]
        assert f.write is not None and f.write.command not in jk_ble.DENIED_COMMANDS
        assert payload["command_topic"] == f"BMS_3/control/{key}/set"
        assert {"topic": tier_topic(f.write.tier)} in payload["availability"]  # type: ignore[operator]
        assert payload["unique_id"] == f"BMS_3_device_{control_object_id(key)}"


def test_no_control_for_actions_or_communication() -> None:
    ids = {str(p["unique_id"]) for p in _configs().values() if "command_topic" in p}
    for key in ("emergency_button_trigger_switch", "gps_locked_charging_switch",
                "multiplexed_port_rs485", "uart1_protocol_id", "can_protocol_id",
                "emergency_duration", "device_address"):
        assert f"BMS_3_device_{key}_control" not in ids


def test_new_writable_tiers() -> None:
    tiers = {f.key: f.write.tier for f in new_fields() if f.write}
    assert tiers["cell_request_charge_voltage_time"] is WriteTier.BASIC
    assert tiers["heating_switch"] is WriteTier.SAFETY
    assert tiers["discharge_undertemperature_protection"] is WriteTier.SAFETY


def test_gateway_entities_on_the_bridge_device() -> None:
    messages = gateway_discovery_messages(discovery_prefix="homeassistant")
    ids = [m.payload["unique_id"] for m in messages if m.payload]
    assert "jkbms2mqtt_bridge_ble_gateway_status" in ids
    assert all(m.payload and m.payload["device"]["identifiers"] == ["jkbms2mqtt_bridge"]  # type: ignore[index]
               for m in messages)


def test_state_messages_and_formatting() -> None:
    values: dict[str, jk_ble.Value] = {
        "charge_status_id": 1, "charge_status": "Absorption", "charge_status_elapsed_s": 115,
        "precharging": False, "bms_clock": 0, "detail_log_entry_count": 3,
    }
    out = {t: (p, r) for t, p, r in state_messages(values, "BMS_3", jk_ble.FRAME_CELL_INFO)}
    assert out["BMS_3/charge_status"] == ("Absorption", False)
    assert out["BMS_3/charge_status_id"] == ("1", False)
    assert out["BMS_3/precharging"] == ("OFF", False)
    assert out["BMS_3/bms_clock"] == ("None", False)
    settings = state_messages({"cell_request_charge_voltage_time": 5.0}, "BMS_3",
                              jk_ble.FRAME_DEVICE_INFO)
    assert settings == [("BMS_3/control/cell_request_charge_voltage_time", "5.0", True)]
    clock = jk_ble.field_by_key("bms_clock")
    assert format_value(clock, 1) == "2019-12-31T16:00:01+00:00"


def test_unknown_and_link_messages() -> None:
    assert unknown_messages("BMS_3", ["charge_status_id"]) == [
        ("BMS_3/charge_status_id", "None"), ("BMS_3/charge_status", "None")]
    assert link_state_messages("BMS_3", "connected", -60, 2)[1] == ("BMS_3/ble_rssi", "-60")
