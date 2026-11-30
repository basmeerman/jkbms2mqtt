"""Tests for scripts/migrate_bms_address.py — keeping history across an address change.

Only the planning is exercised; the websocket side is operator tooling.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
from migrate_bms_address import find_references, plan_moves  # noqa: E402


def _entry(entity_id: str, object_id: str, bms: str = "BMS_1") -> dict:
    return {"entity_id": entity_id, "unique_id": f"{bms}_device_{object_id}"}


class TestPlanMoves:
    def test_moves_every_entity_of_the_old_pack_to_the_new_ids(self) -> None:
        entries = [
            _entry("sensor.bms_1_total_voltage", "total_voltage"),
            _entry("number.bms_1_maximum_charge_current_control", "max_charge_current_control"),
            _entry("sensor.bms_2_total_voltage", "total_voltage", bms="BMS_2"),
        ]
        renames, conflicts = plan_moves(entries, old_bms="BMS_1", new_bms="BMS_0")
        assert renames == [
            ("sensor.bms_1_total_voltage", "sensor.bms_0_total_voltage"),
            ("number.bms_1_maximum_charge_current_control",
             "number.bms_0_maximum_charge_current_control"),
        ]
        assert conflicts == []

    def test_matches_by_unique_id_even_with_an_area_prefixed_id(self) -> None:
        entries = [_entry("sensor.technische_ruimte_bms_1_total_voltage", "total_voltage")]
        renames, _ = plan_moves(entries, old_bms="BMS_1", new_bms="BMS_0")
        assert renames == [
            ("sensor.technische_ruimte_bms_1_total_voltage", "sensor.bms_0_total_voltage")
        ]

    def test_existing_target_is_a_conflict(self) -> None:
        entries = [
            _entry("sensor.bms_1_total_voltage", "total_voltage"),
            _entry("sensor.bms_0_total_voltage", "total_voltage", bms="BMS_0"),
        ]
        renames, conflicts = plan_moves(entries, old_bms="BMS_1", new_bms="BMS_0")
        assert renames == []
        assert conflicts == ["sensor.bms_0_total_voltage"]

    def test_ignores_foreign_and_unknown_entities(self) -> None:
        entries = [
            {"entity_id": "sensor.other", "unique_id": None},
            {"entity_id": "sensor.other2", "unique_id": "something_else"},
            _entry("sensor.bms_1_mystery", "not_an_object_id"),
        ]
        assert plan_moves(entries, old_bms="BMS_1", new_bms="BMS_0") == ([], [])


class TestFindReferences:
    def test_finds_old_ids_anywhere_in_a_dashboard(self) -> None:
        config = {"views": [{"cards": [
            {"entity": "sensor.bms_1_total_voltage"},
            {"content": "{{ states('binary_sensor.bms_1_switch_charge') }}"},
            {"entity": "sensor.bms_10_total_voltage"},
            {"entity": "sensor.bms_2_total_voltage"},
        ]}]}
        assert find_references(config, "BMS_1") == [
            "binary_sensor.bms_1_switch_charge",
            "sensor.bms_1_total_voltage",
        ]

    def test_nothing_found(self) -> None:
        assert find_references(None, "BMS_1") == []
