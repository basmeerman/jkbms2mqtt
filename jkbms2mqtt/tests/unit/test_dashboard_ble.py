"""The Battery Bank dashboard per protocol (WP5): serial / tcp unchanged, bluetooth
adds the D3 charge card, BLE-only settings and diagnostics, the bank charge
comparison and the O12 timeline; a protocol switch rewrites the file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from jkbms2mqtt import dashboard_bbc as bbc
from jkbms2mqtt import entity_ids
from jkbms2mqtt.ble_entities import ble_discovery_messages
from jkbms2mqtt.catalog import Catalog
from jkbms2mqtt.config import Settings
from jkbms2mqtt.dashboard_sync import DashboardSync, Debouncer
from jkbms2mqtt.protocol import jk_ble
from jkbms2mqtt.settings_meta import BLE_SETTINGS_META, PRIORITY_SETPOINTS, ble_setting_meta

REPO = Path(__file__).resolve().parents[3]
PACKS = bbc.packs_from_ids([0, 2, 3, 4, 5, 6], 16)


def ble_tree() -> dict[str, Any]:
    return bbc.build_bbc(PACKS, protocol="bluetooth")


def cards_of(view: dict[str, Any]) -> list[dict[str, Any]]:
    return list(view["cards"][0]["cards"])


def published_ble_ids(bms_name: str) -> set[str]:
    device = entity_ids.ha_slugify(bms_name)
    out = set()
    for m in ble_discovery_messages(bms_name, discovery_prefix="homeassistant"):
        if m.payload is not None:
            out.add(f"{m.topic.split('/')[1]}.{device}_{entity_ids.ha_slugify(m.payload['name'])}")
    return out


def strings(node: object) -> set[str]:
    if isinstance(node, dict):
        return set().union(*(strings(v) for v in node.values()))
    if isinstance(node, list):
        return set().union(*(strings(v) for v in node))
    return {node} if isinstance(node, str) else set()


# -- serial / tcp: exactly the RS485 dashboard ------------------------------------------------


def test_serial_and_tcp_are_unchanged() -> None:
    serial = bbc.render_bbc(PACKS)
    assert bbc.render_bbc(PACKS, protocol="tcp") == serial == bbc.render_bbc(PACKS, protocol="serial")
    for marker in ("bbc-charge-card", "charge_status", "settings_last_read", "protocol:",
                   "support_entity", bbc.TIMELINE_TITLE):
        assert marker not in serial, marker
    # The committed serial sample is byte-identical to the generator's output.
    sample = REPO / "dashboards" / "out" / bbc.FILE_NAME
    ids = bbc.packs_from_ids([1, 2, 3, 4, 5, 6], 16)
    assert sample.read_text(encoding="utf-8") == bbc.render_bbc(ids)


def test_committed_bluetooth_sample_is_in_sync() -> None:
    sample = REPO / "dashboards" / "out" / "battery_bank_compact.bluetooth.yaml"
    assert sample.read_text(encoding="utf-8") == bbc.render_bbc(PACKS, protocol="bluetooth")
    assert "# protocol: bluetooth\n" in sample.read_text(encoding="utf-8").split("\n\n")[0] + "\n"


def test_unknown_protocol_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown protocol"):
        bbc.build_bbc(PACKS, protocol="zigbee")


# -- bluetooth: the pack tab ----------------------------------------------------------------


def test_pack_tab_order_and_charge_card() -> None:
    view = ble_tree()["views"][3]
    types = [c["type"] for c in cards_of(view)]
    assert types == ["custom:bbc-pack-card", "custom:bbc-charge-card", "custom:bbc-history-card",
                     "custom:bbc-capacity-card", "entities", "custom:bbc-legend-card"]
    charge = cards_of(view)[1]
    assert charge["title"] == "Charging"
    e = charge["pack"]["entities"]
    assert e["charge_status"] == "sensor.bms_0_charge_status_text"
    assert e["charge_elapsed"] == "sensor.bms_0_charge_status_time_elapsed"
    assert e["balancer_status"] == "sensor.bms_0_balancer_status_text"
    keys = [s["key"] for s in charge["setpoints"]]
    assert keys == list(PRIORITY_SETPOINTS)
    by_key = {s["key"]: s for s in charge["setpoints"]}
    rcv = by_key["cell_request_charge_voltage"]
    assert (rcv["entity"], rcv["bms_label"], rcv["unit"]) == (
        "sensor.bms_0_charge_voltage_request", "Vol. Cell RCV", "V")
    assert rcv["read_entity"] == "sensor.bms_0_settings_last_read"
    rcv_time = by_key["cell_request_charge_voltage_time"]
    assert rcv_time["entity"] == "sensor.bms_0_rcv_time"
    assert rcv_time["read_entity"] == "sensor.bms_0_device_info_last_read"
    assert "bms_label" not in rcv_time  # no verified JK app label: "BMS label not verified"
    assert rcv_time["unit"] == "h"
    # The configured duration is never the measured elapsed timer.
    assert e["charge_elapsed"] not in {s["entity"] for s in charge["setpoints"]}
    legend = cards_of(view)[-1]
    assert legend == {"type": "custom:bbc-legend-card", "variant": "pack", "charge": True}
    history = cards_of(view)[2]
    assert history["groups"][0]["title"] == "Charge and balancer status"


def test_settings_section_lists_every_ble_setting_with_its_tier() -> None:
    view = ble_tree()["views"][3]
    rows = cards_of(view)[4]["entities"]
    setting_rows = [r for r in rows if r.get("type") == "custom:bbc-setting-row"]
    by_key = {r["source_key"]: r for r in setting_rows}
    for meta in BLE_SETTINGS_META:
        row = by_key[meta.key]
        f = jk_ble.field_by_key(meta.key)
        assert row["readonly_entity"] == entity_ids.ble_field_entity("BMS_0", meta.key)
        if meta.read_only:
            assert row["read_only"] is True and row["note"] == meta.read_only
            assert "control_entity" not in row and f.write is None
        else:
            assert f.write is not None
            assert row["tier"] == f.write.tier.value
            assert row["control_entity"] == entity_ids.ble_field_entity("BMS_0", meta.key,
                                                                        part="control")
        assert "bms_label" not in row
    # Every row, shared or BLE-only, knows which settings this BMS does not support.
    assert {r["support_entity"] for r in setting_rows} == {"sensor.bms_0_unsupported_settings"}
    assert by_key["re_bulk_soc"]["tier"] == "basic"
    assert by_key["heating_switch"]["tier"] == "safety"
    # BLE-only rows sit in their group, after the shared ones.
    sections = [i for i, r in enumerate(rows) if r.get("type") == "section"]
    labels = {rows[i]["label"]: i for i in sections}
    pos = {r["source_key"]: i for i, r in enumerate(rows) if r.get("type") == "custom:bbc-setting-row"}
    assert labels["Basic settings"] < pos["cell_request_float_voltage"] < pos["re_bulk_soc"] \
        < labels["Safety thresholds"]
    assert pos["pack_capacity_setting"] < pos["heating_start_temperature"] \
        < labels["Additional BMS switches"] < pos["heating_switch"]
    # The "Not verified" note names only the unverified switches.
    note = next(r for r in rows if r.get("lead") == "Not verified:")
    assert note["text"].startswith("Smart sleep, Disable PCL module, Timed stored data:")


def test_diagnostics_show_every_ble_only_field_once() -> None:
    view = ble_tree()["views"][3]
    rows = cards_of(view)[4]["entities"]
    entities = [r["entity"] for r in rows if "entity" in r]
    assert len(entities) == len(set(entities))
    labels = [r["label"] for r in rows if r.get("type") == "section"]
    assert labels[-3:] == ["Protection countdowns", "Communication", "Bluetooth link"]
    shown = strings(cards_of(view))
    published = published_ble_ids("BMS_0")
    raw_enums = {entity_ids.ble_field_entity("BMS_0", f.key) for f in jk_ble.FIELDS
                 if f.text_key and f.existing is None and f.ha}
    assert published - raw_enums <= shown
    assert not (raw_enums & shown)
    # Charge card fields are not repeated as diagnostics rows.
    assert "sensor.bms_0_charge_status_time_elapsed" not in entities
    assert "sensor.bms_0_uart1_protocol_text" in entities


def test_every_ble_id_on_the_dashboard_is_published() -> None:
    tree = ble_tree()
    published = set().union(*(published_ble_ids(p.bms_name) for p in PACKS))
    for eid in strings(tree):
        if eid.startswith(("sensor.bms_", "binary_sensor.bms_", "number.bms_", "switch.bms_")):
            rs485 = eid in strings(bbc.build_bbc(PACKS))
            assert rs485 or eid in published, eid


# -- bluetooth: bank and capacity -----------------------------------------------------------


def test_bank_compares_charge_status() -> None:
    bank = cards_of(ble_tree()["views"][0])
    assert bank[0]["charge_status"] is True
    assert bank[0]["packs"][1]["entities"]["charge_status"] == "sensor.bms_2_charge_status_text"
    assert bank[1] == {"type": "custom:bbc-legend-card", "variant": "bank", "charge": True}
    # Overview: the pack cards are unchanged apart from the extra entity keys.
    overview = cards_of(ble_tree()["views"][1])
    assert overview[1] == {"type": "custom:bbc-legend-card", "variant": "overview"}


def test_capacity_has_the_o12_timeline() -> None:
    cards = cards_of(ble_tree()["views"][2])
    timeline = cards[-2]
    assert timeline["title"] == bbc.TIMELINE_TITLE
    assert timeline["layout"] == "column" and timeline["note"] == bbc.TIMELINE_NOTE
    assert [g["title"] for g in timeline["groups"]] == [
        "Charge status", "Time in charge status", "State of charge", "Remaining capacity",
        "Pack voltage", "Lowest cell voltage", "Highest cell voltage"]
    for g in timeline["groups"]:
        assert [e["name"] for e in g["entities"]] == [p.name for p in PACKS]
    assert timeline["groups"][0]["entities"][0]["entity"] == "sensor.bms_0_charge_status_text"
    assert timeline["groups"][4]["entities"][5]["entity"] == "sensor.bms_6_total_voltage"
    assert cards[-1] == {"type": "custom:bbc-legend-card", "variant": "capacity", "timeline": True}


def test_timeline_splits_groups_above_the_history_graph_limit() -> None:
    many = bbc.packs_from_ids(range(10), 16)
    timeline = bbc.timeline_card(many)
    titles = [g["title"] for g in timeline["groups"]]
    assert titles[:2] == ["Charge status (part 1 of 2)", "Charge status (part 2 of 2)"]
    assert all(len(g["entities"]) <= bbc.MAX_HISTORY_ENTITIES for g in timeline["groups"])


def test_no_packs_no_bluetooth_extras() -> None:
    tree = bbc.build_bbc([], protocol="bluetooth")
    assert "charge_status" not in cards_of(tree["views"][0])[0]
    assert cards_of(tree["views"][0])[1] == {"type": "custom:bbc-legend-card", "variant": "bank"}
    capacity = cards_of(tree["views"][2])
    assert [c["type"] for c in capacity] == ["custom:bbc-capacity-card", "markdown",
                                            "custom:bbc-legend-card"]
    assert "timeline" not in capacity[-1]


# -- entity ids -----------------------------------------------------------------------------


def test_ble_entity_id_helpers() -> None:
    assert entity_ids.ble_field_entity("BMS_0", "charge_status_id") == "sensor.bms_0_charge_status"
    assert entity_ids.ble_field_entity("BMS_0", "heating_switch") == "binary_sensor.bms_0_heating"
    assert entity_ids.ble_field_entity("BMS_0", "heating_switch", part="control") == (
        "switch.bms_0_heating_control")
    assert entity_ids.ble_field_entity("BMS_0", "re_bulk_soc", part="control") == (
        "number.bms_0_re_bulk_soc_control")
    for key, part in (("total_voltage", "state"),          # an RS485-shared field
                      ("user_alarm", "state"),             # ESP page only
                      ("precharging", "text"),             # not an enum
                      ("precharging", "control")):         # not writable
        with pytest.raises(KeyError):
            entity_ids.ble_field_entity("BMS_0", key, part=part)
    names = {str(m.payload["unique_id"]).removeprefix("BMS_0_device_"): m.payload["name"]
             for m in ble_discovery_messages("BMS_0", discovery_prefix="homeassistant")
             if m.payload is not None}
    for object_id, name in entity_ids.BLE_LINK_NAMES.items():
        assert names[object_id] == name
        assert entity_ids.ble_link_entity("BMS_0", object_id) == (
            f"sensor.bms_0_{entity_ids.ha_slugify(name)}")
    assert ble_setting_meta("re_bulk_soc").unit == "%"
    with pytest.raises(KeyError):
        ble_setting_meta("total_voltage")


def test_ble_settings_meta_covers_every_ble_only_setting() -> None:
    writable = {f.key for f in jk_ble.writable_fields() if f.existing is None}
    meta = {m.key for m in BLE_SETTINGS_META if m.read_only is None}
    assert meta == writable
    read_only = {m.key for m in BLE_SETTINGS_META if m.read_only}
    assert read_only == {"multiplexed_port_rs485", "emergency_button_trigger_switch",
                         "gps_locked_charging_switch", "gps_locked_discharging_switch"}


# -- protocol switch (item 4) ---------------------------------------------------------------


def _catalog(protocol: str) -> Catalog:
    settings = Settings.model_validate({"protocol": protocol, "bms_ids": [0, 2],
                                        "topology": "passive_listening",
                                        "ble_gateway_id": "gw"})
    cat = Catalog.for_settings(settings, monotonic=lambda: 0.0)
    cat.seed(settings.bms_ids)
    return cat


def test_protocol_switch_regenerates_the_dashboard(tmp_path: Path) -> None:
    path = tmp_path / "jkbms2mqtt" / bbc.FILE_NAME
    ble = DashboardSync(catalog=_catalog("bluetooth"), config_dir=tmp_path,
                        debouncer=Debouncer(clock=lambda: 0.0), protocol="bluetooth")
    assert ble.sync() is True
    text = path.read_text(encoding="utf-8")
    assert "custom:bbc-charge-card" in text and "# protocol: bluetooth" in text
    # Restart on serial: the first sync rewrites it without anything bluetooth-only.
    serial = DashboardSync(catalog=_catalog("serial"), config_dir=tmp_path,
                           debouncer=Debouncer(clock=lambda: 0.0), protocol="serial")
    assert serial.sync() is True
    text = path.read_text(encoding="utf-8")
    assert "bbc-charge-card" not in text and "settings_last_read" not in text
    assert "custom:bbc-charge-card" in (path.parent / (bbc.FILE_NAME + bbc.PREV_SUFFIX)).read_text()
    tree = yaml.safe_load(text)
    assert json.dumps(tree).count("charge_status") == 0
