"""Tests for the orchestrator's non-glue helpers.

The ``run()`` coroutine is excluded from coverage (top-level glue); we test
``configure_logging`` and the documented contracts users actually depend on.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jkbms2mqtt.app import configure_logging, is_ha_birth, open_catalog
from jkbms2mqtt.catalog import Catalog
from jkbms2mqtt.config import LogLevel, Settings, Topology, Transport
from jkbms2mqtt.store import Store, StoreError, StorePaths, StoreWriter


class TestIsHaBirth:
    """Home Assistant restarting is the cue to re-send everything retained."""

    STATUS = "homeassistant/status"

    @pytest.mark.parametrize("payload", ["online", "ONLINE", " online ", "Online"])
    def test_birth_is_recognised(self, payload: str) -> None:
        assert is_ha_birth(self.STATUS, payload, self.STATUS) is True

    def test_will_is_not_a_birth(self) -> None:
        """HA going offline must not trigger a republish storm."""
        assert is_ha_birth(self.STATUS, "offline", self.STATUS) is False

    def test_other_topics_are_ignored(self) -> None:
        assert is_ha_birth("BMS_1/control/x/set", "online", self.STATUS) is False

    def test_empty_status_topic_disables_it(self) -> None:
        assert is_ha_birth(self.STATUS, "online", "") is False

    def test_a_custom_status_topic_is_honoured(self) -> None:
        """HA's birth topic is configured separately from the discovery prefix."""
        assert is_ha_birth("ha/state", "online", "ha/state") is True
        assert is_ha_birth(self.STATUS, "online", "ha/state") is False


def test_configure_logging_sets_root_level() -> None:
    s = Settings(
        transport=Transport.TCP_GATEWAY,
        gateway_host="x.x.x.x",
        gateway_port=502,
        log_level=LogLevel.DEBUG,
    )
    configure_logging(s)
    assert logging.getLogger().level == logging.DEBUG


def test_configure_logging_info_level() -> None:
    s = Settings(
        transport=Transport.TCP_GATEWAY,
        gateway_host="x.x.x.x",
        gateway_port=502,
        log_level=LogLevel.INFO,
    )
    configure_logging(s)
    assert logging.getLogger().level == logging.INFO


def test_configure_logging_recording_enables_pymodbus_debug() -> None:
    s = Settings(
        transport=Transport.TCP_GATEWAY,
        gateway_host="x.x.x.x",
        gateway_port=502,
        log_level=LogLevel.INFO,
        recording_enabled=True,
    )
    configure_logging(s)
    assert logging.getLogger("pymodbus").level == logging.DEBUG


def test_configure_logging_recording_disabled_leaves_pymodbus_alone() -> None:
    pymodbus_logger = logging.getLogger("pymodbus")
    pymodbus_logger.setLevel(logging.NOTSET)
    s = Settings(
        transport=Transport.TCP_GATEWAY,
        gateway_host="x.x.x.x",
        gateway_port=502,
        log_level=LogLevel.WARNING,
        recording_enabled=False,
    )
    configure_logging(s)
    # We only INCREASE pymodbus' logger level when recording is on; we don't
    # touch it otherwise.
    assert pymodbus_logger.level == logging.NOTSET


def test_configure_logging_uses_force_true() -> None:
    """Adding a pre-existing root handler must not block our config.

    This is the actual bug we're guarding against (legacy code: logging stayed
    at WARNING because aiomqtt had already attached a handler).
    """
    root = logging.getLogger()
    dummy = logging.StreamHandler()
    root.addHandler(dummy)
    try:
        s = Settings(
            transport=Transport.TCP_GATEWAY,
            gateway_host="x.x.x.x",
            gateway_port=502,
            log_level=LogLevel.DEBUG,
        )
        configure_logging(s)
        assert root.level == logging.DEBUG
        # ``basicConfig(force=True)`` removes any prior handlers.
        assert dummy not in root.handlers
    finally:
        if dummy in root.handlers:
            root.removeHandler(dummy)


class TestOpenCatalog:
    """The process's catalog: loaded from the store, seeded once, saved on change."""

    T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)

    def _paths(self, tmp_path: Path) -> StorePaths:
        return StorePaths(
            live=tmp_path / "bbc.sqlite3",
            data_snapshot=tmp_path / "bbc.snapshot.sqlite3",
            config_snapshot=tmp_path / "config" / "bbc.snapshot.sqlite3",
        )

    def _open(self, tmp_path: Path, settings: Settings, known: list[int]) -> tuple[Catalog, StoreWriter | None]:
        return open_catalog(
            settings,
            open_store=lambda: Store.open(self._paths(tmp_path), now=self.T0),
            known=known,
            monotonic=lambda: 0.0,
            utc=lambda: self.T0,
        )

    def test_restart_keeps_identity_and_user_actions(self, tmp_path: Path) -> None:
        """CAP-06 / DISC-03: seeded once from known_packs + bms_ids; survives a restart."""
        settings = Settings(topology=Topology.PASSIVE_LISTENING, bms_ids=[0, 6])
        catalog, writer = self._open(tmp_path, settings, known=[3])
        assert writer is not None
        assert [(p.pack_id, p.bus_address) for p in catalog.packs()] == [
            ("p001", 0), ("p002", 3), ("p003", 6),
        ]
        catalog.rename("p002", "Middle")
        catalog.archive("p003")
        catalog.tick(0.0)  # freshness only: not a save
        writer.close()

        again, writer2 = self._open(tmp_path, settings, known=[3, 9])  # 9: no reseeding
        assert writer2 is not None
        assert again.packs() == catalog.packs()
        writer2.close()

    def test_store_failure_falls_back_to_memory(self, caplog: pytest.LogCaptureFixture) -> None:
        def broken() -> Store:
            raise StoreError("schema v7, newer")

        catalog, writer = open_catalog(
            Settings(), open_store=broken, known=[], monotonic=lambda: 0.0
        )
        assert writer is None
        assert catalog.packs() == ()
        catalog.confirm(1)  # still works, in memory
        assert "cannot open the database (schema v7, newer)" in caplog.text
