"""Configuration model for the add-on.

Loads settings from one of three sources, in priority order (later overrides
earlier):

1. ``/data/options.json`` (Home Assistant add-on convention).
2. A YAML file pointed to by ``JKBMS2MQTT_CONFIG_YAML`` (standalone Docker).
3. ``JKBMS2MQTT_*`` environment variables (also standalone Docker).

The add-on's options are grouped (``connection``, ``bus``, ``mqtt``, …; see
``OPTION_GROUPS``) so the Home Assistant UI can show them in sections. The
model itself stays flat: ``flatten_options`` maps the groups onto it, and still
accepts the flat keys of 2.5.x and earlier, so an install that has not yet been
migrated keeps its values (see ``options_migration``).

Every field is **required** with a default, so the HA Configuration tab does
not show the "Show unused optional configuration options" toggle.
"""

from __future__ import annotations

import json
import os
import re
from enum import Enum, unique
from pathlib import Path
from typing import Annotated, Any, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

HA_OPTIONS_PATH = Path("/data/options.json")


@unique
class Protocol(str, Enum):
    """The one source of BMS data of this bridge (OWNER_DECISIONS_V3 D1).

    ``SERIAL`` / ``TCP``: the RS485 Modbus stack over a USB adapter or an
    RTU-over-TCP gateway, with the active / passive sub-choice of
    ``Topology``. ``BLUETOOTH``: raw JK BLE frames forwarded by an ESP32
    gateway over MQTT (``jk-ble-gateway/CONTRACT_V2.md``). Exactly one per bridge: no
    blending, no sidecar.
    """

    SERIAL = "serial"
    TCP = "tcp"
    BLUETOOTH = "bluetooth"


@unique
class Transport(str, Enum):
    """The RS485 physical link of ``serial`` / ``tcp`` (the 3.2 option values)."""

    TCP_GATEWAY = "tcp_gateway"
    USB_SERIAL = "usb_serial"


# The 3.2 ``connection.transport`` value -> its 3.3 ``connection.protocol``.
TRANSPORT_TO_PROTOCOL: dict[str, str] = {
    Transport.TCP_GATEWAY.value: Protocol.TCP.value,
    Transport.USB_SERIAL.value: Protocol.SERIAL.value,
}


@unique
class Topology(str, Enum):
    """How the bridge gets its data.

    ``ACTIVE_POLLING``: this add-on is the bus master and polls every pack.
    ``PASSIVE_LISTENING``: a JK master polls the packs; this add-on only
    listens to that traffic and never transmits.
    """

    ACTIVE_POLLING = "active_polling"
    PASSIVE_LISTENING = "passive_listening"


# Values renamed in 2.6.0, still accepted so an unmigrated install starts.
LEGACY_TOPOLOGY = {"master_poll": Topology.ACTIVE_POLLING.value}

# Gateway id set on the BLE gateway's setup page: one MQTT topic level, no wildcards.
GATEWAY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# The HMAC key shared with the ESP (CONTRACT_V2 §4): 32 random bytes as hex.
COMMAND_KEY_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# Bus addresses. 0 is a JK master's own address on its native bus, and the
# Modbus broadcast address: no pack answers a request to 0, and a write to 0
# reaches every pack at once — so active polling never addresses it.
MAX_BUS_ADDRESS = 15


@unique
class LogLevel(str, Enum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


def parse_gateways(text: str, bms_ids: list[int]) -> dict[str, tuple[int, ...]]:
    """The BLE gateways of ``bluetooth.gateway_id`` and the packs each one may serve.

    - **Gateway ids**, separated by ``;`` (``jk-ble-gateway; jk-ble-gateway-2``):
      every gateway may serve every pack of ``bms_ids``. Which one does is set
      on the gateways themselves (the MAC per bus address on their setup page)
      and learnt by the bridge from the frames (``ble_source``), so the add-on
      needs no change when a pack moves to another gateway.
    - **Fixed**: ``<gateway id>: <addresses>`` per gateway, e.g.
      ``jk-ble-gateway: 0,2,3; jk-ble-gateway-2: 4,5,6``. Every pack of ``bms_ids`` on exactly
      one gateway; frames of a pack from any other gateway are refused.

    Either way a pack is fed by one gateway at a time, never two. The two forms
    are not mixed. Raises ``ValueError`` with the reason.
    """
    entries = [e.strip() for e in text.split(";")]
    if entries[-1] == "" and len(entries) > 1:
        entries.pop()  # one trailing ";" is harmless
    parsed: list[tuple[str, str | None]] = []
    for entry in entries:
        name, sep, rest = (s.strip() for s in entry.partition(":"))
        if not GATEWAY_ID_RE.fullmatch(name):
            raise ValueError(
                "bluetooth.gateway_id: each gateway needs a gateway id (letters, "
                f"digits, '-' and '_'), got {name!r}"
            )
        if any(name == n for n, _ in parsed):
            raise ValueError(f"bluetooth.gateway_id: gateway {name} is listed twice")
        parsed.append((name, rest if sep else None))
    fixed = [rest is not None for _, rest in parsed]
    if not any(fixed):
        return {name: tuple(sorted(bms_ids)) for name, _ in parsed}
    if not all(fixed):
        raise ValueError(
            "bluetooth.gateway_id: either only gateway ids (the gateways' own link settings "
            "decide which packs each serves) or every gateway with its packs, "
            "e.g. jk-ble-gateway: 0,2,3; jk-ble-gateway-2: 4,5,6"
        )
    gateways: dict[str, tuple[int, ...]] = {}
    owner: dict[int, str] = {}
    for name, spec in parsed:
        assert spec is not None
        if not re.fullmatch(r"\d+(\s*,\s*\d+)*", spec):
            raise ValueError(
                f"bluetooth.gateway_id: {name}: expected comma-separated bus addresses, got {spec!r}"
            )
        addresses = [int(a) for a in spec.split(",")]
        for address in addresses:
            if address in owner:
                raise ValueError(
                    f"bluetooth.gateway_id: pack {address} is listed on {owner[address]} and "
                    f"{name}; a pack belongs to one gateway"
                )
            owner[address] = name
        gateways[name] = tuple(sorted(addresses))
    if set(owner) != set(bms_ids):
        extra, missing = sorted(set(owner) - set(bms_ids)), sorted(set(bms_ids) - set(owner))
        raise ValueError(
            "bluetooth.gateway_id and bms_ids must name the same packs"
            + (f"; not in bms_ids: {extra}" if extra else "")
            + (f"; on no gateway: {missing}" if missing else "")
        )
    return gateways


class Settings(BaseModel):
    """Run-time configuration. Frozen, validated, all-fields-required."""

    # hide_input_in_errors: a validation error must never print the raw options,
    # which hold the MQTT password and the BLE command key.
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    protocol: Protocol = Protocol.TCP
    gateway_host: str = "192.168.1.100"
    gateway_port: Annotated[int, Field(ge=1, le=65535)] = 502
    jkbms_path: str = "/dev/ttyUSB0"
    # Bus addresses of the packs. Empty means "auto": active polling scans
    # 1..15 at startup, passive listening adds every pack it hears. A list is
    # an allowlist.
    bms_ids: list[Annotated[int, Field(ge=0, le=MAX_BUS_ADDRESS)]] = Field(default_factory=list)
    topology: Topology = Topology.ACTIVE_POLLING
    poll_interval_s: Annotated[float, Field(ge=1.0, le=60.0)] = 5.0

    # Bluetooth (CONTRACT_V2): the gateway id, the HMAC key for
    # signed write commands (empty: no write is ever sent) and the age at which
    # a BLE frame counts as stale (measured from the ESP's own frame time).
    ble_gateway_id: str = ""
    ble_command_key: SecretStr = SecretStr("")
    ble_frame_stale_s: Annotated[float, Field(ge=5.0, le=600.0)] = 30.0

    # Passive listening: a pack that has sent nothing valid for this long is
    # published as unavailable. The JK master's cycle measured 4.74-4.94 s on
    # a six-pack bank, so the default allows three missed cycles.
    stale_after_s: Annotated[float, Field(ge=5.0, le=600.0)] = 15.0

    # Minimum silent interval between Modbus frames. RTU needs a gap; without
    # one the BMS ignores the request, pymodbus times out and only the retry
    # succeeds — invisibly turning a ~25 ms read into a ~3 s one. Measured
    # threshold on PB2A16S20P is 35 ms; 50 ms leaves margin. See transport.
    min_frame_gap_ms: Annotated[int, Field(ge=0, le=500)] = 50

    mqtt_host: str = "core-mosquitto.local.hass.io"
    mqtt_port: Annotated[int, Field(ge=1, le=65535)] = 1883
    mqtt_user: str = ""
    mqtt_password: str = ""
    discovery_prefix: str = "homeassistant"
    bms_name_prefix: str = "BMS"

    # Home Assistant's birth/will topic. HA publishes "online" here when it
    # starts, which is the bridge's cue to re-announce discovery and re-send
    # every retained value — HA may have restarted against a broker that lost
    # its retained set. This is a separate HA setting from the discovery
    # prefix even though both default to "homeassistant"; set it to "" to
    # disable the behaviour.
    ha_status_topic: str = "homeassistant/status"

    enable_basic_writes: bool = False
    enable_safety_writes: bool = False

    # Surface entities whose Modbus offset has not yet been confirmed against
    # real hardware. Off by default — these entities would otherwise publish
    # plausibly-shaped but unverified values.
    debug_unverified_fields: bool = False

    log_level: LogLevel = LogLevel.INFO
    recording_enabled: bool = False

    # Install the Battery Bank dashboard into the HA config dir and keep it in
    # step with the pack catalog (<config>/jkbms2mqtt/battery_bank_compact.yaml
    # + its frontend module). Default on; needs the homeassistant_config map.
    install_dashboard: bool = True

    # On startup, clear retained discovery configs of packs that are no longer
    # in bms_ids (a decommissioned pack, or a changed bms_name_prefix), which
    # HA would otherwise keep forever as dead entities. Off by default: a pack
    # only temporarily left out of bms_ids would lose its device, area and
    # names. (One add-on instance per broker is supported.) See DOCS.md.
    clean_orphaned_discovery: bool = False

    # Capacity estimate profile (spec §10 step 2): a run starts at SoC >=
    # start, ends at SoC <= end and drops at least min_drop percentage points.
    # Non-default values give a distinct profile id, so results of different
    # parameters are never mixed (capacity.profile_for).
    capacity_start_soc_min: Annotated[int, Field(ge=50, le=100)] = 95
    capacity_end_soc_max: Annotated[int, Field(ge=0, le=50)] = 15
    capacity_min_drop_pp: Annotated[int, Field(ge=10, le=100)] = 80

    @property
    def auto_discover(self) -> bool:
        """True when ``bms_ids`` is ``auto``: the packs are found, not listed."""
        return not self.bms_ids

    @property
    def passive(self) -> bool:
        """Passive listening on the RS485 bus (``serial`` / ``tcp`` only)."""
        return self.protocol is not Protocol.BLUETOOTH and self.topology is Topology.PASSIVE_LISTENING

    @property
    def bluetooth(self) -> bool:
        return self.protocol is Protocol.BLUETOOTH

    @property
    def transport(self) -> Transport:
        """The RS485 link of ``serial`` / ``tcp``; bluetooth has none."""
        if self.protocol is Protocol.TCP:
            return Transport.TCP_GATEWAY
        if self.protocol is Protocol.SERIAL:
            return Transport.USB_SERIAL
        raise ValueError("protocol=bluetooth has no RS485 transport")

    @property
    def mode(self) -> str:
        """The operating mode shown on the bridge device: ``active_polling``,
        ``passive_listening`` or ``bluetooth``."""
        return Protocol.BLUETOOTH.value if self.bluetooth else self.topology.value

    @property
    def ble_gateways(self) -> dict[str, tuple[int, ...]]:
        """Gateway id -> the packs it may serve (``parse_gateways``); empty
        unless bluetooth. Parsed on every call: callers keep the result."""
        return parse_gateways(self.ble_gateway_id, self.bms_ids) if self.bluetooth else {}

    @property
    def ble_writes_possible(self) -> bool:
        """A BLE write can be signed: bluetooth with a command key."""
        return self.bluetooth and bool(self.ble_command_key.get_secret_value())

    @model_validator(mode="before")
    @classmethod
    def _legacy_transport(cls, data: Any) -> Any:
        """Accept the 3.2 ``transport`` key as ``protocol`` (unmigrated options,
        YAML or env). Both given must agree."""
        if not isinstance(data, dict) or "transport" not in data:
            return data
        data = dict(data)
        raw = data.pop("transport")
        value = raw.value if isinstance(raw, Enum) else raw
        if value not in TRANSPORT_TO_PROTOCOL:
            raise ValueError(f"transport: unknown value {value!r}")
        mapped = TRANSPORT_TO_PROTOCOL[value]
        given = data.get("protocol")
        given = given.value if isinstance(given, Enum) else given
        if given is not None and given != mapped:
            raise ValueError(
                f"connection: transport={value} (3.2) and protocol={given} disagree; "
                "remove transport"
            )
        data["protocol"] = mapped
        return data

    @field_validator("topology", mode="before")
    @classmethod
    def _legacy_topology(cls, v: object) -> object:
        return LEGACY_TOPOLOGY.get(v, v) if isinstance(v, str) else v

    @field_validator("bms_ids", mode="before")
    @classmethod
    def _parse_bms_ids(cls, v: object) -> object:
        """Accept either a list of ints or a comma-separated string.

        Home Assistant's add-on UI renders a regex-validated ``str`` field
        as a single text input — easier and more reliable across HA versions
        than the list editor. The Python side accepts both forms so YAML
        configs, JSON options, and the ``JKBMS2MQTT_BMS_IDS`` env var all
        work uniformly.
        """
        if isinstance(v, str):
            if v.strip().lower() in ("", "auto"):
                return []
            return [int(s.strip()) for s in v.split(",") if s.strip()]
        return v

    @model_validator(mode="after")
    def _validate(self) -> Self:
        if self.protocol is Protocol.TCP and not self.gateway_host:
            raise ValueError("protocol=tcp requires a non-empty gateway_host")
        if self.protocol is Protocol.SERIAL and not self.jkbms_path:
            raise ValueError("protocol=serial requires a non-empty serial_device (jkbms_path)")
        if len(self.bms_ids) != len(set(self.bms_ids)):
            raise ValueError(f"bms_ids contains duplicates: {self.bms_ids}")
        key = self.ble_command_key.get_secret_value()
        if key and not COMMAND_KEY_RE.fullmatch(key):
            # Never echo the value: it is a secret.
            raise ValueError("bluetooth.command_key must be 64 hex characters (32 bytes) or empty")
        if self.bluetooth:
            if not self.ble_gateway_id.strip():
                raise ValueError(
                    "protocol=bluetooth requires bluetooth.gateway_id: the gateway's id "
                    "(letters, digits, '-' and '_'), or for more gateways "
                    "<gateway id>:<addresses> separated by ';'"
                )
            if not self.bms_ids:
                raise ValueError(
                    "protocol=bluetooth requires bms_ids: the bus addresses the gateways' "
                    "BLE links are configured for, e.g. 0,2,3,4,5,6"
                )
            parse_gateways(self.ble_gateway_id, self.bms_ids)
        elif self.passive:
            if self.enable_basic_writes or self.enable_safety_writes:
                raise ValueError(
                    "topology=passive_listening never transmits, so it cannot write "
                    "settings: turn off enable_basic_writes and enable_safety_writes"
                )
        elif 0 in self.bms_ids:
            raise ValueError(
                "bms_ids: address 0 is the Modbus broadcast address — active polling "
                "cannot read it, and a write to it would reach every pack. Use "
                "topology=passive_listening to listen to a JK master at address 0"
            )
        if not self.bms_name_prefix:
            raise ValueError("bms_name_prefix must not be empty")
        start, end = self.capacity_start_soc_min, self.capacity_end_soc_max
        if end >= start:
            raise ValueError(
                f"capacity_profile: end_soc_max ({end}) must be below start_soc_min ({start})"
            )
        if self.capacity_min_drop_pp > start - end:
            raise ValueError(
                f"capacity_profile: min_drop_pp ({self.capacity_min_drop_pp}) cannot exceed "
                f"start_soc_min - end_soc_max ({start - end}); no run could ever qualify"
            )
        return self


def load_settings(
    *,
    options_path: Path | None = None,
    env: dict[str, str] | None = None,
    options: dict[str, object] | None = None,
) -> Settings:
    """Load settings from ``/data/options.json``, YAML, and env vars.

    ``options`` replaces ``/data/options.json`` — the migrated options of a
    first start after upgrading (see ``options_migration``).
    """
    if options_path is None:
        options_path = HA_OPTIONS_PATH
    if env is None:
        env = dict(os.environ)

    raw: dict[str, object] = {}

    if options is not None:
        raw.update(flatten_options(options))
    elif options_path.is_file():
        raw.update(flatten_options(_load_options_json(options_path)))

    yaml_path = env.get("JKBMS2MQTT_CONFIG_YAML")
    if yaml_path:
        raw.update(flatten_options(_load_yaml(Path(yaml_path))))

    raw.update(_collect_env(env))

    return Settings.model_validate(raw)


# Option groups as the add-on UI shows them: group -> {option key: Settings field}.
OPTION_GROUPS: dict[str, dict[str, str]] = {
    "connection": {
        "protocol": "protocol",
        "gateway_host": "gateway_host",
        "gateway_port": "gateway_port",
        "serial_device": "jkbms_path",
    },
    "bus": {
        "topology": "topology",
        "bms_ids": "bms_ids",
        "bms_name_prefix": "bms_name_prefix",
    },
    "active_polling": {
        "poll_interval_s": "poll_interval_s",
        "min_frame_gap_ms": "min_frame_gap_ms",
        "enable_basic_writes": "enable_basic_writes",
        "enable_safety_writes": "enable_safety_writes",
    },
    "passive_listening": {
        "stale_after_s": "stale_after_s",
    },
    "bluetooth": {
        "gateway_id": "ble_gateway_id",
        "command_key": "ble_command_key",
        "frame_stale_s": "ble_frame_stale_s",
    },
    "mqtt": {
        "host": "mqtt_host",
        "port": "mqtt_port",
        "user": "mqtt_user",
        "password": "mqtt_password",
        "discovery_prefix": "discovery_prefix",
        "ha_status_topic": "ha_status_topic",
    },
    "home_assistant": {
        "install_dashboard": "install_dashboard",
        "clean_orphaned_discovery": "clean_orphaned_discovery",
    },
    "capacity_profile": {
        "start_soc_min": "capacity_start_soc_min",
        "end_soc_max": "capacity_end_soc_max",
        "min_drop_pp": "capacity_min_drop_pp",
    },
    "diagnostics": {
        "log_level": "log_level",
        "debug_unverified_fields": "debug_unverified_fields",
        "recording_enabled": "recording_enabled",
    },
}

# Options of 3.2 that 3.3 replaced, still read from an unmigrated install:
# group -> {option key: Settings input}. ``Settings`` maps ``transport`` onto
# ``protocol``; ``options_migration`` rewrites the stored options.
LEGACY_GROUP_OPTIONS: dict[str, dict[str, str]] = {
    "connection": {"transport": "transport"},
}

# Settings fields added after 2.5.x, so never a flat (2.5.x) option key.
_FIELDS_AFTER_2_5: frozenset[str] = frozenset(
    {"protocol", "ble_gateway_id", "ble_command_key", "ble_frame_stale_s"}
)

# The flat option keys of 2.5.x and earlier — the Settings fields of that time
# (``transport`` included: it became ``protocol`` in 3.3).
LEGACY_KEYS: frozenset[str] = frozenset(
    {field for group in OPTION_GROUPS.values() for field in group.values()} - _FIELDS_AFTER_2_5
) | {"transport"}

# Options removed with the old JK-BMS dashboard in 3.2 (they only shaped that
# dashboard and its template package). A stored value — grouped, or flat from
# 2.5.x — is ignored, never an error: the Supervisor may still hand it over.
RETIRED_OPTIONS: frozenset[str] = frozenset({"dashboard_cells", "bank_completeness"})


def flatten_options(raw: dict[str, object]) -> dict[str, object]:
    """Map grouped options onto the flat ``Settings`` fields.

    A flat (2.5.x) key wins over the same option inside a group. Home
    Assistant fills groups an unmigrated install has never seen with their
    defaults, so on that first start the flat key is the user's own value and
    the group's is not. Unknown keys pass through, for ``Settings`` to reject;
    ``RETIRED_OPTIONS`` are dropped.
    """
    out: dict[str, object] = {}
    for key, value in raw.items():
        group = OPTION_GROUPS.get(key)
        if group is None or not isinstance(value, dict):
            continue
        accepted = {**LEGACY_GROUP_OPTIONS.get(key, {}), **group}
        for option, field in accepted.items():
            if option in value:
                out[field] = value[option]
        unknown = set(value) - set(accepted) - RETIRED_OPTIONS
        if unknown:
            raise ValueError(f"unknown option(s) in {key}: {sorted(unknown)}")
    for key, value in raw.items():
        if (key not in OPTION_GROUPS or not isinstance(value, dict)) and key not in RETIRED_OPTIONS:
            out[key] = value
    return out


def _load_options_json(path: Path) -> dict[str, object]:
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object at top level")
    return data


def _load_yaml(path: Path) -> dict[str, object]:
    data = yaml.safe_load(path.read_text())
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a YAML mapping at top level")
    return data


_ENV_PREFIX = "JKBMS2MQTT_"
_ENV_SKIP = frozenset({"CONFIG_YAML"})
# Kept as strings: a hex key or a gateway id of digits only is no number.
_ENV_VERBATIM = frozenset({"bms_ids", "ble_command_key", "ble_gateway_id"})


def _collect_env(env: dict[str, str]) -> dict[str, object]:
    """Translate ``JKBMS2MQTT_FOO_BAR`` env vars into ``{foo_bar: ...}``.

    ``bms_ids`` is left as a string here — the Settings field validator
    handles the comma-split parsing uniformly for env, YAML, and HA-options
    inputs.
    """
    out: dict[str, object] = {}
    for key, value in env.items():
        if not key.startswith(_ENV_PREFIX):
            continue
        suffix = key[len(_ENV_PREFIX) :]
        if suffix in _ENV_SKIP:
            continue
        field = suffix.lower()
        if field in _ENV_VERBATIM:
            out[field] = value  # bms_ids: parsed by Settings._parse_bms_ids
        else:
            out[field] = _coerce_env_value(value)
    return out


def _coerce_env_value(value: str) -> bool | int | float | str:
    lowered = value.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    return value
