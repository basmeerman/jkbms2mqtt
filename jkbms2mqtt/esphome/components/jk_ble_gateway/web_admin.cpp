// Setup / admin web app of the JK BLE gateway (httpd task) and the settings / reboot / factory-reset / mDNS glue
// (main loop). Pure logic and its tests: config_core.h, tests/test_config.cpp.
//
// Endpoints (all JSON unless noted; POST bodies are application/x-www-form-urlencoded text sent with
// Content-Type: text/plain, so ESPHome's web_server_idf streams them to handleBody(), web_server_idf.cpp:283-318):
//   GET  /setup, /admin, /admin.js      admin page (one page, setup and admin mode)          host check
//   GET  /api/state                     setup_required / logged_in (+ CSRF token if logged in) host check
//   GET  /api/config                    settings without secrets (fingerprint / "set" only)  login
//   POST /api/setup                     first admin password (only while none is set)         host + origin
//   POST /api/login, /api/logout        session cookie                                        host + origin
//   POST /api/config                    settings form                                         login + CSRF
//   POST /api/password                  change admin password (current password required)     login + CSRF
//   POST /api/key/generate, /api/key/set  command key (generated key is returned once)        login + CSRF
//   POST /api/reboot, /api/factory-reset                                                      login + CSRF
//   POST /api/ota                       firmware.ota.bin as application/octet-stream          login + CSRF
// The read-only page (/, /frames.json, /scan, /gateway.js, /field_table.js) needs a login only if the owner ticked
// "protect the table page".

#include "jk_ble_gateway.h"

#ifdef USE_ESP32

#include "web_util.h"

#include "esphome/core/application.h"
#include "esphome/core/log.h"

#include <esp_heap_caps.h>
#include <esp_ota_ops.h>
#include <esp_random.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#ifdef USE_MDNS
#include <mdns.h>
#endif

#include <cinttypes>

namespace esphome::jk_ble_gateway {

namespace cfg = jkgw::cfg;

static const char *const TAG = "jk_ble_gateway.web";
static const char *const COOKIE_NAME = "jkgw_s";
static constexpr uint32_t REBOOT_DELAY_MS = 1500;
static constexpr uint32_t FACTORY_RESET_HOLD_MS = 10000;
static constexpr uint32_t MDNS_MAX_TRIES = 60;

// ---------------------------------------------------------------------------------------------------------------
// Settings into the running gateway (setup) and main-loop services
// ---------------------------------------------------------------------------------------------------------------

void JkBleGateway::apply_settings_() {
  if (this->config_ == nullptr)
    return;
  LockGuard guard(this->config_->mutex());
  const cfg::Config &c = this->config_->config();
  cfg::copy_str(this->gateway_id_buf_, sizeof(this->gateway_id_buf_), c.gateway_id);
  this->gateway_id_ = this->gateway_id_buf_;
  this->frame_interval_ms_ = static_cast<uint32_t>(c.frame_interval_s) * 1000;
  this->set_key_(c.has_key ? c.key : nullptr);
  for (size_t i = 0; i < this->links_.size(); i++) {
    JkBleLink *link = this->links_[i];
    if (i < c.link_count) {
      link->bus_address_ = c.links[i].address;
      link->variant_ = static_cast<Variant>(c.links[i].variant);
      link->mac_ = c.links[i].mac;
      link->used_ = true;
    } else {
      link->mac_ = 0;
      link->used_ = false;
    }
  }
}

void JkBleGateway::set_key_(const uint8_t *key) {
  LockGuard guard(this->mutex_);
  if (key == nullptr) {
    cfg::secure_zero(this->key_, sizeof(this->key_));
    this->key_set_ = false;
  } else {
    memcpy(this->key_, key, sizeof(this->key_));
    this->key_set_ = true;
  }
}

void JkBleGateway::service_admin_(uint64_t now) {
  const uint32_t reboot_at = this->reboot_at_ms_.load();
  if (reboot_at != 0 && static_cast<int32_t>(millis() - reboot_at) >= 0) {
    ESP_LOGW(TAG, "Rebooting (requested from the admin page)");
    App.safe_reboot();
  }

  // Physical factory reset of the gateway settings: hold the button for 10 s while the gateway runs. (Holding the
  // ESP32-S3 BOOT button while powering up enters the ROM download mode instead; that is not this.)
  if (this->factory_reset_pin_ != nullptr && this->config_ != nullptr) {
    if (this->factory_reset_pin_->digital_read()) {
      if (this->reset_pressed_since_ms_ == 0) {
        this->reset_pressed_since_ms_ = now;
        ESP_LOGW(TAG, "Reset button pressed: keep holding for 10 s to erase the gateway settings");
      } else if (now - this->reset_pressed_since_ms_ >= FACTORY_RESET_HOLD_MS) {
        this->config_->erase();
        App.safe_reboot();
      }
    } else {
      this->reset_pressed_since_ms_ = 0;
    }
  }

#ifdef USE_MDNS
  // The mDNS host name is the compile-time node name (mdns_esp32.cpp:44-46). Rename it to the configured gateway
  // id once the mDNS component has started, so the gateway answers as <gateway_id>.local.
  if (!this->mdns_done_ && now >= this->mdns_next_ms_) {
    if (strcmp(this->gateway_id_, App.get_name().c_str()) == 0) {
      this->mdns_done_ = true;
    } else if (mdns_hostname_set(this->gateway_id_) == ESP_OK) {
      mdns_instance_name_set(this->gateway_id_);
      this->mdns_done_ = true;
      ESP_LOGI(TAG, "mDNS host name: %s.local", this->gateway_id_);
    } else if (++this->mdns_tries_ >= MDNS_MAX_TRIES) {
      this->mdns_done_ = true;
      ESP_LOGW(TAG, "mDNS host name not changed; reachable as %s.local", App.get_name().c_str());
    } else {
      this->mdns_next_ms_ = now + 1000;
    }
  }
#endif
}

// ---------------------------------------------------------------------------------------------------------------
// HTTP helpers
// ---------------------------------------------------------------------------------------------------------------

namespace {

void common_headers(httpd_req_t *req) {
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  httpd_resp_set_hdr(req, "X-Content-Type-Options", "nosniff");
  httpd_resp_set_hdr(req, "X-Frame-Options", "DENY");
}

void send_json(httpd_req_t *req, const char *status, const char *body) {
  httpd_resp_set_status(req, status);
  httpd_resp_set_type(req, "application/json");
  common_headers(req);
  httpd_resp_send(req, body, HTTPD_RESP_USE_STRLEN);
}

void send_error(httpd_req_t *req, const char *status, const char *reason) {
  char buf[96];
  snprintf(buf, sizeof(buf), "{\"ok\":false,\"error\":\"%s\"}", reason);
  send_json(req, status, buf);
}

void redirect(httpd_req_t *req, const char *to) {
  httpd_resp_set_status(req, "302 Found");
  httpd_resp_set_hdr(req, "Location", to);
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  httpd_resp_send(req, nullptr, 0);
}

bool starts_with(const StringRef &u, const char *prefix) {
  const size_t n = strlen(prefix);
  return u.size() >= n && memcmp(u.c_str(), prefix, n) == 0;
}

bool is_public_get(const StringRef &u) {
  return u == "/" || u == "/frames.json" || u == "/scan" || u == "/diag.json" || u == "/field_table.js" || u == "/gateway.js";
}

bool is_admin_get(const StringRef &u) {
  return u == "/setup" || u == "/admin" || u == "/admin.js" || u == "/api/state" || u == "/api/config";
}

}  // namespace

bool JkBleGateway::canHandle(AsyncWebServerRequest *request) const {
  char url_buf[AsyncWebServerRequest::URL_BUF_SIZE];
  auto u = request->url_to(url_buf);
  if (request->method() == HTTP_GET)
    return is_public_get(u) || is_admin_get(u);
  if (request->method() == HTTP_POST)
    return starts_with(u, "/api/");
  return false;
}

cfg::Session *JkBleGateway::session_(httpd_req_t *req) {
  char hdr[256];
  const size_t n = header_value(req, "Cookie", hdr, sizeof(hdr));
  char token[40];
  if (n == 0 || !cfg::cookie_value(hdr, n, COOKIE_NAME, token, sizeof(token)))
    return nullptr;
  return this->sessions_.find(token, strlen(token), uptime_ms());
}

bool JkBleGateway::host_ok_(httpd_req_t *req) {
  char host[96];
  const size_t n = header_value(req, "Host", host, sizeof(host));
  return cfg::host_allowed(host, n, this->gateway_id_, App.get_name().c_str());
}

// State-changing request: same-origin (Origin / Referer), a live session and its CSRF token
bool JkBleGateway::post_allowed_(httpd_req_t *req, cfg::Session **out) {
  *out = nullptr;
  char origin[96], referer[160], host[96];
  const size_t on = header_value(req, "Origin", origin, sizeof(origin));
  const size_t rn = header_value(req, "Referer", referer, sizeof(referer));
  const size_t hn = header_value(req, "Host", host, sizeof(host));
  // A header that does not fit counts as present and foreign
  if ((on == 0 && httpd_req_get_hdr_value_len(req, "Origin") != 0) ||
      (rn == 0 && httpd_req_get_hdr_value_len(req, "Referer") != 0))
    return false;
  if (!cfg::same_origin(origin, on, referer, rn, host, hn))
    return false;
  cfg::Session *s = this->session_(req);
  if (s == nullptr)
    return false;
  char csrf[40];
  const size_t cn = header_value(req, "X-CSRF-Token", csrf, sizeof(csrf));
  if (!cfg::Sessions::csrf_ok(*s, csrf, cn))
    return false;
  *out = s;
  return true;
}

void JkBleGateway::start_session_(httpd_req_t *req) {
  uint8_t rnd[32];
  esp_fill_random(rnd, sizeof(rnd));
  const cfg::Session &s = this->sessions_.create(rnd, uptime_ms());
  cfg::secure_zero(rnd, sizeof(rnd));
  snprintf(this->cookie_, sizeof(this->cookie_), "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=43200",
           COOKIE_NAME, s.token);
  httpd_resp_set_hdr(req, "Set-Cookie", this->cookie_);
  char body[96];
  snprintf(body, sizeof(body), "{\"ok\":true,\"csrf\":\"%s\"}", s.csrf);
  send_json(req, "200 OK", body);
}

// ---------------------------------------------------------------------------------------------------------------
// Dispatch
// ---------------------------------------------------------------------------------------------------------------

void JkBleGateway::handleRequest(AsyncWebServerRequest *request) {
  char url_buf[AsyncWebServerRequest::URL_BUF_SIZE];
  auto u = request->url_to(url_buf);
  if (request->method() == HTTP_POST) {
    this->handle_post_(request, u);
  } else {
    this->handle_get_(request, u);
  }
}

void JkBleGateway::handle_get_(AsyncWebServerRequest *request, const StringRef &u) {
  httpd_req_t *req = *request;
  if (is_public_get(u)) {
    bool provisioned, protect;
    {
      LockGuard guard(this->config_->mutex());
      provisioned = cfg::provisioned(this->config_->config());
      protect = this->config_->config().protect_page;
    }
    if (u == "/" && !provisioned) {
      redirect(req, "/setup");
      return;
    }
    if (protect && this->session_(req) == nullptr) {
      if (u == "/")
        redirect(req, "/admin");
      else
        send_error(req, "401 Unauthorized", "login_required");
      return;
    }
    if (u == "/") {
      send_static(req, "text/html", this->index_html_, this->index_len_);
    } else if (u == "/gateway.js") {
      send_static(req, "application/javascript", this->app_js_, this->app_len_);
    } else if (u == "/field_table.js") {
      send_static(req, "application/javascript", this->table_js_, this->table_len_);
    } else if (u == "/frames.json") {
      this->serve_frames_(request);
    } else if (u == "/diag.json") {
      this->serve_diag_(request);
    } else {
      this->serve_scan_(request);
    }
    return;
  }

  if (!this->host_ok_(req)) {
    httpd_resp_set_status(req, "421 Misdirected Request");
    httpd_resp_set_type(req, "text/plain");
    httpd_resp_send(req, "Open the admin page by IP address or http://<gateway_id>.local/admin", HTTPD_RESP_USE_STRLEN);
    return;
  }
  if (u == "/setup" || u == "/admin") {
    httpd_resp_set_type(req, "text/html");
    common_headers(req);
    httpd_resp_set_hdr(req, "Content-Security-Policy",
                       "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; "
                       "form-action 'self'; base-uri 'none'");
    httpd_resp_set_hdr(req, "Referrer-Policy", "same-origin");
    httpd_resp_send(req, this->admin_html_, this->admin_html_len_);
  } else if (u == "/admin.js") {
    send_static(req, "application/javascript", this->admin_js_, this->admin_js_len_);
  } else if (u == "/api/state") {
    this->serve_state_(req);
  } else if (this->session_(req) == nullptr) {
    send_error(req, "401 Unauthorized", "login_required");
  } else {
    this->serve_config_(req);
  }
}

void JkBleGateway::handleBody(AsyncWebServerRequest *request, uint8_t *data, size_t len, size_t index, size_t total) {
  char url_buf[AsyncWebServerRequest::URL_BUF_SIZE];
  auto u = request->url_to(url_buf);
  if (u == "/api/ota") {
    this->ota_chunk_(*request, data, len, index, total);
    return;
  }
  if (index == 0) {
    this->body_req_ = request;
    this->body_len_ = 0;
    this->body_overflow_ = this->body_ == nullptr || total > BODY_MAX;
  }
  if (this->body_req_ != request || this->body_overflow_)
    return;
  if (index + len > BODY_MAX) {
    this->body_overflow_ = true;
    return;
  }
  memcpy(this->body_ + index, data, len);
  this->body_len_ = index + len;
}

void JkBleGateway::handle_post_(AsyncWebServerRequest *request, const StringRef &u) {
  httpd_req_t *req = *request;
  if (u == "/api/ota") {
    this->ota_finish_(req);
    return;
  }
  // The body belongs to this request only if it was received completely just now (content_len checked, so a
  // stale buffer of an aborted earlier request is never used)
  const bool too_big = req->content_len > BODY_MAX || (this->body_req_ == request && this->body_overflow_);
  const bool complete = req->content_len == 0 ||
                        (this->body_req_ == request && !this->body_overflow_ && this->body_len_ == req->content_len);
  if (too_big || !complete || this->body_ == nullptr) {
    send_error(req, too_big ? "413 Payload Too Large" : "400 Bad Request", too_big ? "body_too_large" : "body");
  } else if (!this->host_ok_(req)) {
    send_error(req, "421 Misdirected Request", "host_not_allowed");
  } else {
    const size_t len = req->content_len;
    this->body_[len] = '\0';
    if (u == "/api/setup") {
      this->post_setup_(req);
    } else if (u == "/api/login") {
      this->post_login_(req);
    } else {
      cfg::Session *s;
      if (!this->post_allowed_(req, &s)) {
        send_error(req, "403 Forbidden", "login_or_csrf");
      } else if (u == "/api/logout") {
        this->sessions_.remove(s);
        snprintf(this->cookie_, sizeof(this->cookie_), "%s=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0",
                 COOKIE_NAME);
        httpd_resp_set_hdr(req, "Set-Cookie", this->cookie_);
        send_json(req, "200 OK", "{\"ok\":true}");
      } else if (u == "/api/config") {
        this->post_config_(req);
      } else if (u == "/api/password") {
        this->post_password_(req);
      } else if (u == "/api/key/generate") {
        this->post_key_(req, true);
      } else if (u == "/api/key/set") {
        this->post_key_(req, false);
      } else if (u == "/api/reboot") {
        this->reboot_at_ms_.store(millis() + REBOOT_DELAY_MS);
        send_json(req, "200 OK", "{\"ok\":true}");
      } else if (u == "/api/factory-reset") {
        this->post_factory_reset_(req);
      } else {
        send_error(req, "404 Not Found", "not_found");
      }
    }
  }
  if (this->body_ != nullptr)
    cfg::secure_zero(this->body_, BODY_MAX + 1);
  this->body_req_ = nullptr;
  this->body_len_ = 0;
  this->body_overflow_ = false;
}

// ---------------------------------------------------------------------------------------------------------------
// GET handlers
// ---------------------------------------------------------------------------------------------------------------

void JkBleGateway::serve_state_(httpd_req_t *req) {
  bool has_admin, provisioned, protect;
  {
    LockGuard guard(this->config_->mutex());
    has_admin = this->config_->config().has_admin;
    provisioned = cfg::provisioned(this->config_->config());
    protect = this->config_->config().protect_page;
  }
  cfg::Session *s = this->session_(req);
  char buf[320];
  snprintf(buf, sizeof(buf),
           "{\"setup_required\":%s,\"provisioned\":%s,\"logged_in\":%s,\"csrf\":\"%s\",\"protect_page\":%s,"
           "\"gateway_id\":\"%s\",\"node_name\":\"%s\",\"fw\":\"%s\",\"login_locked_ms\":%" PRIu64 "}",
           has_admin ? "false" : "true", provisioned ? "true" : "false", s ? "true" : "false", s ? s->csrf : "",
           protect ? "true" : "false", this->gateway_id_, App.get_name().c_str(), GATEWAY_FW,
           this->limiter_.blocked_for(uptime_ms()));
  send_json(req, "200 OK", buf);
}

void JkBleGateway::serve_config_(httpd_req_t *req) {
  {
    LockGuard guard(this->config_->mutex());
    this->scratch_ = this->config_->config();
  }
  const cfg::Config &c = this->scratch_;
  httpd_resp_set_type(req, "application/json");
  common_headers(req);
  WebScratch &w = *this->web_;
  Chunker out(req, w.chunk, sizeof(w.chunk));
  char *line = w.line;
  const size_t line_size = sizeof(w.line);
  char esc[2 * cfg::MQTT_USER_MAX + 8];
  snprintf(line, line_size, "{\"gateway_id\":\"%s\",\"mqtt_host\":\"%s\",\"mqtt_port\":%u,\"mqtt_user\":\"",
           c.gateway_id, c.mqtt_host, c.mqtt_port);
  out.put(line);
  cfg::json_escape(c.mqtt_user, esc, sizeof(esc));
  out.put(esc);
  char fp[9] = "";
  if (c.has_key)
    cfg::key_fingerprint(c.key, sha256, fp);
  snprintf(line, line_size,
           "\",\"mqtt_password_set\":%s,\"frame_interval\":%u,\"protect_page\":%s,\"key_set\":%s,"
           "\"key_fingerprint\":\"%s\",\"max_links\":%u,\"links\":[",
           c.mqtt_pass[0] ? "true" : "false", c.frame_interval_s, c.protect_page ? "true" : "false",
           c.has_key ? "true" : "false", fp, (unsigned) this->config_->max_links());
  out.put(line);
  for (size_t i = 0; i < c.link_count; i++) {
    char mac[18];
    cfg::format_mac(c.links[i].mac, mac);
    snprintf(line, line_size, "%s{\"address\":%u,\"mac\":\"%s\",\"variant\":\"%s\"}", i ? "," : "",
             c.links[i].address, c.links[i].mac ? mac : "", cfg::variant_name(c.links[i].variant));
    out.put(line);
  }
  const esp_partition_t *running = esp_ota_get_running_partition();
  snprintf(line, line_size,
           "],\"running\":{\"gateway_id\":\"%s\",\"fw\":\"%s\",\"esphome\":\"%s\",\"partition\":\"%s\","
           "\"uptime_ms\":%" PRIu64 ",\"heap_internal_free\":%u,\"httpd_stack_free\":%u}}",
           this->gateway_id_, GATEWAY_FW, ESPHOME_VERSION, running ? running->label : "?", uptime_ms(),
           (unsigned) heap_caps_get_free_size(MALLOC_CAP_INTERNAL), (unsigned) uxTaskGetStackHighWaterMark(nullptr));
  out.put(line);
  out.end();
  cfg::secure_zero(&this->scratch_, sizeof(this->scratch_));
}

// ---------------------------------------------------------------------------------------------------------------
// POST handlers (body_ holds the NUL-terminated form, req->content_len bytes)
// ---------------------------------------------------------------------------------------------------------------

void JkBleGateway::post_setup_(httpd_req_t *req) {
  if (this->config_->config().has_admin) {
    send_error(req, "409 Conflict", "already_set");
    return;
  }
  char origin[96], referer[160], host[96];
  const size_t on = header_value(req, "Origin", origin, sizeof(origin));
  const size_t rn = header_value(req, "Referer", referer, sizeof(referer));
  const size_t hn = header_value(req, "Host", host, sizeof(host));
  if (!cfg::same_origin(origin, on, referer, rn, host, hn)) {
    send_error(req, "403 Forbidden", "origin");
    return;
  }
  char pw[cfg::ADMIN_PW_MAX + 2];
  size_t n = 0;
  if (cfg::form_get(this->body_, req->content_len, "password", pw, sizeof(pw), &n) != cfg::FormResult::OK) {
    send_error(req, "400 Bad Request", "password_too_long");
    return;
  }
  {
    LockGuard guard(this->config_->mutex());
    this->scratch_ = this->config_->config();
  }
  uint8_t salt[cfg::SALT_LEN];
  esp_fill_random(salt, sizeof(salt));
  const char *err = cfg::set_admin_password(this->scratch_, pw, n, salt, pbkdf2_sha256);
  cfg::secure_zero(pw, sizeof(pw));
  if (err == nullptr && !this->config_->save(this->scratch_))
    err = "nvs_write";
  cfg::secure_zero(&this->scratch_, sizeof(this->scratch_));
  if (err != nullptr) {
    send_error(req, "400 Bad Request", err);
    return;
  }
  ESP_LOGW(TAG, "Admin password set; setup mode ended");
  this->limiter_.success();
  this->start_session_(req);
}

void JkBleGateway::post_login_(httpd_req_t *req) {
  char origin[96], referer[160], host[96];
  const size_t on = header_value(req, "Origin", origin, sizeof(origin));
  const size_t rn = header_value(req, "Referer", referer, sizeof(referer));
  const size_t hn = header_value(req, "Host", host, sizeof(host));
  if (!cfg::same_origin(origin, on, referer, rn, host, hn)) {
    send_error(req, "403 Forbidden", "origin");
    return;
  }
  if (!this->config_->config().has_admin) {
    send_error(req, "409 Conflict", "setup_required");
    return;
  }
  const uint64_t now = uptime_ms();
  const uint64_t wait = this->limiter_.blocked_for(now);
  if (wait > 0) {
    char buf[80];
    snprintf(buf, sizeof(buf), "{\"ok\":false,\"error\":\"locked\",\"retry_ms\":%" PRIu64 "}", wait);
    send_json(req, "429 Too Many Requests", buf);
    return;
  }
  char pw[cfg::ADMIN_PW_MAX + 2];
  size_t n = 0;
  bool ok = false;
  if (cfg::form_get(this->body_, req->content_len, "password", pw, sizeof(pw), &n) == cfg::FormResult::OK) {
    LockGuard guard(this->config_->mutex());
    ok = cfg::verify_admin_password(this->config_->config(), pw, n, pbkdf2_sha256);
  }
  cfg::secure_zero(pw, sizeof(pw));
  if (!ok) {
    this->limiter_.failure(uptime_ms());
    ESP_LOGW(TAG, "Admin login failed (%" PRIu32 " in a row)", this->limiter_.failures());
    char buf[80];
    snprintf(buf, sizeof(buf), "{\"ok\":false,\"error\":\"bad_password\",\"retry_ms\":%" PRIu64 "}",
             this->limiter_.blocked_for(uptime_ms()));
    send_json(req, "401 Unauthorized", buf);
    return;
  }
  this->limiter_.success();
  this->start_session_(req);
}

void JkBleGateway::post_config_(httpd_req_t *req) {
  {
    LockGuard guard(this->config_->mutex());
    this->scratch_ = this->config_->config();
  }
  const char *err = cfg::apply_form(this->scratch_, this->body_, req->content_len, this->config_->max_links());
  if (err == nullptr && !this->config_->save(this->scratch_))
    err = "nvs_write";
  cfg::secure_zero(&this->scratch_, sizeof(this->scratch_));
  if (err != nullptr) {
    send_error(req, "400 Bad Request", err);
    return;
  }
  ESP_LOGI(TAG, "Settings saved; they take effect after a reboot");
  send_json(req, "200 OK", "{\"ok\":true,\"reboot_required\":true}");
}

void JkBleGateway::post_password_(httpd_req_t *req) {
  const uint64_t wait = this->limiter_.blocked_for(uptime_ms());
  if (wait > 0) {
    send_error(req, "429 Too Many Requests", "locked");
    return;
  }
  char cur[cfg::ADMIN_PW_MAX + 2], pw[cfg::ADMIN_PW_MAX + 2];
  size_t cn = 0, n = 0;
  const bool have_cur =
      cfg::form_get(this->body_, req->content_len, "current_password", cur, sizeof(cur), &cn) == cfg::FormResult::OK;
  const bool have_new =
      cfg::form_get(this->body_, req->content_len, "new_password", pw, sizeof(pw), &n) == cfg::FormResult::OK;
  {
    LockGuard guard(this->config_->mutex());
    this->scratch_ = this->config_->config();
  }
  const char *err = nullptr;
  if (!have_cur || !cfg::verify_admin_password(this->scratch_, cur, cn, pbkdf2_sha256)) {
    this->limiter_.failure(uptime_ms());
    err = "bad_password";
  } else if (!have_new) {
    err = "password_too_long";
  } else {
    uint8_t salt[cfg::SALT_LEN];
    esp_fill_random(salt, sizeof(salt));
    err = cfg::set_admin_password(this->scratch_, pw, n, salt, pbkdf2_sha256);
    if (err == nullptr && !this->config_->save(this->scratch_))
      err = "nvs_write";
  }
  cfg::secure_zero(cur, sizeof(cur));
  cfg::secure_zero(pw, sizeof(pw));
  cfg::secure_zero(&this->scratch_, sizeof(this->scratch_));
  if (err != nullptr) {
    send_error(req, strcmp(err, "bad_password") == 0 ? "403 Forbidden" : "400 Bad Request", err);
    return;
  }
  ESP_LOGW(TAG, "Admin password changed; all other sessions logged out");
  this->limiter_.success();
  this->sessions_.clear();
  this->start_session_(req);
}

void JkBleGateway::post_key_(httpd_req_t *req, bool generate) {
  uint8_t key[cfg::KEY_LEN];
  if (generate) {
    // Hardware RNG (esp_fill_random); with the BT controller running it is a true RNG source
    do {
      esp_fill_random(key, sizeof(key));
    } while (cfg::all_zero(key, sizeof(key)));
  } else {
    char hex[2 * cfg::KEY_LEN + 2];
    size_t n = 0;
    const bool ok = cfg::form_get(this->body_, req->content_len, "key", hex, sizeof(hex), &n) == cfg::FormResult::OK &&
                    cfg::parse_key_hex(hex, n, key);
    cfg::secure_zero(hex, sizeof(hex));
    if (!ok) {
      send_error(req, "400 Bad Request", "bad_key");
      return;
    }
  }
  {
    LockGuard guard(this->config_->mutex());
    this->scratch_ = this->config_->config();
  }
  memcpy(this->scratch_.key, key, sizeof(key));
  this->scratch_.has_key = true;
  const bool saved = this->config_->save(this->scratch_);
  cfg::secure_zero(&this->scratch_, sizeof(this->scratch_));
  if (!saved) {
    cfg::secure_zero(key, sizeof(key));
    send_error(req, "500 Internal Server Error", "nvs_write");
    return;
  }
  // Takes effect immediately for incoming commands
  this->set_key_(key);
  char fp[9];
  cfg::key_fingerprint(key, sha256, fp);
  char body[160];
  if (generate) {
    // The only time the key leaves the gateway: shown once for copying into the add-on option
    jkgw::to_hex(key, sizeof(key), this->shown_key_);
    snprintf(body, sizeof(body), "{\"ok\":true,\"key\":\"%s\",\"fingerprint\":\"%s\"}", this->shown_key_, fp);
    cfg::secure_zero(this->shown_key_, sizeof(this->shown_key_));
  } else {
    snprintf(body, sizeof(body), "{\"ok\":true,\"fingerprint\":\"%s\"}", fp);
  }
  cfg::secure_zero(key, sizeof(key));
  ESP_LOGW(TAG, "Command key %s (fingerprint %s)", generate ? "generated" : "replaced", fp);
  send_json(req, "200 OK", body);
  cfg::secure_zero(body, sizeof(body));
}

void JkBleGateway::post_factory_reset_(httpd_req_t *req) {
  char confirm[8];
  if (cfg::form_get(this->body_, req->content_len, "confirm", confirm, sizeof(confirm)) != cfg::FormResult::OK ||
      strcmp(confirm, "RESET") != 0) {
    send_error(req, "400 Bad Request", "confirm");
    return;
  }
  if (!this->config_->erase()) {
    send_error(req, "500 Internal Server Error", "nvs_erase");
    return;
  }
  this->sessions_.clear();
  this->set_key_(nullptr);
  this->reboot_at_ms_.store(millis() + REBOOT_DELAY_MS);
  send_json(req, "200 OK", "{\"ok\":true}");
}

// ---------------------------------------------------------------------------------------------------------------
// Firmware upload: raw firmware.ota.bin streamed into the inactive OTA slot (esp_ota_*), checked by esp_ota_end()
// (image header, chip, SHA-256 appended by the build), then the boot slot is switched and the gateway reboots.
// ESPHome marks the running image valid at boot unless USE_OTA_ROLLBACK (esp32/hal.cpp:48-52).
// ---------------------------------------------------------------------------------------------------------------

void JkBleGateway::ota_abort_() {
  if (this->ota_handle_ != 0) {
    esp_ota_abort(this->ota_handle_);
    this->ota_handle_ = 0;
  }
}

void JkBleGateway::ota_chunk_(httpd_req_t *req, const uint8_t *data, size_t len, size_t index, size_t total) {
  if (index == 0) {
    this->ota_abort_();  // a previous upload that never finished
    this->ota_written_ = 0;
    this->ota_error_ = nullptr;
    this->ota_authorized_ = false;
    cfg::Session *s;
    if (!this->host_ok_(req) || !this->post_allowed_(req, &s)) {
      this->ota_error_ = "login_or_csrf";
      return;
    }
    this->ota_authorized_ = true;
    this->ota_partition_ = esp_ota_get_next_update_partition(nullptr);
    if (this->ota_partition_ == nullptr) {
      this->ota_error_ = "no_ota_partition";
      return;
    }
    if (total > this->ota_partition_->size) {
      this->ota_error_ = "image_too_large";
      return;
    }
    if (len == 0 || data[0] != 0xE9) {  // ESP_IMAGE_HEADER_MAGIC
      this->ota_error_ = "not_an_app_image";
      return;
    }
    esp_err_t err = esp_ota_begin(this->ota_partition_, OTA_WITH_SEQUENTIAL_WRITES, &this->ota_handle_);
    if (err != ESP_OK) {
      this->ota_handle_ = 0;
      this->ota_error_ = "ota_begin";
      return;
    }
    ESP_LOGW(TAG, "Firmware upload started (%u bytes) into %s", (unsigned) total, this->ota_partition_->label);
  }
  if (this->ota_error_ != nullptr || this->ota_handle_ == 0)
    return;
  if (esp_ota_write(this->ota_handle_, data, len) != ESP_OK) {
    this->ota_error_ = "ota_write";
    this->ota_abort_();
    return;
  }
  this->ota_written_ += len;
}

void JkBleGateway::ota_finish_(httpd_req_t *req) {
  const char *err = this->ota_error_;
  if (req->content_len == 0)
    err = "empty";
  else if (!this->ota_authorized_)
    err = err ? err : "login_or_csrf";
  else if (err == nullptr && (this->ota_handle_ == 0 || this->ota_written_ != req->content_len))
    err = "incomplete";
  if (err == nullptr) {
    esp_err_t e = esp_ota_end(this->ota_handle_);
    this->ota_handle_ = 0;
    if (e != ESP_OK) {
      err = e == ESP_ERR_OTA_VALIDATE_FAILED ? "image_invalid" : "ota_end";
    } else if (esp_ota_set_boot_partition(this->ota_partition_) != ESP_OK) {
      err = "set_boot_partition";
    }
  }
  this->ota_abort_();
  const bool auth = this->ota_authorized_;
  this->ota_authorized_ = false;
  this->ota_error_ = nullptr;
  this->ota_written_ = 0;
  if (err != nullptr) {
    ESP_LOGW(TAG, "Firmware upload failed: %s", err);
    send_error(req, auth ? "400 Bad Request" : "403 Forbidden", err);
    return;
  }
  ESP_LOGW(TAG, "Firmware upload complete; rebooting into %s", this->ota_partition_->label);
  this->reboot_at_ms_.store(millis() + REBOOT_DELAY_MS);
  send_json(req, "200 OK", "{\"ok\":true,\"rebooting\":true}");
}

}  // namespace esphome::jk_ble_gateway

#endif  // USE_ESP32
