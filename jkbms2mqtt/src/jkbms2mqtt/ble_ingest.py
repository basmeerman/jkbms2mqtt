"""Validated upstream telemetry contract for ESPHome JK-PB BLE sources.

Pure parser only: deliberately no broker subscription, Home Assistant discovery
or BMS communication. Never translate an incoming MQTT topic into a BMS write.

This is the protocol boundary for a future MQTT source adapter in app.py.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass

TOPIC_RE = re.compile(r"^jkbms2mqtt/ingest/ble/v1/(0|[1-9]|1[0-5])/state$")
FIELD_LIMITS: Mapping[str, tuple[float, float]] = {
    "total_voltage_v": (0.0, 100.0),
    "total_current_a": (-1000.0, 1000.0),
    "soc_percentage": (0.0, 100.0),
    "remaining_capacity_ah": (0.0, 20000.0),
    "cell_voltage_min_v": (0.0, 5.0),
    "cell_voltage_max_v": (0.0, 5.0),
    "charge_status_id": (0.0, 2.0),
    "charge_status_elapsed_s": (0.0, 1_000_000_000.0),
}
_ALLOWED = frozenset({
    "schema_version", "source", "address", "uptime_ms",
    "firmware_version", "hardware_version", "charge_status",
    *FIELD_LIMITS.keys(),
})


@dataclass(frozen=True)
class BleSample:
    address: int
    uptime_ms: int
    fields: Mapping[str, float | str]
    """Values directly reported by ESPHome; missing fields remain absent."""


class BleIngestError(ValueError):
    """Invalid or untrusted upstream input."""


def parse_ble_sample(topic: str, raw: bytes | str, *, retained: bool = False) -> BleSample:
    """Parse one non-retained ESPHome message without inventing missing metrics."""
    if retained:
        raise BleIngestError("retained telemetry not accepted")
    m = TOPIC_RE.fullmatch(topic)
    if m is None:
        raise BleIngestError("invalid input topic")
    if len(raw) > 8192:
        raise BleIngestError("message too large")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError, TypeError) as exc:
        raise BleIngestError("invalid JSON") from exc
    if not isinstance(value, dict):
        raise BleIngestError("JSON root must be object")
    if set(value) - _ALLOWED:
        raise BleIngestError("unknown field")
    if type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        raise BleIngestError("unsupported schema version")
    if value.get("source") != "esphome-jk-pb-ble":
        raise BleIngestError("unsupported source")
    address = int(m.group(1))
    if type(value.get("address")) is not int or value["address"] != address:
        raise BleIngestError("address mismatch")
    uptime = value.get("uptime_ms")
    if type(uptime) is not int or uptime < 0:
        raise BleIngestError("invalid uptime")
    numbers: dict[str, float] = {}
    for key, (low, high) in FIELD_LIMITS.items():
        if key not in value:
            continue
        num = value[key]
        if isinstance(num, bool) or not isinstance(num, (int, float)):
            raise BleIngestError(f"{key} must be a number")
        num = float(num)
        if not math.isfinite(num) or not low <= num <= high:
            raise BleIngestError(f"{key} out of range")
        if key == "charge_status_id" and not num.is_integer():
            raise BleIngestError("charge_status_id must be integer")
        numbers[key] = num
    parsed: dict[str, float | str] = dict(numbers)
    for key in ("charge_status", "firmware_version", "hardware_version"):
        if key in value:
            v = value[key]
            if not isinstance(v, str) or len(v) > 100:
                raise BleIngestError(f"invalid {key}")
            parsed[key] = v
    if "total_voltage_v" not in parsed or "soc_percentage" not in parsed:
        raise BleIngestError("minimum telemetry missing")
    if ("cell_voltage_min_v" in numbers and "cell_voltage_max_v" in numbers
            and numbers["cell_voltage_min_v"] > numbers["cell_voltage_max_v"]):
        raise BleIngestError("min cell voltage exceeds max")
    return BleSample(address=address, uptime_ms=uptime, fields=parsed)
