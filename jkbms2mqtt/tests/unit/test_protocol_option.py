"""WP1: one protocol per bridge (``serial`` / ``tcp`` / ``bluetooth``) and the
migration of the 3.2 ``connection.transport`` option (OWNER_DECISIONS_V3 D1)."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from pydantic import ValidationError

from jkbms2mqtt.catalog import Catalog
from jkbms2mqtt.config import (
    Protocol,
    Settings,
    Topology,
    Transport,
    flatten_options,
    load_settings,
)
from jkbms2mqtt.mqtt import mode_state_message, tier_state_messages
from jkbms2mqtt.options_migration import migrate, migrated_options

KEY = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"


def _ble(**extra: Any) -> Settings:
    options: dict[str, Any] = {"protocol": "bluetooth", "ble_gateway_id": "jk-gw", "bms_ids": [0, 2]}
    options.update(extra)
    return Settings.model_validate(options)


class TestProtocol:
    def test_default_is_tcp_active_polling(self) -> None:
        s = Settings()
        assert s.protocol is Protocol.TCP
        assert s.transport is Transport.TCP_GATEWAY
        assert s.mode == "active_polling"
        assert not s.bluetooth

    def test_serial_maps_to_the_usb_transport(self) -> None:
        s = Settings(protocol=Protocol.SERIAL)
        assert s.transport is Transport.USB_SERIAL

    def test_serial_and_tcp_keep_the_passive_sub_choice(self) -> None:
        for protocol in (Protocol.SERIAL, Protocol.TCP):
            s = Settings(protocol=protocol, topology=Topology.PASSIVE_LISTENING)
            assert s.passive
            assert s.mode == "passive_listening"

    def test_bluetooth_is_never_passive_and_has_no_transport(self) -> None:
        s = _ble(topology="passive_listening")
        assert s.bluetooth
        assert not s.passive
        assert s.mode == "bluetooth"
        with pytest.raises(ValueError, match="no RS485 transport"):
            _ = s.transport

    def test_bluetooth_requires_a_gateway_id(self) -> None:
        with pytest.raises(ValidationError, match="gateway_id"):
            Settings.model_validate({"protocol": "bluetooth", "bms_ids": [1]})
        with pytest.raises(ValidationError, match="gateway_id"):
            _ble(ble_gateway_id="gw/+")

    def test_bluetooth_requires_the_address_list(self) -> None:
        with pytest.raises(ValidationError, match="bms_ids"):
            _ble(bms_ids=[])

    def test_bluetooth_accepts_address_0_and_writes(self) -> None:
        s = _ble(bms_ids=[0, 2, 3, 4, 5, 6], enable_basic_writes=True)
        assert s.bms_ids == [0, 2, 3, 4, 5, 6]

    def test_command_key_must_be_32_bytes_hex_and_is_never_echoed(self) -> None:
        with pytest.raises(ValidationError) as info:
            _ble(ble_command_key="not-a-key-but-a-secret")
        assert "not-a-key-but-a-secret" not in str(info.value)
        assert "64 hex" in str(info.value)

    def test_command_key_is_secret_in_repr(self) -> None:
        s = _ble(ble_command_key=KEY)
        assert KEY not in repr(s)
        assert KEY not in str(s.model_dump())
        assert s.ble_writes_possible

    def test_writes_impossible_without_key(self) -> None:
        assert not _ble().ble_writes_possible
        assert not Settings(ble_command_key=KEY).ble_writes_possible  # tcp: not bluetooth

    def test_validation_errors_never_show_input(self) -> None:
        with pytest.raises(ValidationError) as info:
            Settings.model_validate({"mqtt_password": "hunter2", "gateway_port": 0})
        assert "hunter2" not in str(info.value)


class TestLegacyTransport:
    @pytest.mark.parametrize(
        ("transport", "protocol"),
        [("tcp_gateway", Protocol.TCP), ("usb_serial", Protocol.SERIAL),
         (Transport.USB_SERIAL, Protocol.SERIAL)],
    )
    def test_transport_becomes_protocol(self, transport: object, protocol: Protocol) -> None:
        assert Settings.model_validate({"transport": transport}).protocol is protocol

    def test_agreeing_protocol_is_fine(self) -> None:
        s = Settings.model_validate({"transport": "usb_serial", "protocol": Protocol.SERIAL})
        assert s.protocol is Protocol.SERIAL

    def test_disagreeing_protocol_is_an_error(self) -> None:
        with pytest.raises(ValidationError, match="disagree"):
            Settings.model_validate({"transport": "usb_serial", "protocol": "bluetooth"})

    def test_unknown_transport_is_an_error(self) -> None:
        with pytest.raises(ValidationError, match="transport"):
            Settings.model_validate({"transport": "carrier_pigeon"})

    def test_grouped_transport_is_still_read(self) -> None:
        flat = flatten_options({"connection": {"transport": "usb_serial"}})
        assert Settings.model_validate(flat).protocol is Protocol.SERIAL

    def test_env_transport(self) -> None:
        s = load_settings(options={}, env={"JKBMS2MQTT_TRANSPORT": "usb_serial"})
        assert s.protocol is Protocol.SERIAL

    def test_env_keeps_key_and_gateway_as_strings(self) -> None:
        digits = "1" * 64
        s = load_settings(options={}, env={
            "JKBMS2MQTT_PROTOCOL": "bluetooth", "JKBMS2MQTT_BLE_GATEWAY_ID": "1234",
            "JKBMS2MQTT_BLE_COMMAND_KEY": digits, "JKBMS2MQTT_BMS_IDS": "0,2",
        })
        assert s.ble_gateway_id == "1234"
        assert s.ble_command_key.get_secret_value() == digits

    def test_grouped_bluetooth_options(self) -> None:
        flat = flatten_options({
            "connection": {"protocol": "bluetooth"},
            "bus": {"bms_ids": "0,2"},
            "bluetooth": {"gateway_id": "gw", "command_key": KEY, "frame_stale_s": 20},
        })
        s = Settings.model_validate(flat)
        assert (s.ble_gateway_id, s.ble_frame_stale_s) == ("gw", 20)


# What the Supervisor reports on the first start after upgrading 3.2 -> 3.3: the
# stored 3.2 group (transport) replaces the new default group.
STORED_3_2 = {
    "connection": {"transport": "usb_serial", "gateway_host": "192.168.1.100",
                   "gateway_port": 502, "serial_device": "/dev/ttyACM0"},
    "bus": {"topology": "passive_listening", "bms_ids": "0,2,3", "bms_name_prefix": "BMS"},
}


class TestMigration:
    def test_grouped_transport_is_migrated(self) -> None:
        out = migrated_options(STORED_3_2)
        assert out is not None
        assert out["connection"] == {"protocol": "serial", "gateway_host": "192.168.1.100",
                                     "gateway_port": 502, "serial_device": "/dev/ttyACM0"}
        # The sub-choice stays: passive listening on serial.
        assert out["bus"]["topology"] == "passive_listening"

    def test_user_transport_wins_over_a_default_protocol(self) -> None:
        stored = {"connection": {"protocol": "tcp", "transport": "usb_serial"}}
        out = migrated_options(stored)
        assert out is not None
        assert out["connection"] == {"protocol": "serial"}

    def test_migrated_settings_are_the_same(self) -> None:
        out = migrated_options(STORED_3_2)
        assert out is not None
        before = Settings.model_validate(flatten_options(STORED_3_2))
        after = Settings.model_validate(flatten_options(out))
        assert after == before
        assert after.protocol is Protocol.SERIAL
        assert after.passive

    def test_unknown_transport_leaves_protocol(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.WARNING):
            out = migrated_options({"connection": {"transport": "x", "protocol": "tcp"}})
        assert out is not None
        assert out["connection"] == {"protocol": "tcp"}
        assert "unknown transport" in caplog.text

    def test_already_migrated_needs_nothing(self) -> None:
        assert migrated_options({"connection": {"protocol": "bluetooth"}}) is None

    def test_migrate_saves_the_grouped_migration(self, caplog: pytest.LogCaptureFixture) -> None:
        posted: list[dict[str, Any]] = []

        class _Response:
            status = 200

            def __init__(self, body: bytes) -> None:
                self._body = body

            def __enter__(self) -> _Response:
                return self

            def __exit__(self, *_: object) -> None:
                return None

            def read(self) -> bytes:
                return self._body

        def opener(request: Any) -> _Response:
            if request.get_method() == "POST":
                posted.append(json.loads(request.data))
                return _Response(b"{}")
            return _Response(json.dumps({"data": {"options": STORED_3_2}}).encode())

        with caplog.at_level(logging.INFO):
            out = migrate("token", opener=opener, sleeper=lambda _: None)
        assert out is not None
        assert posted[0]["options"]["connection"]["protocol"] == "serial"
        assert "transport -> connection.protocol" in caplog.text


class TestBridgeState:
    def test_mode_sensor_says_bluetooth(self) -> None:
        assert mode_state_message(_ble()) == ("jkbms2mqtt/mode", "bluetooth")

    def test_tiers_are_off_without_a_command_key(self) -> None:
        s = _ble(enable_basic_writes=True, enable_safety_writes=True)
        assert {v for _, v in tier_state_messages(s)} == {"offline"}

    def test_tiers_follow_the_options_with_a_key(self) -> None:
        s = _ble(enable_basic_writes=True, ble_command_key=KEY)
        assert dict(tier_state_messages(s)) == {
            "jkbms2mqtt/basic_writes": "online", "jkbms2mqtt/safety_writes": "offline",
        }

    def test_catalog_source_and_stale_limit(self) -> None:
        catalog = Catalog.for_settings(_ble(ble_frame_stale_s=12.0), monotonic=lambda: 0.0)
        assert catalog.source == "bluetooth"
        catalog.seed([2])
        (pack,) = catalog.packs()
        assert catalog.stale_after_s(pack.pack_id) == 12.0
