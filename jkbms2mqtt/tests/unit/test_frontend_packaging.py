"""The Battery Bank Compact frontend module ships inside the Python package.

The add-on image installs the package with ``pip install .`` (Dockerfile), so
the ``.js`` files under ``src/jkbms2mqtt/frontend`` must be part of the wheel:
the add-on later copies them into ``/homeassistant/www``. Hatch's wheel target
includes every non-ignored file below a listed package directory, so this test
guards the two ways that could silently break: the files moving/disappearing,
or the hatch config gaining an include/exclude filter that drops them.
"""

import tomllib
from importlib import resources
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "src" / "jkbms2mqtt" / "frontend"

EXPECTED = {
    "battery-bank-compact.js",
    "bank.js",
    "base.js",
    "capacity.js",
    "cells.js",
    "charge.js",
    "format.js",
    "history.js",
    "legend.js",
    "nav.js",
    "pack-card.js",
    "pack.js",
    "period.js",
    "setting-row.js",
    "stats.js",
    "tokens.js",
    "trend.js",
}


def test_frontend_files_exist_in_source_tree() -> None:
    present = {p.name for p in FRONTEND.glob("*.js")}
    assert present >= EXPECTED


def test_frontend_files_resolve_as_package_resources() -> None:
    pkg = resources.files("jkbms2mqtt") / "frontend"
    for name in EXPECTED:
        assert (pkg / name).is_file(), name


def test_wheel_config_includes_the_frontend_directory() -> None:
    hatch = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert "src/jkbms2mqtt" in hatch["packages"]
    # No filter that could drop non-Python files from the wheel.
    for key in ("only-include", "exclude", "include"):
        assert key not in hatch, key


def test_frontend_is_not_gitignored() -> None:
    # Hatch honours .gitignore when building; a "*.js" or "frontend/" ignore
    # rule would silently drop the module from the wheel.
    for ignore in (ROOT.parent / ".gitignore", ROOT / ".gitignore"):
        if not ignore.exists():
            continue
        rules = [ln.strip() for ln in ignore.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
        for rule in rules:
            assert rule not in {"*.js", "frontend/", "frontend", "src/", "*.mjs"}, rule
