"""Tests for options_migration.py — flat 2.5.x options into 2.6.0 groups."""

from __future__ import annotations

import json
import logging
import urllib.request
from typing import Any

import pytest

from jkbms2mqtt.config import Settings, flatten_options, load_settings
from jkbms2mqtt.options_migration import (
    FETCH_ATTEMPTS,
    FETCH_DELAY_S,
    SUPERVISOR_INFO_URL,
    SUPERVISOR_OPTIONS_URL,
    OptionsUnavailable,
    fetch_options,
    migrate,
    migrated_options,
    save_options,
)

# What the Supervisor reports as the add-on's options on the first start after
# upgrading from 2.5.2: the user's stored flat values merged with the new
# groups' defaults. (/data/options.json holds only the groups.)
FIRST_START = {
    "transport": "tcp_gateway",
    "gateway_host": "192.168.8.153",
    "gateway_port": 502,
    "jkbms_path": "/dev/ttyUSB0",
    "bms_ids": "1,2,3,4,5,6",
    "topology": "master_poll",
    "mqtt_host": "core-mosquitto",
    "mqtt_password": "secret",
    "enable_basic_writes": True,
    "connection": {"transport": "tcp_gateway", "gateway_host": "192.168.1.100",
                   "gateway_port": 502, "serial_device": "/dev/ttyUSB0"},
    "bus": {"topology": "active_polling", "bms_ids": "auto", "bms_name_prefix": "BMS"},
    "mqtt": {"host": "core-mosquitto.local.hass.io", "port": 1883, "user": "", "password": "",
             "discovery_prefix": "homeassistant", "ha_status_topic": "homeassistant/status"},
}


class TestMigratedOptions:
    def test_nothing_to_do_without_flat_keys(self) -> None:
        assert migrated_options({"bus": {"bms_ids": "auto"}}) is None

    def test_flat_values_move_into_their_groups(self) -> None:
        out = migrated_options(FIRST_START)
        assert out is not None
        assert out["connection"]["gateway_host"] == "192.168.8.153"
        assert out["connection"]["serial_device"] == "/dev/ttyUSB0"
        assert out["bus"]["bms_ids"] == "1,2,3,4,5,6"
        assert out["mqtt"]["host"] == "core-mosquitto"
        assert out["mqtt"]["password"] == "secret"
        assert out["active_polling"] == {"enable_basic_writes": True}
        # Values the user never set keep the group's default.
        assert out["mqtt"]["port"] == 1883
        assert out["bus"]["bms_name_prefix"] == "BMS"

    def test_legacy_topology_is_renamed(self) -> None:
        out = migrated_options(FIRST_START)
        assert out is not None
        assert out["bus"]["topology"] == "active_polling"

    def test_no_flat_key_survives(self) -> None:
        out = migrated_options(FIRST_START)
        assert out is not None
        assert set(out) == {"connection", "bus", "active_polling", "passive_listening",
                            "bluetooth", "mqtt", "home_assistant", "capacity_profile",
                            "diagnostics"}
        assert "transport" not in out["connection"]
        assert out["connection"]["protocol"] == "tcp"

    def test_migrated_options_give_the_same_settings(self) -> None:
        out = migrated_options(FIRST_START)
        assert out is not None
        before = Settings.model_validate(flatten_options(FIRST_START))
        after = Settings.model_validate(flatten_options(out))
        assert after == before

    def test_retired_options_are_not_carried_over(self) -> None:
        """3.2: dashboard_cells / bank_completeness, flat or grouped, are dropped."""
        out = migrated_options({
            "mqtt_host": "b", "dashboard_cells": 8, "bank_completeness": "partial",
            "home_assistant": {"install_dashboard": False, "dashboard_cells": 16,
                               "bank_completeness": "strict"},
        })
        assert out is not None
        assert out["home_assistant"] == {"install_dashboard": False}
        assert Settings.model_validate(flatten_options(out)).install_dashboard is False

    def test_group_given_as_non_dict_is_rebuilt(self) -> None:
        out = migrated_options({"mqtt_host": "b", "mqtt": None})
        assert out is not None
        assert out["mqtt"] == {"host": "b"}


class _Response:
    def __init__(self, status: int, body: object = None) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return json.dumps(self._body).encode()

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class FakeSupervisor:
    """Answers GET /addons/self/info and POST /addons/self/options."""

    def __init__(self, stored: dict[str, Any], save_status: int = 200) -> None:
        self.stored = stored
        self.save_status = save_status
        self.saved: list[dict[str, Any]] = []

    def __call__(self, request: urllib.request.Request) -> _Response:
        assert request.get_header("Authorization") == "Bearer tok"
        if request.full_url == SUPERVISOR_INFO_URL:
            assert request.get_method() == "GET"
            return _Response(200, {"result": "ok", "data": {"options": self.stored}})
        assert request.full_url == SUPERVISOR_OPTIONS_URL
        assert request.get_method() == "POST"
        self.saved.append(json.loads(request.data))  # type: ignore[arg-type]
        return _Response(self.save_status)


class TestFetchOptions:
    def test_reads_options_including_unknown_keys(self) -> None:
        assert fetch_options("tok", FakeSupervisor(FIRST_START)) == FIRST_START

    @pytest.mark.parametrize("body", [None, [], {"data": None}, {"data": {"options": "x"}}])
    def test_unexpected_body_is_none(self, body: object) -> None:
        assert fetch_options("tok", lambda r: _Response(200, body)) is None

    def test_failure_is_logged_not_raised(self, caplog: pytest.LogCaptureFixture) -> None:
        def opener(request: urllib.request.Request) -> Any:
            raise OSError("no supervisor")

        assert fetch_options("tok", opener) is None
        assert "could not read" in caplog.text


class TestSaveOptions:
    def test_posts_like_bashio(self) -> None:
        supervisor = FakeSupervisor({})
        assert save_options({"bus": {"bms_ids": "auto"}}, "tok", supervisor)
        assert supervisor.saved == [{"options": {"bus": {"bms_ids": "auto"}}}]

    def test_non_2xx_is_a_failure(self, caplog: pytest.LogCaptureFixture) -> None:
        assert not save_options({}, "tok", lambda r: _Response(304))
        assert "HTTP 304" in caplog.text

    def test_exception_is_logged_not_raised(self, caplog: pytest.LogCaptureFixture) -> None:
        def opener(request: urllib.request.Request) -> Any:
            raise OSError("no route to supervisor")

        assert not save_options({}, "tok", opener)
        assert "no route" in caplog.text

    def test_default_opener_is_used_without_one(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[float] = []

        def fake_urlopen(request: urllib.request.Request, timeout: float) -> _Response:
            calls.append(timeout)
            return _Response(200)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        assert save_options({}, "tok")
        assert calls == [10]


class TestMigrate:
    def test_first_start_after_upgrade(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.INFO)
        supervisor = FakeSupervisor(FIRST_START)
        options = migrate("tok", supervisor)
        assert options is not None
        assert supervisor.saved == [{"options": options}]
        assert options["connection"]["gateway_host"] == "192.168.8.153"
        assert "moved" in caplog.text and "gateway_host" in caplog.text
        # And this start uses the user's values, not the defaults.
        assert load_settings(options=options, env={}).gateway_host == "192.168.8.153"

    def test_already_grouped_needs_nothing(self) -> None:
        supervisor = FakeSupervisor({"bus": {"bms_ids": "auto"}})
        assert migrate("tok", supervisor) is None
        assert supervisor.saved == []

    def test_without_token_does_nothing(self) -> None:
        assert migrate(None) is None

    def test_unreadable_options_raise_after_retries(self) -> None:
        sleeps: list[float] = []
        with pytest.raises(OptionsUnavailable):
            migrate("tok", lambda r: _Response(200, {}), sleeper=sleeps.append)
        assert sleeps == [FETCH_DELAY_S] * (FETCH_ATTEMPTS - 1)

    def test_a_later_attempt_succeeds(self) -> None:
        calls = 0

        def flaky(request: urllib.request.Request) -> _Response:
            nonlocal calls
            calls += 1
            if calls < 3:
                raise OSError("supervisor busy")
            return _Response(200, {"data": {"options": {"bus": {}}}})

        assert migrate("tok", flaky, sleeper=lambda s: None) is None
        assert calls == 3

    def test_failed_save_still_uses_the_values(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.INFO)
        options = migrate("tok", FakeSupervisor(FIRST_START, save_status=500))
        assert options is not None
        assert "moved" not in caplog.text
        assert "save once" in caplog.text
