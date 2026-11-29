"""The add-on version must match the Python package version.

Home Assistant reads ``config.yaml``; pip and ``jkbms2mqtt.__version__`` read
``pyproject.toml``. Releases bump ``config.yaml`` by hand, so this test fails
CI if the other two are left behind.
"""

import tomllib
from pathlib import Path

import yaml

import jkbms2mqtt

ROOT = Path(__file__).resolve().parents[2]


def test_versions_agree() -> None:
    addon = yaml.safe_load((ROOT / "config.yaml").read_text())["version"]
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert addon == project == jkbms2mqtt.__version__
