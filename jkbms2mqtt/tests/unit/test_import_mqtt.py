"""History import over MQTT: commands, retained report, bridge entities (CAP-15)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from jkbms2mqtt import import_mqtt as im
from jkbms2mqtt.import_mqtt import (
    IMPORT_REPORT_TOPIC,
    IMPORT_SET_TOPIC,
    ImportController,
    ImportState,
    import_discovery_messages,
)
from jkbms2mqtt.store import RunRow, Store, StorePaths, StoreWriter
from tests.fake_ha import TOKEN, FakeRecorder
from tests.unit.test_history_import import DAY_START, NOW, TZ, discharge_states, make_catalog

H = timedelta(hours=1)
WINDOW = {"pack_id": "p001", "start": DAY_START.isoformat(), "end": (DAY_START + 24 * H).isoformat()}


class Broker:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, int, bool]] = []

    async def publish(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        self.messages.append((topic, payload, qos, retain))

    def reports(self) -> list[dict[str, Any]]:
        return [json.loads(p) for t, p, _, _ in self.messages if t == IMPORT_REPORT_TOPIC]


@pytest.fixture
def writer(tmp_path: Path) -> Iterator[StoreWriter]:
    store = Store.open(StorePaths(tmp_path / "bbc.sqlite3", tmp_path / "a", tmp_path / "b"), now=NOW)
    store.save_catalog(make_catalog().state())
    w = StoreWriter(store)
    yield w
    w.close()


@pytest.fixture
def fake() -> FakeRecorder:
    f = FakeRecorder()
    for entity_id, rows in discharge_states(DAY_START + 8 * H).items():
        f.add_history(entity_id, rows)
    return f


def controller(writer: StoreWriter, fake: FakeRecorder, broker: Broker, **kw: Any) -> ImportController:
    return ImportController(
        catalog=make_catalog(), writer=writer, publish=broker.publish, tz=TZ,
        token=kw.pop("token", TOKEN), ws_factory=fake.factory(), clock=lambda: NOW, **kw,
    )


def cmd(**kw: Any) -> str:
    return json.dumps(kw)


def test_discovery_entities() -> None:
    sensor, dry, confirm = import_discovery_messages(discovery_prefix="homeassistant")
    assert sensor.topic == "homeassistant/sensor/jkbms2mqtt_bridge_history_import/config"
    assert sensor.payload is not None
    # Device "jkbms2mqtt" + name "History import" -> sensor.jkbms2mqtt_history_import
    assert sensor.payload["name"] == "History import"
    assert sensor.payload["device"]["name"] == "jkbms2mqtt"
    assert sensor.payload["state_topic"] == sensor.payload["json_attributes_topic"] == IMPORT_REPORT_TOPIC
    assert dry.payload is not None and confirm.payload is not None
    assert dry.payload["command_topic"] == confirm.payload["command_topic"] == IMPORT_SET_TOPIC
    assert json.loads(dry.payload["payload_press"]) == {"action": "dry_run"}
    assert json.loads(confirm.payload["payload_press"]) == {"action": "confirm"}


async def test_publish_discovery_retained(writer: StoreWriter, fake: FakeRecorder) -> None:
    broker = Broker()
    await controller(writer, fake, broker).publish_discovery()
    assert len(broker.messages) == 3
    assert all(retain for *_, retain in broker.messages)


async def test_dry_run_then_confirm_then_rerun_adds_nothing(writer: StoreWriter, fake: FakeRecorder) -> None:
    """CAP-15: dry run first, explicit confirm, retained report, idempotent repeat."""
    broker = Broker()
    handed: list[RunRow] = []
    c = controller(writer, fake, broker, on_runs=handed.extend)
    await c.handle(cmd(action="dry_run", **WINDOW))
    assert c.state is ImportState.DRY_RUN_READY
    reports = broker.reports()
    assert reports[0]["message"] == "dry run running"
    assert reports[-1]["state"] == "dry_run_ready"
    assert reports[-1]["runs"]["accepted"] == 1
    assert all(retain for t, _, _, retain in broker.messages if t == IMPORT_REPORT_TOPIC)
    assert writer.store.conn.execute("SELECT COUNT(*) FROM day_agg").fetchone() == (0,)

    await c.handle(cmd(action="confirm", pack_id="p001"))
    assert c.state is ImportState.DONE
    assert broker.reports()[-1]["result"]["days_written"] == 1
    assert writer.store.conn.execute("SELECT COUNT(*) FROM imports").fetchone() == (1,)
    # The stored run goes to the live pipeline (``UsagePipeline.add_runs``) at once.
    assert handed == writer.store.load_runs() and len(handed) == 1

    # The Dry run button repeats the last window; nothing is left to import.
    await c.handle(cmd(action="dry_run"))
    assert broker.reports()[-1]["days_to_write"] == 0
    await c.handle(cmd(action="confirm"))
    assert broker.reports()[-1]["result"]["import_id"] is None
    assert writer.store.conn.execute("SELECT COUNT(*) FROM imports").fetchone() == (1,)
    assert len(handed) == 1


async def test_confirm_needs_a_matching_dry_run(writer: StoreWriter, fake: FakeRecorder) -> None:
    broker = Broker()
    c = controller(writer, fake, broker)
    await c.handle(cmd(action="confirm"))
    assert broker.messages == []
    await c.handle(cmd(action="dry_run", **WINDOW))
    await c.handle(cmd(action="confirm", pack_id="p002"))
    assert c.state is ImportState.DRY_RUN_READY
    await c.handle(cmd(action="cancel"))
    assert c.state is ImportState.IDLE and c.plan is None
    await c.handle(cmd(action="confirm"))
    assert writer.store.conn.execute("SELECT COUNT(*) FROM imports").fetchone() == (0,)


async def test_confirm_failure_reports_and_stores_nothing(
    writer: StoreWriter, fake: FakeRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = Broker()
    c = controller(writer, fake, broker)
    await c.handle(cmd(action="dry_run", **WINDOW))

    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(im, "apply_plan", boom)
    await c.handle(cmd(action="confirm"))
    assert c.state is ImportState.FAILED
    last = broker.reports()[-1]
    assert "nothing was stored" in last["error"]
    assert last["dry_run"]["runs"]["accepted"] == 1


@pytest.mark.parametrize(
    ("command", "setup", "error"),
    [
        ({"action": "dry_run"}, None, "no import window requested yet"),
        ({"action": "dry_run", "pack_id": "p404", "start": "x", "end": "y"}, None, "invalid request"),
        ({"action": "dry_run", **WINDOW}, "no_token", "no SUPERVISOR_TOKEN"),
        ({"action": "dry_run", **WINDOW}, "refuse", "dry run failed"),
    ],
)
async def test_dry_run_failures(
    writer: StoreWriter, fake: FakeRecorder, monkeypatch: pytest.MonkeyPatch,
    *, command: dict[str, Any], setup: str | None, error: str,
) -> None:
    broker = Broker()
    kw: dict[str, Any] = {}
    if setup == "no_token":
        kw["token"] = None
        monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    if setup == "refuse":
        fake.fail["history/history_during_period"] = "unauthorized"
    c = controller(writer, fake, broker, **kw)
    await c.handle(json.dumps(command))
    assert c.state is ImportState.FAILED
    assert error in broker.reports()[-1]["error"]


@pytest.mark.parametrize("payload", ["not json", "[1]", cmd(action="explode")])
async def test_invalid_commands_ignored(writer: StoreWriter, fake: FakeRecorder, payload: str) -> None:
    broker = Broker()
    c = controller(writer, fake, broker)
    await c.handle(payload)
    assert broker.messages == []
    assert c.state is ImportState.IDLE


async def test_one_operation_at_a_time(writer: StoreWriter, fake: FakeRecorder) -> None:
    broker = Broker()
    c = controller(writer, fake, broker)
    task = c.submit(cmd(action="dry_run", **WINDOW))
    await asyncio.sleep(0)
    assert c._lock.locked()
    await c.handle(cmd(action="cancel"))     # ignored while busy
    await task
    assert c.state is ImportState.DRY_RUN_READY
    assert not c._tasks
