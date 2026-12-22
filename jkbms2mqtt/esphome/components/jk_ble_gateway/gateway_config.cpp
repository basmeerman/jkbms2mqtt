#include "gateway_config.h"
#include "diag.h"
#include "mdns_wrap.h"

#ifdef USE_ESP32

#include "esphome/core/application.h"
#include "esphome/core/log.h"

#include <nvs.h>

#include <memory>
#include <string>

namespace esphome::jk_ble_gateway {

static const char *const TAG = "jk_ble_gateway.config";
// Own NVS namespace, separate from ESPHome's "esphome" one: a factory reset of the gateway settings erases exactly
// this and nothing else. nvs_flash_init() already ran in app_main (esp32/preferences.cpp ESP32Preferences::open()).
static const char *const NVS_NAMESPACE = "jkgw";
static const char *const NVS_KEY = "cfg";

void JkGatewayConfig::defaults(jkgw::cfg::Config &c) const {
  jkgw::cfg::set_defaults(c, this->default_addresses_, this->default_variants_, this->default_count_);
  jkgw::cfg::copy_str(c.gateway_id, sizeof(c.gateway_id), this->default_gateway_id_);
  c.frame_interval_s = this->default_frame_interval_s_;
}

void JkGatewayConfig::load_() {
  this->defaults(this->cfg_);
  nvs_handle_t h;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READONLY, &h);
  if (err != ESP_OK) {
    // ESP_ERR_NVS_NOT_FOUND: namespace never written = first boot
    this->load_error_ = err == ESP_ERR_NVS_NOT_FOUND ? "not_set" : "nvs_open";
    return;
  }
  size_t len = 0;
  err = nvs_get_blob(h, NVS_KEY, nullptr, &len);
  if (err != ESP_OK || len == 0 || len > jkgw::cfg::RECORD_MAX) {
    nvs_close(h);
    this->load_error_ = err == ESP_ERR_NVS_NOT_FOUND ? "not_set" : "record_size";
    return;
  }
  std::unique_ptr<uint8_t[]> buf(new uint8_t[jkgw::cfg::RECORD_MAX]);
  err = nvs_get_blob(h, NVS_KEY, buf.get(), &len);
  nvs_close(h);
  if (err != ESP_OK) {
    this->load_error_ = "nvs_read";
    return;
  }
  jkgw::cfg::Config c;
  const char *reason = jkgw::cfg::decode(buf.get(), len, c, this->default_count_);
  jkgw::cfg::secure_zero(buf.get(), jkgw::cfg::RECORD_MAX);
  if (reason != nullptr) {
    // Corrupt, foreign or newer record: start in setup mode with defaults. The record stays in NVS until the owner
    // saves new settings (or a factory reset), so a downgrade does not silently destroy it.
    this->load_error_ = reason;
    return;
  }
  this->cfg_ = c;
  jkgw::cfg::secure_zero(&c, sizeof(c));
  this->loaded_from_nvs_ = true;
}

void JkGatewayConfig::apply_mqtt_() {
  if (this->mqtt_ == nullptr)
    return;
  const auto &c = this->cfg_;
  if (c.mqtt_host[0] == '\0') {
    // Not configured yet: the client stays disabled (YAML has enable_on_boot: false), nothing tries to connect
    this->mqtt_->set_enable_on_boot(false);
    return;
  }
  // MQTTClientComponent (ESPHome 2026.11.3) reads credentials_ only when it connects: the broker address in
  // start_dnslookup_() (mqtt_client.cpp:325-351) and everything else in start_connect_() (mqtt_client.cpp:415-434).
  // The first connect is started by its setup() -> enable() if enable_on_boot_ (mqtt_client.cpp:177-180, 824-831),
  // and that setup runs at priority AFTER_WIFI (mqtt_client.cpp:568), after this component (priority BUS).
  this->mqtt_->set_broker_address(c.mqtt_host);
  this->mqtt_->set_broker_port(c.mqtt_port);
  this->mqtt_->set_username(c.mqtt_user);
  this->mqtt_->set_password(c.mqtt_pass);
  this->mqtt_->set_client_id(c.gateway_id);
  const std::string base = std::string(this->topic_root_) + "/" + c.gateway_id;
  this->mqtt_->set_topic_prefix(base);
  const std::string status = base + "/status";
  this->mqtt_->set_birth_message(mqtt::MQTTMessage{status, "online", 1, true});
  this->mqtt_->set_last_will(mqtt::MQTTMessage{status, "offline", 1, true});
  this->mqtt_->set_shutdown_message(mqtt::MQTTMessage{status, "offline", 1, true});
  this->mqtt_->set_enable_on_boot(true);
}

void JkGatewayConfig::setup() {
  diag::boot();  // first component to run (priority BUS): record the previous boot before anything else
  this->load_();
  // Before the mdns component starts (AFTER_CONNECTION), so no other name is ever announced
  jkgw::cfg::mdns_name(this->cfg_, App.get_name().c_str(), this->mdns_name_, sizeof(this->mdns_name_));
  set_mdns_name(this->mdns_name_);
  this->apply_mqtt_();
}

void JkGatewayConfig::dump_config() {
  const auto &c = this->cfg_;
  // Never log secrets: only whether they are set
  ESP_LOGCONFIG(TAG,
                "JK BLE gateway config:\n"
                "  Source: %s%s%s\n"
                "  Gateway id: %s\n"
                "  Admin password: %s\n"
                "  MQTT broker: %s:%u (user %s, password %s)\n"
                "  Command key: %s\n"
                "  Links: %u of %u",
                this->loaded_from_nvs_ ? "NVS" : "defaults", this->load_error_ ? ", NVS: " : "",
                this->load_error_ ? this->load_error_ : "", c.gateway_id, c.has_admin ? "set" : "NOT SET (setup mode)",
                c.mqtt_host[0] ? c.mqtt_host : "(not configured)", c.mqtt_port, c.mqtt_user[0] ? "set" : "none",
                c.mqtt_pass[0] ? "set" : "none", c.has_key ? "set" : "NOT SET (commands refused)",
                (unsigned) c.link_count, (unsigned) this->default_count_);
}

bool JkGatewayConfig::save(const jkgw::cfg::Config &c) {
  std::unique_ptr<uint8_t[]> buf(new uint8_t[jkgw::cfg::RECORD_MAX]);
  const size_t len = jkgw::cfg::encode(c, buf.get(), jkgw::cfg::RECORD_MAX);
  if (len == 0)
    return false;
  nvs_handle_t h;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READWRITE, &h);
  if (err == ESP_OK) {
    err = nvs_set_blob(h, NVS_KEY, buf.get(), len);
    if (err == ESP_OK)
      err = nvs_commit(h);
    nvs_close(h);
  }
  jkgw::cfg::secure_zero(buf.get(), jkgw::cfg::RECORD_MAX);
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "Saving the settings failed: %s", esp_err_to_name(err));
    return false;
  }
  LockGuard guard(this->mutex_);
  this->cfg_ = c;
  return true;
}

bool JkGatewayConfig::erase() {
  nvs_handle_t h;
  esp_err_t err = nvs_open(NVS_NAMESPACE, NVS_READWRITE, &h);
  if (err == ESP_OK) {
    err = nvs_erase_all(h);
    if (err == ESP_OK)
      err = nvs_commit(h);
    nvs_close(h);
  }
  if (err != ESP_OK) {
    ESP_LOGE(TAG, "Factory reset of the gateway settings failed: %s", esp_err_to_name(err));
    return false;
  }
  ESP_LOGW(TAG, "Gateway settings erased (factory reset); setup mode after the reboot");
  return true;
}

}  // namespace esphome::jk_ble_gateway

#endif  // USE_ESP32
