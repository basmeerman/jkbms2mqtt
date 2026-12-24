"""JK BMS BLE -> MQTT raw-frame gateway (jkbms2mqtt CONTRACT_V2).

Per configured link: a ble_client by MAC, 0x97/0x96 read requests, frame reassembly, raw publish of
checksum-valid frames, HMAC-signed write commands, read-only web page. See README/GATEWAY_SETUP.md.

Generic firmware: no MAC, broker, password or key is compiled in. The owner sets them in the browser (setup / admin
page), they are stored in NVS and applied at boot (JkGatewayConfig, setup priority BUS, before MQTT and BLE).
"""

from pathlib import Path
import re

import esphome.codegen as cg
from esphome import pins
from esphome.components import ble_client, esp32_ble_tracker, mqtt, time as time_, web_server_base
from esphome.components.web_server_base import CONF_WEB_SERVER_BASE_ID
import esphome.config_validation as cv
from esphome.const import CONF_ID, CONF_MAC_ADDRESS, CONF_MQTT_ID, CONF_TIME_ID
from esphome.core import CORE
import esphome.final_validate as fv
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
CONF_MAX_ACTIVE_LINKS = "max_active_links"
CONF_ROTATE_INTERVAL = "rotate_interval"
CONF_STALE_TIMEOUT = "stale_timeout"
CONF_LINKS = "links"
CONF_BUS_ADDRESS = "bus_address"
CONF_VARIANT = "variant"
CONF_WEB_AUTH = "web_auth"
CONF_FIELD_TABLE_FILE = "field_table_file"
CONF_CONFIG_ID = "config_id"
CONF_FACTORY_RESET_PIN = "factory_reset_pin"

jk_ble_gateway_ns = cg.esphome_ns.namespace("jk_ble_gateway")
JkBleGateway = jk_ble_gateway_ns.class_("JkBleGateway", cg.Component)
JkGatewayConfig = jk_ble_gateway_ns.class_("JkGatewayConfig", cg.Component)
JkBleLink = jk_ble_gateway_ns.class_("JkBleLink", ble_client.BLEClientNode)
Variant = jk_ble_gateway_ns.enum("Variant", is_class=True)
VARIANTS = {"auto": Variant.AUTO, "24S": Variant.V24S, "32S": Variant.V32S}
VARIANT_CODES = {"auto": 0, "24S": 1, "32S": 2}  # config_core.h VARIANT_*

WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"
FIELD_TABLE = WEB_DIR / "field_table.js"
FIELD_TABLE_SAMPLE = WEB_DIR / "field_table.sample.js"

GATEWAY_ID_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?")


def _moved_to_web_app(what):
    def validator(value):
        raise cv.Invalid(
            f"{what} is no longer set in YAML: the generic gateway firmware takes it from the setup/admin "
            "web page (stored in NVS). Remove this option; see GATEWAY_SETUP.md."
        )

    return validator


def _gateway_id(value):
    value = cv.string_strict(value)
    if not GATEWAY_ID_RE.fullmatch(value):
        raise cv.Invalid(
            "gateway_id must be 1-32 characters a-z, 0-9 and '-', not starting or ending with '-' "
            "(it is the MQTT topic level, MQTT client id and mDNS host name)"
        )
    return value


def _unique_addresses(links):
    seen = set()
    for link in links:
        if link[CONF_BUS_ADDRESS] in seen:
            raise cv.Invalid(f"bus_address {link[CONF_BUS_ADDRESS]} configured twice")
        seen.add(link[CONF_BUS_ADDRESS])
    return links


LINK_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(JkBleLink),
        cv.Required(ble_client.CONF_BLE_CLIENT_ID): cv.use_id(ble_client.BLEClient),
        cv.Required(CONF_BUS_ADDRESS): cv.int_range(min=0, max=15),
        cv.Optional(CONF_VARIANT, default="auto"): cv.one_of(*VARIANTS, upper=False),
    }
)


def _consume_sockets(config):
    # The page polls with one connection; allow a second browser tab and the admin page
    web_server_base.add_httpd_clients(3, "jk_ble_gateway")
    return config


CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(JkBleGateway),
            cv.GenerateID(CONF_CONFIG_ID): cv.declare_id(JkGatewayConfig),
            cv.GenerateID(CONF_WEB_SERVER_BASE_ID): cv.use_id(web_server_base.WebServerBase),
            cv.GenerateID(CONF_MQTT_ID): cv.use_id(mqtt.MQTTClientComponent),
            cv.Required(CONF_TIME_ID): cv.use_id(time_.RealTimeClock),
            # Defaults until the owner saves settings in the web app
            cv.Optional(CONF_GATEWAY_ID): _gateway_id,
            cv.Optional(CONF_TOPIC_ROOT, default="jkbms2mqtt/ble/v2"): cv.string_strict,
            cv.Optional(CONF_COMMAND_KEY): _moved_to_web_app("command_key"),
            cv.Optional(CONF_FACTORY_RESET_PIN): pins.internal_gpio_input_pin_schema,
            cv.Optional(CONF_FRAME_INTERVAL, default="5s"): cv.All(
                cv.positive_time_period_seconds,
                cv.Range(min=cv.TimePeriod(seconds=1), max=cv.TimePeriod(seconds=3600)),
            ),
            # Each request makes the BMS beep: refresh the settings rarely; 0s = only on connect
            cv.Optional(CONF_INFO_INTERVAL, default="1h"): cv.Any(
                cv.All(cv.positive_time_period_milliseconds, cv.Range(max=cv.TimePeriod(seconds=0))),
                cv.All(cv.positive_time_period_milliseconds, cv.Range(min=cv.TimePeriod(seconds=15))),
            ),
            cv.Optional(CONF_HEALTH_INTERVAL, default="30s"): cv.positive_time_period_milliseconds,
            cv.Optional(CONF_RECONNECT_MIN, default="5s"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=cv.TimePeriod(seconds=2)),
            ),
            cv.Optional(CONF_RECONNECT_MAX, default="300s"): cv.positive_time_period_milliseconds,
            cv.Optional(CONF_STABLE_AFTER, default="60s"): cv.positive_time_period_milliseconds,
            # Radio limit on the S3 with six streaming JK BMS: five links (hardware, ESP_MEMORY_BUDGET_S3.md).
            # More links than this rotate: one swap every rotate_interval.
            cv.Optional(CONF_MAX_ACTIVE_LINKS, default=5): cv.int_range(min=1, max=8),
            cv.Optional(CONF_ROTATE_INTERVAL, default="150s"): cv.All(
                cv.positive_time_period_milliseconds, cv.Range(min=cv.TimePeriod(seconds=30))
            ),
            cv.Optional(CONF_STALE_TIMEOUT, default="60s"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=cv.TimePeriod(seconds=20)),
            ),
            cv.Optional(CONF_WEB_AUTH): _moved_to_web_app("web_auth"),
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


def _final_validate(config):
    # The ble_client MACs must be 00:00:00:00:00:00: the real ones come from NVS and are set while the client is
    # held, so no client can connect to a compiled-in BMS before the stored settings are applied.
    full = fv.full_config.get()
    ids = {str(link[ble_client.CONF_BLE_CLIENT_ID]) for link in config[CONF_LINKS]}
    for client in full.get("ble_client", []):
        if str(client[CONF_ID]) in ids and str(client[CONF_MAC_ADDRESS]) != "00:00:00:00:00:00":
            raise cv.Invalid(
                f"ble_client {client[CONF_ID]}: set mac_address: 00:00:00:00:00:00 - the BMS MACs are set in the "
                "gateway's web app (stored in NVS), not in YAML"
            )
    return config


FINAL_VALIDATE_SCHEMA = _final_validate


async def to_code(config):
    paren = await cg.get_variable(config[CONF_WEB_SERVER_BASE_ID])
    var = cg.new_Pvariable(config[CONF_ID], paren)
    await cg.register_component(var, config)
    await esp32_ble_tracker.register_ble_device(var, config)
    # Diagnostics: record the controller's HCI status for refused/failed BLE connections (hci_wrap.cpp)
    for fn in ("btm_ble_create_ll_conn_complete", "btm_ble_conn_complete"):
        cg.add_build_flag(f"-Wl,--wrap={fn}")
        cg.add_build_flag(f"-Wl,--undefined=__wrap_{fn}")

    # The mdns component announces the compile-time node name, which every board shares: replace it at the call
    # (mdns_wrap.cpp)
    for fn in ("mdns_hostname_set", "mdns_instance_name_set"):
        cg.add_build_flag(f"-Wl,--wrap={fn}")

    # Settings store: loads NVS and configures MQTT before MQTT/BLE start (own component, priority BUS)
    store = cg.new_Pvariable(config[CONF_CONFIG_ID])
    await cg.register_component(store, {})
    mqtt_client = await cg.get_variable(config[CONF_MQTT_ID])
    cg.add(store.set_mqtt(mqtt_client))
    cg.add(store.set_topic_root(config[CONF_TOPIC_ROOT]))
    cg.add(store.set_default_gateway_id(config.get(CONF_GATEWAY_ID, CORE.name)))
    cg.add(store.set_default_frame_interval(config[CONF_FRAME_INTERVAL].total_seconds))
    for link_conf in config[CONF_LINKS]:
        cg.add(
            store.add_default_link(
                link_conf[CONF_BUS_ADDRESS], VARIANT_CODES[link_conf[CONF_VARIANT]]
            )
        )
    cg.add(var.set_config(store))
    cg.add_define("USE_JK_BLE_GATEWAY_CONFIG")

    if CONF_FACTORY_RESET_PIN in config:
        pin = await cg.gpio_pin_expression(config[CONF_FACTORY_RESET_PIN])
        cg.add(var.set_factory_reset_pin(pin))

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
    cg.add(var.set_rotation(config[CONF_MAX_ACTIVE_LINKS], config[CONF_ROTATE_INTERVAL].total_milliseconds))
    cg.add(var.set_stale_timeout(config[CONF_STALE_TIMEOUT].total_milliseconds))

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
    admin_html = _read_text(WEB_DIR / "admin.html")
    admin_js = _read_text(WEB_DIR / "admin.js")
    cg.add_global(cg.RawStatement(_c_array("JKGW_ADMIN_HTML", admin_html)))
    cg.add_global(cg.RawStatement(_c_array("JKGW_ADMIN_JS", admin_js)))
    cg.add(
        var.set_admin_assets(
            cg.RawExpression("JKGW_ADMIN_HTML"),
            cg.RawExpression("sizeof(JKGW_ADMIN_HTML) - 1"),
            cg.RawExpression("JKGW_ADMIN_JS"),
            cg.RawExpression("sizeof(JKGW_ADMIN_JS) - 1"),
        )
    )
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

    for link_conf in config[CONF_LINKS]:
        link = cg.new_Pvariable(link_conf[CONF_ID])
        client = await cg.get_variable(link_conf[ble_client.CONF_BLE_CLIENT_ID])
        cg.add(client.register_ble_node(link))
        cg.add(link.set_gateway(var))
        cg.add(link.set_bus_address(link_conf[CONF_BUS_ADDRESS]))
        cg.add(link.set_variant(VARIANTS[link_conf[CONF_VARIANT]]))
        cg.add(var.add_link(link))
