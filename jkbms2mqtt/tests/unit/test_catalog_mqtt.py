"""Tests for catalog_mqtt.py — manifest, bridge entities and commands on MQTT (contract C1)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from jkbms2mqtt.catalog import Catalog
from jkbms2mqtt.catalog_mqtt import (
    CATALOG_SET_TOPIC,
    CATALOG_TOPIC,
    CatalogPublisher,
    catalog_discovery_messages,
)
from jkbms2mqtt.mqtt import BRIDGE_AVAILABILITY_TOPIC


@dataclass
class Recorder:
    messages: list[tuple[str, str, int, bool]] = field(default_factory=list)

    async def __call__(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        self.messages.append((topic, payload, qos, retain))

    def topics(self) -> list[str]:
        return [m[0] for m in self.messages]


def _setup(addresses: tuple[int, ...] = (0, 2)) -> tuple[Catalog, CatalogPublisher, Recorder]:
    catalog = Catalog(monotonic=lambda: 10.0, utc=lambda: datetime(2026, 12, 1, 12, tzinfo=UTC))
    catalog.seed(addresses)
    rec = Recorder()
    publisher = CatalogPublisher(
        catalog=catalog, publish=rec, discovery_prefix="homeassistant",
        topology="passive_listening", monotonic=lambda: 10.0,
    )
    publisher.attach()
    return catalog, publisher, rec


def _payload(rec: Recorder, topic: str) -> dict[str, object]:
    return json.loads(next(p for t, p, _, _ in reversed(rec.messages) if t == topic))  # type: ignore[no-any-return]


class TestDiscovery:
    def test_catalog_sensor(self) -> None:
        """sensor.jkbms2mqtt_catalog on the bridge device: state = expected packs."""
        catalog, _, _ = _setup()
        sensor = catalog_discovery_messages(catalog, discovery_prefix="homeassistant")[0]
        assert sensor.topic == "homeassistant/sensor/jkbms2mqtt_bridge_catalog/config"
        assert sensor.payload is not None
        assert sensor.payload["name"] == "Catalog"
        assert sensor.payload["state_topic"] == sensor.payload["json_attributes_topic"] == CATALOG_TOPIC
        assert "selectattr('expected')" in sensor.payload["value_template"]
        assert sensor.payload["device"]["name"] == "jkbms2mqtt"
        assert sensor.payload["availability_topic"] == BRIDGE_AVAILABILITY_TOPIC

    def test_archive_buttons_per_pack(self) -> None:
        catalog, _, _ = _setup()
        buttons = catalog_discovery_messages(catalog, discovery_prefix="homeassistant")[1:]
        assert [(b.payload or {})["name"] for b in buttons] == [
            "Archive BMS 0", "Unarchive BMS 0", "Archive BMS 2", "Unarchive BMS 2",
        ]
        first = buttons[0].payload or {}
        assert buttons[0].topic == "homeassistant/button/jkbms2mqtt_bridge_archive_p001/config"
        assert first["command_topic"] == CATALOG_SET_TOPIC
        assert json.loads(first["payload_press"]) == {"action": "archive", "pack_id": "p001"}
        assert first["entity_category"] == "config"


class TestPublisher:
    async def test_first_flush_sends_discovery_and_retained_manifest(self) -> None:
        _, publisher, rec = _setup()
        await publisher.flush()
        assert all(retain for _, _, _, retain in rec.messages)
        manifest = _payload(rec, CATALOG_TOPIC)
        assert [p["bus_address"] for p in manifest["packs"]] == [0, 2]  # type: ignore[index, union-attr]
        rec.messages.clear()
        await publisher.flush()  # nothing changed
        assert rec.messages == []

    async def test_a_change_republishes_only_what_changed(self) -> None:
        catalog, publisher, rec = _setup()
        await publisher.flush()
        rec.messages.clear()
        catalog.rename("p002", "Rack 2")
        await publisher.flush()
        assert sorted(rec.topics()) == sorted([
            "homeassistant/button/jkbms2mqtt_bridge_archive_p002/config",
            "homeassistant/button/jkbms2mqtt_bridge_unarchive_p002/config",
            CATALOG_TOPIC,
        ])

    async def test_freshness_transition_republishes_the_manifest(self) -> None:
        catalog, publisher, rec = _setup()
        await publisher.flush()
        rec.messages.clear()
        catalog.tick(10.0)
        await publisher.flush()
        assert rec.topics() == [CATALOG_TOPIC]

    async def test_resend_all(self) -> None:
        _, publisher, rec = _setup()
        await publisher.flush()
        count = len(rec.messages)
        rec.messages.clear()
        publisher.resend_all()
        await publisher.flush()
        assert len(rec.messages) == count

    async def test_detach_stops_following_the_catalog(self) -> None:
        catalog, publisher, rec = _setup()
        await publisher.flush()
        publisher.detach()
        publisher.detach()
        rec.messages.clear()
        catalog.archive("p001")
        await publisher.flush()
        assert rec.messages == []

    async def test_commands(self, caplog: pytest.LogCaptureFixture) -> None:
        """B4: archive via the JSON topic; invalid commands are logged and ignored."""
        catalog, publisher, rec = _setup()
        assert publisher.handle_command('{"action": "archive", "pack_id": "p002"}') is True
        assert catalog.pack("p002").archived
        await publisher.flush()
        manifest = _payload(rec, CATALOG_TOPIC)
        assert manifest["packs"][1]["archived"] is True  # type: ignore[index]
        for bad in ("not json", '{"action": "explode"}', '{"action": "archive", "pack_id": "p404"}'):
            assert publisher.handle_command(bad) is False
        assert caplog.text.count("catalog: command") == 3
