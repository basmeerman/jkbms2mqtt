"""Tests for settings_meta.py — settings and diagnostics labels (SET-01, SET-07, SET-08)."""

from __future__ import annotations

import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from jkbms2mqtt.entities import (
    PACKED_BIT_ENTITIES,
    WRITABLE_ENTITIES,
    all_read_only_entities,
)
from jkbms2mqtt.protocol.jk_modbus import MAX_CELLS
from jkbms2mqtt.settings_meta import (
    BMS_LABEL_PROFILE,
    DIAGNOSTICS_META,
    PACK_CARD_KEYS,
    SETTINGS_META,
    UI_EXCLUDED_KEYS,
    setting_meta,
)

SPEC_GROUP_ORDER = ["Basic switches", "Basic settings", "Safety thresholds",
                    "Additional BMS switches"]


def test_37_settings_bijection_with_writable_entities() -> None:
    """SET-01: every writable / packed-bit entity has exactly one row, and vice versa."""
    keys = [m.source_key for m in SETTINGS_META]
    assert len(keys) == 37
    assert not [k for k, n in Counter(keys).items() if n > 1]
    entity_ids = {w.object_id for w in WRITABLE_ENTITIES} | {p.object_id for p in PACKED_BIT_ENTITIES}
    assert set(keys) == entity_ids


def test_groups_in_spec_order() -> None:
    groups = [m.group for m in SETTINGS_META]
    seen = list(dict.fromkeys(groups))
    assert seen == SPEC_GROUP_ORDER
    assert groups == sorted(groups, key=SPEC_GROUP_ORDER.index)
    assert Counter(groups) == {"Basic switches": 3, "Basic settings": 8,
                               "Safety thresholds": 23, "Additional BMS switches": 3}


def test_units_match_register_defs() -> None:
    units = {w.object_id: w.register.unit for w in WRITABLE_ENTITIES}
    units |= {p.object_id: None for p in PACKED_BIT_ENTITIES}
    for m in SETTINGS_META:
        assert m.unit == units[m.source_key], m.source_key


def test_labels_match_entity_descriptions() -> None:
    """The English main label is the catalog name the entities already carry."""
    names = {w.object_id: w.description for w in WRITABLE_ENTITIES}
    names |= {p.object_id: p.bit.description for p in PACKED_BIT_ENTITIES}
    for m in SETTINGS_META:
        assert m.label == names[m.source_key]


def test_every_bms_label_has_a_source_and_profile() -> None:
    """SET-08: every app label is traceable to the profile and its page."""
    for m in SETTINGS_META:
        assert m.bms_label
        assert m.bms_label_profile == BMS_LABEL_PROFILE
        assert m.bms_label_source is not None
        assert re.search(r"p\.[67]\b", m.bms_label_source)
        # The unit stays with the value, never in the sublabel.
        assert "(" not in m.bms_label


def test_switches_cite_the_control_tab() -> None:
    for m in SETTINGS_META:
        is_switch = m.group in {"Basic switches", "Additional BMS switches"}
        assert m.bms_label_source is not None
        assert ("Control tab" in m.bms_label_source) is is_switch


PROTECTION_RECOVERY_PAIRS = [
    ("cell_voltage_undervoltage_protection", "cell_voltage_undervoltage_recovery", "Cell UVP", "Cell UVPR"),
    ("cell_voltage_overvoltage_protection", "cell_voltage_overvoltage_recovery", "Cell OVP", "Cell OVPR"),
    ("charge_overcurrent_protection_delay", "charge_overcurrent_protection_recovery_time",
     "Charge OCP Delay", "Charge OCPR Time"),
    ("discharge_overcurrent_protection_delay", "discharge_overcurrent_protection_recovery_time",
     "Discharge OCP Delay", "Discharge OCPR Time"),
    ("short_circuit_protection_delay_us", "short_circuit_protection_recovery_time", "SCP Delay", "SCPR Time"),
    ("discharge_overtemperature_protection", "discharge_overtemperature_protection_recovery",
     "Discharge OTP", "Discharge OTPR"),
    ("charge_overtemperature_protection", "charge_overtemperature_protection_recovery", "Charge OTP", "Charge OTPR"),
    ("charge_undertemperature_protection", "charge_undertemperature_protection_recovery", "Charge UTP", "Charge UTPR"),
    ("power_tube_overtemperature_protection", "power_tube_overtemperature_protection_recovery", "MOS OTP", "MOS OTPR"),
]


@pytest.mark.parametrize(("prot", "rec", "prot_bms", "rec_bms"), PROTECTION_RECOVERY_PAIRS)
def test_protection_and_recovery_labels_distinct(prot: str, rec: str, prot_bms: str, rec_bms: str) -> None:
    """SET-07: protection keeps the protection label, recovery the recovery label."""
    p, r = setting_meta(prot), setting_meta(rec)
    assert (p.bms_label, r.bms_label) == (prot_bms, rec_bms)
    assert p.label != r.label
    assert "recovery" in r.label.lower()
    assert "recovery" not in p.label.lower()


def test_all_labels_unique() -> None:
    labels = [m.label for m in SETTINGS_META]
    bms_labels = [m.bms_label for m in SETTINGS_META]
    assert len(set(labels)) == len(labels)
    assert len(set(bms_labels)) == len(bms_labels)


def test_packed_bit_switches_not_verified() -> None:
    unverified = {m.source_key for m in SETTINGS_META if not m.verified}
    assert unverified == {p.object_id for p in PACKED_BIT_ENTITIES if not p.verified}
    assert len(unverified) == 3


def test_setting_meta_unknown_key() -> None:
    with pytest.raises(KeyError):
        setting_meta("nope")


# -- Diagnostics -----------------------------------------------------------------------


def _template(object_id: str) -> str:
    return re.sub(r"^cell_\d+_", "cell_{n}_", object_id)


def test_diagnostics_cover_every_read_only_entity() -> None:
    """SET-01: every read-only field is a diagnostic, on the pack card, or excluded."""
    diag = [d.source_key for d in DIAGNOSTICS_META]
    assert len(diag) == len(set(diag))
    buckets = set(diag), set(PACK_CARD_KEYS), set(UI_EXCLUDED_KEYS)
    assert not (buckets[0] & buckets[1] or buckets[0] & buckets[2] or buckets[1] & buckets[2])
    entity_keys = {_template(e.object_id) for e in all_read_only_entities(MAX_CELLS)}
    assert set().union(*buckets) == entity_keys


def test_twelve_spec_fields_and_units() -> None:
    spec = [d for d in DIAGNOSTICS_META if d.in_spec_table]
    assert len(spec) == 12
    assert [d.group for d in spec] == ["Diagnostics"] * 8 + ["Nameplate"] * 4
    units = {_template(e.object_id): e.unit_of_measurement for e in all_read_only_entities(2)}
    for d in DIAGNOSTICS_META:
        assert d.unit == units[d.source_key], d.source_key


def test_diagnostics_details() -> None:
    by_key = {d.source_key: d for d in DIAGNOSTICS_META}
    wire = by_key["cell_{n}_ohm"]
    assert (wire.label, wire.per_cell) == ("Wire resistance", True)
    assert not by_key["heating"].verified
    assert not by_key["heating_current"].verified
    assert "total_power" not in by_key
    assert not any(d.unit in {"W", "kW"} for d in DIAGNOSTICS_META)


def test_imports_without_runtime_dependencies() -> None:
    """The dashboard generator imports this without pydantic (issue #24)."""
    src = Path(__file__).resolve().parents[2] / "src"
    code = (
        "import sys\n"
        "import jkbms2mqtt.settings_meta\n"
        "assert 'pydantic' not in sys.modules\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            env={"PYTHONPATH": str(src), "PATH": "/usr/bin:/bin"}, check=False)
    assert result.returncode == 0, result.stderr
