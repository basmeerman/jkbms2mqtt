"""A7 / F01 / T07 regression guard: the legacy MQTT contract with BLE disabled.

Captures every retained discovery config, the bridge-level retained messages,
the ``unknown`` placeholders and the set of live state topics for active
polling and passive listening, and compares them with a committed snapshot
taken before any BLE code existed (WP0). Any change to an existing topic,
unique_id or discovery payload fails here.

Regenerate deliberately (and review the diff) with
``JKBMS2MQTT_UPDATE_SNAPSHOTS=1 pytest tests/unit/test_legacy_snapshot.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from jkbms2mqtt.config import Settings
from jkbms2mqtt.mqtt import (
    bridge_discovery_messages,
    build_discovery_messages,
    mode_state_message,
    render,
    state_messages_from_live,
    tier_state_messages,
    unknown_state_messages,
)
from jkbms2mqtt.protocol.jk_modbus import RT_BLOCK_WORDS, RT_FIELDS_BEYOND_NATIVE_FRAME, decode_realtime

SNAPSHOT = Path(__file__).parent.parent / "fixtures" / "snapshots" / "legacy_contract_ble_off.json"

CASES: dict[str, dict[str, Any]] = {
    "active_polling": {"topology": "active_polling", "bms_ids": [1, 2]},
    "passive_listening": {"topology": "passive_listening", "bms_ids": [0, 2]},
}


def _contract(options: dict[str, Any]) -> dict[str, Any]:
    settings = Settings.model_validate(options)
    out: dict[str, Any] = {"bridge": {}, "packs": {}}
    for message in bridge_discovery_messages(discovery_prefix=settings.discovery_prefix):
        topic, payload = render(message)
        out["bridge"][topic] = payload.decode()
    for topic, value in (*tier_state_messages(settings), mode_state_message(settings)):
        out["bridge"][topic] = value
    live = decode_realtime([0] * RT_BLOCK_WORDS)
    skip = RT_FIELDS_BEYOND_NATIVE_FRAME if settings.passive else frozenset()
    for address in settings.bms_ids:
        bms = f"{settings.bms_name_prefix}_{address}"
        discovery = {}
        for message in build_discovery_messages(settings=settings, bms_name=bms, cell_count=16):
            topic, payload = render(message)
            discovery[topic] = payload.decode()
        out["packs"][bms] = {
            "discovery": discovery,
            "unknown": sorted(t for t, _ in unknown_state_messages(bms, live_fields=skip)),
            "live_state_topics": sorted(
                {t for t, _ in state_messages_from_live(live, bms, skip_fields=skip)}
            ),
        }
    return out


def snapshot() -> dict[str, Any]:
    return {name: _contract(options) for name, options in CASES.items()}


def test_legacy_contract_unchanged_with_ble_disabled() -> None:
    current = snapshot()
    if os.environ.get("JKBMS2MQTT_UPDATE_SNAPSHOTS") == "1":  # pragma: no cover - manual refresh
        SNAPSHOT.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n")
        pytest.skip("snapshot rewritten")
    assert current == json.loads(SNAPSHOT.read_text())
