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
