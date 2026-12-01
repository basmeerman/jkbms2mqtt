"""Install the Battery Bank Compact frontend module and register it in Lovelace.

Two independent steps, both best-effort (the add-on never fails on them):

1. **Assets.** The plain ES modules in ``frontend/`` are copied to
   ``<config>/www/jkbms2mqtt/bbc-<version>-<hash8>/``. Home Assistant serves
   ``<config>/www`` at ``/local`` only if that directory existed when Core
   started (core ``components/frontend/__init__.py``: ``if os.path.isdir(local)``
   → ``StaticPathConfig("/local", …)``), so creating it reports ``www_created``
   and the add-on asks for one HA restart. ``/local`` files are served with
   ``Cache-Control: public, max-age=2678400`` (core ``components/http/static.py``,
   ``CACHE_HEADER``), which is why every content change gets a new directory
   name — the URL itself is the cache buster. The previous directory is kept
   for rollback; older ones are pruned.

2. **Resource.** Over the Supervisor's WebSocket proxy
   (``ws://supervisor/core/websocket``, needs ``homeassistant_api: true``) the
   Lovelace resource whose URL starts with ``/local/jkbms2mqtt/`` is pointed at
   the new module, or created. Every other resource is left alone. When that is
   impossible (resources in YAML mode, refused, unreachable) a fixed
   ``loader.js`` plus a ``current.json`` pointer let the user add one resource
   by hand, once: ``loader.js`` never changes, so its month-long cache is
   harmless, and it reads ``current.json`` with ``cache: "no-store"``.

Protocol facts, each from source at a pinned commit:

- Core ``d3ef5a3655c2949be271c5e3b6dd4978af026322``:
  ``components/websocket_api/auth.py`` — ``auth_required`` → client sends
  ``{"type": "auth", "access_token": …}`` → ``auth_ok`` | ``auth_invalid``;
  ``components/lovelace/__init__.py`` — with ``resource_mode: yaml`` only the
  list commands ``lovelace/resources`` (+ ``/list``) are registered, so
  ``…/create`` / ``…/update`` answer ``unknown_command``
  (``websocket_api/const.py`` ``ERR_UNKNOWN_COMMAND``); in storage mode
  ``ResourceStorageCollectionWebsocket(…, "lovelace/resources", "resource", …)``;
  ``helpers/collection.py`` — ``{prefix}/create`` and ``{prefix}/update`` are
  ``require_admin``, the update id key is ``f"{model_name}_id"`` =
  ``resource_id``; ``components/lovelace/const.py`` — create/update field
  ``res_type`` (``CONF_RESOURCE_TYPE_WS``) in ``["js", "css", "module",
  "html"]`` plus ``url``; ``components/lovelace/resources.py`` — stored items
  are ``{"id", "type", "url"}`` (``res_type`` renamed to ``type``).
- Core ``components/hassio/__init__.py`` (same sha): the Supervisor's Core user
  is created with ``GROUP_ID_ADMIN``, so proxied admin commands are allowed.
- Supervisor ``8ee64eb99ba042c58a0321e11d3af9f88bce7599``:
  ``api/__init__.py`` route ``/core/websocket``; ``api/proxy.py`` ``websocket``
  — sends ``auth_required``, accepts ``access_token`` = the add-on's
  ``SUPERVISOR_TOKEN``, answers ``auth_invalid`` unless the add-on has
  ``access_homeassistant_api``, else ``auth_ok``; commands starting with
  ``supervisor/`` or ``hassio/`` are blocked (ours are not).
- Frontend ``4fbaf8c0a82d22c48d003e12043c29e08e07dc19``:
  ``src/data/lovelace/resource.ts`` — the UI lists with
  ``{"type": "lovelace/resources"}`` and updates with ``resource_id``.
- Home Assistant has no REST endpoint for Lovelace resources (core
  ``components/lovelace/`` registers no ``HomeAssistantView``), hence WebSocket.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

SOURCE_DIR = Path(__file__).resolve().parent / "frontend"
ENTRY = "battery-bank-compact.js"
WWW_SUBDIR = "jkbms2mqtt"
URL_PREFIX = f"/local/{WWW_SUBDIR}/"
DIR_PREFIX = "bbc-"
TMP_PREFIX = ".tmp-"
LOADER_NAME = "loader.js"
LOADER_URL = f"{URL_PREFIX}{LOADER_NAME}"
POINTER_NAME = "current.json"
STATE_NAME = "frontend_install.json"
SUPERVISOR_WS_URL = "ws://supervisor/core/websocket"
RES_TYPE = "module"
WS_TIMEOUT_S = 30.0

_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")

# Fixed content: never changes between versions, so the month-long /local
# cache cannot serve a stale copy. It imports whatever current.json names.
LOADER_JS = """\
// Battery Bank Compact loader, written by the jkbms2mqtt add-on.
// Fallback resource for installs where the add-on cannot register the
// versioned module itself. This file never changes; current.json does.
const base = new URL(".", import.meta.url);
const res = await fetch(new URL("current.json", base), { cache: "no-store" });
if (!res.ok) throw new Error(`jkbms2mqtt: current.json HTTP ${res.status}`);
const { entry } = await res.json();
await import(new URL(entry, base).href);
"""


class ResourceOutcome(str, Enum):
    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    MANUAL = "manual"  # could not register; the manual instruction was logged
    SKIPPED = "skipped"  # no Supervisor token or no assets: nothing attempted


@dataclass(frozen=True)
class InstallResult:
    url: str | None  # versioned module URL, None when the assets could not be written
    directory: Path | None
    changed: bool  # a new versioned directory was written on this run
    www_created: bool  # <config>/www did not exist: Home Assistant must restart once
    resource: ResourceOutcome
    previous_url: str | None  # the module URL kept for rollback
    reason: str | None = None  # why resource registration was manual/skipped


# --------------------------------------------------------------------------- assets


def content_hash(src: Path) -> str:
    """First 8 hex digits of a SHA-256 over every file's relative path and bytes."""
    digest = hashlib.sha256()
    for path in sorted(p for p in src.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        digest.update(path.relative_to(src).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:8]


def version_dir_name(version: str, hash8: str) -> str:
    if not _VERSION_RE.fullmatch(version):
        raise ValueError(f"unsafe version string for a path: {version!r}")
    return f"{DIR_PREFIX}{version}-{hash8}"


def module_url(dir_name: str) -> str:
    return f"{URL_PREFIX}{dir_name}/{ENTRY}"


def dir_of_url(url: str) -> str | None:
    """The versioned directory a module URL points into, if it is one of ours."""
    if not url.startswith(URL_PREFIX):
        return None
    head = url[len(URL_PREFIX) :].split("/", 1)[0]
    return head if head.startswith(DIR_PREFIX) else None


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f"{TMP_PREFIX}{path.name}")
    tmp.write_text(text)
    os.replace(tmp, path)


def copy_assets(src: Path, root: Path, dir_name: str) -> bool:
    """Copy ``src`` to ``root/dir_name`` atomically. True when it was written now.

    The tree is built in a temporary sibling and renamed into place, so a
    reader never sees a half-written directory. An existing directory with the
    same name already holds identical content (the hash is in the name).
    """
    target = root / dir_name
    if target.is_dir():
        return False
    tmp = root / f"{TMP_PREFIX}{dir_name}"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(src, tmp, ignore=shutil.ignore_patterns("__pycache__"))
    os.replace(tmp, target)
    return True


def write_pointer(root: Path, dir_name: str) -> None:
    """Point the fixed loader at ``dir_name`` (``current.json``)."""
    _write_atomic(root / LOADER_NAME, LOADER_JS)
    _write_atomic(root / POINTER_NAME, json.dumps({"entry": f"{dir_name}/{ENTRY}"}) + "\n")


def prune(root: Path, keep: set[str]) -> list[str]:
    """Remove versioned and leftover temporary directories not in ``keep``."""
    removed = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name in keep:
            continue
        if child.name.startswith((DIR_PREFIX, TMP_PREFIX)):
            shutil.rmtree(child, ignore_errors=True)
            removed.append(child.name)
    return removed


def read_state(data_dir: Path) -> dict[str, str]:
    try:
        raw = json.loads((data_dir / STATE_NAME).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if k in ("current", "previous") and isinstance(v, str)}


def write_state(data_dir: Path, current: str, previous: str | None) -> None:
    state = {"current": current} | ({"previous": previous} if previous else {})
    data_dir.mkdir(parents=True, exist_ok=True)
    _write_atomic(data_dir / STATE_NAME, json.dumps(state, indent=2) + "\n")


# ------------------------------------------------------------------ websocket client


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

    return connect(SUPERVISOR_WS_URL, max_size=2**22)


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


# --------------------------------------------------------------------- registration


@dataclass(frozen=True)
class Registration:
    outcome: ResourceOutcome
    seen_urls: tuple[str, ...]  # our resource URLs as found before any change
    reason: str | None = None


async def register_resource(ws: HaWebSocket, url: str) -> Registration:
    """Point our Lovelace resource at ``url``; create it if absent.

    Only entries whose URL starts with ``/local/jkbms2mqtt/`` are touched. An
    entry pointing at the fixed loader is already correct and left as is.
    """
    items = await ws.call({"type": "lovelace/resources"})
    ours = [
        item
        for item in (items if isinstance(items, list) else [])
        if isinstance(item, dict) and str(item.get("url", "")).startswith(URL_PREFIX)
    ]
    seen = tuple(str(item["url"]) for item in ours)
    stale = [item for item in ours if item["url"] not in (url, LOADER_URL)]
    if ours and not stale:
        return Registration(ResourceOutcome.UNCHANGED, seen)
    try:
        if not ours:
            await ws.call({"type": "lovelace/resources/create", "res_type": RES_TYPE, "url": url})
            return Registration(ResourceOutcome.CREATED, seen)
        for item in stale:
            if not isinstance(item.get("id"), str):
                # YAML-defined resources have no id and cannot be edited here.
                return Registration(ResourceOutcome.MANUAL, seen, "resources are defined in YAML")
            await ws.call(
                {
                    "type": "lovelace/resources/update",
                    "resource_id": item["id"],
                    "res_type": RES_TYPE,
                    "url": url,
                }
            )
    except CommandError as exc:
        if exc.code == "unknown_command":
            return Registration(ResourceOutcome.MANUAL, seen, "Lovelace resources are in YAML mode")
        return Registration(ResourceOutcome.MANUAL, seen, f"Home Assistant refused the change ({exc})")
    return Registration(ResourceOutcome.UPDATED, seen)


async def _register(
    url: str, token: str, ws_factory: WsFactory, timeout_s: float
) -> Registration:
    try:
        async with asyncio.timeout(timeout_s), ws_factory() as conn:
            ws = HaWebSocket(conn)
            await ws.authenticate(token)
            return await register_resource(ws, url)
    except AuthFailed as exc:
        reason = f"WebSocket authentication failed ({exc}); is homeassistant_api enabled?"
    except CommandError as exc:
        reason = f"Home Assistant refused to list resources ({exc})"
    except TimeoutError:
        reason = "Home Assistant did not answer in time"
    except (OSError, ValueError) as exc:
        reason = f"could not reach Home Assistant ({exc})"
    except Exception as exc:  # websockets' ConnectionClosed etc.: never fatal
        reason = f"WebSocket error ({type(exc).__name__}: {exc})"
    return Registration(ResourceOutcome.MANUAL, (), reason)


def manual_instruction(reason: str) -> str:
    return (
        f"Battery Bank Compact: the dashboard resource could not be registered automatically: {reason}. "
        "Add it once by hand and this message stops: Settings → Dashboards → ⋮ → Resources → "
        f"Add resource, URL {LOADER_URL}, type JavaScript module. "
        "With `lovelace: resource_mode: yaml` add instead to configuration.yaml under `lovelace:`: "
        f"`resources: [{{url: {LOADER_URL}, type: module}}]`, then restart Home Assistant."
    )


# ----------------------------------------------------------------------- public API


def _token(token: str | None) -> str | None:
    return token if token is not None else os.environ.get("SUPERVISOR_TOKEN")


async def install_frontend(
    config_dir: Path,
    data_dir: Path,
    version: str,
    *,
    ws_factory: WsFactory | None = None,
    logger: logging.Logger = logger,
    token: str | None = None,
    src: Path = SOURCE_DIR,
    timeout_s: float = WS_TIMEOUT_S,
) -> InstallResult:
    """Install the module, register it, keep the previous version. Never raises.

    ``token`` defaults to ``$SUPERVISOR_TOKEN``; without one (standalone
    container) only the files are written.
    """
    www = Path(config_dir) / "www"
    www_created = not www.is_dir()
    root = www / WWW_SUBDIR
    try:
        dir_name = version_dir_name(version, content_hash(src))
        root.mkdir(parents=True, exist_ok=True)
        changed = copy_assets(src, root, dir_name)
        write_pointer(root, dir_name)
    except (OSError, ValueError) as exc:
        logger.warning("frontend: could not install the Battery Bank Compact module: %s", exc)
        return InstallResult(None, None, False, www_created, ResourceOutcome.SKIPPED, None, str(exc))
    url = module_url(dir_name)
    if www_created:
        logger.warning(
            "frontend: created %s — restart Home Assistant once so it serves /local "
            "(it only does when that folder exists at startup)",
            www,
        )

    tok = _token(token)
    if tok:
        reg = await _register(url, tok, ws_factory or default_ws_factory, timeout_s)
    else:
        reg = Registration(ResourceOutcome.SKIPPED, (), "no SUPERVISOR_TOKEN (not running as an add-on)")
    if reg.outcome is ResourceOutcome.MANUAL:
        logger.warning("frontend: %s", manual_instruction(reg.reason or "unknown reason"))
    elif reg.outcome is ResourceOutcome.SKIPPED:
        logger.info("frontend: resource registration skipped: %s", reg.reason)
    else:
        logger.info("frontend: module %s, Lovelace resource %s", url, reg.outcome.value)

    state = read_state(data_dir)
    previous = _previous_dir(root, dir_name, state, reg.seen_urls)
    keep = {dir_name} | ({previous} if previous else set())
    # Never delete what a resource still points at (e.g. registration failed).
    keep |= {d for d in (dir_of_url(u) for u in reg.seen_urls) if d}
    try:
        write_state(data_dir, dir_name, previous)
        prune(root, keep)
    except OSError as exc:
        logger.warning("frontend: could not record/prune versions: %s", exc)
    return InstallResult(
        url,
        root / dir_name,
        changed,
        www_created,
        reg.outcome,
        module_url(previous) if previous else None,
        reg.reason,
    )


def _previous_dir(
    root: Path, current: str, state: dict[str, str], seen_urls: tuple[str, ...]
) -> str | None:
    """The version kept for rollback: the last recorded other one that still exists."""
    candidates = [state.get("current"), state.get("previous"), *(dir_of_url(u) for u in seen_urls)]
    for name in candidates:
        if name and name != current and (root / name).is_dir():
            return name
    return None


@dataclass(frozen=True)
class RollbackResult:
    url: str | None  # the module URL now in use, None when there was nothing to roll back to
    resource: ResourceOutcome
    reason: str | None = None


async def rollback(
    config_dir: Path,
    data_dir: Path,
    *,
    ws_factory: WsFactory | None = None,
    logger: logging.Logger = logger,
    token: str | None = None,
    timeout_s: float = WS_TIMEOUT_S,
) -> RollbackResult:
    """Point the resource (and the fixed loader) back at the previous version.

    Swaps current and previous in the state file. Lasts until the add-on
    installs its own version again on its next start.
    """
    root = Path(config_dir) / "www" / WWW_SUBDIR
    state = read_state(data_dir)
    previous, current = state.get("previous"), state.get("current")
    if not previous or not (root / previous).is_dir():
        logger.warning("frontend: no previous Battery Bank Compact version to roll back to")
        return RollbackResult(None, ResourceOutcome.SKIPPED, "no previous version")
    url = module_url(previous)
    try:
        write_pointer(root, previous)
        write_state(data_dir, previous, current)
    except OSError as exc:
        logger.warning("frontend: rollback could not write its files: %s", exc)
        return RollbackResult(None, ResourceOutcome.SKIPPED, str(exc))
    tok = _token(token)
    if not tok:
        return RollbackResult(url, ResourceOutcome.SKIPPED, "no SUPERVISOR_TOKEN")
    reg = await _register(url, tok, ws_factory or default_ws_factory, timeout_s)
    if reg.outcome is ResourceOutcome.MANUAL:
        logger.warning("frontend: rollback: %s", manual_instruction(reg.reason or "unknown reason"))
    else:
        logger.info("frontend: rolled back to %s (resource %s)", url, reg.outcome.value)
    return RollbackResult(url, reg.outcome, reg.reason)

