"""The history import on MQTT: command topic, retained report, bridge entities (CAP-15).

- ``jkbms2mqtt/import/set``: JSON commands
  ``{"action": "dry_run", "pack_id": "p001", "start": "…", "end": "…"}`` (optional
  ``entities``, ``statistics``, ``cycle_s``; see ``history_import.parse_request``),
  ``{"action": "confirm"}`` (optionally repeating ``pack_id``/``start``/``end``, which
  must then match the dry run) and ``{"action": "cancel"}``. A ``dry_run`` without a
  window repeats the last requested one. Invalid commands are logged and reported.
- ``jkbms2mqtt/import/report`` (retained): ``{"state": …, …report}``. ``state`` is
  ``idle`` | ``dry_run_ready`` | ``importing`` | ``done`` | ``failed``.
- On the bridge device: ``sensor.jkbms2mqtt_history_import`` (state from the report,
  report as attributes) and the buttons ``History import dry run`` / ``History import
  confirm``, which act on the last requested pack and window.

Nothing here reaches the BMS bus; commands are accepted in both topologies.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Final
from zoneinfo import ZoneInfo

from jkbms2mqtt.catalog import Catalog
from jkbms2mqtt.catalog_mqtt import PublishFn
from jkbms2mqtt.entities import BRIDGE_DEVICE_ID
from jkbms2mqtt.ha_ws import WsFactory, session, supervisor_token
from jkbms2mqtt.history_import import (
    ImportPlan,
    ImportRequestError,
    apply_plan,
    dry_run,
    load_context,
    parse_request,
    summary,
)
from jkbms2mqtt.mqtt import BRIDGE_AVAILABILITY_TOPIC, DiscoveryMessage, bridge_device_info, render
from jkbms2mqtt.store import RunRow, StoreWriter

logger = logging.getLogger(__name__)

IMPORT_SET_TOPIC: Final = "jkbms2mqtt/import/set"
IMPORT_REPORT_TOPIC: Final = "jkbms2mqtt/import/report"
SENSOR_OBJECT_ID: Final = "history_import"
WINDOW_KEYS: Final = ("pack_id", "start", "end")
DRY_RUN_TIMEOUT_S: Final = 600.0


def _task_done(tasks: set[asyncio.Task[None]]) -> Callable[[asyncio.Task[None]], None]:
    """Forget a finished command task, logging an error it ended with."""

    def done(task: asyncio.Task[None]) -> None:
        tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.error("import: command failed: %s: %s", type(exc).__name__, exc)

    return done


class ImportState(str, Enum):
    IDLE = "idle"
    DRY_RUN_READY = "dry_run_ready"
    IMPORTING = "importing"
    DONE = "done"
    FAILED = "failed"


def import_sensor_discovery(*, discovery_prefix: str) -> DiscoveryMessage:
    unique_id = f"{BRIDGE_DEVICE_ID}_{SENSOR_OBJECT_ID}"
    payload: dict[str, Any] = {
        "name": "History import",
        "state_topic": IMPORT_REPORT_TOPIC,
        "value_template": "{{ value_json.state }}",
        "json_attributes_topic": IMPORT_REPORT_TOPIC,
        "unique_id": unique_id,
        "device": bridge_device_info(),
        "availability_topic": BRIDGE_AVAILABILITY_TOPIC,
        "entity_category": "diagnostic",
        "icon": "mdi:database-import",
    }
    return DiscoveryMessage(topic=f"{discovery_prefix}/sensor/{unique_id}/config", payload=payload)


def import_button_discovery(action: str, label: str, *, discovery_prefix: str) -> DiscoveryMessage:
    unique_id = f"{BRIDGE_DEVICE_ID}_{SENSOR_OBJECT_ID}_{action}"
    payload: dict[str, Any] = {
        "name": f"History import {label}",
        "command_topic": IMPORT_SET_TOPIC,
        "payload_press": json.dumps({"action": action}),
        "unique_id": unique_id,
        "device": bridge_device_info(),
        "availability_topic": BRIDGE_AVAILABILITY_TOPIC,
        "entity_category": "config",
        "icon": "mdi:database-search" if action == "dry_run" else "mdi:database-check",
    }
    return DiscoveryMessage(topic=f"{discovery_prefix}/button/{unique_id}/config", payload=payload)


def import_discovery_messages(*, discovery_prefix: str) -> list[DiscoveryMessage]:
    return [
        import_sensor_discovery(discovery_prefix=discovery_prefix),
        import_button_discovery("dry_run", "dry run", discovery_prefix=discovery_prefix),
        import_button_discovery("confirm", "confirm", discovery_prefix=discovery_prefix),
    ]


@dataclass
class ImportController:
    """State machine behind the command topic; one operation at a time."""

    catalog: Catalog
    writer: StoreWriter
    publish: PublishFn
    tz: ZoneInfo
    discovery_prefix: str = "homeassistant"
    token: str | None = None
    ws_factory: WsFactory | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    timeout_s: float = DRY_RUN_TIMEOUT_S
    # The live pipeline's ``add_runs``: imported runs count in the estimates at once.
    on_runs: Callable[[Sequence[RunRow]], None] | None = None

    state: ImportState = field(default=ImportState.IDLE, init=False)
    report: dict[str, Any] = field(default_factory=dict, init=False)
    plan: ImportPlan | None = field(default=None, init=False)
    last_window: dict[str, Any] | None = field(default=None, init=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _tasks: set[asyncio.Task[None]] = field(default_factory=set, init=False)

    async def publish_discovery(self) -> None:
        """At connect and whenever Home Assistant restarts (its birth message)."""
        for message in import_discovery_messages(discovery_prefix=self.discovery_prefix):
            topic, payload = render(message)
            await self.publish(topic, payload.decode(), 1, True)

    async def publish_report(self) -> None:
        body = {"state": self.state.value, **self.report}
        await self.publish(IMPORT_REPORT_TOPIC, json.dumps(body, separators=(",", ":")), 1, True)

    async def _set(self, state: ImportState, report: dict[str, Any]) -> None:
        """Keep the new state and report, then publish it if the session allows.

        A dry run can outlive the MQTT session that started it; publishing through
        the closed session's client then fails. That is logged, never raised: the
        report is kept and goes out when the next session announces it
        (``SessionOutputs.announce_imports``).
        """
        self.state, self.report = state, report
        try:
            await self.publish_report()
        except Exception as exc:
            logger.warning("import: report not published (%s: %s); it is sent again on the "
                           "next connection", type(exc).__name__, exc)

    def submit(self, payload: str) -> asyncio.Task[None]:
        """Handle a command in the background (a dry run may take minutes)."""
        task = asyncio.create_task(self.handle(payload))
        self._tasks.add(task)
        task.add_done_callback(_task_done(self._tasks))
        return task

    async def handle(self, payload: str) -> None:
        try:
            command = json.loads(payload)
        except ValueError:
            command = None
        if not isinstance(command, dict):
            logger.warning("import: command %r ignored: not a JSON object", payload)
            return
        action = command.get("action")
        if self._lock.locked():
            logger.warning("import: %r ignored: an import operation is running", action)
            return
        async with self._lock:
            if action == "dry_run":
                await self._dry_run(command)
            elif action == "confirm":
                await self._confirm(command)
            elif action == "cancel":
                self.plan = None
                await self._set(ImportState.IDLE, {"message": "cancelled"})
            else:
                logger.warning("import: unknown action %r ignored", action)

    async def _fail(self, message: str, **extra: Any) -> None:
        logger.warning("import: %s", message)
        self.plan = None
        await self._set(ImportState.FAILED, {"error": message, **extra})

    async def _dry_run(self, command: dict[str, Any]) -> None:
        if any(k in command for k in WINDOW_KEYS):
            window = {k: v for k, v in command.items() if k != "action"}
        elif self.last_window is not None:
            window = self.last_window
        else:
            await self._fail("no import window requested yet: publish a dry_run with "
                             "pack_id, start and end to jkbms2mqtt/import/set first")
            return
        self.last_window = window
        try:
            request = parse_request(window, self.catalog)
        except ImportRequestError as exc:
            await self._fail(f"invalid request: {exc}")
            return
        token = supervisor_token(self.token)
        if not token:
            await self._fail("no SUPERVISOR_TOKEN (not running as an add-on)")
            return
        self.plan = None
        await self._set(self.state, {"message": "dry run running", "request": request.to_json()})
        now = self.clock()
        try:
            context = await self.writer.run(lambda store: load_context(store, request.pack_id, self.tz))
            async with asyncio.timeout(self.timeout_s), session(token, self.ws_factory) as ws:
                plan = await dry_run(ws, request, context=context, catalog=self.catalog, tz=self.tz, now=now)
        except Exception as exc:  # WebSocket, timeout, store: report, never crash the bridge
            await self._fail(f"dry run failed: {type(exc).__name__}: {exc}")
            return
        self.plan = plan
        await self._set(ImportState.DRY_RUN_READY, plan.report)

    async def _confirm(self, command: dict[str, Any]) -> None:
        plan = self.plan
        if plan is None or self.state is not ImportState.DRY_RUN_READY:
            logger.warning("import: confirm ignored: no dry run is ready")
            return
        asked = {k: command[k] for k in WINDOW_KEYS if k in command}
        shown = {k: (self.last_window or {}).get(k) for k in asked}
        if asked != shown:
            logger.warning("import: confirm ignored: %s does not match the dry run %s", asked, shown)
            return
        await self._set(ImportState.IMPORTING, plan.report)
        try:
            result = await self.writer.run(lambda store: apply_plan(store, plan, now=self.clock()))
        except Exception as exc:  # the transaction rolled back: nothing was stored
            await self._fail(f"import failed, nothing was stored: {type(exc).__name__}: {exc}",
                             dry_run=plan.report)
            return
        self.plan = None
        if self.on_runs is not None and result.runs:
            self.on_runs(result.runs)
        await self._set(ImportState.DONE, {**plan.report, "result": summary(result)})
