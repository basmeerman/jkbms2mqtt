#pragma once
// Pure protocol and security logic of the JK BLE gateway. No ESPHome, ESP-IDF or Arduino dependencies:
// everything here is unit-tested on the host (see tests/). The ESPHome glue lives in jk_ble_gateway.{h,cpp}.
//
// Protocol constants are cited against syssi/esphome-jk-bms @ aeb83c249c54bd10434fc01a78d9753d385c9d04
// (Apache-2.0), file components/jk_bms_ble/jk_bms_ble.cpp unless stated otherwise ("cpp:<line>").
// The frame assembler is an adaptation of JkBmsBle::assemble()/decode_frame_buffer_() (cpp:964-1012) with a fixed
// buffer instead of a std::vector. See NOTICE.md in this directory.

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>

namespace jkgw {

// ---------------------------------------------------------------------------------------------------------------
// Protocol constants
// ---------------------------------------------------------------------------------------------------------------

// Notification service / characteristic (cpp:40-41)
static constexpr uint16_t SERVICE_UUID = 0xFFE0;
static constexpr uint16_t CHARACTERISTIC_UUID = 0xFFE1;

// Read requests sent by the ESP (cpp:43-44): 0x96 = cell info (also answered by one settings frame and starts the
// cell-info notification stream, button/__init__.py:46), 0x97 = device info.
static constexpr uint8_t COMMAND_CELL_INFO = 0x96;
static constexpr uint8_t COMMAND_DEVICE_INFO = 0x97;

// 20-byte command frame: preamble (cpp:54), size (cpp:55), byte 4 register, byte 5 length, payload 6..18,
// byte 19 = sum8 over bytes 0..18 (cpp:911-919).
static constexpr uint8_t COMMAND_PREAMBLE[4] = {0xAA, 0x55, 0x90, 0xEB};
static constexpr size_t COMMAND_FRAME_SIZE = 20;
// Acknowledgement of a processed command: command frame with register 0xC8, length 1, status in byte 6
// (cpp:56, cpp:896-905). Status 0x01 = OK, 0x00 = rejected (jk_bms_ble.h:44-45).
static constexpr uint8_t ACKNOWLEDGEMENT_REGISTER = 0xC8;

// Response frames: preamble (cpp:970), 300 bytes with the sum8 checksum at byte 299 even if the BMS sends 320
// (cpp:58, cpp:1001-1003, has_valid_checksum cpp:448-456). Byte 4 = frame type (cpp:1017), byte 5 = frame counter
// (cpp:2101).
static constexpr uint8_t FRAME_PREAMBLE[4] = {0x55, 0xAA, 0xEB, 0x90};
static constexpr size_t FRAME_SIZE = 300;
static constexpr uint8_t FRAME_TYPE_SETTINGS = 0x01;     // cpp:1019
static constexpr uint8_t FRAME_TYPE_CELL_INFO = 0x02;    // cpp:1027
static constexpr uint8_t FRAME_TYPE_DEVICE_INFO = 0x03;  // cpp:1036

// Device-info byte ranges that hold secrets in plaintext (zeroed before storing/publishing/serving):
//  - device password, bytes 62..77 (cpp:2139-2142)
//  - passcode, bytes 97..101 (cpp:2156-2157)
//  - settings password, bytes 118..133 (cpp:2165-2170)
struct ByteRange {
  uint16_t begin;
  uint16_t length;
};
static constexpr ByteRange DEVICE_INFO_SECRET_RANGES[] = {{62, 16}, {97, 5}, {118, 16}};

// Device-info uptime counter, bytes 38..41 (cpp:2127-2128): changes on every frame, ignored for "on change".
static constexpr ByteRange DEVICE_INFO_UPTIME = {38, 4};

// ---------------------------------------------------------------------------------------------------------------
// Checksum and command frames
// ---------------------------------------------------------------------------------------------------------------

// sum8 as in crc() (cpp:448-454)
// Age of an event at `then_ms`. `now_ms` can be slightly older: a frame may arrive between taking `now` and reading
// the slot, and an unsigned difference would then wrap to about 1.8e19.
inline uint64_t age_ms(uint64_t now_ms, uint64_t then_ms) { return now_ms > then_ms ? now_ms - then_ms : 0; }

inline uint8_t sum8(const uint8_t *data, size_t len) {
  uint8_t s = 0;
  for (size_t i = 0; i < len; i++)
    s = static_cast<uint8_t>(s + data[i]);
  return s;
}

inline bool frame_checksum_ok(const uint8_t *frame) { return sum8(frame, FRAME_SIZE - 1) == frame[FRAME_SIZE - 1]; }

inline bool command_checksum_ok(const uint8_t *cmd) {
  return sum8(cmd, COMMAND_FRAME_SIZE - 1) == cmd[COMMAND_FRAME_SIZE - 1];
}

// A read request as built by request_frame_() -> build_frame() with value 0 and length 0 (cpp:793, cpp:911-919)
inline void build_request(uint8_t command, uint8_t out[COMMAND_FRAME_SIZE]) {
  memset(out, 0, COMMAND_FRAME_SIZE);
  memcpy(out, COMMAND_PREAMBLE, 4);
  out[4] = command;
  out[5] = 0x00;
  out[19] = sum8(out, COMMAND_FRAME_SIZE - 1);
}

// Returns the status byte of an acknowledgement found in a notification, or -1 (find_acknowledgement, cpp:896-905)
inline int find_acknowledgement(const uint8_t *data, size_t length) {
  if (length < COMMAND_FRAME_SIZE)
    return -1;
  for (size_t i = 0; i + COMMAND_FRAME_SIZE <= length; i++) {
    const uint8_t *f = data + i;
    if (memcmp(f, COMMAND_PREAMBLE, 4) == 0 && f[4] == ACKNOWLEDGEMENT_REGISTER && f[5] == 1 && command_checksum_ok(f))
      return f[6];
  }
  return -1;
}

// ---------------------------------------------------------------------------------------------------------------
// Frame reassembly
// ---------------------------------------------------------------------------------------------------------------

// Collects notification bytes into 300-byte frames. Behaviour follows assemble() (cpp:969-992): bytes in front of
// a preamble belong to the frame in progress, a preamble always starts a new frame (dropping an incomplete one),
// bytes outside of a frame are dropped, a frame is complete at 300 bytes and only accepted with a valid checksum.
// Difference to syssi: after a complete frame, the rest of the same notification is scanned for a further preamble
// instead of being discarded, and the buffer is a fixed array (no allocation).
class FrameAssembler {
 public:
  struct Stats {
    uint32_t frames_ok{0};
    uint32_t crc_errors{0};
    uint32_t dropped_incomplete{0};
  };

  void reset() { len_ = 0; }
  size_t pending() const { return len_; }
  const Stats &stats() const { return stats_; }

  // on_frame(const uint8_t *frame /*FRAME_SIZE bytes*/) is called for each complete checksum-valid frame.
  template<typename F> void feed(const uint8_t *data, size_t length, F &&on_frame) {
    size_t pos = 0;
    while (pos < length) {
      const size_t pre = find_preamble_(data + pos, length - pos);  // relative index or (length-pos) if none
      // Bytes in front of the preamble continue a frame in progress, else they are dropped
      if (pre > 0 && len_ > 0) {
        size_t take = pre;
        if (take > FRAME_SIZE - len_)
          take = FRAME_SIZE - len_;
        memcpy(buf_ + len_, data + pos, take);
        len_ += take;
        this->check_complete_(on_frame);
      }
      pos += pre;
      if (pos >= length)
        return;
      // A preamble at data[pos]: a new frame starts
      if (len_ > 0)
        stats_.dropped_incomplete++;
      len_ = 0;
      size_t take = length - pos;
      // Bytes beyond one frame may hold the next preamble: copy at most one frame, rescan the rest
      size_t next = find_preamble_(data + pos + 1, take - 1);
      size_t span = (next < take - 1) ? next + 1 : take;
      size_t copy = span > FRAME_SIZE ? FRAME_SIZE : span;
      memcpy(buf_, data + pos, copy);
      len_ = copy;
      this->check_complete_(on_frame);
      pos += span;
    }
  }

 protected:
  static size_t find_preamble_(const uint8_t *d, size_t n) {
    if (n < 4)
      return n;
    for (size_t i = 0; i + 4 <= n; i++) {
      if (d[i] == FRAME_PREAMBLE[0] && d[i + 1] == FRAME_PREAMBLE[1] && d[i + 2] == FRAME_PREAMBLE[2] &&
          d[i + 3] == FRAME_PREAMBLE[3])
        return i;
    }
    return n;
  }
  template<typename F> void check_complete_(F &on_frame) {
    if (len_ < FRAME_SIZE)
      return;
    if (frame_checksum_ok(buf_)) {
      stats_.frames_ok++;
      on_frame(static_cast<const uint8_t *>(buf_));
    } else {
      stats_.crc_errors++;
    }
    // A device-info frame holds plaintext passwords: do not leave them in the assembly buffer
    memset(buf_, 0, sizeof(buf_));
    len_ = 0;
  }

  uint8_t buf_[FRAME_SIZE]{};
  size_t len_{0};
  Stats stats_{};
};

// ---------------------------------------------------------------------------------------------------------------
// Password redaction and change detection
// ---------------------------------------------------------------------------------------------------------------

// Zeroes the secret byte ranges of a device-info frame (type 0x03) in place and fixes the checksum so the frame
// stays checksum-valid for consumers. Returns true if the frame was a device-info frame.
inline bool redact_secrets(uint8_t *frame) {
  if (frame[4] != FRAME_TYPE_DEVICE_INFO)
    return false;
  for (const auto &r : DEVICE_INFO_SECRET_RANGES)
    memset(frame + r.begin, 0, r.length);
  frame[FRAME_SIZE - 1] = sum8(frame, FRAME_SIZE - 1);
  return true;
}

// Byte-compare for the "on change" publish rule: ignores the frame counter (byte 5), the checksum (byte 299) and,
// for device info, the uptime counter.
inline bool frames_differ(const uint8_t *a, const uint8_t *b) {
  for (size_t i = 0; i < FRAME_SIZE - 1; i++) {
    if (i == 5)
      continue;
    if (a[4] == FRAME_TYPE_DEVICE_INFO && i >= DEVICE_INFO_UPTIME.begin &&
        i < static_cast<size_t>(DEVICE_INFO_UPTIME.begin + DEVICE_INFO_UPTIME.length))
      continue;
    if (a[i] != b[i])
      return true;
  }
  return false;
}

// ---------------------------------------------------------------------------------------------------------------
// Hex helpers
// ---------------------------------------------------------------------------------------------------------------

inline void to_hex(const uint8_t *data, size_t len, char *out) {
  static const char *const digits = "0123456789abcdef";
  for (size_t i = 0; i < len; i++) {
    out[2 * i] = digits[data[i] >> 4];
    out[2 * i + 1] = digits[data[i] & 0x0F];
  }
  out[2 * len] = '\0';
}

// Strict lowercase hex. Returns false on any other character or wrong length.
inline bool from_hex_lower(const char *hex, size_t hex_len, uint8_t *out, size_t out_len) {
  if (hex_len != out_len * 2)
    return false;
  for (size_t i = 0; i < out_len; i++) {
    uint8_t v = 0;
    for (int k = 0; k < 2; k++) {
      char c = hex[2 * i + k];
      uint8_t n;
      if (c >= '0' && c <= '9')
        n = static_cast<uint8_t>(c - '0');
      else if (c >= 'a' && c <= 'f')
        n = static_cast<uint8_t>(c - 'a' + 10);
      else
        return false;
      v = static_cast<uint8_t>((v << 4) | n);
    }
    out[i] = v;
  }
  return true;
}

// ---------------------------------------------------------------------------------------------------------------
// Command policy
// ---------------------------------------------------------------------------------------------------------------

// Read requests owned by the ESP (the bridge never needs to send them, a second requester would disturb the
// ESP's own request/acknowledgement sequence): 0x96/0x97 (cpp:43-44, cpp:414-415), logbook 0xA1 (cpp:45, cpp:422),
// fault records 0xA7 (cpp:428). The acknowledgement register 0xC8 (cpp:56) is no command.
inline bool is_reserved_command(uint8_t reg) {
  switch (reg) {
    case 0x96:
    case 0x97:
    case 0xA1:
    case 0xA7:
    case ACKNOWLEDGEMENT_REGISTER:
      return true;
    default:
      return false;
  }
}

// Commands the ESP refuses even with a valid signature (CONTRACT_V2 §4, ESP_GATEWAY_DESIGN §4 "actions are not
// offered"). Ids from the pinned syssi source:
//   0x65 shutdown          button/__init__.py:53
//   0x66 restart           button/__init__.py:54
//   0x9D factory reset     button/__init__.py:55, cpp:418
//   0xA3 erase all data    cpp:424
//   0x9C device password   text/__init__.py:46, cpp:417
//   0xA0 settings password text/__init__.py:49, cpp:421
//   0x68/0x69/0x6A load Li-Ion / LiFePO4 / LTO preset (overwrites all settings)  cpp:407-409
//   0x6B emergency (start) switch/__init__.py:63, cpp:410
//   0x6D heating test      button/__init__.py:58
inline bool is_denied_command(uint8_t reg) {
  switch (reg) {
    case 0x65:
    case 0x66:
    case 0x9D:
    case 0xA3:
    case 0x9C:
    case 0xA0:
    case 0x68:
    case 0x69:
    case 0x6A:
    case 0x6B:
    case 0x6D:
      return true;
    default:
      return false;
  }
}

// Constant-time comparison (no early exit on the first differing byte)
inline bool constant_time_equal(const uint8_t *a, const uint8_t *b, size_t n) {
  volatile uint8_t diff = 0;
  for (size_t i = 0; i < n; i++)
    diff = static_cast<uint8_t>(diff | (a[i] ^ b[i]));
  return diff == 0;
}

// ---------------------------------------------------------------------------------------------------------------
// Command message parsing (flat JSON object, CONTRACT_V2 §4)
// ---------------------------------------------------------------------------------------------------------------

static constexpr size_t MAX_COMMAND_PAYLOAD = 512;
static constexpr size_t COMMAND_ID_MAX = 64;
static constexpr int64_t MAX_EXPIRY_AHEAD_S = 60;

struct CommandMessage {
  int64_t v{-1};
  char command_id[COMMAND_ID_MAX + 1]{};
  int64_t address{-1};
  uint64_t counter{0};
  int64_t expires{0};
  char frame_hex[COMMAND_FRAME_SIZE * 2 + 1]{};
  char hmac_hex[64 + 1]{};
  bool has_v{false}, has_command_id{false}, has_address{false}, has_counter{false}, has_expires{false},
      has_frame{false}, has_hmac{false};
  uint8_t frame[COMMAND_FRAME_SIZE]{};
};

namespace detail {
inline const char *skip_ws(const char *p, const char *end) {
  while (p < end && (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r'))
    p++;
  return p;
}
// Parses a JSON string without escapes (none of the contract's strings need any). Writes at most cap-1 chars.
inline const char *parse_string(const char *p, const char *end, char *out, size_t cap, size_t *out_len) {
  if (p >= end || *p != '"')
    return nullptr;
  p++;
  size_t n = 0;
  while (p < end && *p != '"') {
    if (*p == '\\' || static_cast<unsigned char>(*p) < 0x20)
      return nullptr;
    if (out != nullptr) {
      if (n + 1 >= cap)
        return nullptr;
      out[n] = *p;
    }
    n++;
    p++;
  }
  if (p >= end)
    return nullptr;
  if (out != nullptr)
    out[n] = '\0';
  if (out_len != nullptr)
    *out_len = n;
  return p + 1;
}
// Non-negative or negative decimal integer without fraction/exponent
inline const char *parse_int(const char *p, const char *end, int64_t *out, bool *negative) {
  bool neg = false;
  if (p < end && *p == '-') {
    neg = true;
    p++;
  }
  if (p >= end || *p < '0' || *p > '9')
    return nullptr;
  uint64_t v = 0;
  int digits = 0;
  while (p < end && *p >= '0' && *p <= '9') {
    if (++digits > 18)
      return nullptr;
    v = v * 10 + static_cast<uint64_t>(*p - '0');
    p++;
  }
  if (p < end && (*p == '.' || *p == 'e' || *p == 'E'))
    return nullptr;
  *out = neg ? -static_cast<int64_t>(v) : static_cast<int64_t>(v);
  if (negative)
    *negative = neg;
  return p;
}
}  // namespace detail

// Returns nullptr on success, else a short reason. Unknown keys are rejected (strict schema).
inline const char *parse_command(const char *json, size_t len, CommandMessage &m) {
  using namespace detail;
  if (len == 0 || len > MAX_COMMAND_PAYLOAD)
    return "payload_size";
  const char *p = skip_ws(json, json + len);
  const char *end = json + len;
  if (p >= end || *p != '{')
    return "malformed_json";
  p = skip_ws(p + 1, end);
  bool first = true;
  while (p < end && *p != '}') {
    if (!first) {
      if (*p != ',')
        return "malformed_json";
      p = skip_ws(p + 1, end);
    }
    first = false;
    char key[16];
    size_t klen = 0;
    p = parse_string(p, end, key, sizeof(key), &klen);
    if (p == nullptr)
      return "malformed_json";
    p = skip_ws(p, end);
    if (p >= end || *p != ':')
      return "malformed_json";
    p = skip_ws(p + 1, end);
    int64_t iv = 0;
    bool neg = false;
    size_t slen = 0;
    if (strcmp(key, "v") == 0 && !m.has_v) {
      p = parse_int(p, end, &iv, &neg);
      m.v = iv;
      m.has_v = true;
    } else if (strcmp(key, "command_id") == 0 && !m.has_command_id) {
      p = parse_string(p, end, m.command_id, sizeof(m.command_id), &slen);
      if (p == nullptr)
        return "bad_command_id";
      if (slen == 0)
        return "bad_command_id";
      for (size_t i = 0; i < slen; i++) {
        char c = m.command_id[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '-' || c == '_')) {
          m.command_id[0] = '\0';
          return "bad_command_id";
        }
      }
      m.has_command_id = true;
    } else if (strcmp(key, "address") == 0 && !m.has_address) {
      p = parse_int(p, end, &iv, &neg);
      m.address = iv;
      m.has_address = true;
    } else if (strcmp(key, "counter") == 0 && !m.has_counter) {
      p = parse_int(p, end, &iv, &neg);
      if (p != nullptr && neg)
        return "bad_counter";
      m.counter = static_cast<uint64_t>(iv);
      m.has_counter = true;
    } else if (strcmp(key, "expires") == 0 && !m.has_expires) {
      p = parse_int(p, end, &iv, &neg);
      m.expires = iv;
      m.has_expires = true;
    } else if (strcmp(key, "frame") == 0 && !m.has_frame) {
      p = parse_string(p, end, m.frame_hex, sizeof(m.frame_hex), &slen);
      if (p == nullptr)
        return "bad_frame";
      m.has_frame = true;
    } else if (strcmp(key, "hmac") == 0 && !m.has_hmac) {
      p = parse_string(p, end, m.hmac_hex, sizeof(m.hmac_hex), &slen);
      if (p == nullptr || slen != 64)
        return "bad_hmac_format";
      m.has_hmac = true;
    } else {
      return "unexpected_key";
    }
    if (p == nullptr)
      return "malformed_json";
    p = skip_ws(p, end);
  }
  if (p >= end || *p != '}')
    return "malformed_json";
  p = skip_ws(p + 1, end);
  if (p != end)
    return "malformed_json";
  if (!(m.has_v && m.has_command_id && m.has_address && m.has_counter && m.has_expires && m.has_frame && m.has_hmac))
    return "missing_field";
  return nullptr;
}

// Canonical string: v|command_id|address|counter|expires|frame (CONTRACT_V2 §4). Returns length or 0 on overflow.
inline size_t canonical_string(const CommandMessage &m, char *out, size_t cap) {
  int n = snprintf(out, cap, "%lld|%s|%lld|%llu|%lld|%s", static_cast<long long>(m.v), m.command_id,
                   static_cast<long long>(m.address), static_cast<unsigned long long>(m.counter),
                   static_cast<long long>(m.expires), m.frame_hex);
  if (n <= 0 || static_cast<size_t>(n) >= cap)
    return 0;
  return static_cast<size_t>(n);
}

// HMAC-SHA256 provider: mbedtls on the ESP (hmac_mbedtls.cpp), a reference implementation in the host tests.
using HmacSha256Fn = void (*)(const uint8_t *key, size_t key_len, const uint8_t *msg, size_t msg_len, uint8_t out[32]);

struct VerifyContext {
  const uint8_t *key{nullptr};
  size_t key_len{0};
  HmacSha256Fn hmac{nullptr};
  int topic_address{-1};
  bool link_configured{false};
  bool link_connected{false};
  // Unix time from SNTP; 0 if the clock is not valid yet
  int64_t now_unix{0};
  // Unix time of this boot (now_unix - uptime); commands issued before it are refused
  int64_t boot_unix{0};
  uint64_t last_counter{0};
};

// Verifies a parsed command. Returns nullptr if it may be dispatched, else the rejection reason.
// Order: signature first (nothing unauthenticated influences any further state), then addressing, time, replay,
// frame content. The caller updates last_counter only after a successful dispatch decision.
inline const char *verify_command(CommandMessage &m, const VerifyContext &ctx) {
  if (m.v != 2)
    return "bad_version";
  if (ctx.key == nullptr || ctx.key_len == 0 || ctx.hmac == nullptr)
    return "no_key";
  uint8_t given[32];
  if (!from_hex_lower(m.hmac_hex, strlen(m.hmac_hex), given, sizeof(given)))
    return "bad_hmac_format";
  char canon[160];
  size_t clen = canonical_string(m, canon, sizeof(canon));
  if (clen == 0)
    return "bad_canonical";
  uint8_t mac[32];
  ctx.hmac(ctx.key, ctx.key_len, reinterpret_cast<const uint8_t *>(canon), clen, mac);
  const bool ok = constant_time_equal(mac, given, sizeof(mac));
  memset(mac, 0, sizeof(mac));
  if (!ok)
    return "bad_hmac";
  if (m.address < 0 || m.address > 15 || m.address != ctx.topic_address)
    return "address_mismatch";
  if (!ctx.link_configured)
    return "unknown_address";
  if (!ctx.link_connected)
    return "link_not_connected";
  if (ctx.now_unix <= 0)
    return "time_not_synced";
  if (m.expires <= ctx.now_unix)
    return "expired";
  if (m.expires > ctx.now_unix + MAX_EXPIRY_AHEAD_S)
    return "expiry_too_far";
  // The earliest a command could have been issued is expires - 60 s; refuse anything that may predate this boot
  // (the counter is kept in RAM only, CONTRACT_V2 §4).
  if (m.expires - MAX_EXPIRY_AHEAD_S < ctx.boot_unix)
    return "issued_before_boot";
  if (m.counter <= ctx.last_counter)
    return "replayed_counter";
  if (!from_hex_lower(m.frame_hex, strlen(m.frame_hex), m.frame, COMMAND_FRAME_SIZE))
    return "bad_frame";
  if (memcmp(m.frame, COMMAND_PREAMBLE, 4) != 0)
    return "bad_frame_preamble";
  if (!command_checksum_ok(m.frame))
    return "bad_frame_checksum";
  if (is_reserved_command(m.frame[4]))
    return "reserved_command";
  if (is_denied_command(m.frame[4]))
    return "denied_command";
  return nullptr;
}

// ---------------------------------------------------------------------------------------------------------------
// Reconnect backoff
// ---------------------------------------------------------------------------------------------------------------

// Bounded exponential backoff: min * 2^(failures-1), capped at max, plus up to 25 % jitter. reset() after a link
// was stable for a while (not on every connect), so a flapping BMS does not get hammered.
class Backoff {
 public:
  Backoff(uint32_t min_ms = 5000, uint32_t max_ms = 300000) : min_ms_(min_ms), max_ms_(max_ms) {}
  void configure(uint32_t min_ms, uint32_t max_ms) {
    min_ms_ = min_ms;
    max_ms_ = max_ms < min_ms ? min_ms : max_ms;
  }
  // random_value: any 32-bit random number (esp_random() on the device)
  uint32_t next_delay(uint32_t random_value) {
    if (failures_ < 31)
      failures_++;
    uint64_t d = min_ms_;
    for (uint32_t i = 1; i < failures_ && d < max_ms_; i++)
      d *= 2;
    if (d > max_ms_)
      d = max_ms_;
    uint32_t jitter = static_cast<uint32_t>(d / 4);
    if (jitter > 0)
      d += random_value % (jitter + 1);
    return static_cast<uint32_t>(d);
  }
  void reset() { failures_ = 0; }
  uint32_t failures() const { return failures_; }

 protected:
  uint32_t min_ms_;
  uint32_t max_ms_;
  uint32_t failures_{0};
};

}  // namespace jkgw
