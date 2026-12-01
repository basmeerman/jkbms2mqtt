"""A scripted Home Assistant WebSocket peer for the Recorder commands we use.

It enforces what Home Assistant core enforces (sources in the module docstrings of
``jkbms2mqtt.ha_statistics`` and ``jkbms2mqtt.history_import``, core
``0f6a0a7df71f93f57a6a6f76daa6269f64260b0d``):

- ``recorder/import_statistics``: external statistic id format (``VALID_STATISTIC_ID``),
  ``source`` == the id's domain, ``start`` timezone aware and at the top of the hour,
  ``unit_of_measurement`` valid for ``unit_class``; an existing hour is updated in place.
  ``mean_type`` and ``unit_class`` are required here (HA deprecated their absence).
- ``recorder/statistics_during_period``: rows with ``start >= start_time`` (and
  ``< end_time``), ``start`` in ms; ``change`` = sum − previous row's sum (0 before the
  first); ``period: "month"`` reduces to the last hourly sum of each (UTC) month.
- ``history/history_during_period``: compressed rows ``{"s", "lu"}`` with ``start < lu
  < end`` (``recorder/history/__init__.py``), plus the state holding at ``start``, stamped
  ``start``, when ``include_start_time_state``.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

TOKEN = "addon-token"
VALID_STATISTIC_ID = re.compile(r"^(?!.+__)(?!_)[\da-z_]+(?<!_):(?!_)[\da-z_]+(?<!_)$")
ENERGY_UNITS = {"Wh", "kWh", "MWh", "GWh", "TWh", "J", "kJ", "MJ", "GJ", "cal", "kcal", "Mcal", "Gcal", "mWh"}


class FakeRecorder:
    def __init__(self) -> None:
        self.stats: dict[str, dict[datetime, dict[str, float]]] = {}
        self.meta: dict[str, dict[str, Any]] = {}
        self.history: dict[str, list[tuple[float, str]]] = {}
        self.sent: list[dict[str, Any]] = []
        self.fail: dict[str, str] = {}       # command type -> error code
        self.auth_ok = True
        self.out: asyncio.Queue[str] = asyncio.Queue()

    # -- helpers for tests ------------------------------------------------------------------

    def calls(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.sent if m.get("type") == kind]

    def sums(self, sid: str) -> list[tuple[datetime, float]]:
        return [(h, row["sum"]) for h, row in sorted(self.stats.get(sid, {}).items())]

    def add_history(self, entity_id: str, rows: list[tuple[datetime, str]]) -> None:
        self.history.setdefault(entity_id, []).extend((t.timestamp(), s) for t, s in rows)
        self.history[entity_id].sort()

    def add_stat(self, sid: str, start: datetime, total: float) -> None:
        self.stats.setdefault(sid, {})[start] = {"sum": total, "state": total}

    # -- transport --------------------------------------------------------------------------

    async def send(self, message: str) -> None:
        msg = json.loads(message)
        self.sent.append(msg)
        if msg["type"] == "auth":
            ok = self.auth_ok and msg.get("access_token") == TOKEN
            self.out.put_nowait(json.dumps({"type": "auth_ok"} if ok else {"type": "auth_invalid", "message": "bad"}))
            return
        if msg["type"] in self.fail:
            self.out.put_nowait(json.dumps(self._error(msg["id"], self.fail[msg["type"]])))
            return
        try:
            result = getattr(self, "_" + msg["type"].replace("/", "_"))(msg)
        except ValueError as exc:
            reply = self._error(msg["id"], "home_assistant_error", str(exc))
        else:
            reply = {"id": msg["id"], "type": "result", "success": True, "result": result}
        self.out.put_nowait(json.dumps(reply))

    async def recv(self) -> str:
        return await self.out.get()

    def factory(self) -> Any:
        @asynccontextmanager
        async def _cm() -> AsyncIterator[FakeRecorder]:
            self.out = asyncio.Queue()
            self.out.put_nowait(json.dumps({"type": "auth_required", "ha_version": "2026.12.0"}))
            yield self

        return _cm

    @staticmethod
    def _error(msg_id: int, code: str, message: str = "") -> dict[str, Any]:
        return {"id": msg_id, "type": "result", "success": False, "error": {"code": code, "message": message or code}}

    # -- commands ---------------------------------------------------------------------------

    def _recorder_import_statistics(self, msg: dict[str, Any]) -> None:
        meta = msg["metadata"]
        for key in ("has_sum", "name", "source", "statistic_id", "unit_of_measurement", "mean_type", "unit_class"):
            if key not in meta:
                raise ValueError(f"metadata misses {key}")
        sid = meta["statistic_id"]
        if not VALID_STATISTIC_ID.match(sid):
            raise ValueError("Invalid statistic_id")
        if meta["source"] != sid.split(":", 1)[0]:
            raise ValueError("Invalid source")
        if meta["unit_class"] == "energy" and meta["unit_of_measurement"] not in ENERGY_UNITS:
            raise ValueError("Unsupported unit_of_measurement")
        if meta["unit_class"] not in (None, "energy"):
            raise ValueError("Unsupported unit_class")
        rows = []
        for stat in msg["stats"]:
            start = datetime.fromisoformat(stat["start"])
            if start.tzinfo is None:
                raise ValueError("Naive timestamp")
            if start.minute or start.second or start.microsecond:
                raise ValueError("Invalid timestamp: timestamps must be from the top of the hour")
            rows.append((start.astimezone(UTC), stat))
        self.meta[sid] = meta
        for start, stat in rows:
            self.stats.setdefault(sid, {})[start] = {k: stat[k] for k in ("sum", "state") if k in stat}

    def _recorder_statistics_during_period(self, msg: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        start = datetime.fromisoformat(msg["start_time"]).astimezone(UTC)
        end = datetime.fromisoformat(msg["end_time"]).astimezone(UTC) if msg.get("end_time") else None
        types = set(msg.get("types") or ["sum"])
        out: dict[str, list[dict[str, Any]]] = {}
        for sid in msg["statistic_ids"]:
            rows = sorted(self.stats.get(sid, {}).items())
            if msg["period"] == "month":
                months: dict[datetime, float] = {}
                for h, row in rows:
                    months[h.replace(day=1, hour=0)] = row["sum"]
                rows = [(m, {"sum": s}) for m, s in months.items()]
            prev = 0.0
            picked = []
            for h, row in rows:
                if h < start:
                    prev = row["sum"]
                    continue
                if end is not None and h >= end:
                    continue
                item: dict[str, Any] = {"start": int(h.timestamp() * 1000), "end": 0}
                if "sum" in types:
                    item["sum"] = row["sum"]
                if "change" in types:
                    item["change"] = row["sum"] - prev
                prev = row["sum"]
                picked.append(item)
            if picked:
                out[sid] = picked
        return out

    def _history_history_during_period(self, msg: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        start = datetime.fromisoformat(msg["start_time"]).timestamp()
        end = datetime.fromisoformat(msg["end_time"]).timestamp()
        out: dict[str, list[dict[str, Any]]] = {}
        for entity_id in msg["entity_ids"]:
            rows = self.history.get(entity_id, [])
            picked = [{"s": s, "lu": t} for t, s in rows if start < t < end]
            if msg.get("include_start_time_state"):
                # The start state's last_updated_ts is selected as 0, so the compressed
                # row carries the start time (row_to_compressed_state).
                before = [(t, s) for t, s in rows if t <= start]
                if before:
                    picked.insert(0, {"s": before[-1][1], "lu": start})
            if picked:
                out[entity_id] = picked
        return out
