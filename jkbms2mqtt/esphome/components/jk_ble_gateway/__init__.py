"""JK BMS BLE -> MQTT raw-frame gateway (jkbms2mqtt CONTRACT_V2).

Per configured link: a ble_client by MAC, 0x97/0x96 read requests, frame reassembly, raw publish of
checksum-valid frames, HMAC-signed write commands, read-only web page. See README/GATEWAY_SETUP.md.
"""

from pathlib import Path
import re

import esphome.codegen as cg
from esphome.components import ble_client, esp32_ble_tracker, time as time_, web_server_base
from esphome.components.web_server_base import CONF_WEB_SERVER_BASE_ID
import esphome.config_validation as cv
from esphome.const import CONF_ID, CONF_PASSWORD, CONF_TIME_ID, CONF_USERNAME
from esphome.core import CORE
from esphome.helpers import cpp_string_escape

CODEOWNERS = ["@basmeerman"]
DEPENDENCIES = ["esp32", "ble_client", "esp32_ble_tracker", "mqtt", "time", "network"]
AUTO_LOAD = ["web_server_base"]

CONF_GATEWAY_ID = "gateway_id"
CONF_TOPIC_ROOT = "topic_root"
CONF_COMMAND_KEY = "command_key"
CONF_FRAME_INTERVAL = "frame_interval"
CONF_INFO_INTERVAL = "info_interval"
CONF_HEALTH_INTERVAL = "health_interval"
CONF_RECONNECT_MIN = "reconnect_min"
CONF_RECONNECT_MAX = "reconnect_max"
CONF_STABLE_AFTER = "stable_after"
CONF_STALE_TIMEOUT = "stale_timeout"
CONF_LINKS = "links"
CONF_BUS_ADDRESS = "bus_address"
CONF_VARIANT = "variant"
CONF_WEB_AUTH = "web_auth"
CONF_FIELD_TABLE_FILE = "field_table_file"

jk_ble_gateway_ns = cg.esphome_ns.namespace("jk_ble_gateway")
JkBleGateway = jk_ble_gateway_ns.class_("JkBleGateway", cg.Component)
JkBleLink = jk_ble_gateway_ns.class_("JkBleLink", ble_client.BLEClientNode)
Variant = jk_ble_gateway_ns.enum("Variant", is_class=True)
VARIANTS = {"auto": Variant.AUTO, "24S": Variant.V24S, "32S": Variant.V32S}

WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"
FIELD_TABLE = WEB_DIR / "field_table.js"
FIELD_TABLE_SAMPLE = WEB_DIR / "field_table.sample.js"


def _command_key(value):
    value = cv.string_strict(value).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise cv.Invalid(
            "command_key must be 64 hex characters (32 random bytes), e.g. from `openssl rand -hex 32`"
        )
    if value == "0" * 64:
        raise cv.Invalid("command_key must not be all zeros")
    return value


def _unique_addresses(links):
    seen = set()
    for link in links:
        if link[CONF_BUS_ADDRESS] in seen:
            raise cv.Invalid(f"bus_address {link[CONF_BUS_ADDRESS]} configured twice")
        seen.add(link[CONF_BUS_ADDRESS])
    return links


def _web_auth(value):
    value = cv.Schema(
        {
            cv.Optional(CONF_USERNAME, default=""): cv.string,
            cv.Optional(CONF_PASSWORD, default=""): cv.string,
        }
    )(value)
    if bool(value[CONF_USERNAME]) != bool(value[CONF_PASSWORD]):
        raise cv.Invalid("web_auth needs both username and password, or neither (auth off)")
    return value


LINK_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(JkBleLink),
        cv.Required(ble_client.CONF_BLE_CLIENT_ID): cv.use_id(ble_client.BLEClient),
        cv.Required(CONF_BUS_ADDRESS): cv.int_range(min=0, max=15),
        cv.Optional(CONF_VARIANT, default="auto"): cv.one_of(*VARIANTS, upper=False),
    }
)


def _consume_sockets(config):
    # The page polls with one connection; allow a second browser tab
    web_server_base.add_httpd_clients(2, "jk_ble_gateway")
    return config


CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(JkBleGateway),
            cv.GenerateID(CONF_WEB_SERVER_BASE_ID): cv.use_id(web_server_base.WebServerBase),
            cv.Required(CONF_TIME_ID): cv.use_id(time_.RealTimeClock),
            cv.Optional(CONF_GATEWAY_ID): cv.All(cv.string_strict, cv.Length(min=1, max=32)),
            cv.Optional(CONF_TOPIC_ROOT, default="jkbms2mqtt/ble/v2"): cv.string_strict,
            cv.Required(CONF_COMMAND_KEY): _command_key,
            cv.Optional(CONF_FRAME_INTERVAL, default="5s"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=cv.TimePeriod(seconds=1)),
            ),
            cv.Optional(CONF_INFO_INTERVAL, default="60s"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=cv.TimePeriod(seconds=15)),
            ),
            cv.Optional(CONF_HEALTH_INTERVAL, default="30s"): cv.positive_time_period_milliseconds,
            cv.Optional(CONF_RECONNECT_MIN, default="5s"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=cv.TimePeriod(seconds=2)),
            ),
            cv.Optional(CONF_RECONNECT_MAX, default="300s"): cv.positive_time_period_milliseconds,
            cv.Optional(CONF_STABLE_AFTER, default="60s"): cv.positive_time_period_milliseconds,
            cv.Optional(CONF_STALE_TIMEOUT, default="60s"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=cv.TimePeriod(seconds=20)),
            ),
            cv.Optional(CONF_WEB_AUTH): _web_auth,
            cv.Optional(CONF_FIELD_TABLE_FILE): cv.file_,
            cv.Required(CONF_LINKS): cv.All(
                cv.ensure_list(LINK_SCHEMA), cv.Length(min=1, max=8), _unique_addresses
            ),
        }
    )
    .extend(esp32_ble_tracker.ESP_BLE_DEVICE_SCHEMA)
    .extend(cv.COMPONENT_SCHEMA),
    _consume_sockets,
)


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _c_array(name: str, text: str) -> str:
    return f"static const char {name}[] = {cpp_string_escape(text)};"


async def to_code(config):
    paren = await cg.get_variable(config[CONF_WEB_SERVER_BASE_ID])
    var = cg.new_Pvariable(config[CONF_ID], paren)
    await cg.register_component(var, config)
    await esp32_ble_tracker.register_ble_device(var, config)

    t = await cg.get_variable(config[CONF_TIME_ID])
    cg.add(var.set_time(t))
    cg.add(var.set_gateway_id(config.get(CONF_GATEWAY_ID, CORE.name)))
    cg.add(var.set_topic_root(config[CONF_TOPIC_ROOT]))
    cg.add(var.set_frame_interval(config[CONF_FRAME_INTERVAL].total_milliseconds))
    cg.add(var.set_info_interval(config[CONF_INFO_INTERVAL].total_milliseconds))
    cg.add(var.set_health_interval(config[CONF_HEALTH_INTERVAL].total_milliseconds))
    cg.add(
        var.set_reconnect(
            config[CONF_RECONNECT_MIN].total_milliseconds,
            config[CONF_RECONNECT_MAX].total_milliseconds,
        )
    )
    cg.add(var.set_stable_after(config[CONF_STABLE_AFTER].total_milliseconds))
    cg.add(var.set_stale_timeout(config[CONF_STALE_TIMEOUT].total_milliseconds))

    # Command key: 32 bytes in flash, never logged or published
    key = bytes.fromhex(config[CONF_COMMAND_KEY])
    key_init = ", ".join(f"0x{b:02x}" for b in key)
    cg.add_global(cg.RawStatement(f"static const uint8_t JKGW_COMMAND_KEY[{len(key)}] = {{{key_init}}};"))
    cg.add(var.set_command_key(cg.RawExpression("JKGW_COMMAND_KEY"), len(key)))

    # Web page assets, embedded at build time. The field table comes from the bridge repo
    # (web/field_table.js, generated) or, if absent, the test sample.
    if CONF_FIELD_TABLE_FILE in config:
        table_path = Path(CORE.relative_config_path(config[CONF_FIELD_TABLE_FILE]))
    elif FIELD_TABLE.is_file():
        table_path = FIELD_TABLE
    else:
        table_path = FIELD_TABLE_SAMPLE
    index_html = _read_text(WEB_DIR / "index.html")
    app_js = _read_text(WEB_DIR / "gateway.js")
    table_js = _read_text(table_path)
    cg.add_global(cg.RawStatement(_c_array("JKGW_INDEX_HTML", index_html)))
    cg.add_global(cg.RawStatement(_c_array("JKGW_APP_JS", app_js)))
    cg.add_global(cg.RawStatement(_c_array("JKGW_TABLE_JS", table_js)))
    cg.add(
        var.set_web_assets(
            cg.RawExpression("JKGW_INDEX_HTML"),
            cg.RawExpression("sizeof(JKGW_INDEX_HTML) - 1"),
            cg.RawExpression("JKGW_APP_JS"),
            cg.RawExpression("sizeof(JKGW_APP_JS) - 1"),
            cg.RawExpression("JKGW_TABLE_JS"),
            cg.RawExpression("sizeof(JKGW_TABLE_JS) - 1"),
        )
    )

    if auth := config.get(CONF_WEB_AUTH):
        if auth[CONF_USERNAME]:
            cg.add_define("USE_WEBSERVER_AUTH")
            cg.add(paren.set_auth_username(auth[CONF_USERNAME]))
            cg.add(paren.set_auth_password(auth[CONF_PASSWORD]))

    for link_conf in config[CONF_LINKS]:
        link = cg.new_Pvariable(link_conf[CONF_ID])
        client = await cg.get_variable(link_conf[ble_client.CONF_BLE_CLIENT_ID])
        cg.add(client.register_ble_node(link))
        cg.add(link.set_gateway(var))
        cg.add(link.set_bus_address(link_conf[CONF_BUS_ADDRESS]))
        cg.add(link.set_variant(VARIANTS[link_conf[CONF_VARIANT]]))
        cg.add(var.add_link(link))
