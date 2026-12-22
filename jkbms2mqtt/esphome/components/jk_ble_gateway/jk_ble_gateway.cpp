#include "jk_ble_gateway.h"

#ifdef USE_ESP32

#include "web_util.h"
#include "diag.h"

#include "esphome/core/application.h"
#include "esphome/core/log.h"
#include "esphome/core/version.h"
#include "esphome/components/mqtt/mqtt_client.h"

#include <esp_gap_ble_api.h>
#include <esp_gattc_api.h>
#include <esp_heap_caps.h>
#include <esp_http_server.h>
#include <esp_random.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include <cinttypes>
#include <cstdlib>
#include <new>

namespace esphome::jk_ble_gateway {

static const char *const TAG = "jk_ble_gateway";

namespace diag {
static RTC_NOINIT_ATTR Record g_rtc;
static State g_state;
Record &rtc() { return g_rtc; }
State &state() { return g_state; }
}  // namespace diag

// Command pacing, values from syssi command_queue.h:35-39 (ACKNOWLEDGEMENT_TIMEOUT_MS, SETTLE_MS,
// VERIFICATION_DELAY_MS)
static constexpr uint32_t ACK_TIMEOUT_MS = 1000;
static constexpr uint32_t SETTLE_MS = 100;
static constexpr uint32_t VERIFY_DELAY_MS = 500;
// A signed write waits at most this long for the command channel (a read request in flight)
static constexpr uint32_t WRITE_WAIT_MS = 1500;
// Re-request cell info if the stream stopped (syssi update() re-sends 0x96 until a status frame arrives, cpp:753-766)
static constexpr uint32_t CELL_KICK_MS = 10000;
static constexpr uint32_t RSSI_INTERVAL_MS = 30000;
// Settings and device info are re-published from the cache at least this often (CONTRACT_V2 §3), without a BLE
// command: a bridge that (re)started gets the variant and the settings within a minute, and the BMS does not beep.
static constexpr uint32_t REPUBLISH_MS = 60000;
static constexpr int RSSI_REPUBLISH_DB = 5;
// Preferred connection parameters, set per link right before it may connect. Bluedroid's default is 12.5-50 ms
// (btm_ble_api.h:161-169); six links at that interval plus scanning made the S3 controller refuse the sixth
// connection on hardware. 50-100 ms carries one 300-byte frame per second easily; supervision timeout 6 s.
// Units: interval 1.25 ms, timeout 10 ms (esp_gap_ble_api.h esp_ble_gap_set_prefer_conn_params).
static constexpr uint16_t CONN_MIN_INT = 40;   // 50 ms
static constexpr uint16_t CONN_MAX_INT = 80;   // 100 ms
static constexpr uint16_t CONN_TIMEOUT = 600;  // 6 s
// While another link is still connecting, a link waiting to be enabled is postponed by this much
static constexpr uint32_t ENABLE_RETRY_MS = 1000;
static constexpr uint32_t FIRST_ENABLE_MS = 2000;
static constexpr uint32_t ENABLE_STAGGER_MS = 3000;

static constexpr uint8_t READ_DEVICE_INFO = 1 << 0;
static constexpr uint8_t READ_CELL_INFO = 1 << 1;

uint64_t JkBleGateway::uptime_ms() { return static_cast<uint64_t>(esp_timer_get_time() / 1000); }

static const char *state_str(LinkState s) {
  switch (s) {
    case LinkState::CONNECTED:
      return "connected";
    case LinkState::CONNECTING:
      return "connecting";
    default:
      return "disconnected";
  }
}

static const char *variant_str(Variant v) {
  switch (v) {
    case Variant::V24S:
      return "24S";
    case Variant::V32S:
      return "32S";
    default:
      return "auto";
  }
}

// ---------------------------------------------------------------------------------------------------------------
// Link (BLE client node)
// ---------------------------------------------------------------------------------------------------------------

bool JkBleLink::configured_() const { return this->parent_ != nullptr && this->mac_ != 0; }

void JkBleLink::reset_connection_state_() {
  this->char_handle_ = 0;
  this->notify_handle_ = 0;
  this->in_flight_ = false;
  this->in_flight_acked_ = false;
  this->pending_reads_ = 0;
  this->verify_due_ms_ = 0;
  this->rssi_valid_ = false;
  if (this->store_ != nullptr)
    this->store_->assembler.reset();
}

void JkBleLink::gattc_event_handler(esp_gattc_cb_event_t event, esp_gatt_if_t gattc_if,
                                    esp_ble_gattc_cb_param_t *param) {
  switch (event) {
    case ESP_GATTC_CONNECT_EVT:
      if (memcmp(param->connect.remote_bda, this->parent()->get_remote_bda(), 6) == 0)
        diag::event(diag::EV_CONN_INT,
                    static_cast<uint16_t>(this->bus_address_ << 12 | (param->connect.conn_params.interval & 0xFFF)));
      break;
    case ESP_GATTC_OPEN_EVT:
      diag::event(diag::EV_GATT_OPEN, static_cast<uint16_t>(this->bus_address_ << 12 | (param->open.status & 0xFFF)));
      if (param->open.status != ESP_GATT_OK) {
        // Failed attempt: hold the client until the backoff expires (supervise_link_ schedules the re-enable).
        // The flag only stops parse_device() from connecting; set_enabled(false) would also try to disconnect.
        this->parent()->enabled = false;
      }
      break;
    case ESP_GATTC_DISCONNECT_EVT:
      diag::event(diag::EV_GATT_DISC, static_cast<uint16_t>(this->bus_address_ << 12 | (param->disconnect.reason & 0xFFF)));
      [[fallthrough]];
    case ESP_GATTC_CLOSE_EVT: {
      // Same cleanup as syssi (cpp:620-640); a pending write belongs to the lost connection and is rejected.
      if (this->notify_handle_ != 0) {
        esp_ble_gattc_unregister_for_notify(this->parent()->get_gattc_if(), this->parent()->get_remote_bda(),
                                            this->notify_handle_);
      }
      this->reset_connection_state_();
      if (this->write_pending_) {
        this->write_pending_ = false;
        this->gw_->on_write_acknowledged(this, -2);
      }
      // No immediate reconnect: the backoff decides when the client may connect again (flag only, the
      // connection is already gone)
      this->parent()->enabled = false;
      break;
    }
    case ESP_GATTC_SEARCH_CMPL_EVT: {
      auto *chr = this->parent()->get_characteristic(jkgw::SERVICE_UUID, jkgw::CHARACTERISTIC_UUID);
      diag::event(diag::EV_GATT_SEARCH, static_cast<uint16_t>(this->bus_address_ << 12 | (chr != nullptr ? 1 : 0)));
      if (chr == nullptr) {
        ESP_LOGW(TAG, "[%u] No 0xFFE0/0xFFE1 characteristic, not a JK BMS?", this->bus_address_);
        this->parent()->disconnect();
        break;
      }
      this->char_handle_ = chr->handle;
      // New BLE module: write handle 0x03, notify handle 0x05 (syssi cpp:697-701)
      this->notify_handle_ = (chr->handle == 0x03) ? 0x05 : chr->handle;
      auto status = this->parent()->register_for_notify(this->notify_handle_);
      diag::event(diag::EV_NOTIFY_REG, static_cast<uint16_t>(this->bus_address_ << 12 | (status & 0xFFF)));
      if (status != ESP_OK) {
        ESP_LOGW(TAG, "[%u] register_for_notify failed: %d", this->bus_address_, status);
        this->parent()->disconnect();
      }
      break;
    }
    case ESP_GATTC_REG_FOR_NOTIFY_EVT: {
      this->node_state = espbt::ClientState::ESTABLISHED;
      // Read requests: device info first, then cell info (syssi cpp:706-717, cpp:753-766)
      this->pending_reads_ = READ_DEVICE_INFO | READ_CELL_INFO;
      break;
    }
    case ESP_GATTC_NOTIFY_EVT: {
      if (param->notify.handle != this->notify_handle_ || this->store_ == nullptr)
        break;
      const uint8_t *data = param->notify.value;
      const uint16_t len = param->notify.value_len;
      int ack = jkgw::find_acknowledgement(data, len);
      if (ack >= 0 && this->in_flight_ && !this->in_flight_acked_) {
        this->in_flight_acked_ = true;
        this->in_flight_acked_ms_ = JkBleGateway::uptime_ms();
      }
      this->store_->assembler.feed(data, len, [this](const uint8_t *frame) { this->on_frame_(frame); });
      break;
    }
    default:
      break;
  }
}

void JkBleLink::gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) {
  if (event == ESP_GAP_BLE_UPDATE_CONN_PARAMS_EVT) {
    if (memcmp(param->update_conn_params.bda, this->parent()->get_remote_bda(), 6) == 0 &&
        param->update_conn_params.status == ESP_BT_STATUS_SUCCESS)
      diag::event(diag::EV_CONN_INT,
                  static_cast<uint16_t>(this->bus_address_ << 12 | (param->update_conn_params.conn_int & 0xFFF)));
    return;
  }
  if (event != ESP_GAP_BLE_READ_RSSI_COMPLETE_EVT)
    return;
  if (memcmp(param->read_rssi_cmpl.remote_addr, this->parent()->get_remote_bda(), 6) != 0)
    return;
  if (param->read_rssi_cmpl.status == ESP_BT_STATUS_SUCCESS) {
    const int rssi = param->read_rssi_cmpl.rssi;
    // Republish the retained link message on the first reading and on a change of 5 dB or more (the link message
    // was otherwise only sent on state changes, before any RSSI reading, so it kept "rssi":null)
    if (!this->rssi_valid_ || std::abs(rssi - this->rssi_) >= RSSI_REPUBLISH_DB)
      this->state_published_ = false;
    this->rssi_ = rssi;
    this->rssi_valid_ = true;
  }
}

void JkBleLink::on_frame_(const uint8_t *frame) {
  this->gw_->on_frame(this, frame, JkBleGateway::uptime_ms());
}

bool JkBleLink::send_raw_(const uint8_t *frame) {
  // Unacknowledged write like syssi send_frame_() (cpp:843-847)
  auto status = esp_ble_gattc_write_char(this->parent()->get_gattc_if(), this->parent()->get_conn_id(),
                                         this->char_handle_, jkgw::COMMAND_FRAME_SIZE, const_cast<uint8_t *>(frame),
                                         ESP_GATT_WRITE_TYPE_NO_RSP, ESP_GATT_AUTH_REQ_NONE);
  if (status != ESP_OK) {
    ESP_LOGW(TAG, "[%u] write_char failed: %d", this->bus_address_, status);
    return false;
  }
  this->in_flight_ = true;
  this->in_flight_acked_ = false;
  this->in_flight_sent_ms_ = JkBleGateway::uptime_ms();
  return true;
}

// ---------------------------------------------------------------------------------------------------------------
// Gateway
// ---------------------------------------------------------------------------------------------------------------

void JkBleGateway::setup() {
  uint8_t rnd[8];
  esp_fill_random(rnd, sizeof(rnd));
  jkgw::to_hex(rnd, sizeof(rnd), this->boot_id_);

  // Stored settings (gateway id, links, key, frame interval); JkGatewayConfig loaded them at priority BUS
  this->apply_settings_();

  std::string base = std::string(this->topic_root_) + "/" + this->gateway_id_;
  this->topic_health_ = base + "/health";

  const uint64_t now = uptime_ms();
  size_t index = 0;
  for (auto *link : this->links_) {
    if (!link->used_) {
      // More links compiled in than configured: this one stays idle (no buffers, topics, page column)
      link->parent()->set_enabled(false);
      link->parent()->set_address(0);
      continue;
    }
    void *mem = heap_caps_calloc(1, sizeof(LinkStore), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (mem == nullptr)
      mem = heap_caps_calloc(1, sizeof(LinkStore), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (mem == nullptr) {
      ESP_LOGE(TAG, "Out of memory for link buffers");
      this->mark_failed();
      return;
    }
    link->store_ = new (mem) LinkStore();
    link->backoff_.configure(this->reconnect_min_ms_, this->reconnect_max_ms_);

    char addr[4];
    snprintf(addr, sizeof(addr), "%u", link->bus_address_);
    std::string lb = base + "/" + addr;
    link->topic_frame_ = lb + "/frame";
    link->topic_link_ = lb + "/link";
    link->topic_command_ = lb + "/command";
    link->topic_ack_ = lb + "/ack";

    // Hold every client; enable them one after another so six BMS do not all connect in the same second.
    // The YAML MAC of every ble_client is 00:00:00:00:00:00, so no client could connect before this point
    // (BLEClientBase::parse_device ignores address 0, esp32_ble_client/ble_client_base.cpp:107); the stored MAC is
    // set only now, while the client is held (BLEClientBase::set_address, ble_client_base.h:58-70).
    link->parent()->set_enabled(false);
    link->parent()->set_address(link->mac_);
    link->state_since_ms_ = now;
    if (link->configured_()) {
      if (index < this->max_active_) {
        link->enable_at_ms_ = now + FIRST_ENABLE_MS + ENABLE_STAGGER_MS * index;
      } else {
        // More BMS than the radio can hold at once: wait for a turn (rotate_)
        link->parked_ = true;
        link->parked_seq_ = ++this->park_seq_;
      }
      index++;
    }

    if (mqtt::global_mqtt_client != nullptr && link->configured_()) {
      // Commands are not retained (CONTRACT_V2 §2); QoS 1
      mqtt::global_mqtt_client->subscribe(
          link->topic_command_,
          [link](const std::string & /*topic*/, const std::string &payload) {
            link->gw_->handle_command_(link, payload);
          },
          1);
    }
  }

  this->web_ = static_cast<WebScratch *>(heap_caps_calloc(1, sizeof(WebScratch), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  if (this->web_ == nullptr)
    this->web_ = static_cast<WebScratch *>(heap_caps_calloc(1, sizeof(WebScratch), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
  if (this->web_ == nullptr) {
    ESP_LOGE(TAG, "Out of memory for web buffers");
    this->mark_failed();
    return;
  }

  this->next_rotate_ms_ = now + this->rotate_interval_ms_;
  if (this->rotation_active_())
    ESP_LOGW(TAG, "%u links configured, %u at a time: rotating one every %" PRIu32 " s", index, this->max_active_,
             this->rotate_interval_ms_ / 1000);

  // POST bodies of the admin app (max 2 KB) live in PSRAM
  this->body_ = static_cast<char *>(heap_caps_malloc(BODY_MAX + 1, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  if (this->body_ == nullptr)
    this->body_ = static_cast<char *>(heap_caps_malloc(BODY_MAX + 1, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
  if (this->factory_reset_pin_ != nullptr)
    this->factory_reset_pin_->setup();

  this->base_->init();
  this->base_->add_handler(this);
}

void JkBleGateway::dump_config() {
  ESP_LOGCONFIG(TAG,
                "JK BLE gateway:\n"
                "  Gateway id: %s\n"
                "  Links: %u\n"
                "  Frame interval: %" PRIu32 " ms, info interval: %" PRIu32 " ms\n"
                "  Reconnect backoff: %" PRIu32 "..%" PRIu32 " ms",
                this->gateway_id_, (unsigned) this->links_.size(), this->frame_interval_ms_, this->info_interval_ms_,
                this->reconnect_min_ms_, this->reconnect_max_ms_);
  for (auto *link : this->links_) {
    ESP_LOGCONFIG(TAG, "  BMS %u: ..:%02X:%02X variant %s%s", link->bus_address_, (unsigned) ((link->mac_ >> 8) & 0xFF),
                  (unsigned) (link->mac_ & 0xFF), variant_str(link->variant_),
                  link->configured_() ? "" : " (no MAC configured, disabled)");
  }
}

bool JkBleGateway::mqtt_connected_() const {
  return mqtt::global_mqtt_client != nullptr && mqtt::global_mqtt_client->is_connected();
}

bool JkBleGateway::mqtt_publish_(const std::string &topic, const char *payload, size_t len, uint8_t qos,
                                 bool retain) {
  if (!this->mqtt_connected_())
    return false;
  return mqtt::global_mqtt_client->publish(topic.c_str(), payload, len, qos, retain);
}

void JkBleGateway::loop() {
  const uint64_t now = uptime_ms();

  const bool mqtt_up = this->mqtt_connected_();
  if (mqtt_up != this->mqtt_was_connected_)
    diag::event(diag::EV_MQTT, mqtt_up ? 1 : 0);
  if (now - this->last_diag_ms_ >= 500) {
    this->last_diag_ms_ = now;
    uint32_t connected = 0;
    for (auto *link : this->links_)
      if (link->state_ == LinkState::CONNECTED)
        connected++;
    diag::sample(connected);
  }
  if (mqtt_up && !this->mqtt_was_connected_) {
    // Retained link states are (re)published after every broker connect
    for (auto *link : this->links_)
      link->state_published_ = false;
  }
  this->mqtt_was_connected_ = mqtt_up;

  for (auto *link : this->links_) {
    if (link->store_ == nullptr)
      continue;
    this->supervise_link_(link, now);
    this->service_tx_(link, now);
    if (!link->state_published_ && link->configured_())
      this->publish_link_(link);
  }

  if (this->rotation_active_() && now >= this->next_rotate_ms_)
    this->rotate_(now);

  if (now - this->last_health_ms_ >= this->health_interval_ms_) {
    this->last_health_ms_ = now;
    this->publish_health_(now);
  }

  this->service_admin_(now);
}

bool JkBleGateway::rotation_active_() const {
  unsigned configured = 0;
  for (auto *l : this->links_)
    if (l->store_ != nullptr && l->configured_())
      configured++;
  return configured > this->max_active_;
}

// Clients (other than self) that hold or are setting up a connection, including one still disconnecting
unsigned JkBleGateway::busy_clients_(const JkBleLink *self) const {
  unsigned n = 0;
  for (auto *l : this->links_) {
    if (l == self || l->store_ == nullptr || !l->configured_())
      continue;
    const espbt::ClientState cs = l->parent()->state();
    if (cs != espbt::ClientState::IDLE && cs != espbt::ClientState::INIT)
      n++;
  }
  return n;
}

// One rotation step: the link connected longest (with all three frame types read) gives its slot to the link that
// has waited longest. Disconnect first; the waiting link is only enabled once a slot is free (supervise_link_).
void JkBleGateway::rotate_(uint64_t now) {
  JkBleLink *out = nullptr;
  JkBleLink *in = nullptr;
  for (auto *l : this->links_) {
    if (l->store_ == nullptr || !l->configured_())
      continue;
    if (l->parked_) {
      if (in == nullptr || l->parked_seq_ < in->parked_seq_)
        in = l;
      continue;
    }
    bool read_all;
    {
      LockGuard guard(this->mutex_);
      read_all = l->store_->slots[0].valid && l->store_->slots[1].valid && l->store_->slots[2].valid &&
                 l->store_->slots[0].t_ms >= l->established_ms_ && l->store_->slots[1].t_ms >= l->established_ms_ &&
                 l->store_->slots[2].t_ms >= l->established_ms_;
    }
    if (l->state_ == LinkState::CONNECTED && read_all && (out == nullptr || l->established_ms_ < out->established_ms_))
      out = l;
  }
  if (in == nullptr || out == nullptr) {
    this->next_rotate_ms_ = now + 10000;  // nobody waiting, or nobody read yet: try again shortly
    return;
  }
  diag::event(diag::EV_ROTATE, static_cast<uint16_t>(out->bus_address_ << 4 | in->bus_address_));
  ESP_LOGI(TAG, "rotate: BMS %u leaves, BMS %u gets the slot", out->bus_address_, in->bus_address_);
  out->parked_ = true;
  out->parked_seq_ = ++this->park_seq_;
  out->stable_ = true;  // a planned disconnect is not a failure
  in->parked_ = false;
  in->rotated_in_ = true;
  in->backoff_.reset();
  in->failed_attempts_ = 0;
  in->enable_at_ms_ = now + FIRST_ENABLE_MS;
  this->next_rotate_ms_ = now + this->rotate_interval_ms_;
}

bool JkBleGateway::other_link_connecting_(const JkBleLink *self) const {
  for (auto *other : this->links_) {
    if (other == self || other->store_ == nullptr || !other->configured_())
      continue;
    const espbt::ClientState cs = other->parent()->state();
    if (cs == espbt::ClientState::DISCOVERED || cs == espbt::ClientState::CONNECTING ||
        cs == espbt::ClientState::CONNECTED || (cs == espbt::ClientState::ESTABLISHED && !other->ready_()))
      return true;
  }
  return false;
}

void JkBleGateway::set_link_state_(JkBleLink *link, LinkState s, uint64_t now) {
  if (link->state_ == s)
    return;
  {
    LockGuard guard(this->mutex_);
    link->state_ = s;
    link->state_since_ms_ = now;
  }
  diag::event(diag::EV_LINK_STATE, static_cast<uint16_t>(link->bus_address_ << 4 |
                                                         (s == LinkState::CONNECTED ? 2 : s == LinkState::CONNECTING ? 1 : 0)));
  link->state_published_ = false;
}

void JkBleGateway::supervise_link_(JkBleLink *link, uint64_t now) {
  if (!link->configured_())
    return;
  auto *client = link->parent();
  const espbt::ClientState cs = client->state();

  if (link->parked_) {
    // Waiting for a turn: hold the client (set_enabled(false) also disconnects a link that was just rotated out)
    if (client->enabled)
      client->set_enabled(false);
    link->enable_at_ms_ = 0;
    link->last_client_state_ = cs;
    this->set_link_state_(link, cs == espbt::ClientState::IDLE ? LinkState::DISCONNECTED : LinkState::CONNECTING,
                          now);
    return;
  }

  // Map the client state to the contract's link state
  LinkState s;
  if (cs == espbt::ClientState::ESTABLISHED && link->ready_())
    s = LinkState::CONNECTED;
  else if (cs == espbt::ClientState::DISCOVERED || cs == espbt::ClientState::CONNECTING ||
           cs == espbt::ClientState::CONNECTED || cs == espbt::ClientState::ESTABLISHED)
    s = LinkState::CONNECTING;
  else
    s = LinkState::DISCONNECTED;

  if (s == LinkState::CONNECTED && link->state_ != LinkState::CONNECTED) {
    link->established_ms_ = now;
    link->stable_ = false;
    link->last_any_frame_ms_ = now;
    link->last_cell_info_ms_ = 0;
    link->last_cell_kick_ms_ = now;
    link->last_info_request_ms_ = now;
    link->last_rssi_req_ms_ = 0;
    if (link->ever_connected_ && !link->rotated_in_)
      link->reconnects_++;
    link->rotated_in_ = false;
    link->ever_connected_ = true;
  }
  this->set_link_state_(link, s, now);

  // An attempt or a connection ended: hold the client and schedule the next attempt with backoff
  const bool ended = (cs == espbt::ClientState::IDLE && link->last_client_state_ != espbt::ClientState::IDLE &&
                      link->last_client_state_ != espbt::ClientState::INIT);
  link->last_client_state_ = cs;
  if (ended || (!client->enabled && link->enable_at_ms_ == 0 && cs == espbt::ClientState::IDLE)) {
    if (client->enabled)
      client->set_enabled(false);
    if (link->enable_at_ms_ == 0) {
      if (!link->stable_)
        link->failed_attempts_++;
      link->stable_ = false;
      const uint32_t delay = link->backoff_.next_delay(esp_random());
      link->enable_at_ms_ = now + delay;
      ESP_LOGW(TAG, "[%u] link down, next attempt in %" PRIu32 " s (failures in a row: %" PRIu32 ")",
               link->bus_address_, delay / 1000, link->backoff_.failures());
    }
  }
  if (link->enable_at_ms_ != 0 && now >= link->enable_at_ms_ && cs == espbt::ClientState::IDLE) {
    // One connection attempt at a time: wait while another link is still being set up
    if (this->other_link_connecting_(link) || this->busy_clients_(link) >= this->max_active_) {
      link->enable_at_ms_ = now + ENABLE_RETRY_MS;
      diag::event(diag::EV_ENABLE_WAIT, link->bus_address_);
      return;
    }
    link->enable_at_ms_ = 0;
    // BLEClientBase::disconnect() clears the address of a client that was only DISCOVERED
    // (ble_client_base.cpp:215-217); put the stored MAC back before the client may connect again
    if (client->get_address() != link->mac_)
      client->set_address(link->mac_);
    esp_err_t perr = esp_ble_gap_set_prefer_conn_params(client->get_remote_bda(), CONN_MIN_INT, CONN_MAX_INT, 0,
                                                        CONN_TIMEOUT);
    if (perr != ESP_OK)
      ESP_LOGW(TAG, "[%u] set_prefer_conn_params failed: %d", link->bus_address_, perr);
    diag::event(diag::EV_LINK_ENABLE, link->bus_address_);
    client->set_enabled(true);
  }

  if (s != LinkState::CONNECTED)
    return;

  // Stable link: forget the failure history
  if (!link->stable_ && now - link->established_ms_ >= this->stable_after_ms_ && link->last_cell_info_ms_ != 0) {
    link->stable_ = true;
    link->backoff_.reset();
  }

  // Stale link: connected but silent -> drop it (counts as a failure, reconnect with backoff)
  if (now - link->last_any_frame_ms_ >= this->stale_timeout_ms_) {
    ESP_LOGW(TAG, "[%u] no frame for %" PRIu32 " s, disconnecting", link->bus_address_,
             (uint32_t) ((now - link->last_any_frame_ms_) / 1000));
    link->stable_ = false;
    client->disconnect();
    return;
  }

  // Cell-info stream missing: ask again (rate-limited)
  if ((link->last_cell_info_ms_ == 0 || now - link->last_cell_info_ms_ >= CELL_KICK_MS) &&
      now - link->last_cell_kick_ms_ >= CELL_KICK_MS) {
    link->last_cell_kick_ms_ = now;
    link->pending_reads_ |= READ_CELL_INFO;
  }

  // Periodic settings refresh: 0x96 yields a fresh settings frame. The BMS acknowledges every received
  // command with a buzzer beep (syssi/esphome-jk-bms discussions #119 and #440, issue #664), so the gateway
  // asks as little as it can: the cell-info stream needs no request once it runs, device info (0x97) is
  // static and asked only on connect, and info_interval 0 turns the periodic refresh off.
  if (this->info_interval_ms_ != 0 && now - link->last_info_request_ms_ >= this->info_interval_ms_) {
    link->last_info_request_ms_ = now;
    link->pending_reads_ |= READ_CELL_INFO;
  }

  // Cached settings (slot 0) and device info (slot 2): re-publish unchanged, with the time they were received
  for (size_t i : {static_cast<size_t>(0), static_cast<size_t>(2)}) {
    FrameSlot &slot = link->store_->slots[i];
    if (this->mqtt_connected_() && slot.valid && slot.published_once && now - slot.last_published_ms >= REPUBLISH_MS)
      this->publish_frame_(link, slot, now);
  }

  if (link->last_rssi_req_ms_ == 0 || now - link->last_rssi_req_ms_ >= RSSI_INTERVAL_MS) {
    link->last_rssi_req_ms_ = now;
    esp_ble_gap_read_rssi(client->get_remote_bda());
  }
}

void JkBleGateway::service_tx_(JkBleLink *link, uint64_t now) {
  // A held write that could not get the channel in time is refused, never queued indefinitely
  if (link->write_pending_ && now - link->write_received_ms_ >= WRITE_WAIT_MS) {
    link->write_pending_ = false;
    this->publish_ack_(link, link->write_command_id_, false, "link_busy");
  }
  if (!link->ready_())
    return;

  if (link->in_flight_) {
    const bool settled = link->in_flight_acked_ && now - link->in_flight_acked_ms_ >= SETTLE_MS;
    const bool timed_out = now - link->in_flight_sent_ms_ >= ACK_TIMEOUT_MS;
    if (!settled && !timed_out)
      return;
    link->in_flight_ = false;
  }

  if (link->verify_due_ms_ != 0 && now >= link->verify_due_ms_) {
    link->verify_due_ms_ = 0;
    link->pending_reads_ |= READ_CELL_INFO | READ_DEVICE_INFO;
  }

  if (link->write_pending_) {
    link->write_pending_ = false;
    if (link->send_raw_(link->write_frame_)) {
      this->commands_dispatched_++;
      this->publish_ack_(link, link->write_command_id_, true, "");
      // Read back so the bridge sees the result promptly (read-after-write is the bridge's job, CONTRACT_V2 §4)
      link->verify_due_ms_ = now + VERIFY_DELAY_MS;
      LockGuard guard(this->mutex_);
      link->store_->slots[0].force_publish = true;
      link->store_->slots[2].force_publish = true;
    } else {
      this->commands_rejected_++;
      this->publish_ack_(link, link->write_command_id_, false, "ble_write_failed");
    }
    memset(link->write_frame_, 0, sizeof(link->write_frame_));
    return;
  }

  uint8_t request[jkgw::COMMAND_FRAME_SIZE];
  if (link->pending_reads_ & READ_DEVICE_INFO) {
    jkgw::build_request(jkgw::COMMAND_DEVICE_INFO, request);
    link->pending_reads_ &= ~READ_DEVICE_INFO;
    link->send_raw_(request);
  } else if (link->pending_reads_ & READ_CELL_INFO) {
    jkgw::build_request(jkgw::COMMAND_CELL_INFO, request);
    link->pending_reads_ &= ~READ_CELL_INFO;
    link->send_raw_(request);
  }
}

void JkBleGateway::on_frame(JkBleLink *link, const uint8_t *frame, uint64_t t_ms) {
  const uint8_t type = frame[4];
  if (type < jkgw::FRAME_TYPE_SETTINGS || type > jkgw::FRAME_TYPE_DEVICE_INFO)
    return;  // e.g. logbook 0x05: not requested, not part of the contract
  link->last_any_frame_ms_ = t_ms;
  if (type == jkgw::FRAME_TYPE_CELL_INFO)
    link->last_cell_info_ms_ = t_ms;

  FrameSlot &slot = link->store_->slots[type - 1];
  if (!slot.published_once)
    diag::event(diag::EV_FRAME, static_cast<uint16_t>(link->bus_address_ << 4 | type));
  {
    LockGuard guard(this->mutex_);
    memcpy(slot.data, frame, jkgw::FRAME_SIZE);
    // Passwords are zeroed before the frame is stored, published or served
    jkgw::redact_secrets(slot.data);
    slot.t_ms = t_ms;
    slot.valid = true;
  }

  // Rate limits (CONTRACT_V2 §3)
  bool publish;
  if (type == jkgw::FRAME_TYPE_CELL_INFO) {
    publish = !slot.published_once || t_ms - slot.last_published_ms >= this->frame_interval_ms_;
  } else {
    // Settings/device info: on change, forced after a write, and at least every REPUBLISH_MS (also from the cache,
    // see supervise_link_)
    publish = !slot.published_once || slot.force_publish || jkgw::frames_differ(slot.data, slot.last_published) ||
              t_ms - slot.last_published_ms >= REPUBLISH_MS;
  }
  if (publish)
    this->publish_frame_(link, slot, t_ms);
}

void JkBleGateway::publish_frame_(JkBleLink *link, FrameSlot &slot, uint64_t now) {
  if (!this->mqtt_connected_()) {
    this->frames_unpublished_++;
    return;
  }
  int n = snprintf(this->payload_, sizeof(this->payload_),
                   "{\"v\":2,\"boot_id\":\"%s\",\"seq\":%" PRIu32 ",\"t_ms\":%" PRIu64
                   ",\"type\":%u,\"len\":%u,\"hex\":\"",
                   this->boot_id_, this->seq_ + 1, slot.t_ms, slot.data[4], (unsigned) jkgw::FRAME_SIZE);
  if (n <= 0 || (size_t) n + jkgw::FRAME_SIZE * 2 + 3 > sizeof(this->payload_))
    return;
  jkgw::to_hex(slot.data, jkgw::FRAME_SIZE, this->payload_ + n);
  n += jkgw::FRAME_SIZE * 2;
  this->payload_[n++] = '"';
  this->payload_[n++] = '}';
  this->payload_[n] = '\0';
  if (!this->mqtt_publish_(link->topic_frame_, this->payload_, n, 0, false)) {
    diag::event(diag::EV_PUBLISH_FAIL, link->bus_address_);
    this->frames_unpublished_++;
    return;
  }
  this->seq_++;
  this->frames_published_++;
  memcpy(slot.last_published, slot.data, jkgw::FRAME_SIZE);
  slot.last_published_ms = now;
  slot.published_once = true;
  slot.force_publish = false;
}

void JkBleGateway::publish_link_(JkBleLink *link) {
  if (!this->mqtt_connected_())
    return;
  const uint8_t *bda = link->parent()->get_remote_bda();
  char rssi[8];
  if (link->rssi_valid_ && link->state_ == LinkState::CONNECTED)
    snprintf(rssi, sizeof(rssi), "%d", link->rssi_);
  else
    snprintf(rssi, sizeof(rssi), "null");
  char buf[200];
  int n = snprintf(buf, sizeof(buf),
                   "{\"state\":\"%s\",\"rssi\":%s,\"mac_suffix\":\"%02X:%02X\",\"since_ms\":%" PRIu64
                   ",\"reconnects\":%" PRIu32 "}",
                   state_str(link->state_), rssi, bda[4], bda[5], link->state_since_ms_, link->reconnects_);
  if (n > 0 && this->mqtt_publish_(link->topic_link_, buf, n, 1, true))
    link->state_published_ = true;
}

void JkBleGateway::publish_health_(uint64_t now) {
  if (!this->mqtt_connected_())
    return;
  unsigned configured = 0, connected = 0;
  uint32_t crc_errors = 0;
  for (auto *link : this->links_) {
    if (!link->configured_())
      continue;
    configured++;
    if (link->state_ == LinkState::CONNECTED)
      connected++;
    if (link->store_ != nullptr)
      crc_errors += link->store_->assembler.stats().crc_errors;
  }
  const bool time_valid = this->time_ != nullptr && this->time_->now().is_valid();
  char buf[512];
  int n = snprintf(
      buf, sizeof(buf),
      "{\"boot_id\":\"%s\",\"uptime_ms\":%" PRIu64 ",\"heap_internal_free\":%u,\"heap_internal_min\":%u,"
      "\"heap_internal_block\":%u,\"psram_free\":%u,\"links\":%u,\"fw\":\"%s esphome/%s\","
      "\"links_connected\":%u,\"time_valid\":%s,\"crc_errors\":%" PRIu32 ",\"frames_published\":%" PRIu32
      ",\"frames_unpublished\":%" PRIu32 ",\"commands_dispatched\":%" PRIu32 ",\"commands_rejected\":%" PRIu32 "}",
      this->boot_id_, now, (unsigned) heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
      (unsigned) heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL),
      (unsigned) heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL),
      (unsigned) heap_caps_get_free_size(MALLOC_CAP_SPIRAM), configured, GATEWAY_FW, ESPHOME_VERSION, connected,
      time_valid ? "true" : "false", crc_errors, this->frames_published_, this->frames_unpublished_,
      this->commands_dispatched_, this->commands_rejected_);
  if (n > 0 && (size_t) n < sizeof(buf))
    this->mqtt_publish_(this->topic_health_, buf, n, 0, false);
}

void JkBleGateway::publish_ack_(JkBleLink *link, const char *command_id, bool dispatched, const char *reason) {
  char buf[200];
  int n = snprintf(buf, sizeof(buf), "{\"command_id\":\"%s\",\"status\":\"%s\",\"reason\":\"%s\"}", command_id,
                   dispatched ? "dispatched" : "rejected", reason);
  if (!dispatched)
    ESP_LOGW(TAG, "[%u] command rejected: %s", link->bus_address_, reason);
  if (n > 0 && (size_t) n < sizeof(buf))
    this->mqtt_publish_(link->topic_ack_, buf, n, 1, false);
}

void JkBleGateway::on_write_acknowledged(JkBleLink *link, int status) {
  if (status == -2) {
    this->commands_rejected_++;
    this->publish_ack_(link, link->write_command_id_, false, "link_lost");
  }
}

void JkBleGateway::handle_command_(JkBleLink *link, const std::string &payload) {
  jkgw::CommandMessage msg;
  const char *reason = jkgw::parse_command(payload.data(), payload.size(), msg);
  if (reason == nullptr) {
    uint8_t key[jkgw::cfg::KEY_LEN];
    bool key_set;
    {
      LockGuard guard(this->mutex_);
      memcpy(key, this->key_, sizeof(key));
      key_set = this->key_set_;
    }
    jkgw::VerifyContext ctx;
    // No key configured yet: verify_command refuses everything with "no_key"
    ctx.key = key_set ? key : nullptr;
    ctx.key_len = key_set ? sizeof(key) : 0;
    ctx.hmac = hmac_sha256;
    ctx.topic_address = link->bus_address_;
    ctx.link_configured = link->configured_();
    ctx.link_connected = link->state_ == LinkState::CONNECTED;
    ctx.last_counter = this->last_counter_;
    if (this->time_ != nullptr) {
      ESPTime t = this->time_->now();
      if (t.is_valid()) {
        ctx.now_unix = static_cast<int64_t>(t.timestamp);
        ctx.boot_unix = ctx.now_unix - static_cast<int64_t>(uptime_ms() / 1000);
      }
    }
    reason = jkgw::verify_command(msg, ctx);
    jkgw::cfg::secure_zero(key, sizeof(key));
  }
  if (reason == nullptr && (link->write_pending_ || (link->in_flight_ && link->verify_due_ms_ != 0)))
    reason = "write_in_progress";
  if (reason != nullptr) {
    this->commands_rejected_++;
    this->publish_ack_(link, msg.has_command_id ? msg.command_id : "", false, reason);
    return;
  }
  // Accepted: the counter advances before dispatch, so a replay is refused even if the BLE write fails
  this->last_counter_ = msg.counter;
  memcpy(link->write_frame_, msg.frame, jkgw::COMMAND_FRAME_SIZE);
  strncpy(link->write_command_id_, msg.command_id, sizeof(link->write_command_id_) - 1);
  link->write_command_id_[sizeof(link->write_command_id_) - 1] = '\0';
  link->write_pending_ = true;
  link->write_received_ms_ = uptime_ms();
  this->service_tx_(link, link->write_received_ms_);
}

// ---------------------------------------------------------------------------------------------------------------
// Scanner (for /scan)
// ---------------------------------------------------------------------------------------------------------------

bool JkBleGateway::parse_device(const espbt::ESPBTDevice &device) {
  // JK BMS advertise service 0xFFE0 and/or manufacturer id 0x0B65 (syssi esp32-ble-scanner.yaml:40-50)
  static const auto JK_SERVICE = espbt::ESPBTUUID::from_uint16(jkgw::SERVICE_UUID);
  static const auto JK_COMPANY = espbt::ESPBTUUID::from_uint16(0x0B65);
  bool jk = false;
  for (const auto &u : device.get_service_uuids()) {
    if (u == JK_SERVICE) {
      jk = true;
      break;
    }
  }
  if (!jk) {
    for (const auto &md : device.get_manufacturer_datas()) {
      if (md.uuid == JK_COMPANY) {
        jk = true;
        break;
      }
    }
  }
  if (!jk)
    return false;

  const uint64_t now = uptime_ms();
  const uint64_t addr = device.address_uint64();
  LockGuard guard(this->mutex_);
  ScanEntry *slot = nullptr;
  ScanEntry *oldest = &this->scan_[0];
  for (auto &e : this->scan_) {
    if (e.address == addr) {
      slot = &e;
      break;
    }
    if (e.last_seen_ms < oldest->last_seen_ms)
      oldest = &e;
  }
  if (slot == nullptr) {
    slot = oldest;
    memset(slot, 0, sizeof(*slot));
    slot->address = addr;
    device.address_str_to(slot->mac);
  }
  auto name = device.get_name();
  if (name.size() > 0) {
    size_t n = std::min(name.size(), sizeof(slot->name) - 1);
    memcpy(slot->name, name.c_str(), n);
    slot->name[n] = '\0';
  }
  slot->rssi = static_cast<int8_t>(device.get_rssi());
  slot->last_seen_ms = now;
  return false;  // never claims the device: ble_client decides on connections
}

// ---------------------------------------------------------------------------------------------------------------
// Web (read-only; runs in the httpd task)
// ---------------------------------------------------------------------------------------------------------------

void JkBleGateway::serve_frames_(AsyncWebServerRequest *request) {
  diag::event(diag::EV_HTTP_BEGIN, 1);
  httpd_req_t *req = *request;
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  WebScratch &w = *this->web_;
  Chunker c(req, w.chunk, sizeof(w.chunk));
  char *line = w.line;
  const size_t line_size = sizeof(w.line);
  const uint64_t now = uptime_ms();
  snprintf(line, line_size, "{\"gateway_id\":\"%s\",\"uptime_ms\":%" PRIu64 ",\"links\":[", this->gateway_id_,
           now);
  c.put(line);
  bool first = true;
  uint8_t *frame = w.frame;
  char *hex = w.hex;
  for (auto *link : this->links_) {
    if (link->store_ == nullptr)
      continue;
    const uint8_t *bda = link->parent()->get_remote_bda();
    LinkState st;
    uint32_t reconnects;
    int rssi;
    bool rssi_ok;
    {
      LockGuard guard(this->mutex_);
      st = link->state_;
      reconnects = link->reconnects_;
      rssi = link->rssi_;
      rssi_ok = link->rssi_valid_;
    }
    snprintf(line, line_size,
             "%s{\"address\":%u,\"mac_suffix\":\"%02X:%02X\",\"configured\":%s,\"state\":\"%s\",\"rssi\":",
             first ? "" : ",", link->bus_address_, bda[4], bda[5], link->configured_() ? "true" : "false",
             state_str(st));
    c.put(line);
    if (rssi_ok && st == LinkState::CONNECTED) {
      snprintf(line, line_size, "%d", rssi);
      c.put(line);
    } else {
      c.put("null");
    }
    snprintf(line, line_size, ",\"reconnects\":%" PRIu32 ",\"variant\":\"%s\",\"frames\":{", reconnects,
             variant_str(link->variant_));
    c.put(line);
    first = false;
    bool first_frame = true;
    for (int i = 0; i < 3; i++) {
      bool valid;
      uint64_t t_ms;
      {
        LockGuard guard(this->mutex_);
        FrameSlot &slot = link->store_->slots[i];
        valid = slot.valid;
        t_ms = slot.t_ms;
        if (valid)
          memcpy(frame, slot.data, jkgw::FRAME_SIZE);  // already redacted
      }
      if (!valid)
        continue;
      snprintf(line, line_size, "%s\"%d\":{\"age_ms\":%" PRIu64 ",\"hex\":\"", first_frame ? "" : ",", i + 1,
               jkgw::age_ms(now, t_ms));
      c.put(line);
      first_frame = false;
      for (size_t off = 0; off < jkgw::FRAME_SIZE; off += 64) {
        size_t n = std::min<size_t>(64, jkgw::FRAME_SIZE - off);
        jkgw::to_hex(frame + off, n, hex);
        c.put(hex, n * 2);
      }
      c.put("\"}");
    }
    c.put("}}");
  }
  c.put("]}");
  c.end();
  diag::event(diag::EV_HTTP_END, static_cast<uint16_t>(uxTaskGetStackHighWaterMark(nullptr)));
}

void JkBleGateway::serve_diag_(AsyncWebServerRequest *request) {
  diag::event(diag::EV_HTTP_BEGIN, 3);
  httpd_req_t *req = *request;
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  WebScratch &w = *this->web_;
  Chunker c(req, w.chunk, sizeof(w.chunk));
  char *line = w.line;
  const size_t line_size = sizeof(w.line);
  const diag::State &st = diag::state();
  const diag::Record &cur = diag::rtc();
  snprintf(line, line_size,
           "{\"fw\":\"%s\",\"boot_count\":%" PRIu32 ",\"reset_reason\":\"%s\",\"uptime_ms\":%" PRIu32
           ",\"mqtt\":%s,",
           GATEWAY_FW, cur.boot_count, diag::reset_reason_str(st.reset_reason), diag::now_ms(),
           this->mqtt_connected_() ? "true" : "false");
  c.put(line);
  snprintf(line, line_size,
           "\"heap_internal_free\":%u,\"heap_internal_block\":%u,\"psram_free\":%u,",
           (unsigned) heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
           (unsigned) heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL),
           (unsigned) heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
  c.put(line);
  const diag::Record *recs[2] = {&cur, st.prev_valid ? &st.prev : nullptr};
  const char *names[2] = {"current", "previous"};
  for (int k = 0; k < 2; k++) {
    snprintf(line, line_size, "%s\"%s\":", k ? "," : "", names[k]);
    c.put(line);
    const diag::Record *r = recs[k];
    if (r == nullptr) {
      c.put("null");
      continue;
    }
    snprintf(line, line_size,
             "{\"uptime_ms\":%" PRIu32 ",\"heap_min\":%" PRIu32 ",\"block_min\":%" PRIu32 ",\"psram_min\":%" PRIu32
             ",\"links_connected\":%" PRIu32 ",\"events\":[",
             r->uptime_ms, r->heap_min, r->block_min, r->psram_min, r->links_connected);
    c.put(line);
    const uint32_t head = r->head;
    const uint32_t n = head < diag::RING ? head : diag::RING;
    for (uint32_t i = 0; i < n; i++) {
      const diag::Entry &e = r->ring[(head - n + i) % diag::RING];
      snprintf(line, line_size, "%s[%" PRIu32 ",%u,%u]", i ? "," : "", e.t_ms, e.code, e.arg);
      c.put(line);
    }
    c.put("]}");
  }
  c.put("}");
  c.end();
  diag::event(diag::EV_HTTP_END, static_cast<uint16_t>(uxTaskGetStackHighWaterMark(nullptr)));
}

void JkBleGateway::serve_scan_(AsyncWebServerRequest *request) {
  httpd_req_t *req = *request;
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  WebScratch &w = *this->web_;
  Chunker c(req, w.chunk, sizeof(w.chunk));
  const uint64_t now = uptime_ms();
  c.put("{\"devices\":[");
  bool first = true;
  char *line = w.line;
  const size_t line_size = sizeof(w.line);
  for (size_t i = 0; i < SCAN_SLOTS; i++) {
    ScanEntry e;
    {
      LockGuard guard(this->mutex_);
      e = this->scan_[i];
    }
    if (e.address == 0)
      continue;
    // Escape-free name: keep printable ASCII except quotes and backslashes
    for (char &ch : e.name) {
      if (ch == '\0')
        break;
      if (ch < 0x20 || ch > 0x7E || ch == '"' || ch == '\\')
        ch = '?';
    }
    int configured = -1;
    for (auto *link : this->links_) {
      if (link->configured_() && link->parent()->get_address() == e.address)
        configured = link->bus_address_;
    }
    snprintf(line, line_size,
             "%s{\"name\":\"%s\",\"mac\":\"%s\",\"rssi\":%d,\"age_ms\":%" PRIu64 ",\"configured_address\":%d}",
             first ? "" : ",", e.name, e.mac, e.rssi, jkgw::age_ms(now, e.last_seen_ms), configured);
    c.put(line);
    first = false;
  }
  c.put("]}");
  c.end();
}

}  // namespace esphome::jk_ble_gateway

#endif  // USE_ESP32
