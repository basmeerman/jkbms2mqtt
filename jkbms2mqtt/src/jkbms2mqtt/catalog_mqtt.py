"""The catalog on MQTT: retained manifest, bridge entities and commands (contract C1).

- ``jkbms2mqtt/catalog``: the manifest (``catalog.build_manifest``), retained,
  published at start and whenever the catalog or a pack's freshness changes.
- ``sensor.jkbms2mqtt_catalog`` on the bridge device: state = expected packs,
  attributes = the manifest.
- Per pack, ``Archive <name>`` / ``Unarchive <name>`` buttons on the bridge
  device, which publish to ...
- ``jkbms2mqtt/catalog/set``: JSON commands (``catalog.apply_command``).
  Accepted in both topologies; nothing here ever reaches the BMS bus.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from jkbms2mqtt.catalog import Catalog, CatalogEvent, apply_command, build_manifest
from jkbms2mqtt.entities import BRIDGE_DEVICE_ID
from jkbms2mqtt.mqtt import (
    BRIDGE_AVAILABILITY_TOPIC,
    DiscoveryMessage,
    bridge_device_info,
    render,
)

logger = logging.getLogger(__name__)

PublishFn = Callable[[str, str, int, bool], Awaitable[None]]
"""``(topic, payload, qos, retain) -> None``."""

CATALOG_TOPIC = "jkbms2mqtt/catalog"
CATALOG_SET_TOPIC = "jkbms2mqtt/catalog/set"
CATALOG_OBJECT_ID = "catalog"


def catalog_sensor_discovery(*, discovery_prefix: str) -> DiscoveryMessage:
    unique_id = f"{BRIDGE_DEVICE_ID}_{CATALOG_OBJECT_ID}"
    payload: dict[str, Any] = {
        "name": "Catalog",
        "state_topic": CATALOG_TOPIC,
        "value_template": "{{ value_json.packs | selectattr('expected') | list | count }}",
        "json_attributes_topic": CATALOG_TOPIC,
        "unique_id": unique_id,
        "device": bridge_device_info(),
        "availability_topic": BRIDGE_AVAILABILITY_TOPIC,
        "entity_category": "diagnostic",
        "icon": "mdi:battery-sync",
        "unit_of_measurement": "packs",
    }
    return DiscoveryMessage(topic=f"{discovery_prefix}/sensor/{unique_id}/config", payload=payload)


def archive_button_discovery(
    pack_id: str, name: str, *, archive: bool, discovery_prefix: str
) -> DiscoveryMessage:
    action = "archive" if archive else "unarchive"
    unique_id = f"{BRIDGE_DEVICE_ID}_{action}_{pack_id}"
    payload: dict[str, Any] = {
        "name": f"{action.capitalize()} {name}",
        "command_topic": CATALOG_SET_TOPIC,
        "payload_press": json.dumps({"action": action, "pack_id": pack_id}),
        "unique_id": unique_id,
        "device": bridge_device_info(),
        "availability_topic": BRIDGE_AVAILABILITY_TOPIC,
        "entity_category": "config",
        "icon": "mdi:archive-arrow-down" if archive else "mdi:archive-arrow-up",
    }
    return DiscoveryMessage(topic=f"{discovery_prefix}/button/{unique_id}/config", payload=payload)


def catalog_discovery_messages(catalog: Catalog, *, discovery_prefix: str) -> list[DiscoveryMessage]:
    messages = [catalog_sensor_discovery(discovery_prefix=discovery_prefix)]
    for pack in catalog.packs():
        for archive in (True, False):
            messages.append(
                archive_button_discovery(
                    pack.pack_id, pack.name, archive=archive, discovery_prefix=discovery_prefix
                )
            )
    return messages


@dataclass
class CatalogPublisher:
    """Keeps the broker in step with the catalog for one MQTT session.

    Catalog callbacks are synchronous, publishing is not: a change only marks
    the publisher dirty, and ``flush`` (called every second by the session,
    after ``Catalog.tick``) sends what changed.
    """

    catalog: Catalog
    publish: PublishFn
    discovery_prefix: str
    topology: str
    monotonic: Callable[[], float]

    _dirty: bool = field(default=True, init=False)
    _discovery_sent: dict[str, str] = field(default_factory=dict, init=False)
    _unsubscribe: Callable[[], None] | None = field(default=None, init=False)

    def attach(self) -> None:
        self._unsubscribe = self.catalog.subscribe(self._on_change)

    def detach(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    def _on_change(self, _event: CatalogEvent) -> None:
        self._dirty = True

    def resend_all(self) -> None:
        """Home Assistant restarted: everything goes out again at the next flush."""
        self._discovery_sent.clear()
        self._dirty = True

    async def flush(self) -> None:
        if not self._dirty:
            return
        self._dirty = False
        for message in catalog_discovery_messages(self.catalog, discovery_prefix=self.discovery_prefix):
            topic, payload = render(message)
            text = payload.decode()
            if self._discovery_sent.get(topic) != text:
                await self.publish(topic, text, 1, True)
                self._discovery_sent[topic] = text
        manifest = build_manifest(self.catalog, now=self.monotonic(), topology=self.topology)
        await self.publish(CATALOG_TOPIC, json.dumps(manifest, separators=(",", ":")), 1, True)

    def handle_command(self, payload: str) -> bool:
        """Apply a ``jkbms2mqtt/catalog/set`` payload; invalid ones are logged and ignored."""
        try:
            apply_command(self.catalog, json.loads(payload))
        except ValueError as exc:  # CatalogError and bad JSON alike
            logger.warning("catalog: command %r ignored: %s", payload, exc)
            return False
        return True
