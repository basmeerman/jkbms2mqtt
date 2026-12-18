#pragma once
// Small helpers shared by the read-only page (jk_ble_gateway.cpp) and the admin app (web_admin.cpp). httpd task only.

#ifdef USE_ESP32

#include <esp_http_server.h>

#include <algorithm>
#include <cstring>

namespace esphome::jk_ble_gateway {

// Largest accepted POST body of the admin app (settings form); the firmware upload is streamed, not buffered
static constexpr size_t BODY_MAX = 2048;

// Streams a response in small chunks so no response is ever buffered whole in RAM (AsyncResponseStream would)
class Chunker {
 public:
  // The chunk buffer is passed in (heap/PSRAM): ESPHome runs handlers on a fixed 4.5 KB httpd stack
  // (web_server_idf.cpp:163) and a stack buffer here overflowed it with /frames.json (panic on hardware).
  Chunker(httpd_req_t *req, char *buf, size_t cap) : req_(req), buf_(buf), cap_(cap) {}
  void put(const char *s, size_t n) {
    while (n) {
      size_t k = std::min(n, cap_ - len_);
      memcpy(buf_ + len_, s, k);
      len_ += k;
      s += k;
      n -= k;
      if (len_ == cap_)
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
  char *buf_;
  size_t cap_;
  size_t len_{0};
  bool ok_{true};
};

inline void send_static(httpd_req_t *req, const char *type, const char *body, size_t len) {
  httpd_resp_set_type(req, type);
  httpd_resp_set_hdr(req, "Cache-Control", "no-cache");
  httpd_resp_send(req, body, len);
}

// Copies a request header into buf (NUL-terminated). Returns its length, 0 if absent or longer than cap - 1.
inline size_t header_value(httpd_req_t *req, const char *name, char *buf, size_t cap) {
  const size_t n = httpd_req_get_hdr_value_len(req, name);
  if (n == 0 || n + 1 > cap) {
    buf[0] = '\0';
    return 0;
  }
  if (httpd_req_get_hdr_value_str(req, name, buf, cap) != ESP_OK) {
    buf[0] = '\0';
    return 0;
  }
  return n;
}

}  // namespace esphome::jk_ble_gateway

#endif  // USE_ESP32
