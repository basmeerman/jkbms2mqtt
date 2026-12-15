"""Contract tests for the ESPHome BLE ingress; no hardware or broker needed."""
import json

import pytest

from jkbms2mqtt.ble_ingest import BleIngestError, parse_ble_sample


def sample(**changes):
    data = {
        "schema_version": 1,
        "source": "esphome-jk-pb-ble",
        "address": 3,
        "uptime_ms": 1500,
        "total_voltage_v": 55.193,
        "soc_percentage": 95,
        "charge_status": "Absorption",
        "charge_status_id": 1,
        "charge_status_elapsed_s": 2145,
    }
    data.update(changes)
    return json.dumps(data)


TOPIC = "jkbms2mqtt/ingest/ble/v1/3/state"


def test_valid_sample_keeps_sparse_fields():
    result = parse_ble_sample(TOPIC, sample())
    assert result.address == 3
    assert result.uptime_ms == 1500
    assert result.fields["charge_status_elapsed_s"] == 2145.0
    assert "total_current_a" not in result.fields


@pytest.mark.parametrize("topic", [
    "BMS_3/Total_Voltage_V",
    "homeassistant/sensor/BMS_3/config",
    "jkbms2mqtt/ingest/ble/v1/16/state",
    "jkbms2mqtt/ingest/ble/v1/03/state",
    "jkbms2mqtt/ingest/ble/v1/3/set",
])
def test_reject_unowned_or_bad_topics(topic):
    with pytest.raises(BleIngestError):
        parse_ble_sample(topic, sample())


def test_no_retained_samples():
    with pytest.raises(BleIngestError):
        parse_ble_sample(TOPIC, sample(), retained=True)


@pytest.mark.parametrize("changes", [
    {"address": 2},
    {"schema_version": 2},
    {"source": "other"},
    {"uptime_ms": -1},
    {"soc_percentage": 101},
    {"soc_percentage": float("nan")},
    {"charge_status_id": 3},
    {"charge_status_id": 1.5},
    {"extra": "unexpected"},
    {"cell_voltage_min_v": 3.6, "cell_voltage_max_v": 3.4},
])
def test_invalid_samples(changes):
    with pytest.raises(BleIngestError):
        parse_ble_sample(TOPIC, sample(**changes))


def test_master_address_zero():
    assert parse_ble_sample(
        "jkbms2mqtt/ingest/ble/v1/0/state", sample(address=0)
    ).address == 0


def test_invalid_json_rejected():
    with pytest.raises(BleIngestError):
        parse_ble_sample(TOPIC, b"not-json")


def test_oversized_message_rejected():
    with pytest.raises(BleIngestError, match="too large"):
        parse_ble_sample(TOPIC, "x" * 8193)


def test_non_object_root_rejected():
    with pytest.raises(BleIngestError, match="object"):
        parse_ble_sample(TOPIC, "[1, 2]")


@pytest.mark.parametrize("value", ["55.1", True, None])
def test_non_numeric_metric_rejected(value):
    with pytest.raises(BleIngestError, match="must be a number"):
        parse_ble_sample(TOPIC, sample(total_voltage_v=value))


@pytest.mark.parametrize("key", ["charge_status", "firmware_version", "hardware_version"])
@pytest.mark.parametrize("value", [3, "x" * 101])
def test_invalid_text_field_rejected(key, value):
    with pytest.raises(BleIngestError, match=f"invalid {key}"):
        parse_ble_sample(TOPIC, sample(**{key: value}))


@pytest.mark.parametrize("missing", ["total_voltage_v", "soc_percentage"])
def test_minimum_telemetry_required(missing):
    data = json.loads(sample())
    del data[missing]
    with pytest.raises(BleIngestError, match="minimum telemetry"):
        parse_ble_sample(TOPIC, json.dumps(data))


def test_cell_min_above_max_rejected():
    with pytest.raises(BleIngestError, match="exceeds max"):
        parse_ble_sample(TOPIC, sample(cell_voltage_min_v=3.5, cell_voltage_max_v=3.4))


def test_cell_min_max_ordered_and_text_fields_kept():
    result = parse_ble_sample(
        TOPIC,
        sample(cell_voltage_min_v=3.4, cell_voltage_max_v=3.5, firmware_version="V15.41", hardware_version="V15A"),
    )
    assert result.fields["cell_voltage_min_v"] == 3.4
    assert result.fields["firmware_version"] == "V15.41"
