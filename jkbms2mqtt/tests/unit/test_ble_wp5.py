"""WP5 bridge side: setting read times, the settings the bridge will not write
(unsupported command / JK02_24S layout), and item 6: a pending write cut off by
a broker reconnect or bridge restart ends UNKNOWN_OUTCOME, never silently."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jkbms2mqtt.ble_entities import (
    LAYOUT_READ_ONLY_REASON,
    NOT_SUPPORTED_REASON,
    ble_discovery_messages,
    link_unknown_messages,
    read_time_message,
    unsupported_messages,
)
from jkbms2mqtt.ble_writes import SESSION_LOST_REASON, BleWriteManager, PendingJournal
from jkbms2mqtt.protocol import jk_ble
from tests.unit.test_ble_source import CELL_INFO, DEVICE_INFO, SETTINGS, Harness
from tests.unit.test_ble_writes import W, with_value

# -- entities -------------------------------------------------------------------------------


def test_read_time_and_unsupported_entities() -> None:
    by_uid = {
        str(m.payload["unique_id"]): m.payload
        for m in ble_discovery_messages("BMS_3", discovery_prefix="homeassistant")
        if m.payload is not None
    }
    for key in ("settings_last_read", "device_info_last_read"):
        p = by_uid[f"BMS_3_device_{key}"]
        assert p["device_class"] == "timestamp"
        assert p["entity_category"] == "diagnostic"
        assert len(p["availability"]) == 1  # stays available while the pack is not
    p = by_uid["BMS_3_device_unsupported_settings"]
    assert p["json_attributes_topic"] == "BMS_3/unsupported_settings/attributes"
    assert "device_class" not in p
    when = datetime(2026, 12, 17, 10, 0, 5, tzinfo=UTC)
    assert read_time_message("BMS_3", jk_ble.FRAME_SETTINGS, when) == (
        "BMS_3/settings_last_read", "2026-12-17T10:00:05+00:00")
    assert read_time_message("BMS_3", jk_ble.FRAME_DEVICE_INFO, when)[0] == (
        "BMS_3/device_info_last_read")
    assert link_unknown_messages("BMS_3") == [
        ("BMS_3/settings_last_read", "None"), ("BMS_3/device_info_last_read", "None"),
        ("BMS_3/unsupported_settings", "None"), ("BMS_3/unsupported_settings/attributes", "{}"),
        ("BMS_3/ble_gateway", "None"),
    ]


def test_unsupported_messages_mirror_the_write_gate() -> None:
    writable = [f.key for f in jk_ble.writable_fields()]
    # JK02_24S: every setting read-only, with its own reason.
    count, attrs = unsupported_messages("BMS_3", jk_ble.Variant.JK02_24S, None)
    assert count == ("BMS_3/unsupported_settings", str(len(writable)))
    assert json.loads(attrs[1]) == {"keys": writable, "reason": LAYOUT_READ_ONLY_REASON}
    # JK02_32S without a bitmask: written anyway (upstream rule), nothing listed.
    count, attrs = unsupported_messages("BMS_3", jk_ble.Variant.JK02_32S, None)
    assert count[1] == "0" and json.loads(attrs[1])["keys"] == []
    # A bitmask that lists only command 0x09 (RCV).
    mask = bytearray(32)
    mask[0x09 // 8] |= 1 << (0x09 % 8)
    count, attrs = unsupported_messages("BMS_3", jk_ble.Variant.JK02_32S, mask.hex())
    data = json.loads(attrs[1])
    assert "cell_request_charge_voltage" not in data["keys"]
    assert "cell_request_float_voltage" in data["keys"]
    assert data["reason"] == NOT_SUPPORTED_REASON == "Not supported by this BMS"
    assert count[1] == str(len(writable) - 1)


# -- ble_source -----------------------------------------------------------------------------


async def test_read_times_and_unsupported_are_published() -> None:
    h = Harness()
    await h.bridge.start()
    assert h.state("BMS_2/settings_last_read") == "None"
    assert h.state("BMS_2/unsupported_settings") == "None"
    await h.health()  # the gateway clock: a frame's read time needs it
    await h.frame(DEVICE_INFO)
    assert h.state("BMS_2/device_info_last_read") == "2026-12-16T00:00:00+00:00"
    assert h.state("BMS_2/settings_last_read") == "None"
    attrs = json.loads(h.state("BMS_2/unsupported_settings/attributes") or "{}")
    assert h.state("BMS_2/unsupported_settings") == str(len(attrs["keys"]))
    assert attrs["reason"] == NOT_SUPPORTED_REASON
    await h.frame(SETTINGS)
    assert h.state("BMS_2/settings_last_read") == "2026-12-16T00:00:00+00:00"
    retained = {t for t, _, _, r in h.published if r}
    assert {"BMS_2/settings_last_read", "BMS_2/device_info_last_read",
            "BMS_2/unsupported_settings", "BMS_2/unsupported_settings/attributes"} <= retained


async def test_24s_pack_lists_every_setting_as_read_only() -> None:
    h = Harness()
    await h.bridge.start()
    frame = bytearray(DEVICE_INFO)
    frame[30:38] = b"10.07\x00\x00\x00"
    frame[299] = jk_ble.sum8(bytes(frame[:299]))
    await h.frame(bytes(frame))
    attrs = json.loads(h.state("BMS_2/unsupported_settings/attributes") or "{}")
    assert len(attrs["keys"]) == len(jk_ble.writable_fields())
    assert attrs["reason"] == LAYOUT_READ_ONLY_REASON


# -- item 6: pending writes across sessions ---------------------------------------------------


def _manager(w: W, journal: PendingJournal, h: Harness | None = None) -> BleWriteManager:
    h = h or w.h
    m = BleWriteManager(settings=h.settings, bridge=h.bridge, catalog=h.catalog,
                        publish=h.publish, monotonic=h.clock, wall=lambda: w.wall,
                        new_id=lambda: next(w.ids), journal=journal)
    h.bridge.on_readback = m.on_readback
    h.bridge.on_ack = m.on_ack
    return m


def _results(h: Harness) -> list[dict[str, object]]:
    return [json.loads(p) for t, p, _, _ in h.published if t.endswith("/write_result")]


async def test_write_cut_off_by_a_reconnect_ends_unknown_outcome() -> None:
    journal = PendingJournal()
    w = W()
    w.m = _manager(w, journal)
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.ack("op0")
    assert [op for op, _ in journal.entries()] == ["op0"]
    # The MQTT session ends (broker reconnect): a new bridge and manager, same journal.
    h2 = Harness(ble_command_key=w.h.settings.ble_command_key.get_secret_value(),
                 enable_basic_writes=True, enable_safety_writes=True)
    m2 = _manager(w, journal, h2)
    await h2.ready()
    await m2.recover()
    (result,) = _results(h2)
    assert result["outcome"] == "UNKNOWN_OUTCOME"
    assert (result["operation_id"], result["param"]) == ("op0", "cell_request_charge_voltage")
    assert (result["requested"], result["before"], result["after"]) == (3.455, 3.448, None)
    assert result["reason"] == SESSION_LOST_REASON
    audit = [json.loads(p) for t, p, _, _ in h2.published if t == "BMS_2/write_audit"]
    assert audit[-1]["event"] == "UNKNOWN_OUTCOME"
    assert journal.entries() == []
    # Locked until a fresh read of the settings frame.
    assert "UNKNOWN_OUTCOME" in (m2.blocked(2) or "")
    await h2.frame(SETTINGS)
    await h2.frame(CELL_INFO)
    await m2.submit("BMS_2", "cell_request_charge_voltage", "3.46")  # same instant: still locked
    error = json.loads(h2.state("BMS_2/error") or "{}")
    assert "UNKNOWN_OUTCOME" in error["reason"]
    assert not [t for t, _, _, _ in h2.published if t.endswith("/command")]
    h2.clock.t += 1
    await h2.frame(SETTINGS)
    assert m2.blocked(2) is None
    # Nothing left to recover the next time.
    await m2.recover()
    assert len(_results(h2)) == 1


async def test_device_info_setting_blocks_until_device_info(tmp_path: Path) -> None:
    journal = PendingJournal(tmp_path / "pending.json")
    journal.add("opX", {"address": 2, "bms_name": "BMS_2", "param": "re_bulk_soc",
                        "requested": 10, "before": 5, "sent_ts": 1.0})
    w = W()
    m = _manager(w, journal)
    await w.h.ready()
    await m.recover()
    assert "UNKNOWN_OUTCOME" in (m.blocked(2) or "")
    w.h.clock.t += 1
    await w.h.frame(SETTINGS)  # not the setting's frame type
    assert m.blocked(2) is not None
    await w.h.frame(DEVICE_INFO)
    assert m.blocked(2) is None


async def test_journal_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "pending.json"
    w = W()
    w.m = _manager(w, PendingJournal(path))
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_float_voltage", "3.36")
    saved = json.loads(path.read_text())
    assert list(saved) == ["op0"]
    assert saved["op0"]["param"] == "cell_request_float_voltage"
    assert w.h.settings.ble_command_key.get_secret_value() not in path.read_text()
    # A new process: the journal is read back from the file.
    restarted = PendingJournal(path)
    assert [op for op, _ in restarted.entries()] == ["op0"]
    h2 = Harness()
    m2 = _manager(w, restarted, h2)
    await h2.bridge.start()
    await m2.recover()
    assert _results(h2)[0]["outcome"] == "UNKNOWN_OUTCOME"
    assert json.loads(path.read_text()) == {}


async def test_finished_writes_leave_the_journal(tmp_path: Path) -> None:
    path = tmp_path / "pending.json"
    w = W()
    w.m = _manager(w, PendingJournal(path))
    await w.ready()
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    await w.ack("op0")
    w.h.clock.t += 1
    await w.h.frame(with_value(SETTINGS, 38, "<I", 3455))
    assert _results(w.h)[-1]["outcome"] == "VERIFIED"
    assert json.loads(path.read_text()) == {}
    # An "already set" request never enters the journal.
    await w.m.submit("BMS_2", "cell_request_charge_voltage", "3.455")
    assert json.loads(path.read_text()) == {}


async def test_recover_reports_packs_and_parameters_the_bridge_no_longer_has(
    caplog: pytest.LogCaptureFixture,
) -> None:
    journal = PendingJournal()
    journal.add("a", {"address": 9, "bms_name": "BMS_9", "param": "re_bulk_soc",
                      "requested": 10, "before": None})
    journal.add("b", {"address": 2, "bms_name": "BMS_2", "param": "gone_param",
                      "requested": 1, "before": None})
    journal.add("c", {"param": "x"})
    w = W()
    m = _manager(w, journal)
    await w.h.bridge.start()
    await m.recover()
    topics = [t for t, _, _, _ in w.h.published if t.endswith("/write_result")]
    assert topics == ["BMS_9/write_result", "BMS_2/write_result"]
    assert m.blocked(9) is None
    assert "UNKNOWN_OUTCOME" in (m.blocked(2) or "")
    assert "c: UNKNOWN_OUTCOME" in caplog.text
    assert journal.entries() == []


def test_unreadable_or_unwritable_journal(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    assert PendingJournal(bad).entries() == []
    listed = tmp_path / "list.json"
    listed.write_text("[1, 2]")
    assert PendingJournal(listed).entries() == []
    mixed = tmp_path / "mixed.json"
    mixed.write_text(json.dumps({"ok": {"param": "x"}, "bad": 3}))
    assert [op for op, _ in PendingJournal(mixed).entries()] == ["ok"]
    assert caplog.text.count("unreadable (") == 2
    missing_dir = PendingJournal(tmp_path / "no" / "such" / "dir.json")
    missing_dir.add("op", {"param": "x"})
    assert "could not save" in caplog.text
    missing_dir.remove("op")
    missing_dir.remove("op")  # absent: nothing to save
    assert missing_dir.entries() == []
