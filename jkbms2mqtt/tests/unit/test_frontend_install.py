"""Frontend asset installation and Lovelace resource registration (OPS-01, OPS-02).

A fake Home Assistant behind the Supervisor WebSocket proxy implements the
auth handshake and the ``lovelace/resources`` commands the way core does
(see the module docstring of ``jkbms2mqtt.frontend_install`` for sources).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from jkbms2mqtt import frontend_install as fi
from jkbms2mqtt.frontend_install import (
    LOADER_URL,
    HaWebSocket,
    ResourceOutcome,
    install_frontend,
    rollback,
)

TOKEN = "addon-token"
FOREIGN = {"id": "f1", "type": "module", "url": "/hacsfiles/mushroom/mushroom.js"}


class FakeHa:
    """Scripted HA WebSocket peer: storage or YAML resource mode."""

    def __init__(
        self,
        resources: list[dict[str, Any]] | None = None,
        *,
        mode: str = "storage",
        auth: str = "ok",
        refuse: str | None = None,
        list_error: str | None = None,
        noise: bool = False,
        greeting: str = "auth_required",
    ) -> None:
        self.resources = [dict(r) for r in (resources or [])]
        self.mode = mode
        self.auth = auth
        self.refuse = refuse
        self.list_error = list_error
        self.noise = noise
        self.out: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[dict[str, Any]] = []
        self.greeting = greeting
        self._ids = 0

    async def send(self, message: str) -> None:
        msg = json.loads(message)
        self.sent.append(msg)
        if msg["type"] == "auth":
            ok = self.auth == "ok" and msg.get("access_token") == TOKEN
            reply = {"type": "auth_ok"} if ok else {"type": "auth_invalid", "message": "Invalid access"}
            self.out.put_nowait(json.dumps(reply))
            return
        if self.noise:
            self.out.put_nowait(json.dumps({"id": 999, "type": "result", "success": True}))
            self.out.put_nowait(json.dumps({"id": msg["id"], "type": "event", "event": {}}))
        self.out.put_nowait(json.dumps(self._handle(msg)))

    def _result(self, msg_id: int, result: Any) -> dict[str, Any]:
        return {"id": msg_id, "type": "result", "success": True, "result": result}

    def _error(self, msg_id: int, code: str) -> dict[str, Any]:
        return {"id": msg_id, "type": "result", "success": False, "error": {"code": code, "message": code}}

    def _handle(self, msg: dict[str, Any]) -> dict[str, Any]:
        kind = msg["type"]
        if kind == "lovelace/resources":
            if self.list_error:
                return self._error(msg["id"], self.list_error)
            return self._result(msg["id"], [dict(r) for r in self.resources])
        if self.mode == "yaml":
            return self._error(msg["id"], "unknown_command")
        if self.refuse:
            return self._error(msg["id"], self.refuse)
        if kind == "lovelace/resources/create":
            self._ids += 1
            item = {"id": f"new{self._ids}", "type": msg["res_type"], "url": msg["url"]}
            self.resources.append(item)
            return self._result(msg["id"], item)
        if kind == "lovelace/resources/update":
            for item in self.resources:
                if item.get("id") == msg["resource_id"]:
                    item.update(type=msg["res_type"], url=msg["url"])
                    return self._result(msg["id"], item)
            return self._error(msg["id"], "not_found")
        return self._error(msg["id"], "unknown_command")  # pragma: no cover - not sent

    async def recv(self) -> str:
        return await self.out.get()

    def factory(self) -> Any:
        @asynccontextmanager
        async def _cm() -> AsyncIterator[FakeHa]:
            # Every connection starts with the server's greeting.
            self.out = asyncio.Queue()
            self.out.put_nowait(json.dumps({"type": self.greeting, "ha_version": "2026.12.0"}))
            yield self

        return _cm

    def ours(self) -> list[str]:
        return [r["url"] for r in self.resources if r["url"].startswith(fi.URL_PREFIX)]


@pytest.fixture
def src(tmp_path: Path) -> Path:
    d = tmp_path / "src"
    d.mkdir()
    (d / fi.ENTRY).write_text('import "./a.js";\n')
    (d / "a.js").write_text("export const A = 1;\n")
    (d / "__pycache__").mkdir()
    (d / "__pycache__" / "x.pyc").write_bytes(b"junk")
    return d


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    d = tmp_path / "config"
    (d / "www").mkdir(parents=True)
    return d


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return tmp_path / "data"


async def _install(cfg: Path, data: Path, src: Path, ha: FakeHa | None, version: str = "3.0.0") -> fi.InstallResult:
    return await install_frontend(
        cfg, data, version, ws_factory=ha.factory() if ha else None, token=TOKEN if ha else "", src=src
    )


def _bbc_dirs(cfg: Path) -> list[str]:
    return sorted(p.name for p in (cfg / "www" / "jkbms2mqtt").iterdir() if p.name.startswith("bbc-"))


# ------------------------------------------------------------------------- assets


def test_hash_is_stable_and_content_sensitive(src: Path) -> None:
    """OPS-02: the URL hash depends only on file names + bytes."""
    h1 = fi.content_hash(src)
    assert h1 == fi.content_hash(src) and len(h1) == 8
    (src / "__pycache__" / "x.pyc").write_bytes(b"other")  # ignored
    assert fi.content_hash(src) == h1
    (src / "a.js").write_text("export const A = 2;\n")
    assert fi.content_hash(src) != h1


def test_hash_covers_file_names(src: Path) -> None:
    h1 = fi.content_hash(src)
    (src / "a.js").rename(src / "b.js")
    assert fi.content_hash(src) != h1


def test_version_dir_name_and_url() -> None:
    assert fi.version_dir_name("3.0.0", "abcd1234") == "bbc-3.0.0-abcd1234"
    assert fi.module_url("bbc-3.0.0-abcd1234") == "/local/jkbms2mqtt/bbc-3.0.0-abcd1234/battery-bank-compact.js"
    with pytest.raises(ValueError):
        fi.version_dir_name("../evil", "abcd1234")


def test_dir_of_url() -> None:
    assert fi.dir_of_url("/local/jkbms2mqtt/bbc-1-aa/battery-bank-compact.js") == "bbc-1-aa"
    assert fi.dir_of_url(LOADER_URL) is None
    assert fi.dir_of_url("/hacsfiles/x.js") is None


async def test_first_install_copies_atomically_and_creates_resource(cfg: Path, data: Path, src: Path) -> None:
    """OPS-01/OPS-02: module copied into a versioned dir, resource created, foreign kept."""
    ha = FakeHa([FOREIGN])
    res = await _install(cfg, data, src, ha)
    name = fi.version_dir_name("3.0.0", fi.content_hash(src))
    assert res.url == fi.module_url(name)
    assert res.changed and not res.www_created
    assert res.resource is ResourceOutcome.CREATED and res.previous_url is None
    target = cfg / "www" / "jkbms2mqtt" / name
    assert res.directory == target
    assert {p.name for p in target.iterdir()} == {fi.ENTRY, "a.js"}
    root = cfg / "www" / "jkbms2mqtt"
    assert not [p for p in root.iterdir() if p.name.startswith(".tmp-")]
    assert ha.resources[0] == FOREIGN
    assert ha.resources[1] == {"id": "new1", "type": "module", "url": res.url}
    assert ha.sent[0] == {"type": "auth", "access_token": TOKEN}
    assert json.loads((root / "current.json").read_text()) == {"entry": f"{name}/{fi.ENTRY}"}
    assert (root / "loader.js").read_text() == fi.LOADER_JS
    assert json.loads((data / fi.STATE_NAME).read_text()) == {"current": name}


async def test_rerun_without_change_is_idempotent(cfg: Path, data: Path, src: Path) -> None:
    ha = FakeHa([FOREIGN])
    first = await _install(cfg, data, src, ha)
    sent = len(ha.sent)
    again = await _install(cfg, data, src, ha)
    assert again.url == first.url and not again.changed
    assert again.resource is ResourceOutcome.UNCHANGED
    assert [m["type"] for m in ha.sent[sent:]] == ["auth", "lovelace/resources"]
    assert ha.ours() == [first.url]


async def test_content_change_busts_cache_updates_resource_and_keeps_previous(
    cfg: Path, data: Path, src: Path
) -> None:
    """OPS-02: new content → new URL; the old dir stays for rollback; older pruned."""
    ha = FakeHa([FOREIGN])
    v1 = await _install(cfg, data, src, ha)
    (src / "a.js").write_text("export const A = 2;\n")
    v2 = await _install(cfg, data, src, ha)
    assert v2.url != v1.url and v2.changed
    assert v2.resource is ResourceOutcome.UPDATED and v2.previous_url == v1.url
    assert ha.ours() == [v2.url] and ha.resources[0] == FOREIGN
    (src / "a.js").write_text("export const A = 3;\n")
    v3 = await _install(cfg, data, src, ha)
    assert v3.previous_url == v2.url
    assert _bbc_dirs(cfg) == sorted([fi.dir_of_url(v2.url), fi.dir_of_url(v3.url)])  # type: ignore[type-var]
    assert ha.ours() == [v3.url]


async def test_same_content_new_version_gets_new_url(cfg: Path, data: Path, src: Path) -> None:
    a = await _install(cfg, data, src, None, "3.0.0")
    b = await _install(cfg, data, src, None, "3.0.1")
    assert a.url != b.url and b.previous_url == a.url


async def test_rerun_keeps_recorded_previous(cfg: Path, data: Path, src: Path) -> None:
    await _install(cfg, data, src, None, "1")
    second = await _install(cfg, data, src, None, "2")
    third = await _install(cfg, data, src, None, "2")
    assert third.previous_url == second.previous_url is not None
    assert len(_bbc_dirs(cfg)) == 2


async def test_prune_removes_strays_and_leftover_temp(cfg: Path, data: Path, src: Path) -> None:
    root = cfg / "www" / "jkbms2mqtt"
    (root / "bbc-0.9-deadbeef").mkdir(parents=True)
    (root / ".tmp-bbc-0.8-cafe").mkdir()
    (root / "user-file.js").write_text("keep")
    (root / "user-dir").mkdir()
    res = await _install(cfg, data, src, None)
    names = {p.name for p in root.iterdir()}
    assert names == {fi.dir_of_url(res.url or ""), "user-file.js", "user-dir", "loader.js", "current.json"}


async def test_stale_temp_dir_from_crash_is_replaced(cfg: Path, data: Path, src: Path) -> None:
    root = cfg / "www" / "jkbms2mqtt"
    name = fi.version_dir_name("3.0.0", fi.content_hash(src))
    (root / f".tmp-{name}").mkdir(parents=True)
    (root / f".tmp-{name}" / "partial.js").write_text("half")
    res = await _install(cfg, data, src, None)
    assert res.changed and not (root / name / "partial.js").exists()


async def test_www_missing_is_reported(tmp_path: Path, data: Path, src: Path, caplog: pytest.LogCaptureFixture) -> None:
    cfg = tmp_path / "fresh"
    with caplog.at_level(logging.WARNING):
        res = await _install(cfg, data, src, None)
    assert res.www_created and (cfg / "www" / "jkbms2mqtt").is_dir()
    assert "restart Home Assistant once" in caplog.text


async def test_unwritable_config_is_not_fatal(tmp_path: Path, data: Path, src: Path) -> None:
    cfg = tmp_path / "file"
    cfg.write_text("not a dir")
    res = await _install(cfg, data, src, FakeHa())
    assert res.url is None and res.resource is ResourceOutcome.SKIPPED and res.reason


async def test_unsafe_version_is_not_fatal(cfg: Path, data: Path, src: Path) -> None:
    res = await _install(cfg, data, src, None, "a/b")
    assert res.url is None


async def test_state_write_failure_is_not_fatal(
    cfg: Path, tmp_path: Path, src: Path, caplog: pytest.LogCaptureFixture
) -> None:
    data = tmp_path / "datafile"
    data.write_text("x")
    with caplog.at_level(logging.WARNING):
        res = await _install(cfg, data, src, None)
    assert res.url and "could not record" in caplog.text


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '{"current": 5, "previous": "bbc-x"}'])
def test_read_state_tolerates_garbage(tmp_path: Path, content: str) -> None:
    (tmp_path / fi.STATE_NAME).write_text(content)
    assert fi.read_state(tmp_path) in ({}, {"previous": "bbc-x"})


async def test_previous_from_resource_when_state_lost(cfg: Path, data: Path, src: Path) -> None:
    """/data wiped (reinstall): the dir the resource still points at is kept as previous."""
    root = cfg / "www" / "jkbms2mqtt"
    (root / "bbc-2.0-11111111").mkdir(parents=True)
    (root / "bbc-1.0-00000000").mkdir()
    old = fi.module_url("bbc-2.0-11111111")
    ha = FakeHa([{"id": "r1", "type": "module", "url": old}])
    res = await _install(cfg, data, src, ha)
    assert res.previous_url == old and res.resource is ResourceOutcome.UPDATED
    assert "bbc-1.0-00000000" not in _bbc_dirs(cfg)


# ------------------------------------------------------------------- registration


async def test_loader_resource_counts_as_registered(cfg: Path, data: Path, src: Path) -> None:
    """A manually added loader.js is ours and correct: nothing to change."""
    ha = FakeHa([FOREIGN, {"id": "r1", "type": "module", "url": LOADER_URL}], mode="yaml")
    res = await _install(cfg, data, src, ha)
    assert res.resource is ResourceOutcome.UNCHANGED
    assert ha.ours() == [LOADER_URL]


async def test_duplicate_own_entries_all_repointed(cfg: Path, data: Path, src: Path) -> None:
    ha = FakeHa(
        [
            {"id": "a", "type": "module", "url": "/local/jkbms2mqtt/bbc-1-aaaaaaaa/battery-bank-compact.js"},
            FOREIGN,
            {"id": "b", "type": "js", "url": "/local/jkbms2mqtt/bbc-0-bbbbbbbb/battery-bank-compact.js"},
        ]
    )
    res = await _install(cfg, data, src, ha)
    assert res.resource is ResourceOutcome.UPDATED
    assert ha.ours() == [res.url, res.url]
    assert ha.resources[1] == FOREIGN and ha.resources[2]["type"] == "module"


async def test_yaml_mode_without_resource_logs_manual_instruction(
    cfg: Path, data: Path, src: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """OPS-02 fallback: YAML resource mode → clear one-time manual step, no failure."""
    ha = FakeHa([FOREIGN], mode="yaml")
    with caplog.at_level(logging.WARNING):
        res = await _install(cfg, data, src, ha)
    assert res.resource is ResourceOutcome.MANUAL and res.reason and "YAML mode" in res.reason
    assert res.url and LOADER_URL in caplog.text and "resource_mode: yaml" in caplog.text
    assert ha.resources == [FOREIGN]


async def test_yaml_defined_stale_entry_without_id(cfg: Path, data: Path, src: Path) -> None:
    stale = {"type": "module", "url": "/local/jkbms2mqtt/bbc-1-aaaaaaaa/battery-bank-compact.js"}
    ha = FakeHa([stale], mode="yaml")
    (cfg / "www" / "jkbms2mqtt" / "bbc-1-aaaaaaaa").mkdir(parents=True)
    res = await _install(cfg, data, src, ha)
    assert res.resource is ResourceOutcome.MANUAL and "YAML" in (res.reason or "")
    # The directory the YAML resource still points at survives pruning.
    assert "bbc-1-aaaaaaaa" in _bbc_dirs(cfg)


async def test_refused_update_falls_back(cfg: Path, data: Path, src: Path) -> None:
    ha = FakeHa([], refuse="unauthorized")
    res = await _install(cfg, data, src, ha)
    assert res.resource is ResourceOutcome.MANUAL and "refused" in (res.reason or "")


async def test_list_refused_falls_back(cfg: Path, data: Path, src: Path) -> None:
    res = await _install(cfg, data, src, FakeHa(list_error="unauthorized"))
    assert res.resource is ResourceOutcome.MANUAL and "list" in (res.reason or "")


async def test_auth_invalid_falls_back(cfg: Path, data: Path, src: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Without homeassistant_api the proxy answers auth_invalid."""
    ha = FakeHa(auth="invalid")
    with caplog.at_level(logging.WARNING):
        res = await _install(cfg, data, src, ha)
    assert res.resource is ResourceOutcome.MANUAL and "homeassistant_api" in (res.reason or "")
    assert [m["type"] for m in ha.sent] == ["auth"]
    assert "Invalid access" in caplog.text


async def test_unexpected_greeting_is_auth_failure(cfg: Path, data: Path, src: Path) -> None:
    res = await _install(cfg, data, src, FakeHa(greeting="hello"))
    assert res.resource is ResourceOutcome.MANUAL and "auth_required" in (res.reason or "")


async def test_unrelated_messages_are_skipped(cfg: Path, data: Path, src: Path) -> None:
    ha = FakeHa(noise=True)
    res = await _install(cfg, data, src, ha)
    assert res.resource is ResourceOutcome.CREATED


async def test_no_token_skips_registration(
    cfg: Path, data: Path, src: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    with caplog.at_level(logging.INFO):
        res = await install_frontend(cfg, data, "3.0.0", src=src)
    assert res.resource is ResourceOutcome.SKIPPED and res.url
    assert "skipped" in caplog.text


async def test_token_from_environment(cfg: Path, data: Path, src: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    ha = FakeHa()
    res = await install_frontend(cfg, data, "3.0.0", ws_factory=ha.factory(), src=src)
    assert res.resource is ResourceOutcome.CREATED


class _Broken:
    def __init__(self, exc: BaseException | None = None, frames: list[str] | None = None, hang: bool = False) -> None:
        self.exc, self.frames, self.hang = exc, list(frames or []), hang

    async def send(self, message: str) -> None:
        return None

    async def recv(self) -> str:
        if self.hang:
            await asyncio.sleep(10)
        if self.frames:
            return self.frames.pop(0)
        assert self.exc is not None
        raise self.exc

    def factory(self) -> Any:
        @asynccontextmanager
        async def _cm() -> AsyncIterator[_Broken]:
            yield self

        return _cm


class _Closed(Exception):
    """Stands in for websockets.exceptions.ConnectionClosed."""


@pytest.mark.parametrize(
    ("conn", "needle"),
    [
        (_Broken(OSError("refused")), "could not reach"),
        (_Broken(_Closed("gone")), "_Closed"),
        (_Broken(frames=["[]"]), "list"),  # non-dict frame → CommandError on greeting read
        (_Broken(frames=["not json"]), "could not reach"),
        (_Broken(hang=True), "in time"),
    ],
)
async def test_transport_failures_fall_back(cfg: Path, data: Path, src: Path, conn: _Broken, needle: str) -> None:
    res = await install_frontend(
        cfg, data, "3.0.0", ws_factory=conn.factory(), token=TOKEN, src=src, timeout_s=0.05
    )
    assert res.resource is ResourceOutcome.MANUAL
    assert needle in (res.reason or "")


async def test_result_error_without_details() -> None:
    class Conn:
        async def send(self, message: str) -> None:
            return None

        async def recv(self) -> str:
            return json.dumps({"id": 1, "type": "result", "success": False})

    with pytest.raises(fi.CommandError) as err:
        await HaWebSocket(Conn()).call({"type": "x"})
    assert err.value.code == "unknown_error"


async def test_auth_invalid_without_message() -> None:
    class Conn:
        def __init__(self) -> None:
            self.frames = [json.dumps({"type": "auth_required"}), json.dumps({"type": "auth_invalid"})]

        async def send(self, message: str) -> None:
            return None

        async def recv(self) -> str:
            return self.frames.pop(0)

    with pytest.raises(fi.AuthFailed, match="auth_invalid"):
        await HaWebSocket(Conn()).authenticate(TOKEN)


async def test_non_list_resources_answer_creates(cfg: Path, data: Path, src: Path) -> None:
    ha = FakeHa()
    original = ha._handle

    def handle(msg: dict[str, Any]) -> dict[str, Any]:
        if msg["type"] == "lovelace/resources":
            return ha._result(msg["id"], None)
        return original(msg)

    ha._handle = handle  # type: ignore[method-assign]
    res = await _install(cfg, data, src, ha)
    assert res.resource is ResourceOutcome.CREATED


# ------------------------------------------------------------------------ rollback


async def test_rollback_repoints_resource_and_loader(cfg: Path, data: Path, src: Path) -> None:
    """OPS-02 rollback: resource and current.json go back to the previous version."""
    ha = FakeHa([FOREIGN])
    v1 = await _install(cfg, data, src, ha)
    (src / "a.js").write_text("export const A = 2;\n")
    v2 = await _install(cfg, data, src, ha)
    rb = await rollback(cfg, data, ws_factory=ha.factory(), token=TOKEN)
    assert rb.url == v1.url and rb.resource is ResourceOutcome.UPDATED
    assert ha.ours() == [v1.url] and ha.resources[0] == FOREIGN
    root = cfg / "www" / "jkbms2mqtt"
    assert json.loads((root / "current.json").read_text())["entry"].startswith(fi.dir_of_url(v1.url or "") or "?")
    # Rolling back again returns to v2 (current and previous were swapped).
    rb2 = await rollback(cfg, data, ws_factory=ha.factory(), token=TOKEN)
    assert rb2.url == v2.url
    # The next add-on start reinstalls its own version.
    again = await _install(cfg, data, src, ha)
    assert again.url == v2.url and again.previous_url == v1.url


async def test_rollback_without_previous(cfg: Path, data: Path, src: Path, caplog: pytest.LogCaptureFixture) -> None:
    await _install(cfg, data, src, None)
    with caplog.at_level(logging.WARNING):
        rb = await rollback(cfg, data, token=TOKEN)
    assert rb.url is None and rb.resource is ResourceOutcome.SKIPPED
    assert "no previous" in caplog.text


async def test_rollback_without_token_rewrites_loader_only(
    cfg: Path, data: Path, src: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    v1 = await _install(cfg, data, src, None, "1")
    await _install(cfg, data, src, None, "2")
    rb = await rollback(cfg, data)
    assert rb.url == v1.url and rb.resource is ResourceOutcome.SKIPPED


async def test_rollback_registration_refused(
    cfg: Path, data: Path, src: Path, caplog: pytest.LogCaptureFixture
) -> None:
    v1 = await _install(cfg, data, src, None, "1")
    await _install(cfg, data, src, None, "2")
    with caplog.at_level(logging.WARNING):
        rb = await rollback(cfg, data, ws_factory=FakeHa(mode="yaml").factory(), token=TOKEN)
    assert rb.url == v1.url and rb.resource is ResourceOutcome.MANUAL
    assert LOADER_URL in caplog.text


async def test_rollback_write_failure(cfg: Path, data: Path, src: Path) -> None:
    await _install(cfg, data, src, None, "1")
    await _install(cfg, data, src, None, "2")
    root = cfg / "www" / "jkbms2mqtt"
    (root / "current.json").unlink()
    (root / "current.json").mkdir()  # os.replace onto a directory fails
    rb = await rollback(cfg, data, token=TOKEN)
    assert rb.url is None and rb.resource is ResourceOutcome.SKIPPED and rb.reason
