#pragma once
// Runtime configuration of the JK BLE gateway (setup / admin web app): pure logic without ESPHome, ESP-IDF or
// Arduino dependencies, unit-tested on the host (tests/test_config.cpp). The ESPHome glue (NVS, HTTP, mbedtls) is in
// gateway_config.{h,cpp} and web_admin.cpp.
//
// What lives here:
//   - Config: everything the owner sets in the browser (MQTT, gateway id, links, command key, admin password hash)
//   - encode()/decode(): the versioned NVS record (magic, version, fields, CRC-32)
//   - validation of every field, MAC / key parsing and formatting
//   - PBKDF2-HMAC-SHA256 (reference implementation; the firmware uses mbedtls_pkcs5_pbkdf2_hmac_ext, the tests check
//     both against RFC 7914 §11 vectors on the host)
//   - login rate limiter, sessions, cookie / form / origin parsing for the web app

#include "gateway_core.h"

#include <cstddef>
#include <cstdint>
#include <cstring>

namespace jkgw {
namespace cfg {

static constexpr size_t MAX_LINKS = 8;  // __init__.py allows at most 8 links
static constexpr size_t GATEWAY_ID_MAX = 32;
static constexpr size_t HOST_MAX = 63;
static constexpr size_t MQTT_USER_MAX = 64;
static constexpr size_t MQTT_PASS_MAX = 64;
static constexpr size_t ADMIN_PW_MIN = 10;
static constexpr size_t ADMIN_PW_MAX = 64;
static constexpr size_t KEY_LEN = 32;
static constexpr size_t SALT_LEN = 16;
static constexpr size_t HASH_LEN = 32;
static constexpr uint32_t PBKDF2_ITERATIONS = 10000;
// A stored record with fewer iterations is refused (it can only come from a corrupt or forged record)
static constexpr uint32_t PBKDF2_MIN_ITERATIONS = 1000;
static constexpr uint32_t PBKDF2_MAX_ITERATIONS = 1000000;
static constexpr uint16_t FRAME_INTERVAL_MIN_S = 1;
static constexpr uint16_t FRAME_INTERVAL_MAX_S = 3600;
static constexpr const char *DEFAULT_GATEWAY_ID = "jk-ble-gateway";

static constexpr uint8_t VARIANT_AUTO = 0;
static constexpr uint8_t VARIANT_24S = 1;
static constexpr uint8_t VARIANT_32S = 2;

struct LinkConfig {
  uint8_t address;  // JK bus address 0..15
  uint8_t variant;  // VARIANT_*
  uint64_t mac;     // 48-bit BLE MAC, 0 = link disabled
};

struct Config {
  bool has_admin;     // admin password set (setup mode ends)
  bool has_key;       // command key set
  bool protect_page;  // the read-only table page needs a login too
  char gateway_id[GATEWAY_ID_MAX + 1];
  char mqtt_host[HOST_MAX + 1];  // empty = MQTT not configured
  uint16_t mqtt_port;
  char mqtt_user[MQTT_USER_MAX + 1];
  char mqtt_pass[MQTT_PASS_MAX + 1];
  uint16_t frame_interval_s;
  uint8_t link_count;
  LinkConfig links[MAX_LINKS];
  uint8_t key[KEY_LEN];
  uint8_t admin_salt[SALT_LEN];
  uint32_t admin_iterations;
  uint8_t admin_hash[HASH_LEN];
};

// Wipes secrets before a Config goes out of scope (not optimised away: volatile writes)
inline void secure_zero(void *p, size_t n) {
  volatile uint8_t *v = static_cast<volatile uint8_t *>(p);
  while (n--)
    *v++ = 0;
}

inline void copy_str(char *dst, size_t cap, const char *src) {
  size_t n = strlen(src);
  if (n >= cap)
    n = cap - 1;
  memcpy(dst, src, n);
  dst[n] = '\0';
}

// Factory defaults: no admin, no MQTT, no key, links with the given addresses and no MAC.
inline void set_defaults(Config &c, const uint8_t *addresses, const uint8_t *variants, size_t n) {
  secure_zero(&c, sizeof(c));
  copy_str(c.gateway_id, sizeof(c.gateway_id), DEFAULT_GATEWAY_ID);
  c.mqtt_port = 1883;
  c.frame_interval_s = 5;
  if (n > MAX_LINKS)
    n = MAX_LINKS;
  c.link_count = static_cast<uint8_t>(n);
  for (size_t i = 0; i < n; i++) {
    c.links[i].address = addresses[i];
    c.links[i].variant = variants != nullptr ? variants[i] : VARIANT_AUTO;
    c.links[i].mac = 0;
  }
}

inline bool provisioned(const Config &c) { return c.has_admin && c.mqtt_host[0] != '\0'; }

// ---------------------------------------------------------------------------------------------------------------
// Field validation. Each returns nullptr if valid, else a short machine-readable reason.
// ---------------------------------------------------------------------------------------------------------------

// Gateway id = MQTT topic level, MQTT client id and mDNS host name: one DNS label, lowercase.
inline const char *check_gateway_id(const char *s) {
  size_t n = strlen(s);
  if (n == 0 || n > GATEWAY_ID_MAX)
    return "gateway_id_length";
  for (size_t i = 0; i < n; i++) {
    char ch = s[i];
    bool ok = (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') || ch == '-';
    if (!ok)
      return "gateway_id_chars";
  }
  if (s[0] == '-' || s[n - 1] == '-')
    return "gateway_id_dash";
  return nullptr;
}

// Broker host name or IPv4 address (no scheme, no port). Empty is allowed: MQTT stays off.
inline const char *check_host(const char *s) {
  size_t n = strlen(s);
  if (n > HOST_MAX)
    return "mqtt_host_length";
  for (size_t i = 0; i < n; i++) {
    char ch = s[i];
    bool ok = (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9') || ch == '-' ||
              ch == '.';
    if (!ok)
      return "mqtt_host_chars";
  }
  if (n > 0 && (s[0] == '.' || s[0] == '-'))
    return "mqtt_host_chars";
  return nullptr;
}

// Printable ASCII only: the values end up in JSON responses (escaped) and the MQTT CONNECT packet.
inline bool printable_ascii(const char *s, size_t n) {
  for (size_t i = 0; i < n; i++) {
    unsigned char ch = static_cast<unsigned char>(s[i]);
    if (ch < 0x20 || ch > 0x7E)
      return false;
  }
  return true;
}

inline const char *check_link_list(const LinkConfig *links, size_t count, size_t max_links) {
  if (count > max_links || count > MAX_LINKS)
    return "too_many_links";
  for (size_t i = 0; i < count; i++) {
    if (links[i].address > 15)
      return "link_address_range";
    if (links[i].variant > VARIANT_32S)
      return "link_variant";
    if (links[i].mac > 0xFFFFFFFFFFFFULL)
      return "link_mac";
    for (size_t j = 0; j < i; j++) {
      if (links[j].address == links[i].address)
        return "link_address_duplicate";
      if (links[i].mac != 0 && links[j].mac == links[i].mac)
        return "link_mac_duplicate";
    }
  }
  return nullptr;
}

inline const char *validate(const Config &c, size_t max_links) {
  const char *e;
  if ((e = check_gateway_id(c.gateway_id)) != nullptr)
    return e;
  if ((e = check_host(c.mqtt_host)) != nullptr)
    return e;
  if (c.mqtt_port == 0)
    return "mqtt_port";
  if (!printable_ascii(c.mqtt_user, strlen(c.mqtt_user)))
    return "mqtt_user_chars";
  if (!printable_ascii(c.mqtt_pass, strlen(c.mqtt_pass)))
    return "mqtt_password_chars";
  if (c.frame_interval_s < FRAME_INTERVAL_MIN_S || c.frame_interval_s > FRAME_INTERVAL_MAX_S)
    return "frame_interval";
  if ((e = check_link_list(c.links, c.link_count, max_links)) != nullptr)
    return e;
  if (c.has_admin &&
      (c.admin_iterations < PBKDF2_MIN_ITERATIONS || c.admin_iterations > PBKDF2_MAX_ITERATIONS))
    return "admin_iterations";
  return nullptr;
}

// ---------------------------------------------------------------------------------------------------------------
// MAC and key
// ---------------------------------------------------------------------------------------------------------------

inline int hex_nibble(char c) {
  if (c >= '0' && c <= '9')
    return c - '0';
  if (c >= 'a' && c <= 'f')
    return c - 'a' + 10;
  if (c >= 'A' && c <= 'F')
    return c - 'A' + 10;
  return -1;
}

// "AA:BB:CC:DD:EE:FF", "aa-bb-cc-dd-ee-ff" or "aabbccddeeff"; empty or all zero = 0 (link disabled).
inline bool parse_mac(const char *s, size_t n, uint64_t *out) {
  if (n == 0) {
    *out = 0;
    return true;
  }
  uint64_t v = 0;
  int digits = 0;
  if (n == 17) {
    const char sep = s[2];
    if (sep != ':' && sep != '-')
      return false;
    for (size_t i = 0; i < 17; i++) {
      if (i % 3 == 2) {
        if (s[i] != sep)
          return false;
        continue;
      }
      int h = hex_nibble(s[i]);
      if (h < 0)
        return false;
      v = (v << 4) | static_cast<uint64_t>(h);
      digits++;
    }
  } else if (n == 12) {
    for (size_t i = 0; i < 12; i++) {
      int h = hex_nibble(s[i]);
      if (h < 0)
        return false;
      v = (v << 4) | static_cast<uint64_t>(h);
      digits++;
    }
  } else {
    return false;
  }
  if (digits != 12)
    return false;
  *out = v;
  return true;
}

inline void format_mac(uint64_t mac, char out[18]) {
  static const char *const digits = "0123456789ABCDEF";
  for (int i = 0; i < 6; i++) {
    uint8_t b = static_cast<uint8_t>(mac >> (8 * (5 - i)));
    out[3 * i] = digits[b >> 4];
    out[3 * i + 1] = digits[b & 0x0F];
    out[3 * i + 2] = i == 5 ? '\0' : ':';
  }
}

inline bool all_zero(const uint8_t *p, size_t n) {
  uint8_t acc = 0;
  for (size_t i = 0; i < n; i++)
    acc = static_cast<uint8_t>(acc | p[i]);
  return acc == 0;
}

// 64 hex characters (either case), not all zeros
inline bool parse_key_hex(const char *s, size_t n, uint8_t out[KEY_LEN]) {
  if (n != KEY_LEN * 2)
    return false;
  uint8_t tmp[KEY_LEN];
  for (size_t i = 0; i < KEY_LEN; i++) {
    int hi = hex_nibble(s[2 * i]);
    int lo = hex_nibble(s[2 * i + 1]);
    if (hi < 0 || lo < 0) {
      secure_zero(tmp, sizeof(tmp));
      return false;
    }
    tmp[i] = static_cast<uint8_t>((hi << 4) | lo);
  }
  const bool ok = !all_zero(tmp, KEY_LEN);
  if (ok)
    memcpy(out, tmp, KEY_LEN);
  secure_zero(tmp, sizeof(tmp));
  return ok;
}

using Sha256Fn = void (*)(const uint8_t *data, size_t len, uint8_t out[32]);

// Key fingerprint shown instead of the key: the first 8 hex characters of SHA-256(key bytes). The bridge can show
// the same value for its configured key (sha256(bytes.fromhex(key)).hexdigest()[:8]).
inline void key_fingerprint(const uint8_t key[KEY_LEN], Sha256Fn sha256, char out[9]) {
  uint8_t d[32];
  sha256(key, KEY_LEN, d);
  to_hex(d, 4, out);
  secure_zero(d, sizeof(d));
}

// ---------------------------------------------------------------------------------------------------------------
// Admin password: PBKDF2-HMAC-SHA256 with a random salt
// ---------------------------------------------------------------------------------------------------------------

inline const char *check_new_password(const char *pw, size_t n) {
  if (n < ADMIN_PW_MIN)
    return "password_too_short";
  if (n > ADMIN_PW_MAX)
    return "password_too_long";
  // Printable ASCII and UTF-8 bytes; no control characters
  for (size_t i = 0; i < n; i++) {
    unsigned char ch = static_cast<unsigned char>(pw[i]);
    if (ch < 0x20 || ch == 0x7F)
      return "password_chars";
  }
  return nullptr;
}

// PBKDF2 (RFC 8018 §5.2) with HMAC-SHA256 as PRF. salt_len <= 64.
inline bool pbkdf2_hmac_sha256(HmacSha256Fn hmac, const uint8_t *pw, size_t pw_len, const uint8_t *salt,
                               size_t salt_len, uint32_t iterations, uint8_t *out, size_t out_len) {
  if (hmac == nullptr || iterations == 0 || salt_len > 64)
    return false;
  uint8_t block_in[64 + 4];
  uint8_t u[32], t[32];
  uint32_t block = 1;
  size_t done = 0;
  while (done < out_len) {
    memcpy(block_in, salt, salt_len);
    block_in[salt_len] = static_cast<uint8_t>(block >> 24);
    block_in[salt_len + 1] = static_cast<uint8_t>(block >> 16);
    block_in[salt_len + 2] = static_cast<uint8_t>(block >> 8);
    block_in[salt_len + 3] = static_cast<uint8_t>(block);
    hmac(pw, pw_len, block_in, salt_len + 4, u);
    memcpy(t, u, sizeof(t));
    for (uint32_t i = 1; i < iterations; i++) {
      hmac(pw, pw_len, u, sizeof(u), u);
      for (size_t k = 0; k < sizeof(t); k++)
        t[k] ^= u[k];
    }
    size_t take = out_len - done < sizeof(t) ? out_len - done : sizeof(t);
    memcpy(out + done, t, take);
    done += take;
    block++;
  }
  secure_zero(u, sizeof(u));
  secure_zero(t, sizeof(t));
  return true;
}

// PBKDF2-HMAC-SHA256 implementation: the firmware passes an mbedtls-backed one, the tests the reference above.
using Pbkdf2Fn = bool (*)(const uint8_t *pw, size_t pw_len, const uint8_t *salt, size_t salt_len, uint32_t iterations,
                          uint8_t *out, size_t out_len);

// Stores salt + hash. `salt` must come from the hardware RNG.
inline const char *set_admin_password(Config &c, const char *pw, size_t n, const uint8_t salt[SALT_LEN],
                                      Pbkdf2Fn pbkdf2, uint32_t iterations = PBKDF2_ITERATIONS) {
  const char *e = check_new_password(pw, n);
  if (e != nullptr)
    return e;
  uint8_t hash[HASH_LEN];
  if (!pbkdf2(reinterpret_cast<const uint8_t *>(pw), n, salt, SALT_LEN, iterations, hash, sizeof(hash)))
    return "hash_failed";
  memcpy(c.admin_salt, salt, SALT_LEN);
  memcpy(c.admin_hash, hash, HASH_LEN);
  c.admin_iterations = iterations;
  c.has_admin = true;
  secure_zero(hash, sizeof(hash));
  return nullptr;
}

inline bool verify_admin_password(const Config &c, const char *pw, size_t n, Pbkdf2Fn pbkdf2) {
  if (!c.has_admin || n == 0 || n > ADMIN_PW_MAX)
    return false;
  uint8_t hash[HASH_LEN];
  if (!pbkdf2(reinterpret_cast<const uint8_t *>(pw), n, c.admin_salt, SALT_LEN, c.admin_iterations, hash,
              sizeof(hash)))
    return false;
  const bool ok = constant_time_equal(hash, c.admin_hash, HASH_LEN);
  secure_zero(hash, sizeof(hash));
  return ok;
}

// ---------------------------------------------------------------------------------------------------------------
// NVS record: "JKGC" | version | fields | CRC-32 (IEEE, over everything before it). Little endian.
// ---------------------------------------------------------------------------------------------------------------

static constexpr uint8_t RECORD_VERSION = 1;
static constexpr size_t RECORD_MAX = 4 + 1 + 1 + (1 + GATEWAY_ID_MAX) + (1 + HOST_MAX) + 2 + (1 + MQTT_USER_MAX) +
                                     (1 + MQTT_PASS_MAX) + 2 + 1 + MAX_LINKS * 8 + KEY_LEN + SALT_LEN + 4 + HASH_LEN +
                                     4;

inline uint32_t crc32(const uint8_t *d, size_t n) {
  uint32_t c = 0xFFFFFFFFu;
  for (size_t i = 0; i < n; i++) {
    c ^= d[i];
    for (int k = 0; k < 8; k++)
      c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
  }
  return ~c;
}

namespace detail {
struct Writer {
  uint8_t *p;
  size_t cap;
  size_t n{0};
  bool ok{true};
  void u8(uint8_t v) {
    if (n + 1 > cap) {
      ok = false;
      return;
    }
    p[n++] = v;
  }
  void u16(uint16_t v) {
    u8(static_cast<uint8_t>(v));
    u8(static_cast<uint8_t>(v >> 8));
  }
  void u32(uint32_t v) {
    u16(static_cast<uint16_t>(v));
    u16(static_cast<uint16_t>(v >> 16));
  }
  void bytes(const uint8_t *b, size_t len) {
    if (n + len > cap) {
      ok = false;
      return;
    }
    memcpy(p + n, b, len);
    n += len;
  }
  void str(const char *s) {
    size_t len = strlen(s);
    if (len > 255) {
      ok = false;
      return;
    }
    u8(static_cast<uint8_t>(len));
    bytes(reinterpret_cast<const uint8_t *>(s), len);
  }
};

struct Reader {
  const uint8_t *p;
  size_t len;
  size_t n{0};
  bool ok{true};
  uint8_t u8() {
    if (n + 1 > len) {
      ok = false;
      return 0;
    }
    return p[n++];
  }
  uint16_t u16() {
    uint16_t lo = u8();
    uint16_t hi = u8();
    return static_cast<uint16_t>(lo | (hi << 8));
  }
  uint32_t u32() {
    uint32_t lo = u16();
    uint32_t hi = u16();
    return lo | (hi << 16);
  }
  void bytes(uint8_t *out, size_t k) {
    if (n + k > len) {
      ok = false;
      return;
    }
    memcpy(out, p + n, k);
    n += k;
  }
  void str(char *out, size_t cap) {
    size_t k = u8();
    if (!ok || k >= cap || n + k > len) {
      ok = false;
      out[0] = '\0';
      return;
    }
    memcpy(out, p + n, k);
    out[k] = '\0';
    if (memchr(out, '\0', k) != nullptr)
      ok = false;
    n += k;
  }
};
}  // namespace detail

// Returns the record length, 0 if `cap` is too small.
inline size_t encode(const Config &c, uint8_t *out, size_t cap) {
  detail::Writer w{out, cap};
  w.bytes(reinterpret_cast<const uint8_t *>("JKGC"), 4);
  w.u8(RECORD_VERSION);
  w.u8(static_cast<uint8_t>((c.has_admin ? 1 : 0) | (c.has_key ? 2 : 0) | (c.protect_page ? 4 : 0)));
  w.str(c.gateway_id);
  w.str(c.mqtt_host);
  w.u16(c.mqtt_port);
  w.str(c.mqtt_user);
  w.str(c.mqtt_pass);
  w.u16(c.frame_interval_s);
  const uint8_t count = c.link_count > MAX_LINKS ? static_cast<uint8_t>(MAX_LINKS) : c.link_count;
  w.u8(count);
  for (size_t i = 0; i < count; i++) {
    w.u8(c.links[i].address);
    w.u8(c.links[i].variant);
    for (int k = 5; k >= 0; k--)
      w.u8(static_cast<uint8_t>(c.links[i].mac >> (8 * k)));
  }
  w.bytes(c.key, KEY_LEN);
  w.bytes(c.admin_salt, SALT_LEN);
  w.u32(c.admin_iterations);
  w.bytes(c.admin_hash, HASH_LEN);
  if (!w.ok)
    return 0;
  w.u32(crc32(out, w.n));
  return w.ok ? w.n : 0;
}

// Decodes and validates a record. Returns nullptr on success (then `c` holds the config), else the reason;
// on failure `c` is left zeroed.
inline const char *decode(const uint8_t *in, size_t len, Config &c, size_t max_links = MAX_LINKS) {
  secure_zero(&c, sizeof(c));
  if (len < 4 + 1 + 4)
    return "record_short";
  if (memcmp(in, "JKGC", 4) != 0)
    return "record_magic";
  if (in[4] != RECORD_VERSION)
    return "record_version";
  const uint32_t want = static_cast<uint32_t>(in[len - 4]) | (static_cast<uint32_t>(in[len - 3]) << 8) |
                        (static_cast<uint32_t>(in[len - 2]) << 16) | (static_cast<uint32_t>(in[len - 1]) << 24);
  if (crc32(in, len - 4) != want)
    return "record_crc";
  detail::Reader r{in, len - 4};
  r.n = 5;
  const uint8_t flags = r.u8();
  c.has_admin = flags & 1;
  c.has_key = flags & 2;
  c.protect_page = flags & 4;
  r.str(c.gateway_id, sizeof(c.gateway_id));
  r.str(c.mqtt_host, sizeof(c.mqtt_host));
  c.mqtt_port = r.u16();
  r.str(c.mqtt_user, sizeof(c.mqtt_user));
  r.str(c.mqtt_pass, sizeof(c.mqtt_pass));
  c.frame_interval_s = r.u16();
  c.link_count = r.u8();
  if (c.link_count > MAX_LINKS) {
    secure_zero(&c, sizeof(c));
    return "record_links";
  }
  for (size_t i = 0; i < c.link_count; i++) {
    c.links[i].address = r.u8();
    c.links[i].variant = r.u8();
    uint64_t mac = 0;
    for (int k = 0; k < 6; k++)
      mac = (mac << 8) | r.u8();
    c.links[i].mac = mac;
  }
  r.bytes(c.key, KEY_LEN);
  r.bytes(c.admin_salt, SALT_LEN);
  c.admin_iterations = r.u32();
  r.bytes(c.admin_hash, HASH_LEN);
  if (!r.ok || r.n != r.len) {
    secure_zero(&c, sizeof(c));
    return "record_layout";
  }
  if (c.has_key && all_zero(c.key, KEY_LEN)) {
    secure_zero(&c, sizeof(c));
    return "record_key";
  }
  const char *e = validate(c, max_links);
  if (e != nullptr) {
    secure_zero(&c, sizeof(c));
    return e;
  }
  return nullptr;
}

// ---------------------------------------------------------------------------------------------------------------
// Web app helpers: form bodies, cookies, origin, sessions, login rate limit
// ---------------------------------------------------------------------------------------------------------------

enum class FormResult : uint8_t { MISSING, OK, BAD };

// Looks up `key` in an application/x-www-form-urlencoded body and URL-decodes its value into `out` (NUL-terminated).
// BAD: malformed escape, a decoded NUL or control character, or the value does not fit.
inline FormResult form_get(const char *body, size_t len, const char *key, char *out, size_t cap,
                           size_t *out_len = nullptr) {
  const size_t klen = strlen(key);
  size_t i = 0;
  while (i < len) {
    size_t end = i;
    while (end < len && body[end] != '&')
      end++;
    size_t eq = i;
    while (eq < end && body[eq] != '=')
      eq++;
    if (eq - i == klen && memcmp(body + i, key, klen) == 0) {
      size_t o = 0;
      for (size_t p = (eq < end ? eq + 1 : end); p < end; p++) {
        char ch = body[p];
        if (ch == '+') {
          ch = ' ';
        } else if (ch == '%') {
          if (p + 2 >= end)
            return FormResult::BAD;
          int hi = hex_nibble(body[p + 1]);
          int lo = hex_nibble(body[p + 2]);
          if (hi < 0 || lo < 0)
            return FormResult::BAD;
          ch = static_cast<char>((hi << 4) | lo);
          p += 2;
        }
        if (static_cast<unsigned char>(ch) < 0x20 || ch == 0x7F)
          return FormResult::BAD;
        if (o + 1 >= cap)
          return FormResult::BAD;
        out[o++] = ch;
      }
      out[o] = '\0';
      if (out_len != nullptr)
        *out_len = o;
      return FormResult::OK;
    }
    i = end + 1;
  }
  return FormResult::MISSING;
}

inline bool parse_uint(const char *s, uint32_t max, uint32_t *out) {
  if (*s == '\0')
    return false;
  uint64_t v = 0;
  for (; *s; s++) {
    if (*s < '0' || *s > '9')
      return false;
    v = v * 10 + static_cast<uint64_t>(*s - '0');
    if (v > max)
      return false;
  }
  *out = static_cast<uint32_t>(v);
  return true;
}

inline bool parse_variant(const char *s, uint8_t *out) {
  if (strcmp(s, "auto") == 0)
    *out = VARIANT_AUTO;
  else if (strcmp(s, "24S") == 0)
    *out = VARIANT_24S;
  else if (strcmp(s, "32S") == 0)
    *out = VARIANT_32S;
  else
    return false;
  return true;
}

inline const char *variant_name(uint8_t v) {
  return v == VARIANT_24S ? "24S" : (v == VARIANT_32S ? "32S" : "auto");
}

// Applies the settings form to `c` (fields that are absent stay unchanged) and validates the result.
// Fields: gateway_id, mqtt_host, mqtt_port, mqtt_user, mqtt_password (empty = keep), mqtt_password_clear=1,
// frame_interval (s), protect_page=0|1, link_count, link<i>_addr, link<i>_mac, link<i>_variant (auto|24S|32S).
// Secrets (admin password, command key) are not settable here. Returns nullptr or the reason; on failure `c` may be
// partially modified, so callers apply the form to a copy.
inline const char *apply_form(Config &c, const char *body, size_t len, size_t max_links) {
  char v[MQTT_PASS_MAX + 2];
  FormResult r;
  uint32_t n;
  if ((r = form_get(body, len, "gateway_id", v, GATEWAY_ID_MAX + 1)) == FormResult::BAD)
    return "gateway_id_length";
  if (r == FormResult::OK)
    copy_str(c.gateway_id, sizeof(c.gateway_id), v);
  if ((r = form_get(body, len, "mqtt_host", v, HOST_MAX + 1)) == FormResult::BAD)
    return "mqtt_host_length";
  if (r == FormResult::OK)
    copy_str(c.mqtt_host, sizeof(c.mqtt_host), v);
  if ((r = form_get(body, len, "mqtt_port", v, 8)) == FormResult::BAD)
    return "mqtt_port";
  if (r == FormResult::OK) {
    if (!parse_uint(v, 65535, &n) || n == 0)
      return "mqtt_port";
    c.mqtt_port = static_cast<uint16_t>(n);
  }
  if ((r = form_get(body, len, "mqtt_user", v, MQTT_USER_MAX + 1)) == FormResult::BAD)
    return "mqtt_user_length";
  if (r == FormResult::OK)
    copy_str(c.mqtt_user, sizeof(c.mqtt_user), v);
  if ((r = form_get(body, len, "mqtt_password", v, MQTT_PASS_MAX + 1)) == FormResult::BAD) {
    secure_zero(v, sizeof(v));
    return "mqtt_password_length";
  }
  if (r == FormResult::OK && v[0] != '\0')
    copy_str(c.mqtt_pass, sizeof(c.mqtt_pass), v);
  secure_zero(v, sizeof(v));
  if (form_get(body, len, "mqtt_password_clear", v, 4) == FormResult::OK && strcmp(v, "1") == 0)
    secure_zero(c.mqtt_pass, sizeof(c.mqtt_pass));
  if ((r = form_get(body, len, "frame_interval", v, 8)) == FormResult::BAD)
    return "frame_interval";
  if (r == FormResult::OK) {
    if (!parse_uint(v, FRAME_INTERVAL_MAX_S, &n))
      return "frame_interval";
    c.frame_interval_s = static_cast<uint16_t>(n);
  }
  if ((r = form_get(body, len, "protect_page", v, 4)) == FormResult::BAD)
    return "protect_page";
  if (r == FormResult::OK) {
    if (strcmp(v, "1") != 0 && strcmp(v, "0") != 0)
      return "protect_page";
    c.protect_page = v[0] == '1';
  }
  if ((r = form_get(body, len, "link_count", v, 4)) == FormResult::BAD)
    return "too_many_links";
  if (r == FormResult::OK) {
    if (!parse_uint(v, MAX_LINKS, &n) || n > max_links)
      return "too_many_links";
    for (size_t i = c.link_count; i < n; i++)
      c.links[i] = LinkConfig{0, VARIANT_AUTO, 0};
    c.link_count = static_cast<uint8_t>(n);
  }
  for (size_t i = 0; i < c.link_count; i++) {
    char key[32];
    snprintf(key, sizeof(key), "link%u_addr", static_cast<unsigned>(i));
    if ((r = form_get(body, len, key, v, 4)) == FormResult::BAD)
      return "link_address_range";
    if (r == FormResult::OK) {
      if (!parse_uint(v, 15, &n))
        return "link_address_range";
      c.links[i].address = static_cast<uint8_t>(n);
    }
    snprintf(key, sizeof(key), "link%u_mac", static_cast<unsigned>(i));
    size_t mlen = 0;
    if ((r = form_get(body, len, key, v, 18, &mlen)) == FormResult::BAD)
      return "link_mac";
    if (r == FormResult::OK) {
      uint64_t mac;
      if (!parse_mac(v, mlen, &mac))
        return "link_mac";
      c.links[i].mac = mac;
    }
    snprintf(key, sizeof(key), "link%u_variant", static_cast<unsigned>(i));
    if ((r = form_get(body, len, key, v, 5)) == FormResult::BAD)
      return "link_variant";
    if (r == FormResult::OK && !parse_variant(v, &c.links[i].variant))
      return "link_variant";
  }
  return validate(c, max_links);
}

// Writes `s` as JSON string content (without quotes), escaping quotes, backslashes and control characters.
// Returns false if it does not fit (out is then truncated but NUL-terminated).
inline bool json_escape(const char *s, char *out, size_t cap) {
  size_t o = 0;
  for (; *s; s++) {
    unsigned char ch = static_cast<unsigned char>(*s);
    char tmp[7];
    size_t k;
    if (ch == '"' || ch == '\\') {
      tmp[0] = '\\';
      tmp[1] = static_cast<char>(ch);
      k = 2;
    } else if (ch < 0x20) {
      snprintf(tmp, sizeof(tmp), "\\u%04x", ch);
      k = 6;
    } else {
      tmp[0] = static_cast<char>(ch);
      k = 1;
    }
    if (o + k + 1 > cap) {
      out[o] = '\0';
      return false;
    }
    memcpy(out + o, tmp, k);
    o += k;
  }
  out[o] = '\0';
  return true;
}

// Cookie header "a=1; jkgw_s=abc; b=2" -> value of `name`
inline bool cookie_value(const char *hdr, size_t len, const char *name, char *out, size_t cap) {
  const size_t nlen = strlen(name);
  size_t i = 0;
  while (i < len) {
    while (i < len && (hdr[i] == ' ' || hdr[i] == ';'))
      i++;
    size_t end = i;
    while (end < len && hdr[end] != ';')
      end++;
    if (end - i > nlen && memcmp(hdr + i, name, nlen) == 0 && hdr[i + nlen] == '=') {
      size_t vlen = end - (i + nlen + 1);
      while (vlen > 0 && hdr[i + nlen + vlen] == ' ')
        vlen--;
      if (vlen + 1 > cap)
        return false;
      memcpy(out, hdr + i + nlen + 1, vlen);
      out[vlen] = '\0';
      return true;
    }
    i = end;
  }
  return false;
}

// CSRF defence for state-changing requests: a browser always sends Origin on fetch() POSTs; it must name this host.
// Without Origin, a Referer must point at this host. Without either (curl, scripts) the request is allowed: those
// clients carry no ambient browser credentials, and the session cookie + CSRF token are still required.
inline bool same_origin(const char *origin, size_t origin_len, const char *referer, size_t referer_len,
                        const char *host, size_t host_len) {
  auto matches = [&](const char *u, size_t n, bool prefix) {
    size_t skip;
    if (n >= 7 && memcmp(u, "http://", 7) == 0)
      skip = 7;
    else if (n >= 8 && memcmp(u, "https://", 8) == 0)
      skip = 8;
    else
      return false;
    if (host_len == 0 || n - skip < host_len || memcmp(u + skip, host, host_len) != 0)
      return false;
    if (n - skip == host_len)
      return true;
    return prefix && u[skip + host_len] == '/';
  };
  if (origin_len > 0)
    return matches(origin, origin_len, false);
  if (referer_len > 0)
    return matches(referer, referer_len, true);
  return true;
}

// mDNS host name: the gateway id once the gateway is set up (MQTT broker saved), else "<node name>-setup". A new
// board must never announce the shared default name: mDNS resolves the clash by renaming the gateway already in use
// (name -> name-2), which can then collide with a second gateway's id.
static constexpr const char *SETUP_NAME_SUFFIX = "-setup";
static constexpr size_t MDNS_NAME_MAX = 63;  // one DNS label
inline void mdns_name(const Config &c, const char *node_name, char *out, size_t cap) {
  if (c.mqtt_host[0] != '\0') {
    snprintf(out, cap, "%s", c.gateway_id);
  } else {
    snprintf(out, cap, "%.*s%s", static_cast<int>(MDNS_NAME_MAX - strlen(SETUP_NAME_SUFFIX)), node_name,
             SETUP_NAME_SUFFIX);
  }
}

// DNS-rebinding defence for the admin app: the Host header must be an IP literal or the gateway's own name
// (`<name>` or `<name>.local`, name = gateway id, the mDNS name or the firmware's node name). A page on attacker.example whose DNS
// record is switched to the gateway's address sends Host: attacker.example and is refused - that matters most in
// setup mode, where no password protects the first request. Other DNS names (router-assigned) are refused too.
inline bool host_allowed(const char *host, size_t n, const char *gateway_id, const char *node_name,
                         const char *mdns_name = nullptr) {
  if (n == 0)
    return false;
  if (host[0] == '[')
    return true;  // IPv6 literal
  // Strip ":port"
  size_t end = n;
  for (size_t i = n; i > 0; i--) {
    if (host[i - 1] == ':') {
      end = i - 1;
      break;
    }
    if (host[i - 1] < '0' || host[i - 1] > '9')
      break;
  }
  if (end == 0)
    return false;
  // IPv4 literal
  int parts = 0, digits = 0, value = 0;
  bool ipv4 = true;
  for (size_t i = 0; i <= end && ipv4; i++) {
    if (i == end || host[i] == '.') {
      if (digits == 0 || value > 255)
        ipv4 = false;
      parts++;
      digits = 0;
      value = 0;
    } else if (host[i] >= '0' && host[i] <= '9' && digits < 3) {
      value = value * 10 + (host[i] - '0');
      digits++;
    } else {
      ipv4 = false;
    }
  }
  if (ipv4 && parts == 4)
    return true;
  auto is_name = [&](const char *name) {
    const size_t k = strlen(name);
    if (k == 0 || k > end)
      return false;
    for (size_t i = 0; i < k; i++) {
      char a = host[i];
      if (a >= 'A' && a <= 'Z')
        a = static_cast<char>(a - 'A' + 'a');
      if (a != name[i])
        return false;
    }
    if (end == k)
      return true;
    if (end == k + 6 || (end == k + 7 && host[end - 1] == '.')) {
      const char *suffix = ".local.";
      for (size_t i = 0; i < end - k; i++) {
        char a = host[k + i];
        if (a >= 'A' && a <= 'Z')
          a = static_cast<char>(a - 'A' + 'a');
        if (a != suffix[i])
          return false;
      }
      return true;
    }
    return false;
  };
  return is_name(gateway_id) || (node_name != nullptr && is_name(node_name)) ||
         (mdns_name != nullptr && is_name(mdns_name));
}

// Login rate limit: the first FREE_FAILURES wrong passwords cost nothing extra (PBKDF2 already takes a while);
// after that every failure locks login for 1 s, 2 s, 4 s ... up to 5 min. A success resets it. It is global, not per
// client: one LAN client can lock the admin out for at most 5 minutes at a time.
class LoginLimiter {
 public:
  static constexpr uint32_t FREE_FAILURES = 3;
  static constexpr uint64_t MAX_LOCK_MS = 300000;
  uint64_t blocked_for(uint64_t now_ms) const { return now_ms < until_ms_ ? until_ms_ - now_ms : 0; }
  void failure(uint64_t now_ms) {
    failures_++;
    if (failures_ >= FREE_FAILURES) {
      uint32_t shift = failures_ - FREE_FAILURES;
      uint64_t lock = shift >= 9 ? MAX_LOCK_MS : (1000ULL << shift);
      if (lock > MAX_LOCK_MS)
        lock = MAX_LOCK_MS;
      until_ms_ = now_ms + lock;
    }
  }
  void success() {
    failures_ = 0;
    until_ms_ = 0;
  }
  uint32_t failures() const { return failures_; }

 private:
  uint32_t failures_{0};
  uint64_t until_ms_{0};
};

// Login sessions: a random token (cookie, HttpOnly, SameSite=Strict) plus a random CSRF token that the page sends
// as X-CSRF-Token on every POST. Kept in RAM only: a reboot logs everyone out.
struct Session {
  char token[33];
  char csrf[33];
  uint64_t created_ms;
  uint64_t last_ms;
  bool used;
};

class Sessions {
 public:
  static constexpr size_t SLOTS = 3;
  static constexpr uint64_t IDLE_MS = 15ULL * 60 * 1000;
  static constexpr uint64_t MAX_AGE_MS = 12ULL * 3600 * 1000;

  // `rnd` = 32 bytes from the hardware RNG. Replaces the least recently used slot.
  const Session &create(const uint8_t rnd[32], uint64_t now_ms) {
    Session *slot = &s_[0];
    for (auto &s : s_) {
      if (!s.used) {
        slot = &s;
        break;
      }
      if (s.last_ms < slot->last_ms)
        slot = &s;
    }
    to_hex(rnd, 16, slot->token);
    to_hex(rnd + 16, 16, slot->csrf);
    slot->created_ms = now_ms;
    slot->last_ms = now_ms;
    slot->used = true;
    return *slot;
  }

  // Finds a live session by cookie token (constant-time compare) and refreshes its idle timer.
  Session *find(const char *token, size_t len, uint64_t now_ms) {
    if (len != 32)
      return nullptr;
    Session *hit = nullptr;
    for (auto &s : s_) {
      if (!s.used)
        continue;
      if (now_ms - s.last_ms > IDLE_MS || now_ms - s.created_ms > MAX_AGE_MS) {
        secure_zero(&s, sizeof(s));
        continue;
      }
      if (constant_time_equal(reinterpret_cast<const uint8_t *>(s.token), reinterpret_cast<const uint8_t *>(token),
                              32))
        hit = &s;
    }
    if (hit != nullptr)
      hit->last_ms = now_ms;
    return hit;
  }

  static bool csrf_ok(const Session &s, const char *hdr, size_t len) {
    return len == 32 &&
           constant_time_equal(reinterpret_cast<const uint8_t *>(s.csrf), reinterpret_cast<const uint8_t *>(hdr), 32);
  }

  void remove(Session *s) {
    if (s != nullptr)
      secure_zero(s, sizeof(*s));
  }
  void clear() { secure_zero(s_, sizeof(s_)); }

 private:
  Session s_[SLOTS]{};
};

}  // namespace cfg
}  // namespace jkgw
