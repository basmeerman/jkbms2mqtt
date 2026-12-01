"""Tests for the legacy dashboard generator's settings rows (BBC spec SET-03, PLAN A8)."""

from __future__ import annotations

from typing import Any

from jkbms2mqtt import dashboard
from jkbms2mqtt.protocol.jk_settings import WriteTier


def _shown(row: dict[str, Any], tier_state: str) -> bool:
    """Evaluate a ``hui-conditional-row`` state condition like Home Assistant does."""
    (cond,) = row["conditions"]
    if "state" in cond:
        return bool(tier_state == cond["state"])
    return bool(tier_state != cond["state_not"])


def test_read_only_twin_shows_when_tier_unknown() -> None:
    """SET-03: with the tier sensor unknown/unavailable the read-only twin stays visible."""
    ro = dashboard._conditional_row("sensor.bms_1_x", "X", tier=WriteTier.SAFETY, when_on=False)
    ctl = dashboard._conditional_row("number.bms_1_x_control", "X", tier=WriteTier.SAFETY,
                                     when_on=True)
    assert ro["conditions"][0]["entity"] == "binary_sensor.jkbms2mqtt_safety_writes"
    for state in ("off", "unknown", "unavailable"):
        assert _shown(ro, state) and not _shown(ctl, state)
    assert _shown(ctl, "on") and not _shown(ro, "on")


def test_every_setting_has_a_fallback_row() -> None:
    """SET-03: every settings row pair in the generated dashboard uses the fallback rule."""
    tree = dashboard.build_dashboard([1], {1: 16})
    rows: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "conditional" and "row" in node:
                rows.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(tree)
    assert rows
    assert all(_shown(r, "unknown") != _shown(r, "on") for r in rows)
    assert sum(_shown(r, "unavailable") for r in rows) == len(rows) // 2


def test_device_helpers_match_legacy_ids() -> None:
    """The device-name helpers give the same ids as the address helpers."""
    assert dashboard.device_ent("sensor", "BMS_0", "total_voltage") == dashboard.sensor(0, "total_voltage")
    assert dashboard.device_setting("BMS_2", "balance_switch", writable=True) == dashboard.setting(
        2, "balance_switch", writable=True)
    assert dashboard.tier_sensor(WriteTier.BASIC) == "binary_sensor.jkbms2mqtt_basic_writes"
