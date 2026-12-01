"""The add-on manifest (config.yaml) and its translations must match the code.

The Supervisor validates options against ``schema`` and the UI labels them from
``translations/en.yaml``; ``config.OPTION_GROUPS`` maps them onto ``Settings``.
A key missing from any of the three is an option the user cannot set, or one
the bridge silently ignores.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from jkbms2mqtt.config import (
    OPTION_GROUPS,
    BankCompleteness,
    LogLevel,
    Settings,
    Topology,
    Transport,
    flatten_options,
)

ADDON = Path(__file__).resolve().parents[2]
MANIFEST = yaml.safe_load((ADDON / "config.yaml").read_text())
TRANSLATIONS = yaml.safe_load((ADDON / "translations" / "en.yaml").read_text())["configuration"]


def _choices(spec: str) -> set[str]:
    match = re.fullmatch(r"list\((.*)\)", spec)
    assert match, spec
    return set(match[1].split("|"))


def test_groups_and_options_match_everywhere() -> None:
    assert set(MANIFEST["options"]) == set(MANIFEST["schema"]) == set(OPTION_GROUPS)
    assert set(TRANSLATIONS) == set(OPTION_GROUPS)
    for group, options in OPTION_GROUPS.items():
        assert set(MANIFEST["options"][group]) == set(options), group
        assert set(MANIFEST["schema"][group]) == set(options), group
        assert set(TRANSLATIONS[group]["fields"]) == set(options), group


def test_every_group_and_option_has_a_label_and_description() -> None:
    for group, entry in TRANSLATIONS.items():
        assert entry["name"] and entry["description"], group
        for option, field in entry["fields"].items():
            assert field["name"] and field["description"], f"{group}.{option}"


def test_defaults_are_valid_settings() -> None:
    s = Settings.model_validate(flatten_options(MANIFEST["options"]))
    assert s == Settings()


def test_choice_lists_match_the_enums() -> None:
    schema = MANIFEST["schema"]
    assert _choices(schema["bus"]["topology"]) == {t.value for t in Topology}
    assert _choices(schema["connection"]["transport"]) == {t.value for t in Transport}
    assert _choices(schema["home_assistant"]["bank_completeness"]) == {
        b.value for b in BankCompleteness
    }
    assert _choices(schema["diagnostics"]["log_level"]) == {lv.value for lv in LogLevel}


@pytest.mark.parametrize(
    ("value", "ok"),
    [("auto", True), ("0,2,3,4,5,6", True), (" 1 , 2 ", True), ("7", True),
     ("", False), ("auto,1", False), ("1;2", False)],
)
def test_bms_ids_pattern(value: str, ok: bool) -> None:
    pattern = re.fullmatch(r"match\((.*)\)", MANIFEST["schema"]["bus"]["bms_ids"])
    assert pattern
    assert bool(re.match(pattern[1], value)) is ok


def test_api_access_for_frontend_install() -> None:
    """OPS-02: resource registration needs the Core WebSocket API via the Supervisor
    (``homeassistant_api``) and write access to ``/homeassistant/www``."""
    assert MANIFEST["homeassistant_api"] is True
    assert "homeassistant_config:rw" in MANIFEST["map"]
