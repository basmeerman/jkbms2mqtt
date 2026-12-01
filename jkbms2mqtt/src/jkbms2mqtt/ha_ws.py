"""Minimal Home Assistant WebSocket API client over the Supervisor proxy.

Shared by the frontend installer (Lovelace resources), the long-term
statistics export and the Recorder history import. Only the standard
request/response pattern is used: one ``{"id": n, "type": ...}`` command,
then the ``{"id": n, "type": "result", "success": ...}`` reply; other frames
(events) are skipped.

Protocol facts (sources cited in ``frontend_install``'s module docstring):
the proxy at ``ws://supervisor/core/websocket`` greets with
``auth_required``, accepts ``{"type": "auth", "access_token":
$SUPERVISOR_TOKEN}`` when the add-on has ``homeassistant_api: true`` and
answers ``auth_ok`` / ``auth_invalid``. The Supervisor's Core user is an
admin, so ``require_admin`` commands (``recorder/import_statistics``) are
allowed.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Protocol

SUPERVISOR_WS_URL = "ws://supervisor/core/websocket"
WS_TIMEOUT_S = 30.0
# History answers can be large (one row per recorded state change).
MAX_FRAME_BYTES = 2**26


class WsConnection(Protocol):
    async def send(self, message: str) -> None: ...  # pragma: no cover - protocol

    async def recv(self) -> str | bytes: ...  # pragma: no cover - protocol


WsFactory = Callable[[], AbstractAsyncContextManager[WsConnection]]


class AuthFailed(Exception):
    """The Supervisor proxy did not accept the token (``auth_invalid``)."""


class CommandError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def default_ws_factory() -> AbstractAsyncContextManager[WsConnection]:  # pragma: no cover - real I/O
    from websockets.asyncio.client import connect

    return connect(SUPERVISOR_WS_URL, max_size=MAX_FRAME_BYTES)


def supervisor_token(token: str | None = None) -> str | None:
    """``token`` if given, else ``$SUPERVISOR_TOKEN`` (``None`` outside an add-on)."""
    return token if token is not None else os.environ.get("SUPERVISOR_TOKEN")


class HaWebSocket:
    """Minimal Home Assistant WebSocket API session over an open connection."""

    def __init__(self, conn: WsConnection) -> None:
        self._conn = conn
        self._next_id = 0

    async def _recv(self) -> dict[str, Any]:
        msg = json.loads(await self._conn.recv())
        if not isinstance(msg, dict):
            raise CommandError("invalid_message", f"unexpected frame {msg!r}")
        return msg

    async def authenticate(self, token: str) -> None:
        first = await self._recv()
        if first.get("type") != "auth_required":
            raise AuthFailed(f"expected auth_required, got {first.get('type')!r}")
        await self._conn.send(json.dumps({"type": "auth", "access_token": token}))
        reply = await self._recv()
        if reply.get("type") != "auth_ok":
            raise AuthFailed(str(reply.get("message") or reply.get("type")))

    async def call(self, command: dict[str, Any]) -> Any:
        self._next_id += 1
        msg_id = self._next_id
        await self._conn.send(json.dumps({"id": msg_id, **command}))
        while True:
            msg = await self._recv()
            if msg.get("id") != msg_id or msg.get("type") != "result":
                continue  # not our answer (e.g. an event); keep reading
            if msg.get("success"):
                return msg.get("result")
            error = msg.get("error") or {}
            raise CommandError(str(error.get("code", "unknown_error")), str(error.get("message", "")))


@asynccontextmanager
async def session(token: str, ws_factory: WsFactory | None = None) -> AsyncIterator[HaWebSocket]:
    """An authenticated session; the connection closes when the block ends."""
    async with (ws_factory or default_ws_factory)() as conn:
        ws = HaWebSocket(conn)
        await ws.authenticate(token)
        yield ws
