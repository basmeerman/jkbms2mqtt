#pragma once
// JK BMS BLE -> MQTT raw-frame gateway (CONTRACT_V2). ESPHome glue around gateway_core.h; runtime settings
// (setup / admin web app) in gateway_config.h + web_admin.cpp around config_core.h.

#include "esphome/core/component.h"
#include "esphome/core/hal.h"
#include "esphome/core/helpers.h"
#include "esphome/components/ble_client/ble_client.h"
#include "esphome/components/esp32_ble_tracker/esp32_ble_tracker.h"
#include "esphome/components/time/real_time_clock.h"
#include "esphome/components/web_server_base/web_server_base.h"

#include "gateway_core.h"
#include "gateway_config.h"

#include <esp_ota_ops.h>

#include <atomic>

#include <string>
#include <vector>

#ifdef USE_ESP32

namespace esphome::jk_ble_gateway {

namespace espbt = esphome::esp32_ble_tracker;

static constexpr const char *GATEWAY_FW = "jk_ble_gateway/1.2.1";

class JkBleGateway;

// HMAC-SHA256 via mbedtls (hmac_mbedtls.cpp); matches jkgw::HmacSha256Fn
void hmac_sha256(const uint8_t *key, size_t key_len, const uint8_t *msg, size_t msg_len, uint8_t out[32]);

enum class Variant : uint8_t { AUTO = 0, V24S = 1, V32S = 2 };
enum class LinkState : uint8_t { DISCONNECTED = 0, CONNECTING = 1, CONNECTED = 2 };

// Last frame of one type, plus what was last published for the on-change rule
struct FrameSlot {
  uint8_t data[jkgw::FRAME_SIZE];
  uint8_t last_published[jkgw::FRAME_SIZE];
  uint64_t t_ms;               // uptime when the last byte of `data` arrived
  uint64_t last_published_ms;  // uptime of the last publish (0 = never)
  bool valid;
  bool published_once;
  bool force_publish;
};

// Per-link buffers, allocated in PSRAM when available (ESPHome's psram: does not redirect plain new/malloc)
struct LinkStore {
  jkgw::FrameAssembler assembler;
  FrameSlot slots[3];  // index = frame type - 1 (0x01 settings, 0x02 cell info, 0x03 device info)
};

class JkBleLink : public ble_client::BLEClientNode {
 public:
  void set_gateway(JkBleGateway *gw) { gw_ = gw; }
  void set_bus_address(uint8_t address) { bus_address_ = address; }
  void set_variant(Variant v) { variant_ = v; }
  void set_mac(uint64_t mac) { mac_ = mac; }
  uint8_t bus_address() const { return bus_address_; }
  Variant variant() const { return variant_; }

  void gattc_event_handler(esp_gattc_cb_event_t event, esp_gatt_if_t gattc_if,
                           esp_ble_gattc_cb_param_t *param) override;
  void gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) override;

 protected:
  friend class JkBleGateway;

  bool configured_() const;
  bool ready_() const { return this->node_state == espbt::ClientState::ESTABLISHED && this->char_handle_ != 0; }
  bool send_raw_(const uint8_t *frame);
  void on_frame_(const uint8_t *frame);
  void reset_connection_state_();

  JkBleGateway *gw_{nullptr};
  LinkStore *store_{nullptr};
  uint8_t bus_address_{0};
  Variant variant_{Variant::AUTO};
  uint64_t mac_{0};  // from the stored settings; 0 = link disabled
  bool used_{true};  // false: more ble_clients compiled in than links configured

  uint16_t char_handle_{0};
  uint16_t notify_handle_{0};

  // Link supervision (main loop)
  espbt::ClientState last_client_state_{espbt::ClientState::INIT};
  LinkState state_{LinkState::DISCONNECTED};
  bool state_published_{false};
  uint64_t state_since_ms_{0};
  uint64_t established_ms_{0};
  uint64_t enable_at_ms_{0};  // 0 = no pending re-enable
  bool ever_connected_{false};
  // Rotation (more links configured than max_active_links): a parked link stays disconnected until its turn
  bool parked_{false};
  uint32_t parked_seq_{0};
  bool rotated_in_{false};
  bool stable_{false};
  uint32_t reconnects_{0};
  uint32_t failed_attempts_{0};
  jkgw::Backoff backoff_;
  int8_t rssi_{0};
  bool rssi_valid_{false};
  uint64_t last_rssi_req_ms_{0};
  uint64_t last_any_frame_ms_{0};
  uint64_t last_cell_info_ms_{0};
  uint64_t last_cell_kick_ms_{0};
  uint64_t last_info_request_ms_{0};

  // Command channel to the BMS: one outstanding command (read request or write) at a time. The BMS drops a command
  // that arrives while it is still processing the previous one (syssi command_queue.h:24-28).
  uint8_t pending_reads_{0};  // bit 0 = device info (0x97), bit 1 = cell info (0x96)
  bool in_flight_{false};
  bool in_flight_acked_{false};
  uint64_t in_flight_sent_ms_{0};
  uint64_t in_flight_acked_ms_{0};
  bool write_pending_{false};
  uint64_t write_received_ms_{0};
  uint8_t write_frame_[jkgw::COMMAND_FRAME_SIZE]{};
  char write_command_id_[jkgw::COMMAND_ID_MAX + 1]{};
  uint64_t verify_due_ms_{0};

  // MQTT topics
  std::string topic_frame_, topic_link_, topic_command_, topic_ack_;
};

struct ScanEntry {
  uint64_t address;
  char mac[18];
  char name[32];
  int8_t rssi;
  uint64_t last_seen_ms;
};

class JkBleGateway : public Component, public AsyncWebHandler, public espbt::ESPBTDeviceListener {
 public:
  explicit JkBleGateway(web_server_base::WebServerBase *base) : base_(base) {}

  // Configuration (generated code)
  void add_link(JkBleLink *link) { links_.push_back(link); }
  void set_time(time::RealTimeClock *t) { time_ = t; }
  void set_gateway_id(const char *id) { gateway_id_ = id; }
  void set_topic_root(const char *root) { topic_root_ = root; }
  void set_config(JkGatewayConfig *config) { config_ = config; }
  void set_factory_reset_pin(InternalGPIOPin *pin) { factory_reset_pin_ = pin; }
  void set_frame_interval(uint32_t ms) { frame_interval_ms_ = ms; }
  void set_info_interval(uint32_t ms) { info_interval_ms_ = ms; }
  void set_health_interval(uint32_t ms) { health_interval_ms_ = ms; }
  void set_reconnect(uint32_t min_ms, uint32_t max_ms) {
    reconnect_min_ms_ = min_ms;
    reconnect_max_ms_ = max_ms;
  }
  void set_stable_after(uint32_t ms) { stable_after_ms_ = ms; }
  void set_rotation(uint8_t max_active, uint32_t interval_ms) {
    max_active_ = max_active;
    rotate_interval_ms_ = interval_ms;
  }
  void set_stale_timeout(uint32_t ms) { stale_timeout_ms_ = ms; }
  void set_web_assets(const char *index_html, size_t index_len, const char *app_js, size_t app_len,
                      const char *table_js, size_t table_len) {
    index_html_ = index_html;
    index_len_ = index_len;
    app_js_ = app_js;
    app_len_ = app_len;
    table_js_ = table_js;
    table_len_ = table_len;
  }
  void set_admin_assets(const char *admin_html, size_t admin_html_len, const char *admin_js, size_t admin_js_len) {
    admin_html_ = admin_html;
    admin_html_len_ = admin_html_len;
    admin_js_ = admin_js;
    admin_js_len_ = admin_js_len;
  }

  // Component
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::AFTER_CONNECTION; }

  // AsyncWebHandler (runs in the httpd task)
  bool canHandle(AsyncWebServerRequest *request) const override;
  void handleRequest(AsyncWebServerRequest *request) override;
  void handleBody(AsyncWebServerRequest *request, uint8_t *data, size_t len, size_t index, size_t total) override;

  // ESPBTDeviceListener: collects nearby JK devices for /scan
  bool parse_device(const espbt::ESPBTDevice &device) override;

  // Called by links (main loop)
  void on_frame(JkBleLink *link, const uint8_t *frame, uint64_t t_ms);
  void on_write_acknowledged(JkBleLink *link, int status);
  Mutex &mutex() { return mutex_; }
  static uint64_t uptime_ms();

 protected:
  void supervise_link_(JkBleLink *link, uint64_t now);
  void service_tx_(JkBleLink *link, uint64_t now);
  void set_link_state_(JkBleLink *link, LinkState s, uint64_t now);
  void publish_link_(JkBleLink *link);
  void publish_frame_(JkBleLink *link, FrameSlot &slot, uint64_t now);
  void publish_health_(uint64_t now);
  void publish_ack_(JkBleLink *link, const char *command_id, bool dispatched, const char *reason);
  void handle_command_(JkBleLink *link, const std::string &payload);
  bool mqtt_connected_() const;
  bool mqtt_publish_(const std::string &topic, const char *payload, size_t len, uint8_t qos, bool retain);

  void serve_frames_(AsyncWebServerRequest *request);
  void serve_scan_(AsyncWebServerRequest *request);
  void serve_diag_(AsyncWebServerRequest *request);
  bool other_link_connecting_(const JkBleLink *self) const;

  // Setup / admin web app (web_admin.cpp; httpd task)
  void apply_settings_();
  void service_admin_(uint64_t now);
  void set_key_(const uint8_t *key);
  jkgw::cfg::Session *session_(httpd_req_t *req);
  bool host_ok_(httpd_req_t *req);
  bool post_allowed_(httpd_req_t *req, jkgw::cfg::Session **out);
  void handle_get_(AsyncWebServerRequest *request, const StringRef &url);
  void handle_post_(AsyncWebServerRequest *request, const StringRef &url);
  void serve_state_(httpd_req_t *req);
  void serve_config_(httpd_req_t *req);
  void post_setup_(httpd_req_t *req);
  void post_login_(httpd_req_t *req);
  void post_config_(httpd_req_t *req);
  void post_password_(httpd_req_t *req);
  void post_key_(httpd_req_t *req, bool generate);
  void post_factory_reset_(httpd_req_t *req);
  void ota_chunk_(httpd_req_t *req, const uint8_t *data, size_t len, size_t index, size_t total);
  void ota_finish_(httpd_req_t *req);
  void ota_abort_();
  void start_session_(httpd_req_t *req);

  web_server_base::WebServerBase *base_;
  time::RealTimeClock *time_{nullptr};
  std::vector<JkBleLink *> links_;
  uint8_t max_active_{5};
  uint32_t rotate_interval_ms_{150000};
  uint64_t next_rotate_ms_{0};
  uint32_t park_seq_{0};
  bool rotation_active_() const;
  void rotate_(uint64_t now);
  unsigned busy_clients_(const JkBleLink *self) const;
  const char *gateway_id_{""};
  char gateway_id_buf_[jkgw::cfg::GATEWAY_ID_MAX + 1]{};  // running gateway id (from the stored settings)
  const char *topic_root_{"jkbms2mqtt/ble/v2"};
  std::string topic_health_;
  JkGatewayConfig *config_{nullptr};
  InternalGPIOPin *factory_reset_pin_{nullptr};
  // Command key (copy of the stored one; replaced at runtime by a key rotation, guarded by mutex_)
  uint8_t key_[jkgw::cfg::KEY_LEN]{};
  bool key_set_{false};

  uint32_t frame_interval_ms_{5000};
  uint32_t info_interval_ms_{3600000};  // 0 = settings only on connect
  uint32_t health_interval_ms_{30000};
  uint32_t reconnect_min_ms_{5000};
  uint32_t reconnect_max_ms_{300000};
  uint32_t stable_after_ms_{60000};
  uint32_t stale_timeout_ms_{60000};

  const char *index_html_{nullptr};
  size_t index_len_{0};
  const char *app_js_{nullptr};
  size_t app_len_{0};
  const char *table_js_{nullptr};
  size_t table_len_{0};
  const char *admin_html_{nullptr};
  size_t admin_html_len_{0};
  const char *admin_js_{nullptr};
  size_t admin_js_len_{0};

  // Admin web app state (httpd task unless noted)
  jkgw::cfg::Sessions sessions_;
  jkgw::cfg::LoginLimiter limiter_;
  jkgw::cfg::Config scratch_{};      // settings being edited (kept off the 4.5 KB httpd stack)
  char *body_{nullptr};              // POST body, PSRAM
  size_t body_len_{0};
  bool body_overflow_{false};
  const AsyncWebServerRequest *body_req_{nullptr};
  char cookie_[96];                  // Set-Cookie value for the response being built
  char shown_key_[2 * jkgw::cfg::KEY_LEN + 1]{};
  // OTA upload
  esp_ota_handle_t ota_handle_{0};
  const esp_partition_t *ota_partition_{nullptr};
  const AsyncWebServerRequest *ota_req_{nullptr};
  size_t ota_written_{0};
  const char *ota_error_{nullptr};
  bool ota_authorized_{false};
  // Set by the httpd task, acted on by loop()
  std::atomic<uint32_t> reboot_at_ms_{0};
  std::atomic<bool> erase_requested_{false};
  // Factory reset by holding the BOOT button (loop)
  uint64_t reset_pressed_since_ms_{0};
  // mDNS host name = gateway id (loop)
  bool mdns_done_{false};
  uint32_t mdns_tries_{0};
  uint64_t mdns_next_ms_{0};

  char boot_id_[17]{};
  uint32_t seq_{0};
  uint64_t last_health_ms_{0};
  bool mqtt_was_connected_{false};
  uint64_t last_diag_ms_{0};
  // Buffers of the read-only JSON handlers, kept off the 4.5 KB httpd stack (one httpd task: never shared)
  struct WebScratch {
    uint8_t frame[jkgw::FRAME_SIZE];
    char hex[129];
    char line[256];
    char chunk[1024];
  };
  WebScratch *web_{nullptr};
  uint64_t last_counter_{0};

  // Counters for health
  uint32_t frames_published_{0};
  uint32_t frames_unpublished_{0};
  uint32_t commands_dispatched_{0};
  uint32_t commands_rejected_{0};

  char payload_[900];  // frame message: 600 hex chars + envelope

  // Protects frame slots, scan table and the link fields read by the web handler
  Mutex mutex_;
  static constexpr size_t SCAN_SLOTS = 16;
  ScanEntry scan_[SCAN_SLOTS]{};
};

}  // namespace esphome::jk_ble_gateway

#endif  // USE_ESP32
