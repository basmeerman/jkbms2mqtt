"""Bank and usage publishers, their session wiring in app.py, and the listener hooks."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from jkbms2mqtt.app import open_catalog, session_outputs, start_pipelines, start_statistics_export
from jkbms2mqtt.bank_mqtt import BankPublisher, LiveTracker
from jkbms2mqtt.catalog import Catalog
from jkbms2mqtt.config import Settings, Topology
from jkbms2mqtt.import_mqtt import IMPORT_REPORT_TOPIC, IMPORT_SET_TOPIC
from jkbms2mqtt.passive_listener import PassiveListener
from jkbms2mqtt.protocol.jk_modbus import RT_BLOCK_WORDS, decode_realtime
from jkbms2mqtt.protocol.jk_settings import BASIC_REGISTERS
from jkbms2mqtt.store import Store, StorePaths, StoreWriter
from jkbms2mqtt.usage import UsagePipeline
from jkbms2mqtt.usage_mqtt import UsagePublisher

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@dataclass
class Recorder:
    messages: list[tuple[str, str, int, bool]] = field(default_factory=list)

    async def __call__(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        self.messages.append((topic, payload, qos, retain))

    def topics(self) -> list[str]:
        return [m[0] for m in self.messages]


@dataclass
class Clock:
    t: float = 0.0

    def mono(self) -> float:
        return self.t

    def utc(self) -> datetime:
        return T0 + timedelta(seconds=self.t)


def _live(soc: int = 50) -> Any:
    return dataclasses.replace(decode_realtime([0] * RT_BLOCK_WORDS), soc_percentage=soc,
                               total_current_a=-5.0, total_voltage_v=52.0,
                               nominal_capacity_ah=314.0, cell_count=16)


async def test_bank_publisher_rate_limit_and_resend() -> None:
    """C3: discovery once per session, state at most once per 5 s, not retained."""
    clock = Clock()
    catalog = Catalog(monotonic=clock.mono, utc=clock.utc)
    catalog.confirm(1)
    tracker = LiveTracker(catalog)
    tracker.attach()
    balance = next(r for r in BASIC_REGISTERS if r.name == "balance_switch")
    tracker.on_settings(1, {balance: True})
    tracker.on_settings(9, {balance: False})          # not a catalog pack: ignored
    catalog.on_sample(1, clock.t, clock.utc(), _live())
    (snap,) = tracker.snapshots(clock.t)
    assert snap.balance_on is True
    rec = Recorder()
    pub = BankPublisher(tracker=tracker, publish=rec, discovery_prefix="homeassistant",
                        monotonic=clock.mono)
    await pub.flush()
    configs = [m for m in rec.messages if m[0].endswith("/config")]
    states = [m for m in rec.messages if m[0] == "jkbms2mqtt/bank/bank_packs_current"]
    assert len(configs) == 10 and all(m[3] for m in configs)
    assert states == [("jkbms2mqtt/bank/bank_packs_current", "1", 0, False)]
    clock.t = 4.0
    await pub.flush()
    assert rec.topics().count("jkbms2mqtt/bank/bank_packs_current") == 1
    clock.t = 5.0
    await pub.flush()
    assert rec.topics().count("jkbms2mqtt/bank/bank_packs_current") == 2
    pub.resend_all()
    await pub.flush()
    assert rec.topics().count("jkbms2mqtt/bank/bank_packs_current") == 3
    assert len([t for t in rec.topics() if t.endswith("/config")]) == 20


async def test_usage_publisher_follows_the_pack_identity(tmp_path: Path) -> None:
    """A replacement on the same address gets its own sensors; the old pack keeps its own."""
    clock = Clock()
    catalog = Catalog(monotonic=clock.mono, utc=clock.utc)
    catalog.confirm(3)
    usage = UsagePipeline(catalog, tz=ZoneInfo("UTC"))
    usage.attach()
    rec = Recorder()
    pub = UsagePublisher(pipeline=usage, catalog=catalog, publish=rec, discovery_prefix="ha")
    await pub.flush()
    assert [p.pack_id for p in pub.published_packs()] == ["p001"]
    assert "ha/sensor/jkbms2mqtt_p001_capacity_estimate/config" in rec.topics()
    # The address-keyed copies of earlier development builds are cleared, once per session.
    assert ("ha/sensor/BMS_3_device_charged_energy/config", "", 1, True) in rec.messages
    assert ("BMS_3/charged_energy", "", 1, True) in rec.messages
    new = catalog.register_replacement(3)
    assert [p.pack_id for p in pub.published_packs()] == ["p001", new.pack_id]
    await pub.flush()                          # the new identity is announced at once
    assert f"ha/sensor/jkbms2mqtt_{new.pack_id}_capacity_estimate/config" in rec.topics()
    assert rec.topics().count("ha/sensor/BMS_3_device_charged_energy/config") == 1
    count = len(rec.messages)
    await pub.flush()                          # same minute, same version: nothing new
    assert len(rec.messages) == count
    pub.resend_all()
    await pub.flush()
    assert len(rec.messages) > count


async def test_session_wiring(tmp_path: Path) -> None:
    """A session is a new energy source; HA's birth resends bank and usage sensors."""
    settings = Settings(topology=Topology.PASSIVE_LISTENING)
    clock = Clock()
    catalog, writer = open_catalog(
        settings, known=[0],
        open_store=lambda: Store.open(StorePaths(live=tmp_path / "db.sqlite3",
                                                 data_snapshot=tmp_path / "a",
                                                 config_snapshot=tmp_path / "b"), now=T0),
        monotonic=clock.mono, utc=clock.utc,
    )
    tz = ZoneInfo("Europe/Amsterdam")
    pipelines = await start_pipelines(settings, catalog, writer, tz=tz, now=T0)
    # One history import per process, on the usage pipeline's time zone and runs.
    imports = pipelines.imports
    assert imports is not None and imports.tz is tz
    assert imports.on_runs == pipelines.usage.add_runs
    await imports.publish_report()                       # before any session: goes nowhere
    rec = Recorder()
    outputs = session_outputs(settings, catalog, pipelines, rec, monotonic=clock.mono)
    assert outputs.imports is imports and imports.publish is rec
    await outputs.announce_imports()
    p = settings.discovery_prefix
    assert {f"{p}/sensor/jkbms2mqtt_bridge_history_import/config",
            f"{p}/button/jkbms2mqtt_bridge_history_import_dry_run/config",
            f"{p}/button/jkbms2mqtt_bridge_history_import_confirm/config",
            IMPORT_REPORT_TOPIC} <= set(rec.topics())
    assert outputs.handle_command("jkbms2mqtt/catalog/set", "{}") is False
    assert outputs.handle_command(IMPORT_SET_TOPIC, '{"action": "cancel"}') is True
    await asyncio.gather(*imports._tasks)
    assert json.loads(rec.messages[-1][1])["state"] == "idle"
    await outputs.flush()
    sent = len(rec.messages)
    outputs.resend_all()
    await outputs.flush()
    assert len(rec.messages) > sent
    pipelines.close()
    assert writer is not None
    writer.close()


async def test_unreadable_usage_store_is_not_written(tmp_path: Path,
                                                     caplog: pytest.LogCaptureFixture) -> None:
    """Fresh counters must never overwrite stored ones that could not be read."""
    settings = Settings()
    catalog = Catalog(monotonic=lambda: 0.0)
    store = Store.open(StorePaths(live=tmp_path / "db.sqlite3", data_snapshot=tmp_path / "a",
                                  config_snapshot=tmp_path / "b"), now=T0)
    store.conn.execute("DROP TABLE runs")
    writer = StoreWriter(store)
    pipelines = await start_pipelines(settings, catalog, writer, tz=ZoneInfo("UTC"), now=T0)
    assert "cannot read the stored usage" in caplog.text
    assert pipelines.usage._submit is None
    assert pipelines.imports is None
    writer.close()


async def test_listener_hooks() -> None:
    """Settings frames reach the bank tracker; a stream restart is a new energy source."""
    seen: list[int] = []
    resets: list[bool] = []
    listener = PassiveListener(
        settings=Settings(topology=Topology.PASSIVE_LISTENING),
        publish=Recorder(), monotonic=lambda: 0.0,
        on_settings=lambda address, _values: seen.append(address),
        on_reconnect=lambda: resets.append(True),
    )
    listener.reset_stream()
    assert resets == [True]
    from tests.passive_replay import SMOKE, load_chunks

    for _, chunk in load_chunks(SMOKE)[:400]:
        await listener.feed(chunk)
    assert set(seen) <= {0, 2, 3, 4, 5, 6} and seen


def test_capacity_attributes_are_json(tmp_path: Path) -> None:
    clock = Clock()
    catalog = Catalog(monotonic=clock.mono, utc=clock.utc)
    catalog.confirm(1)
    usage = UsagePipeline(catalog, tz=ZoneInfo("UTC"))
    usage.attach()
    state, attrs = usage.pack_capacity("p001")
    assert state is None and json.loads(json.dumps(attrs))["status"] == "No valid run yet"


async def test_pipelines_without_a_store(caplog: pytest.LogCaptureFixture) -> None:
    catalog = Catalog(monotonic=lambda: 0.0)
    pipelines = await start_pipelines(Settings(), catalog, None, tz=ZoneInfo("UTC"), now=T0)
    assert pipelines.usage._submit is None and pipelines.tracker.missing_fields == frozenset()
    assert pipelines.imports is None
    rec = Recorder()
    outputs = session_outputs(Settings(), catalog, pipelines, rec)
    await outputs.announce_imports()
    assert rec.messages == []
    with caplog.at_level(logging.WARNING):
        assert outputs.handle_command(IMPORT_SET_TOPIC, '{"action": "cancel"}') is True
    assert "the store is not available" in caplog.text


async def test_statistics_export_needs_store_and_token(tmp_path: Path) -> None:
    """One export task per process, only with the store and the Supervisor token."""
    assert start_statistics_export(None, "token") is None
    writer = StoreWriter(Store.open(StorePaths(live=tmp_path / "db.sqlite3", data_snapshot=tmp_path / "a",
                                               config_snapshot=tmp_path / "b"), now=T0))
    try:
        assert start_statistics_export(writer, None) is None
        assert start_statistics_export(writer, "") is None
        task = start_statistics_export(writer, "token")
        assert task is not None
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    finally:
        writer.close()
