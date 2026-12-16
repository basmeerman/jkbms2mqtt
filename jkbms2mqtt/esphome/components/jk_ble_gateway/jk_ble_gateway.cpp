#include "jk_ble_gateway.h"

#ifdef USE_ESP32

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

#include <cinttypes>
#include <new>

namespace esphome::jk_ble_gateway {

static const char *const TAG = "jk_ble_gateway";
static constexpr const char *GATEWAY_FW = "jk_ble_gateway/1.0.0";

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

bool JkBleLink::configured_() const { return this->parent_ != nullptr && this->parent_->get_address() != 0; }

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
    case ESP_GATTC_OPEN_EVT:
      if (param->open.status != ESP_GATT_OK) {
        // Failed attempt: hold the client until the backoff expires (supervise_link_ schedules the re-enable).
        // The flag only stops parse_device() from connecting; set_enabled(false) would also try to disconnect.
        this->parent()->enabled = false;
      }
      break;
    case ESP_GATTC_DISCONNECT_EVT:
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
      if (chr == nullptr) {
        ESP_LOGW(TAG, "[%u] No 0xFFE0/0xFFE1 characteristic, not a JK BMS?", this->bus_address_);
        this->parent()->disconnect();
        break;
      }
      this->char_handle_ = chr->handle;
      // New BLE module: write handle 0x03, notify handle 0x05 (syssi cpp:697-701)
      this->notify_handle_ = (chr->handle == 0x03) ? 0x05 : chr->handle;
      auto status = this->parent()->register_for_notify(this->notify_handle_);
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
  if (event != ESP_GAP_BLE_READ_RSSI_COMPLETE_EVT)
    return;
  if (memcmp(param->read_rssi_cmpl.remote_addr, this->parent()->get_remote_bda(), 6) != 0)
    return;
  if (param->read_rssi_cmpl.status == ESP_BT_STATUS_SUCCESS) {
    this->rssi_ = param->read_rssi_cmpl.rssi;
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

  std::string base = std::string(this->topic_root_) + "/" + this->gateway_id_;
  this->topic_health_ = base + "/health";

  const uint64_t now = uptime_ms();
  size_t index = 0;
  for (auto *link : this->links_) {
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

    // Hold every client; enable them one after another so six BMS do not all connect in the same second
    link->parent()->set_enabled(false);
    link->state_since_ms_ = now;
    if (link->configured_())
      link->enable_at_ms_ = now + FIRST_ENABLE_MS + ENABLE_STAGGER_MS * index++;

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
    const uint8_t *bda = link->parent()->get_remote_bda();
    ESP_LOGCONFIG(TAG, "  BMS %u: ..:%02X:%02X variant %s%s", link->bus_address_, bda[4], bda[5],
                  variant_str(link->variant_), link->configured_() ? "" : " (no MAC configured, disabled)");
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

  if (now - this->last_health_ms_ >= this->health_interval_ms_) {
    this->last_health_ms_ = now;
    this->publish_health_(now);
  }
}

void JkBleGateway::set_link_state_(JkBleLink *link, LinkState s, uint64_t now) {
  if (link->state_ == s)
    return;
  {
    LockGuard guard(this->mutex_);
    link->state_ = s;
    link->state_since_ms_ = now;
  }
  link->state_published_ = false;
}

void JkBleGateway::supervise_link_(JkBleLink *link, uint64_t now) {
  if (!link->configured_())
    return;
  auto *client = link->parent();
  const espbt::ClientState cs = client->state();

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
    if (link->ever_connected_)
      link->reconnects_++;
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
    link->enable_at_ms_ = 0;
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

  // Periodic refresh: 0x96 yields a fresh settings frame, 0x97 a fresh device-info frame
  if (now - link->last_info_request_ms_ >= this->info_interval_ms_) {
    link->last_info_request_ms_ = now;
    link->pending_reads_ |= READ_DEVICE_INFO | READ_CELL_INFO;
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
    // Settings/device info: on change, forced after a write, and at least every info interval (the refresh
    // requests are sent every info interval; a 5 s margin absorbs the request/response latency)
    const uint32_t refresh = this->info_interval_ms_ > 10000 ? this->info_interval_ms_ - 5000 : this->info_interval_ms_;
    publish = !slot.published_once || slot.force_publish || jkgw::frames_differ(slot.data, slot.last_published) ||
              t_ms - slot.last_published_ms >= refresh;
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
    jkgw::VerifyContext ctx;
    ctx.key = this->key_;
    ctx.key_len = this->key_len_;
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

namespace {
// Streams a response in small chunks so no response is ever buffered whole in RAM (AsyncResponseStream would)
class Chunker {
 public:
  explicit Chunker(httpd_req_t *req) : req_(req) {}
  void put(const char *s, size_t n) {
    while (n) {
      size_t k = std::min(n, sizeof(buf_) - len_);
      memcpy(buf_ + len_, s, k);
      len_ += k;
      s += k;
      n -= k;
      if (len_ == sizeof(buf_))
        flush();
    }
  }
  void put(const char *s) { put(s, strlen(s)); }
  void flush() {
    if (len_ && ok_)
      ok_ = httpd_resp_send_chunk(req_, buf_, len_) == ESP_OK;
    len_ = 0;
  }
  void end() {
    flush();
    if (ok_)
      httpd_resp_send_chunk(req_, nullptr, 0);
  }

 private:
  httpd_req_t *req_;
  char buf_[512];
  size_t len_{0};
  bool ok_{true};
};

void send_static(httpd_req_t *req, const char *type, const char *body, size_t len) {
  httpd_resp_set_type(req, type);
  httpd_resp_set_hdr(req, "Cache-Control", "no-cache");
  httpd_resp_send(req, body, len);
}
}  // namespace

bool JkBleGateway::canHandle(AsyncWebServerRequest *request) const {
  if (request->method() != HTTP_GET)
    return false;  // no POST/PUT anywhere (CONTRACT_V2 §5)
  char url_buf[AsyncWebServerRequest::URL_BUF_SIZE];
  auto u = request->url_to(url_buf);
  return u == "/" || u == "/frames.json" || u == "/scan" || u == "/field_table.js" || u == "/gateway.js";
}

void JkBleGateway::handleRequest(AsyncWebServerRequest *request) {
  httpd_req_t *req = *request;
  char url_buf[AsyncWebServerRequest::URL_BUF_SIZE];
  auto u = request->url_to(url_buf);
  if (u == "/") {
    send_static(req, "text/html", this->index_html_, this->index_len_);
  } else if (u == "/gateway.js") {
    send_static(req, "application/javascript", this->app_js_, this->app_len_);
  } else if (u == "/field_table.js") {
    send_static(req, "application/javascript", this->table_js_, this->table_len_);
  } else if (u == "/frames.json") {
    this->serve_frames_(request);
  } else {
    this->serve_scan_(request);
  }
}

void JkBleGateway::serve_frames_(AsyncWebServerRequest *request) {
  httpd_req_t *req = *request;
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  Chunker c(req);
  char line[200];
  const uint64_t now = uptime_ms();
  snprintf(line, sizeof(line), "{\"gateway_id\":\"%s\",\"uptime_ms\":%" PRIu64 ",\"links\":[", this->gateway_id_,
           now);
  c.put(line);
  bool first = true;
  uint8_t frame[jkgw::FRAME_SIZE];
  char hex[129];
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
    snprintf(line, sizeof(line),
             "%s{\"address\":%u,\"mac_suffix\":\"%02X:%02X\",\"configured\":%s,\"state\":\"%s\",\"rssi\":",
             first ? "" : ",", link->bus_address_, bda[4], bda[5], link->configured_() ? "true" : "false",
             state_str(st));
    c.put(line);
    if (rssi_ok && st == LinkState::CONNECTED) {
      snprintf(line, sizeof(line), "%d", rssi);
      c.put(line);
    } else {
      c.put("null");
    }
    snprintf(line, sizeof(line), ",\"reconnects\":%" PRIu32 ",\"variant\":\"%s\",\"frames\":{", reconnects,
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
          memcpy(frame, slot.data, sizeof(frame));  // already redacted
      }
      if (!valid)
        continue;
      snprintf(line, sizeof(line), "%s\"%d\":{\"age_ms\":%" PRIu64 ",\"hex\":\"", first_frame ? "" : ",", i + 1,
               now - t_ms);
      c.put(line);
      first_frame = false;
      for (size_t off = 0; off < sizeof(frame); off += 64) {
        size_t n = std::min<size_t>(64, sizeof(frame) - off);
        jkgw::to_hex(frame + off, n, hex);
        c.put(hex, n * 2);
      }
      c.put("\"}");
    }
    c.put("}}");
  }
  c.put("]}");
  c.end();
}

void JkBleGateway::serve_scan_(AsyncWebServerRequest *request) {
  httpd_req_t *req = *request;
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  Chunker c(req);
  const uint64_t now = uptime_ms();
  c.put("{\"devices\":[");
  bool first = true;
  char line[220];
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
    snprintf(line, sizeof(line),
             "%s{\"name\":\"%s\",\"mac\":\"%s\",\"rssi\":%d,\"age_ms\":%" PRIu64 ",\"configured_address\":%d}",
             first ? "" : ",", e.name, e.mac, e.rssi, now - e.last_seen_ms, configured);
    c.put(line);
    first = false;
  }
  c.put("]}");
  c.end();
}

}  // namespace esphome::jk_ble_gateway

#endif  // USE_ESP32
