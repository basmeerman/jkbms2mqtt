#pragma once
// Runtime configuration store of the JK BLE gateway: loads the owner's settings (set in the browser) from NVS before
// MQTT and the BLE links start, and points the MQTT client at the configured broker. Pure logic: config_core.h.

#include "esphome/core/component.h"
#include "esphome/core/helpers.h"
#include "esphome/components/mqtt/mqtt_client.h"

#include "config_core.h"

#ifdef USE_ESP32

namespace esphome::jk_ble_gateway {

// PBKDF2-HMAC-SHA256 and SHA-256 via mbedtls (hmac_mbedtls.cpp)
bool pbkdf2_sha256(const uint8_t *pw, size_t pw_len, const uint8_t *salt, size_t salt_len, uint32_t iterations,
                   uint8_t *out, size_t out_len);
void sha256(const uint8_t *data, size_t len, uint8_t out[32]);

class JkGatewayConfig : public Component {
 public:
  // Code generation: the YAML link list provides the default bus addresses / variants and the number of links the
  // firmware was built with (one ble_client per link).
  void set_mqtt(mqtt::MQTTClientComponent *mqtt) { mqtt_ = mqtt; }
  void set_topic_root(const char *root) { topic_root_ = root; }
  void set_default_gateway_id(const char *id) { default_gateway_id_ = id; }
  void set_default_frame_interval(uint16_t s) { default_frame_interval_s_ = s; }
  void add_default_link(uint8_t address, uint8_t variant) {
    if (default_count_ < jkgw::cfg::MAX_LINKS) {
      default_addresses_[default_count_] = address;
      default_variants_[default_count_] = variant;
      default_count_++;
    }
  }

  // Runs before MQTT (AFTER_WIFI), Ethernet and the BLE stack so the broker and links use the stored values.
  float get_setup_priority() const override { return setup_priority::BUS; }
  void setup() override;
  void dump_config() override;

  // The stored configuration. After setup only the web handler (httpd task) changes it; it is read-mostly
  // elsewhere, guarded by mutex().
  const jkgw::cfg::Config &config() const { return cfg_; }
  size_t max_links() const { return default_count_; }
  Mutex &mutex() { return mutex_; }
  // Host name announced over mDNS (cfg::mdns_name), fixed at setup()
  const char *mdns_name() const { return mdns_name_; }
  bool loaded_from_nvs() const { return loaded_from_nvs_; }

  // Encodes and commits `c` to NVS; on success it becomes config(). Returns false on an NVS error.
  bool save(const jkgw::cfg::Config &c);
  // Erases the gateway's NVS namespace (gateway settings only; nothing on the BMS). Takes effect after a reboot.
  bool erase();
  // Factory defaults for this firmware (no admin, no MQTT, no key, YAML link addresses without MACs)
  void defaults(jkgw::cfg::Config &c) const;

 protected:
  void load_();
  void apply_mqtt_();

  mqtt::MQTTClientComponent *mqtt_{nullptr};
  const char *topic_root_{"jkbms2mqtt/ble/v2"};
  const char *default_gateway_id_{jkgw::cfg::DEFAULT_GATEWAY_ID};
  uint16_t default_frame_interval_s_{5};
  uint8_t default_addresses_[jkgw::cfg::MAX_LINKS]{};
  uint8_t default_variants_[jkgw::cfg::MAX_LINKS]{};
  size_t default_count_{0};

  char mdns_name_[jkgw::cfg::MDNS_NAME_MAX + 1]{};
  jkgw::cfg::Config cfg_{};
  bool loaded_from_nvs_{false};
  const char *load_error_{nullptr};
  Mutex mutex_;
};

}  // namespace esphome::jk_ble_gateway

#endif  // USE_ESP32
