"""Tests for dashboard_bbc.py — the Battery Bank dashboard (contract C6).

Each test names the spec v1.3 §13 acceptance id it proves.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from jkbms2mqtt import dashboard_bbc as bbc
from jkbms2mqtt import entity_ids as eid
from jkbms2mqtt.bank_entities import BANK_ENTITIES
from jkbms2mqtt.dashboard_bbc import DashboardNominal, DashboardPack
from jkbms2mqtt.protocol.jk_modbus import MAX_CELLS
from jkbms2mqtt.settings_meta import DIAGNOSTICS_META, SETTINGS_META
from jkbms2mqtt.usage_entities import BANK_USAGE_ENTITIES, PACK_USAGE_ENTITIES

# Native card / row types the dashboard may use besides custom:bbc-* (OPS-01).
NATIVE_TYPES = {"panel", "vertical-stack", "history-graph", "entities", "markdown", "conditional",
                "section"}
CUSTOM_CARDS = {"custom:bbc-bank-card", "custom:bbc-overview-card", "custom:bbc-pack-card",
                "custom:bbc-capacity-card", "custom:bbc-legend-card", "custom:bbc-setting-row",
                "custom:bbc-history-card", "custom:bbc-note-row"}
ENTITY_ID = re.compile(r"^(sensor|binary_sensor|number|switch)\.[a-z0-9_]+$")


def walk(node: Any) -> Iterator[Any]:
    """Every node of a YAML tree, depth first."""
    yield node
    if isinstance(node, dict):
        for v in node.values():
            yield from walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v)


def cards_of(view: dict[str, Any]) -> list[dict[str, Any]]:
    """The cards of a view: the panel's single vertical stack."""
    assert view["type"] == "panel"
    (stack,) = view["cards"]
    assert stack["type"] == "vertical-stack"
    cards: list[dict[str, Any]] = stack["cards"]
    return cards


def entity_ids(node: Any) -> set[str]:
    return {n for n in walk(node) if isinstance(n, str) and ENTITY_ID.match(n)}


def dash(ids: list[int], cells: int = 16) -> dict[str, Any]:
    out: dict[str, Any] = bbc.build_bbc(bbc.packs_from_ids(ids, cells))
    return out


def pack(pack_id: str = "p001", addr: int = 1, **kw: Any) -> DashboardPack:
    return DashboardPack(pack_id=pack_id, name=f"BMS {addr}", bus_address=addr,
                         bms_name=f"BMS_{addr}", role="master" if addr == 0 else "slave", **kw)


# -- Packs -------------------------------------------------------------------------------


def test_packs_from_ids_order_and_names() -> None:
    """DISC-01: p001… allocated in ascending address order, named ``BMS <addr>``."""
    packs = bbc.packs_from_ids([6, 0, 2, 2], {0: 8, 6: 24})
    assert [(p.pack_id, p.bus_address, p.name, p.bms_name, p.role) for p in packs] == [
        ("p001", 0, "BMS 0", "BMS_0", "master"),
        ("p002", 2, "BMS 2", "BMS_2", "slave"),
        ("p003", 6, "BMS 6", "BMS_6", "slave"),
    ]
    assert [p.cell_count for p in packs] == [8, MAX_CELLS, 24]
    assert [p.sort_key for p in packs] == [0, 2, 6]      # the bus address, as the catalog
    assert all(p.cell_count == 4 for p in bbc.packs_from_ids([1, 2], 4))


@pytest.mark.parametrize(("count", "shown"), [(None, MAX_CELLS), (0, MAX_CELLS), (8, 8), (24, MAX_CELLS)])
def test_cells_capped_to_published(count: int | None, shown: int) -> None:
    """DATA-04: the real cell count, capped to the cells the bridge publishes."""
    p = pack(cell_count=count)
    assert p.cells == shown
    entities = bbc.pack_entities(p)
    assert len(entities["cells"]) == len(entities["wire_resistance"]) == shown


def test_route_and_view_path() -> None:
    p = pack("p042", 3)
    assert p.view_path == "pack-p042"
    assert p.route == "/battery-bank-compact/pack-p042"


# -- Navigation --------------------------------------------------------------------------


@pytest.mark.parametrize("ids", [[], [1], [1, 2, 3, 4, 5, 6], [0, 2, 3, 4, 5, 6, 7], list(range(16))])
def test_view_order_and_one_view_per_pack(ids: list[int]) -> None:
    """NAV-01, NAV-02, DISC-01: Bank, Overview, Capacity first, then one pack view each."""
    views = dash(ids)["views"]
    paths = [v["path"] for v in views]
    packs = bbc.packs_from_ids(ids)
    assert paths[:3] == ["bank", "overview", "capacity"]
    assert [v["title"] for v in views[:3]] == ["Bank", "Overview", "Capacity"]
    assert paths[3:] == [f"pack-{p.pack_id}" for p in packs]
    assert [v["title"] for v in views[3:]] == [p.name for p in packs]
    assert len(set(paths)) == len(paths)


def test_no_subviews_anywhere() -> None:
    """NAV-02: pack pages are visible views, never ``subview``."""
    tree = dash([0, 1, 2])
    assert not [n for n in walk(tree) if isinstance(n, dict) and "subview" in n]


def test_archived_excluded_and_catalog_order() -> None:
    """NAV-02: archived packs get no view and no card; order follows sort_key, not address."""
    packs = [
        pack("p003", 5, sort_key=1),
        pack("p001", 0, sort_key=3),
        pack("p002", 2, sort_key=2, archived=True),
    ]
    tree = bbc.build_bbc(packs)
    assert [v["path"] for v in tree["views"][3:]] == ["pack-p003", "pack-p001"]
    assert "p002" not in bbc.dump_yaml(tree)
    overview = cards_of(tree["views"][1])[0]
    assert [p["pack_id"] for p in overview["packs"]] == ["p003", "p001"]


def test_not_expected_pack_left_out_everywhere() -> None:
    """3.2: a pack configured out of an explicit bms_ids (expected = False) gets no bank row,
    no overview or capacity card and no tab; it is not in the header either."""
    packs = [pack("p001", 1, sort_key=1), pack("p002", 2, sort_key=2, expected=False)]
    tree = bbc.build_bbc(packs)
    assert [v["path"] for v in tree["views"]] == ["bank", "overview", "capacity", "pack-p001"]
    for view in tree["views"][:3]:
        assert "p002" not in bbc.dump_yaml(view)
    assert "# packs: p001=BMS_1\n" in bbc.render_bbc(packs)
    assert [p.pack_id for p in bbc.active_packs(packs)] == ["p001"]


def test_same_route_on_all_three_overview_pages() -> None:
    """NAV-03: the bank row, overview card and capacity card of a pack open the same route."""
    tree = dash([0, 3])
    bank, overview, capacity = (cards_of(v) for v in tree["views"][:3])
    for i, p in enumerate(bbc.packs_from_ids([0, 3])):
        routes = {
            bank[0]["packs"][i]["route"],
            overview[0]["packs"][i]["route"],
            capacity[i + 1]["pack"]["route"],
        }
        assert routes == {f"/battery-bank-compact/pack-{p.pack_id}"}
        assert capacity[i + 1]["navigate"] is True
        assert any(v["path"] == f"pack-{p.pack_id}" for v in tree["views"])


def test_zero_packs_keeps_overview_pages() -> None:
    """DISC-01 / §2: zero packs still give Bank, Overview and Capacity, with an empty state."""
    views = dash([])["views"]
    assert [v["path"] for v in views] == ["bank", "overview", "capacity"]
    assert cards_of(views[0])[0]["packs"] == []
    assert cards_of(views[1])[0]["packs"] == []
    assert cards_of(views[2])[0]["mode"] == "bank"
    assert cards_of(views[2])[1]["type"] == "markdown"
    assert "No packs discovered yet" in cards_of(views[2])[1]["content"]


# -- Entity ids --------------------------------------------------------------------------


def test_bms_0_keeps_address_zero() -> None:
    """DISC-02: BMS_0 gives bms_0 entity ids, never renumbered to bms_1."""
    tree = dash([0])
    ids = entity_ids(tree["views"][3])
    pack_ids = {i for i in ids if ".bms_" in i}
    assert pack_ids
    assert all(".bms_0_" in i for i in pack_ids)
    assert "sensor.bms_0_state_of_charge" in ids


def test_entity_ids_follow_device_name() -> None:
    """Ids come from the pack's device name via ``entity_ids``."""
    p = DashboardPack(pack_id="p001", name="Rack A", bus_address=3, bms_name="Rack_3", role="slave")
    e = bbc.pack_entities(p)
    assert e["soc"] == eid.device_ent("sensor", "Rack_3", "soc_percentage") == "sensor.rack_3_state_of_charge"
    # Default device names give the BMS_<n> ids.
    assert bbc.pack_entities(pack(addr=4))["voltage"] == eid.sensor(4, "total_voltage")


def test_pack_entities_semantics() -> None:
    """UI-02 / spec §4: Balance is the switch setting, balancing the live state; no alarm guess."""
    e = bbc.pack_entities(pack(addr=2))
    assert e["balance"] == eid.setting(2, "balance_switch", writable=False)
    assert e["balancing"] == eid.binsensor(2, "switch_balance")
    assert e["charge"] == eid.binsensor(2, "switch_charge")
    assert e["discharge"] == eid.binsensor(2, "switch_discharge")
    assert e["alarm"] is None and e["availability"] is None
    assert e["alarms_text"] == eid.sensor(2, "alarms")
    assert e["probes"] == [eid.sensor(2, f"probe_{i}_temp") for i in range(1, 6)]
    assert e["cells"][0] == eid.sensor(2, "cell_1_volt")
    # 3.1: BMS cell statistics for the Bank header / pack rows.
    assert (e["cell_min"], e["cell_max"], e["cell_min_no"], e["cell_max_no"]) == (
        "sensor.bms_2_minimum_cell_voltage", "sensor.bms_2_maximum_cell_voltage",
        "sensor.bms_2_lowest_cell_number", "sensor.bms_2_highest_cell_number")
    assert e["cell_min"] == eid.sensor(2, "cell_voltage_min_value")
    assert e["cell_max_no"] == eid.sensor(2, "cell_voltage_max_number")
    assert e["wire_resistance"][-1] == eid.sensor(2, "cell_16_ohm")


def test_setting_entities_twins() -> None:
    """SET-04: controls are the existing number/switch entities; read-only twins beside them."""
    p = pack(addr=1)
    assert bbc.setting_entities(p, "cell_voltage_overvoltage_protection") == (
        eid.setting(1, "cell_voltage_overvoltage_protection", writable=False),
        eid.setting(1, "cell_voltage_overvoltage_protection", writable=True),
    )
    ro, ctl = bbc.setting_entities(p, "smart_sleep_switch")
    assert ro.startswith("binary_sensor.bms_1_") and ctl.startswith("switch.bms_1_")
    with pytest.raises(KeyError):
        eid.device_packed_bit("BMS_1", "charging_switch", writable=False)


def test_bank_entity_ids() -> None:
    """Contract C3: the bank card reads sensor.jkbms2mqtt_bank_*."""
    assert bbc.bank_entity("bank_state_of_charge") == "sensor.jkbms2mqtt_bank_state_of_charge"
    # 3.1: the cell extremes come from the packs' own cell statistics, so the
    # bank max cell delta / max temperature sensors are no longer read.
    assert set(bbc.BANK_CARD_KEYS.values()) == {e.object_id for e in BANK_ENTITIES} - {
        "bank_max_cell_delta", "bank_max_temperature"}
    with pytest.raises(KeyError):
        bbc.bank_entity("bank_power")
    bank_card = cards_of(dash([1])["views"][0])[0]
    assert bank_card["bank"] == {k: f"sensor.jkbms2mqtt_{v}" for k, v in bbc.BANK_CARD_KEYS.items()}


def test_readonly_domains() -> None:
    p = pack(addr=1)
    assert bbc.readonly_entity(p, "switch_charge").startswith("binary_sensor.")
    assert bbc.readonly_entity(p, "cell_3_volt") == "sensor.bms_1_cell_3_voltage"


def test_pack_config_nominal() -> None:
    """C1/C5: the nominal reference is passed only when known (never a silent default)."""
    assert "nominal" not in bbc.pack_config(pack())
    nominal = DashboardNominal(capacity_ah=314.0, voltage_v=51.2, energy_kwh=16.077)
    block = bbc.pack_config(pack(nominal=nominal), stale_after_s=20)
    assert block["nominal"] == {"capacity_ah": 314.0, "voltage_v": 51.2, "energy_kwh": 16.077,
                                "source": "bms"}
    assert block["stale_after_s"] == 20
    assert block["not_seen_after_s"] == bbc.DEFAULT_NOT_SEEN_AFTER_S == 300


def test_pack_config_per_pack_freshness() -> None:
    """C1/C5: a pack's effective backend limits win over the generator defaults."""
    p = DashboardPack(pack_id="p001", name="BMS 1", bus_address=1, bms_name="BMS_1", role="slave",
                      stale_after_s=40, not_seen_after_s=400)
    block = bbc.pack_config(p, stale_after_s=15)
    assert (block["stale_after_s"], block["not_seen_after_s"]) == (40, 400)


# -- Card types, power, legends -----------------------------------------------------------


def test_only_allowed_card_types() -> None:
    """OPS-01: native cards plus custom:bbc-* only — no mushroom, stack-in, card-mod, …"""
    types = {n["type"] for n in walk(dash([0, 1, 2])) if isinstance(n, dict) and "type" in n}
    custom = {t for t in types if t.startswith("custom:")}
    assert custom <= CUSTOM_CARDS
    assert all(t.startswith(bbc.CUSTOM_PREFIX) for t in custom)
    assert types - custom <= NATIVE_TYPES
    assert custom == CUSTOM_CARDS


def test_no_dc_power_anywhere() -> None:
    """UI-01: no power entity and no W/kW unit in the whole dashboard."""
    text = bbc.render_bbc(bbc.packs_from_ids([0, 1, 2]))
    assert "total_power" not in text
    assert not [i for i in entity_ids(yaml.safe_load(text)) if i.endswith("_power")]
    assert not re.search(r"\bk?W\b", text)
    units = {n.get("unit") for n in walk(yaml.safe_load(text)) if isinstance(n, dict)}
    assert not units & {"W", "kW"}


def test_every_view_ends_with_its_legend() -> None:
    """VIS-07: each view ends with a Color legend of the matching variant."""
    views = dash([0, 1])["views"]
    variants = [cards_of(v)[-1] for v in views]
    assert all(c["type"] == "custom:bbc-legend-card" for c in variants)
    assert [c["variant"] for c in variants] == ["bank", "overview", "capacity", "pack", "pack"]
    # CAP-10: no field filter; the legend's default is exactly the Capacity page's fields.
    assert all("fields" not in c for c in variants)
    for v in views:
        assert sum(c["type"] == "custom:bbc-legend-card" for c in cards_of(v)) == 1


def test_bank_overview_capacity_cards() -> None:
    """§3–§5: bank card + overview card + one capacity card per pack."""
    views = dash([1, 2])["views"]
    assert [c["type"] for c in cards_of(views[0])] == ["custom:bbc-bank-card", "custom:bbc-legend-card"]
    assert [c["type"] for c in cards_of(views[1])] == ["custom:bbc-overview-card", "custom:bbc-legend-card"]
    assert [c["type"] for c in cards_of(views[2])] == [
        "custom:bbc-capacity-card", "custom:bbc-capacity-card", "custom:bbc-capacity-card",
        "custom:bbc-legend-card"]
    assert [c.get("mode") for c in cards_of(views[2])[:3]] == ["bank", None, None]
    assert [len(cards_of(views[1])[0]["packs"]), len(cards_of(views[0])[0]["packs"])] == [2, 2]


def test_capacity_page_bank_aggregation_on_top() -> None:
    """CAP-08/09: the bank aggregation reads the bridge-device C8 sensors, above the pack cards."""
    for ids in ([], [0, 1, 2]):
        cards = cards_of(dash(ids)["views"][2])
        bank = cards[0]
        assert bank == {
            "type": "custom:bbc-capacity-card",
            "mode": "bank",
            "bank": {
                "capacity_estimate": "sensor.jkbms2mqtt_bank_capacity_estimate",
                "usage_24h": "sensor.jkbms2mqtt_bank_usage_24h",
                "charged_energy": "sensor.jkbms2mqtt_bank_charged_energy",
                "discharged_energy": "sensor.jkbms2mqtt_bank_discharged_energy",
            },
        }
        assert all(c.get("mode") != "bank" for c in cards[1:])
        # Without pack cards the Field legend lists only the bank fields (CAP-10).
        legend_card = {"type": "custom:bbc-legend-card", "variant": "capacity"}
        assert cards[-1] == (legend_card if ids else {**legend_card, "bank_only": True})
    # Capacity-page pack cards navigate to the pack page and are not the detail variant.
    pack_card = cards_of(dash([1])["views"][2])[1]
    assert pack_card["navigate"] is True and "detail" not in pack_card


def test_bank_capacity_ids_from_publisher_table() -> None:
    """C8: bank ids follow the bridge device name + the published entity names."""
    for e in BANK_USAGE_ENTITIES:
        assert bbc.bank_entity(e.object_id) == f"sensor.jkbms2mqtt_{eid.ha_slugify(e.name)}"
    assert {f"bank_{k}" for k in bbc.CAPACITY_KEYS} <= {e.object_id for e in BANK_USAGE_ENTITIES}


def test_pack_usage_entities() -> None:
    """C8 / CAP-07: usage, capacity estimate and BMS SoH are distinct entities of the pack."""
    e = bbc.pack_entities(pack(addr=0))
    pid = pack(addr=0).pack_id
    assert e["capacity_estimate"] == f"sensor.jkbms2mqtt_{pid}_capacity_estimate"
    assert e["usage_24h"] == f"sensor.jkbms2mqtt_{pid}_usage_24h"
    assert e["charged_energy"] == f"sensor.jkbms2mqtt_{pid}_charged_energy"
    assert e["discharged_energy"] == f"sensor.jkbms2mqtt_{pid}_discharged_energy"
    assert e["soh"] == eid.sensor(0, "soh_percentage") == "sensor.bms_0_state_of_health"
    # The pack identity drives the id, never the address, the device or the display name.
    renamed = DashboardPack(pack_id="p007", name="Rack A", bus_address=3, bms_name="Rack_3", role="slave")
    assert bbc.usage_entity(renamed, "usage_24h") == "sensor.jkbms2mqtt_p007_usage_24h"
    for u in PACK_USAGE_ENTITIES:
        assert bbc.usage_entity(renamed, u.object_id) == f"sensor.jkbms2mqtt_p007_{u.object_id}"
    with pytest.raises(KeyError):
        bbc.usage_entity(pack(), "bank_usage_24h")


# -- Pack page ---------------------------------------------------------------------------


def _pack_cards(ids: list[int] | None = None) -> list[dict[str, Any]]:
    return cards_of(dash(ids or [1])["views"][3])


def test_pack_page_binding_order() -> None:
    """§6 binding order: pack card, history, capacity, settings and details, legend."""
    cards = _pack_cards()
    kinds = [c["type"] for c in cards]
    first_history = kinds.index("custom:bbc-history-card")
    capacity = kinds.index("custom:bbc-capacity-card")
    first_entities = kinds.index("entities")
    assert kinds[0] == "custom:bbc-pack-card"
    assert cards[0]["navigate"] is False
    assert cards[0]["pack"]["route"] == "/battery-bank-compact/pack-p001"
    assert 0 < first_history < capacity < first_entities < len(kinds) - 1
    assert kinds.count("custom:bbc-history-card") == 1 and "history-graph" not in kinds
    assert cards[capacity]["navigate"] is False
    assert cards[capacity]["detail"] is True          # spec §6 capacity details
    assert kinds.count("custom:bbc-capacity-card") == 1
    assert kinds[-1] == "custom:bbc-legend-card" and cards[-1]["variant"] == "pack"


def test_history_graphs() -> None:
    """HIST-01/02: Current, Voltage and SoC each alone, one shared window, ≤ 8 entities per graph."""
    (card,) = [c for c in _pack_cards() if c["type"] == "custom:bbc-history-card"]
    # One card = one window selector for every graph (the card owns hours_to_show).
    assert set(card) == {"type", "title", "groups"}
    assert not [n for n in walk(card) if isinstance(n, dict) and "hours_to_show" in n]
    graphs = {g["title"]: g for g in card["groups"]}
    assert list(graphs) == ["Current", "Voltage", "State of charge", "Cell voltages",
                            "Cell voltage delta", "Temperatures"]
    assert all(0 < len(g["entities"]) <= bbc.MAX_HISTORY_ENTITIES for g in graphs.values())
    assert [e["entity"] for e in graphs["Current"]["entities"]] == ["sensor.bms_1_total_current"]
    assert [e["entity"] for e in graphs["Voltage"]["entities"]] == ["sensor.bms_1_total_voltage"]
    assert [e["entity"] for e in graphs["State of charge"]["entities"]] == ["sensor.bms_1_state_of_charge"]
    # Min/max (~3.3 V) and delta (~mV) on separate axes, or the delta is a flat line.
    assert {e["entity"] for e in graphs["Cell voltages"]["entities"]} == {
        eid.sensor(1, k) for k in ("cell_voltage_min_value", "cell_voltage_max_value")}
    assert [e["entity"] for e in graphs["Cell voltage delta"]["entities"]] == [
        eid.sensor(1, "cell_voltage_delta")]
    temps = {e["entity"] for e in graphs["Temperatures"]["entities"]}
    assert eid.sensor(1, "mos_temp") in temps and eid.sensor(1, "probe_5_temp") in temps
    assert all(e["name"] for g in graphs.values() for e in g["entities"])


def test_history_groups_within_limit_for_every_pack() -> None:
    """HIST-02: every group on every pack page (incl. 24 cells) stays within the entity limit."""
    for view in bbc.build_bbc(bbc.packs_from_ids([0, 3, 7], 24))["views"][3:]:
        (card,) = [c for c in cards_of(view) if c["type"] == "custom:bbc-history-card"]
        assert all(len(g["entities"]) <= bbc.MAX_HISTORY_ENTITIES for g in card["groups"])


def test_history_entity_limit_enforced() -> None:
    """HIST-02: the builder refuses a history-graph over the limit."""
    with pytest.raises(ValueError, match="> 8"):
        bbc._history_group("too many", [(f"sensor.x_{i}", "x") for i in range(9)])
    assert len(bbc._history_group("ok", [(f"sensor.x_{i}", "x") for i in range(8)])["entities"]) == 8


def _rows(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for c in cards if c["type"] == "entities" for r in c["entities"]]


def test_every_setting_on_every_pack_page() -> None:
    """SET-01 / SET-07: all 37 settings as setting rows, joined by source_key, with both labels."""
    for view in dash([0, 2, 3])["views"][3:]:
        rows = [r for r in _rows(cards_of(view)) if r.get("type") == "custom:bbc-setting-row"]
        assert [r["source_key"] for r in rows] == [m.source_key for m in SETTINGS_META]
        for row, meta in zip(rows, SETTINGS_META, strict=True):
            assert (row["label"], row["bms_label"]) == (meta.label, meta.bms_label)
            assert row["bms_label_source"] == meta.bms_label_source
            assert row["mode_entity"] == "sensor.jkbms2mqtt_mode"
            assert row["basic_writes_entity"] == "binary_sensor.jkbms2mqtt_basic_writes"
            assert row["safety_writes_entity"] == "binary_sensor.jkbms2mqtt_safety_writes"
            assert row["tier"] in {"basic", "safety"}
            assert row.get("unit") == meta.unit


def test_setting_row_tiers_and_controls() -> None:
    """SET-02..04: verified rows carry their control; tiers follow the register table."""
    p = pack(addr=1)
    ovp = bbc.setting_row(p, next(m for m in SETTINGS_META
                                  if m.source_key == "cell_voltage_overvoltage_protection"))
    assert ovp["tier"] == "safety"
    assert ovp["control_entity"] == eid.setting(1, "cell_voltage_overvoltage_protection", writable=True)
    assert ovp["readonly_entity"] == eid.setting(1, "cell_voltage_overvoltage_protection", writable=False)
    assert ovp["pack_entity"] == "sensor.bms_1_total_voltage"
    charging = bbc.setting_row(p, SETTINGS_META[0])
    assert charging["tier"] == "basic" and "unit" not in charging


def _settings(ids: list[int] | None = None) -> dict[str, Any]:
    (card,) = [c for c in _pack_cards(ids) if c["type"] == "entities"]
    return card


def _subsection(label: str) -> list[dict[str, Any]]:
    """The rows of one subsection of the settings card (up to the next section row)."""
    rows = _settings()["entities"]
    start = rows.index({"type": "section", "label": label}) + 1
    end = next((i for i in range(start, len(rows)) if rows[i].get("type") == "section"), len(rows))
    return rows[start:end]


def test_settings_is_one_entities_card_with_sections() -> None:
    """3.1: one native entities card "BMS settings and details"; subsections are section rows."""
    cards = _pack_cards()
    card = _settings()
    assert card["title"] == "BMS settings and details" == bbc.SETTINGS_TITLE
    assert [c["type"] for c in cards].count("entities") == 1
    assert not [c for c in cards if c["type"] in {"markdown", "conditional"}]
    # The capacity card follows, titled "Capacity" by the card itself (detail mode).
    assert cards.index(card) == len(cards) - 2
    # The section-wide write note sits at the top, computed in the browser.
    assert card["entities"][0] == {
        "type": "custom:bbc-note-row", "kind": "writes", "mode_entity": "sensor.jkbms2mqtt_mode",
        "basic_writes_entity": "binary_sensor.jkbms2mqtt_basic_writes",
        "safety_writes_entity": "binary_sensor.jkbms2mqtt_safety_writes"}
    assert card["entities"][1] == {"type": "section", "label": "Status"}
    # No row of any kind carries a per-row passive-listening reason.
    assert "Passive listening" not in bbc.dump_yaml(card)


def test_unverified_switches_have_no_control() -> None:
    """PLAN A1: unverified packed-bit switches show a row marked Not verified, without a control."""
    extra = _subsection("Additional BMS switches")
    assert extra[0]["type"] == "custom:bbc-note-row"
    assert extra[0]["lead"] == "Not verified:"
    rows = extra[1:]
    assert len(rows) == 3
    for row in rows:
        assert "control_entity" not in row
        assert row["verified"] is False and row["note"] == "Not verified"
        assert row["readonly_entity"].startswith("binary_sensor.bms_1_")
    assert all(r["type"] == "custom:bbc-setting-row" for r in _subsection("Basic switches"))


def test_every_diagnostic_on_every_pack_page() -> None:
    """SET-01: the 12 spec diagnostics and every extra field are on each pack page."""
    view = dash([0, 1])["views"][4]
    text = bbc.dump_yaml(view)
    rows = _rows(cards_of(view))
    names = {r.get("name") for r in rows} | {r.get("label") for r in rows} | {r.get("text") for r in rows}
    for meta in DIAGNOSTICS_META:
        if meta.per_cell:
            for k in range(1, 17):
                assert eid.sensor(1, meta.source_key.format(n=k)) in text
        elif meta.verified:
            assert bbc.readonly_entity(bbc.packs_from_ids([0, 1])[1], meta.source_key) in text
            assert meta.label in names
        else:
            assert f"{meta.label} · Not verified" in names
    spec = [m for m in DIAGNOSTICS_META if m.in_spec_table]
    assert len(spec) == 12


def test_status_rows() -> None:
    """§6: Mode, Basic writes, Safety writes and Last seen are shown."""
    status = _subsection("Status")
    assert [r["name"] for r in status] == ["Mode", "Basic writes", "Safety writes", "Last seen"]
    assert [r["entity"] for r in status] == [
        "sensor.jkbms2mqtt_mode", "binary_sensor.jkbms2mqtt_basic_writes",
        "binary_sensor.jkbms2mqtt_safety_writes", "sensor.bms_1_last_seen"]


def test_passive_notes_keep_rows_visible() -> None:
    """§6: in passive listening nameplate / extra probes say Not received; rows stay visible."""
    rows = _settings()["entities"]
    notes = [r for r in rows if r.get("when_mode")]
    assert len(notes) == 2
    for note in notes:
        assert note["type"] == "custom:bbc-note-row" and note["kind"] == "text"
        assert note["when_mode"] == "passive_listening"
        assert note["mode_entity"] == "sensor.jkbms2mqtt_mode"
        assert note["lead"] == "Not received from this source"
    assert "Model, Hardware version, Software version, Serial number" in notes[0]["text"]
    assert "Probe 3 temperature, Probe 4 temperature, Probe 5 temperature" in notes[1]["text"]
    nameplate = _subsection("Nameplate")
    assert nameplate[-1] is not None and nameplate[-1] == notes[0]
    assert len([r for r in nameplate if "entity" in r]) == 4


def test_settings_single_column_no_collapse() -> None:
    """SET-05 / SET-06: no grid, horizontal stack or collapsible anywhere; one vertical column."""
    tree = dash([0, 1])
    forbidden = {"grid", "horizontal-stack", "custom:expander-card", "custom:fold-entity-row"}
    for n in walk(tree):
        if isinstance(n, dict):
            assert n.get("type") not in forbidden
            assert not {"collapsible", "collapsed", "expanded", "state_color_collapsed"} & set(n)
    for view in tree["views"]:
        assert view["type"] == "panel" and len(view["cards"]) == 1
        assert view["cards"][0]["type"] == "vertical-stack"
        # Settings and diagnostics are plain cards of the one vertical stack.
        assert all(c["type"] != "vertical-stack" for c in cards_of(view))


def test_texts_english_titles() -> None:
    """VIS-06 (generator part): fixed English titles."""
    tree = dash([1])
    assert tree["title"] == "Battery Bank"
    titles = [c.get("title") for c in _pack_cards() if c["type"] == "entities"]
    assert titles == ["BMS settings and details"]
    assert [r["label"] for r in _settings()["entities"] if r.get("type") == "section"] == [
        "Status", "Basic switches", "Basic settings", "Safety thresholds",
        "Additional BMS switches", "Diagnostics", "Nameplate", "Temperatures", "Cell statistics"]


def test_markdown_helper_newline() -> None:
    assert bbc._markdown("x\n")["content"] == "x\n"
    assert bbc._markdown("x")["content"] == "x\n"


def test_legend_helper() -> None:
    assert bbc.legend("pack") == {"type": "custom:bbc-legend-card", "variant": "pack"}
    assert bbc.legend("capacity", ["A"])["fields"] == ["A"]


# -- Rendering and files -----------------------------------------------------------------


def test_render_header_and_yaml() -> None:
    text = bbc.render_bbc(bbc.packs_from_ids([0, 2]))
    assert text.startswith("# Generated by jkbms2mqtt (dashboard_bbc.py)")
    assert "# packs: p001=BMS_0, p002=BMS_2\n" in text
    assert yaml.safe_load(text)["title"] == "Battery Bank"
    assert "url path /battery-bank-compact" in text   # stable link, unchanged in 3.1
    assert "# packs: none\n" in bbc.render_bbc([])


def test_install_writes_atomically_and_keeps_prev(tmp_path: Path) -> None:
    """C6: written atomically under <config>/jkbms2mqtt/, previous file kept as .prev."""
    legacy_file = tmp_path / "jkbms2mqtt" / "dashboard.yaml"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_text("legacy\n")

    path = bbc.install_bbc(tmp_path, bbc.packs_from_ids([1]))
    assert path == tmp_path / "jkbms2mqtt" / "battery_bank_compact.yaml"
    first = path.read_text()
    assert not path.with_name(path.name + ".prev").exists()

    assert bbc.install_bbc(tmp_path, bbc.packs_from_ids([1])) == path   # unchanged: no .prev churn
    assert not path.with_name(path.name + ".prev").exists()

    bbc.install_bbc(tmp_path, bbc.packs_from_ids([1, 2]))
    assert path.with_name(path.name + ".prev").read_text() == first
    assert "pack-p002" in path.read_text()
    assert legacy_file.read_text() == "legacy\n"
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "battery_bank_compact.yaml", "battery_bank_compact.yaml.prev", "dashboard.yaml"]


def test_legacy_files_noted_never_touched(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """3.2: the pre-3.2 dashboard.yaml / aggregates package are logged once (saying
    how to remove them) and left exactly as they are; nothing is logged without them."""
    caplog.set_level("INFO", logger="jkbms2mqtt.dashboard_bbc")
    assert bbc.note_legacy_files(tmp_path) == []
    assert not caplog.records

    base = tmp_path / "jkbms2mqtt"
    (base / "packages").mkdir(parents=True)
    (base / "dashboard.yaml").write_text("old\n")
    (base / "packages" / "jkbms_aggregates.yaml").write_text("pkg\n")
    found = bbc.note_legacy_files(tmp_path)
    assert found == [base / "dashboard.yaml", base / "packages" / "jkbms_aggregates.yaml"]
    (record,) = caplog.records
    assert record.levelname == "INFO" and "configuration.yaml" in record.getMessage()
    bbc.install_bbc(tmp_path, bbc.packs_from_ids([1]))
    assert (base / "dashboard.yaml").read_text() == "old\n"
    assert (base / "packages" / "jkbms_aggregates.yaml").read_text() == "pkg\n"


def test_write_without_prev(tmp_path: Path) -> None:
    path = tmp_path / "out" / "bbc.yaml"
    assert bbc.write_bbc(path, bbc.packs_from_ids([1])) is True
    assert bbc.write_bbc(path, bbc.packs_from_ids([1])) is False
    assert bbc.write_bbc(path, bbc.packs_from_ids([2])) is True
    assert sorted(p.name for p in path.parent.iterdir()) == ["bbc.yaml"]


def test_failed_write_leaves_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C6 atomic write: a failed replace keeps the old file and leaves no temp file."""
    path = tmp_path / "bbc.yaml"
    path.write_text("old\n")

    def boom(src: object, dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(bbc.os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        bbc.write_bbc(path, bbc.packs_from_ids([1]))
    assert path.read_text() == "old\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bbc.yaml"]


def test_committed_sample_in_sync() -> None:
    """The committed ha-dashboards/out sample is the generator's output for ids 1..6 / 16 cells."""
    sample = Path(__file__).resolve().parents[3] / "ha-dashboards" / "out" / "battery_bank_compact.yaml"
    if not sample.exists():  # the add-on directory alone has no ha-dashboards/
        pytest.skip("no repo checkout")
    assert sample.read_text() == bbc.render_bbc(bbc.packs_from_ids(range(1, 7), 16))
