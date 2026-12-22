// Host unit tests for config_core.h (runtime configuration, NVS record, admin password, sessions, web helpers).
#include "../config_core.h"
#include "sha256_ref.h"

#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

using namespace jkgw;
using namespace jkgw::cfg;

static int g_failures = 0;
static int g_checks = 0;
#define CHECK(cond)                                                   \
  do {                                                                \
    g_checks++;                                                       \
    if (!(cond)) {                                                    \
      g_failures++;                                                   \
      fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
    }                                                                 \
  } while (0)
#define CHECK_STR(a, b)                                                                          \
  do {                                                                                           \
    g_checks++;                                                                                  \
    const char *_a = (a);                                                                        \
    const char *_b = (b);                                                                        \
    if ((_a == nullptr) != (_b == nullptr) || (_a && strcmp(_a, _b) != 0)) {                     \
      g_failures++;                                                                              \
      fprintf(stderr, "FAIL %s:%d: got '%s' want '%s'\n", __FILE__, __LINE__, _a ? _a : "(null)", \
              _b ? _b : "(null)");                                                               \
    }                                                                                            \
  } while (0)

static std::string tohex(const uint8_t *d, size_t n) {
  std::string s(n * 2, '0');
  to_hex(d, n, &s[0]);
  return s;
}

static bool ref_pbkdf2(const uint8_t *pw, size_t pw_len, const uint8_t *salt, size_t salt_len, uint32_t it,
                       uint8_t *out, size_t out_len) {
  return pbkdf2_hmac_sha256(sha256ref::hmac, pw, pw_len, salt, salt_len, it, out, out_len);
}

static const uint8_t DEFAULT_ADDR[6] = {0, 2, 3, 4, 5, 6};

static Config sample() {
  Config c;
  set_defaults(c, DEFAULT_ADDR, nullptr, 6);
  copy_str(c.gateway_id, sizeof(c.gateway_id), "garage-gw");
  copy_str(c.mqtt_host, sizeof(c.mqtt_host), "192.0.2.10");
  c.mqtt_port = 1884;
  copy_str(c.mqtt_user, sizeof(c.mqtt_user), "jk");
  copy_str(c.mqtt_pass, sizeof(c.mqtt_pass), "p\"w\\d");
  c.frame_interval_s = 7;
  c.protect_page = true;
  c.links[0].mac = 0xC8478C112233ULL;
  c.links[1].mac = 0xC8478C112234ULL;
  c.links[1].variant = VARIANT_32S;
  for (size_t i = 0; i < KEY_LEN; i++)
    c.key[i] = static_cast<uint8_t>(i + 1);
  c.has_key = true;
  uint8_t salt[SALT_LEN];
  for (size_t i = 0; i < SALT_LEN; i++)
    salt[i] = static_cast<uint8_t>(0xA0 + i);
  CHECK(set_admin_password(c, "correct horse", 13, salt, ref_pbkdf2, 1000) == nullptr);
  return c;
}

static void test_pbkdf2_vectors() {
  // RFC 7914 §11 PBKDF2-HMAC-SHA256 test vectors
  uint8_t out[64];
  CHECK(pbkdf2_hmac_sha256(sha256ref::hmac, reinterpret_cast<const uint8_t *>("passwd"), 6,
                           reinterpret_cast<const uint8_t *>("salt"), 4, 1, out, 64));
  CHECK(tohex(out, 64) ==
        "55ac046e56e3089fec1691c22544b605f94185216dde0465e68b9d57c20dacbc49ca9cccf179b645991664b39d77ef317c71b845b1e30bd5"
        "09112041d3a19783");
  CHECK(pbkdf2_hmac_sha256(sha256ref::hmac, reinterpret_cast<const uint8_t *>("Password"), 8,
                           reinterpret_cast<const uint8_t *>("NaCl"), 4, 80000, out, 64));
  CHECK(tohex(out, 64) ==
        "4ddcd8f60b98be21830cee5ef22701f9641a4418d04c0414aeff08876b34ab56a1d425a1225833549adb841b51c9b3176a272bdebba1d078"
        "478f62b397f33c8d");
  // Widely published 32-byte vector (password/salt/4096), cross-checked with Python hashlib.pbkdf2_hmac
  CHECK(pbkdf2_hmac_sha256(sha256ref::hmac, reinterpret_cast<const uint8_t *>("password"), 8,
                           reinterpret_cast<const uint8_t *>("salt"), 4, 4096, out, 32));
  CHECK(tohex(out, 32) == "c5e478d59288c841aa530db6845c4c8d962893a001ce4e11a4963873aa98134a");
  CHECK(!pbkdf2_hmac_sha256(sha256ref::hmac, out, 1, out, 1, 0, out, 32));
}

static void test_password() {
  CHECK_STR(check_new_password("short", 5), "password_too_short");
  CHECK_STR(check_new_password("123456789", 9), "password_too_short");
  CHECK_STR(check_new_password("1234567890", 10), nullptr);
  std::string longpw(65, 'x');
  CHECK_STR(check_new_password(longpw.data(), longpw.size()), "password_too_long");
  CHECK_STR(check_new_password("abcdefghij\n", 11), "password_chars");

  Config c = sample();
  CHECK(c.has_admin);
  CHECK(c.admin_iterations == 1000);
  CHECK(!all_zero(c.admin_hash, HASH_LEN));
  CHECK(verify_admin_password(c, "correct horse", 13, ref_pbkdf2));
  CHECK(!verify_admin_password(c, "correct hors", 12, ref_pbkdf2));
  CHECK(!verify_admin_password(c, "correct horsE", 13, ref_pbkdf2));
  CHECK(!verify_admin_password(c, "", 0, ref_pbkdf2));
  // The stored hash is PBKDF2(password, salt, iterations)
  uint8_t h[32];
  ref_pbkdf2(reinterpret_cast<const uint8_t *>("correct horse"), 13, c.admin_salt, SALT_LEN, 1000, h, 32);
  CHECK(memcmp(h, c.admin_hash, 32) == 0);
  // A too-short new password leaves the old hash untouched
  uint8_t before[HASH_LEN];
  memcpy(before, c.admin_hash, HASH_LEN);
  uint8_t salt2[SALT_LEN] = {1};
  CHECK_STR(set_admin_password(c, "short", 5, salt2, ref_pbkdf2), "password_too_short");
  CHECK(memcmp(before, c.admin_hash, HASH_LEN) == 0);
  // No admin: nothing verifies
  Config d;
  set_defaults(d, DEFAULT_ADDR, nullptr, 6);
  CHECK(!verify_admin_password(d, "correct horse", 13, ref_pbkdf2));
  // Same password, different salt -> different hash
  Config e = sample();
  uint8_t salt3[SALT_LEN] = {9, 9, 9};
  CHECK(set_admin_password(e, "correct horse", 13, salt3, ref_pbkdf2, 1000) == nullptr);
  CHECK(memcmp(e.admin_hash, c.admin_hash, HASH_LEN) != 0);
}

static void test_record_roundtrip() {
  Config c = sample();
  uint8_t buf[RECORD_MAX];
  size_t n = encode(c, buf, sizeof(buf));
  CHECK(n > 0 && n <= RECORD_MAX);
  CHECK(memcmp(buf, "JKGC", 4) == 0);
  CHECK(buf[4] == RECORD_VERSION);
  Config d;
  CHECK_STR(decode(buf, n, d), nullptr);
  CHECK(strcmp(d.gateway_id, "garage-gw") == 0);
  CHECK(strcmp(d.mqtt_host, "192.0.2.10") == 0);
  CHECK(d.mqtt_port == 1884);
  CHECK(strcmp(d.mqtt_user, "jk") == 0);
  CHECK(strcmp(d.mqtt_pass, "p\"w\\d") == 0);
  CHECK(d.frame_interval_s == 7);
  CHECK(d.protect_page && d.has_key && d.has_admin);
  CHECK(d.link_count == 6);
  CHECK(d.links[0].address == 0 && d.links[0].mac == 0xC8478C112233ULL);
  CHECK(d.links[1].address == 2 && d.links[1].variant == VARIANT_32S);
  CHECK(d.links[5].address == 6 && d.links[5].mac == 0);
  CHECK(memcmp(d.key, c.key, KEY_LEN) == 0);
  CHECK(memcmp(d.admin_salt, c.admin_salt, SALT_LEN) == 0);
  CHECK(memcmp(d.admin_hash, c.admin_hash, HASH_LEN) == 0);
  CHECK(d.admin_iterations == 1000);
  CHECK(verify_admin_password(d, "correct horse", 13, ref_pbkdf2));

  // Every single-bit flip is detected (CRC or structure)
  int undetected = 0;
  for (size_t i = 0; i < n; i++) {
    for (int b = 0; b < 8; b++) {
      buf[i] ^= static_cast<uint8_t>(1 << b);
      Config x;
      if (decode(buf, n, x) == nullptr)
        undetected++;
      buf[i] ^= static_cast<uint8_t>(1 << b);
    }
  }
  CHECK(undetected == 0);
  // Truncation and trailing garbage
  Config x;
  CHECK(decode(buf, n - 1, x) != nullptr);
  CHECK(decode(buf, 3, x) != nullptr);
  CHECK_STR(decode(buf, 0, x), "record_short");
  // Wrong version (with a matching CRC) is refused explicitly
  std::vector<uint8_t> v(buf, buf + n);
  v[4] = 2;
  uint32_t crc = crc32(v.data(), n - 4);
  v[n - 4] = static_cast<uint8_t>(crc);
  v[n - 3] = static_cast<uint8_t>(crc >> 8);
  v[n - 2] = static_cast<uint8_t>(crc >> 16);
  v[n - 1] = static_cast<uint8_t>(crc >> 24);
  CHECK_STR(decode(v.data(), n, x), "record_version");
  // Wrong magic
  v[4] = RECORD_VERSION;
  v[0] = 'X';
  CHECK_STR(decode(v.data(), n, x), "record_magic");
  // On failure the output holds no secrets
  CHECK(all_zero(x.key, KEY_LEN) && x.mqtt_pass[0] == '\0');
  // CRC-32 check value
  CHECK(crc32(reinterpret_cast<const uint8_t *>("123456789"), 9) == 0xCBF43926u);
  // Buffer too small
  CHECK(encode(c, buf, 10) == 0);
  // Defaults round-trip (setup mode record: nothing set)
  Config def;
  set_defaults(def, DEFAULT_ADDR, nullptr, 6);
  n = encode(def, buf, sizeof(buf));
  CHECK(n > 0);
  CHECK_STR(decode(buf, n, x), nullptr);
  CHECK(!x.has_admin && !x.has_key && x.mqtt_host[0] == '\0' && strcmp(x.gateway_id, DEFAULT_GATEWAY_ID) == 0);
  CHECK(!provisioned(x));
  CHECK(provisioned(c));
  // A record with more links than this firmware has is refused (caller falls back)
  n = encode(c, buf, sizeof(buf));
  CHECK_STR(decode(buf, n, x, 4), "too_many_links");
}

static Config encode_tamper(Config c, const char **reason) {
  // Re-encode a config that bypassed validation and check decode refuses it
  uint8_t buf[RECORD_MAX];
  size_t n = encode(c, buf, sizeof(buf));
  Config out;
  *reason = decode(buf, n, out);
  return out;
}

static void test_record_validation() {
  const char *r;
  Config c = sample();
  c.links[2].address = 0;  // duplicate of link 0
  encode_tamper(c, &r);
  CHECK_STR(r, "link_address_duplicate");
  c = sample();
  c.links[3].mac = c.links[0].mac;
  encode_tamper(c, &r);
  CHECK_STR(r, "link_mac_duplicate");
  c = sample();
  c.links[0].address = 16;
  encode_tamper(c, &r);
  CHECK_STR(r, "link_address_range");
  c = sample();
  c.admin_iterations = 10;
  encode_tamper(c, &r);
  CHECK_STR(r, "admin_iterations");
  c = sample();
  memset(c.key, 0, KEY_LEN);
  encode_tamper(c, &r);
  CHECK_STR(r, "record_key");
  c = sample();
  c.frame_interval_s = 0;
  encode_tamper(c, &r);
  CHECK_STR(r, "frame_interval");
  c = sample();
  copy_str(c.gateway_id, sizeof(c.gateway_id), "Bad_ID");
  encode_tamper(c, &r);
  CHECK_STR(r, "gateway_id_chars");
}

static void test_field_checks() {
  CHECK_STR(check_gateway_id("jk-ble-gateway"), nullptr);
  CHECK_STR(check_gateway_id("gw1"), nullptr);
  CHECK_STR(check_gateway_id(""), "gateway_id_length");
  CHECK_STR(check_gateway_id("-gw"), "gateway_id_dash");
  CHECK_STR(check_gateway_id("gw-"), "gateway_id_dash");
  CHECK_STR(check_gateway_id("gw_1"), "gateway_id_chars");
  CHECK_STR(check_gateway_id("GW"), "gateway_id_chars");
  CHECK_STR(check_gateway_id("gw/1"), "gateway_id_chars");
  CHECK_STR(check_gateway_id("gw+#"), "gateway_id_chars");
  CHECK_STR(check_gateway_id(std::string(33, 'a').c_str()), "gateway_id_length");
  CHECK_STR(check_host("homeassistant.local"), nullptr);
  CHECK_STR(check_host("192.168.1.2"), nullptr);
  CHECK_STR(check_host(""), nullptr);
  CHECK_STR(check_host("mqtt://x"), "mqtt_host_chars");
  CHECK_STR(check_host("host:1883"), "mqtt_host_chars");
  CHECK_STR(check_host(".x"), "mqtt_host_chars");
  CHECK_STR(check_host(std::string(64, 'a').c_str()), "mqtt_host_length");
}

static void test_mac() {
  uint64_t m = 1;
  CHECK(parse_mac("C8:47:8C:11:22:33", 17, &m) && m == 0xC8478C112233ULL);
  CHECK(parse_mac("c8-47-8c-11-22-33", 17, &m) && m == 0xC8478C112233ULL);
  CHECK(parse_mac("c8478c112233", 12, &m) && m == 0xC8478C112233ULL);
  CHECK(parse_mac("", 0, &m) && m == 0);
  CHECK(parse_mac("00:00:00:00:00:00", 17, &m) && m == 0);
  CHECK(!parse_mac("C8:47:8C:11:22", 14, &m));
  CHECK(!parse_mac("C8:47-8C:11:22:33", 17, &m));
  CHECK(!parse_mac("C8:47:8C:11:22:3G", 17, &m));
  CHECK(!parse_mac("C8.47.8C.11.22.33", 17, &m));
  CHECK(!parse_mac("c8478c11223", 11, &m));
  char out[18];
  format_mac(0xC8478C112233ULL, out);
  CHECK(strcmp(out, "C8:47:8C:11:22:33") == 0);
  format_mac(0, out);
  CHECK(strcmp(out, "00:00:00:00:00:00") == 0);
}

static void sha(const uint8_t *d, size_t n, uint8_t out[32]) { sha256ref::sha256(d, n, out); }

static void test_key() {
  uint8_t k[KEY_LEN];
  const char *hex = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f";
  CHECK(parse_key_hex(hex, 64, k));
  CHECK(k[0] == 0 && k[31] == 31);
  CHECK(parse_key_hex("000102030405060708090A0B0C0D0E0F101112131415161718191A1B1C1D1E1F", 64, k));
  CHECK(k[10] == 10);
  CHECK(!parse_key_hex(std::string(64, '0').c_str(), 64, k));  // all zero
  CHECK(!parse_key_hex(hex, 63, k));
  CHECK(!parse_key_hex("zz0102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f", 64, k));
  char fp[9];
  parse_key_hex(hex, 64, k);
  key_fingerprint(k, sha, fp);
  // python3: hashlib.sha256(bytes(range(32))).hexdigest()[:8]
  CHECK(strcmp(fp, "630dcd29") == 0);
  // Key formatting for the one-time display: 64 lowercase hex characters
  char shown[65];
  to_hex(k, KEY_LEN, shown);
  CHECK(strcmp(shown, hex) == 0);
}

static void test_form() {
  const char *body = "gateway_id=gw-2&mqtt_host=broker.lan&mqtt_port=8883&mqtt_user=u%20x&mqtt_password=a%26b%3Dc+d"
                     "&frame_interval=10&protect_page=1&link_count=2&link0_addr=1&link0_mac=c8%3A47%3A8c%3A11%3A22%3A33"
                     "&link0_variant=24S&link1_addr=9&link1_mac=&link1_variant=auto";
  char v[80];
  size_t n;
  CHECK(form_get(body, strlen(body), "mqtt_password", v, sizeof(v), &n) == FormResult::OK);
  CHECK(strcmp(v, "a&b=c d") == 0 && n == 7);
  CHECK(form_get(body, strlen(body), "mqtt_pass", v, sizeof(v)) == FormResult::MISSING);
  CHECK(form_get(body, strlen(body), "link1_mac", v, sizeof(v), &n) == FormResult::OK && n == 0);
  CHECK(form_get("a=%2", 4, "a", v, sizeof(v)) == FormResult::BAD);
  CHECK(form_get("a=%zz", 5, "a", v, sizeof(v)) == FormResult::BAD);
  CHECK(form_get("a=%00", 5, "a", v, sizeof(v)) == FormResult::BAD);
  CHECK(form_get("a=%0a", 5, "a", v, sizeof(v)) == FormResult::BAD);
  CHECK(form_get("a=12345", 7, "a", v, 5) == FormResult::BAD);
  CHECK(form_get("a=1234", 6, "a", v, 5) == FormResult::OK);
  CHECK(form_get("a", 1, "a", v, 5) == FormResult::OK && v[0] == '\0');

  Config c = sample();
  CHECK_STR(apply_form(c, body, strlen(body), 6), nullptr);
  CHECK(strcmp(c.gateway_id, "gw-2") == 0);
  CHECK(strcmp(c.mqtt_host, "broker.lan") == 0 && c.mqtt_port == 8883);
  CHECK(strcmp(c.mqtt_user, "u x") == 0 && strcmp(c.mqtt_pass, "a&b=c d") == 0);
  CHECK(c.frame_interval_s == 10 && c.protect_page);
  CHECK(c.link_count == 2);
  CHECK(c.links[0].address == 1 && c.links[0].mac == 0xC8478C112233ULL && c.links[0].variant == VARIANT_24S);
  CHECK(c.links[1].address == 9 && c.links[1].mac == 0 && c.links[1].variant == VARIANT_AUTO);
  // Admin hash and key are untouched by the settings form
  Config ref = sample();
  CHECK(memcmp(c.admin_hash, ref.admin_hash, HASH_LEN) == 0 && memcmp(c.key, ref.key, KEY_LEN) == 0);

  // Empty password keeps the stored one; clear flag removes it
  c = sample();
  CHECK_STR(apply_form(c, "mqtt_password=", 14, 6), nullptr);
  CHECK(strcmp(c.mqtt_pass, "p\"w\\d") == 0);
  CHECK_STR(apply_form(c, "mqtt_password_clear=1", 21, 6), nullptr);
  CHECK(c.mqtt_pass[0] == '\0');

  // Rejections
  c = sample();
  CHECK_STR(apply_form(c, "link_count=7", 12, 6), "too_many_links");
  c = sample();
  CHECK_STR(apply_form(c, "link_count=2&link1_addr=0", 25, 6), "link_address_duplicate");
  c = sample();
  CHECK_STR(apply_form(c, "link0_addr=16", 13, 6), "link_address_range");
  c = sample();
  CHECK_STR(apply_form(c, "link0_mac=zz", 12, 6), "link_mac");
  c = sample();
  CHECK_STR(apply_form(c, "link0_variant=16S", 17, 6), "link_variant");
  c = sample();
  CHECK_STR(apply_form(c, "mqtt_port=0", 11, 6), "mqtt_port");
  c = sample();
  CHECK_STR(apply_form(c, "mqtt_port=65536", 15, 6), "mqtt_port");
  c = sample();
  CHECK_STR(apply_form(c, "frame_interval=0", 16, 6), "frame_interval");
  c = sample();
  CHECK_STR(apply_form(c, "gateway_id=a%2Fb", 16, 6), "gateway_id_chars");
  c = sample();
  CHECK_STR(apply_form(c, "mqtt_user=%C3%A9", 16, 6), "mqtt_user_chars");
  c = sample();
  std::string longpw = "mqtt_password=" + std::string(65, 'x');
  CHECK_STR(apply_form(c, longpw.c_str(), longpw.size(), 6), "mqtt_password_length");
  c = sample();
  CHECK_STR(apply_form(c, "protect_page=yes", 16, 6), "protect_page");
  // Growing the list adds disabled links that must get unique addresses
  c = sample();
  CHECK_STR(apply_form(c, "link_count=2", 12, 6), nullptr);
  CHECK(c.link_count == 2);
  CHECK_STR(apply_form(c, "link_count=3&link2_addr=15", 26, 6), nullptr);
  CHECK(c.links[2].address == 15 && c.links[2].mac == 0);
}

static void test_json_cookie_origin() {
  char out[32];
  CHECK(json_escape("a\"b\\c\x01", out, sizeof(out)));
  CHECK(strcmp(out, "a\\\"b\\\\c\\u0001") == 0);
  CHECK(!json_escape("0123456789", out, 5));

  const char *hdr = "theme=dark; jkgw_s=0123456789abcdef0123456789abcdef; x=1";
  char v[40];
  CHECK(cookie_value(hdr, strlen(hdr), "jkgw_s", v, sizeof(v)));
  CHECK(strcmp(v, "0123456789abcdef0123456789abcdef") == 0);
  CHECK(!cookie_value(hdr, strlen(hdr), "jkgw", v, sizeof(v)));
  CHECK(!cookie_value("xjkgw_s=1", 9, "jkgw_s", v, sizeof(v)));
  CHECK(cookie_value("jkgw_s=abc", 10, "jkgw_s", v, sizeof(v)) && strcmp(v, "abc") == 0);
  CHECK(!cookie_value(hdr, strlen(hdr), "jkgw_s", v, 8));  // does not fit

  const char *host = "jk-ble-gateway.local";
  size_t hl = strlen(host);
  auto so = [&](const char *o, const char *r) {
    return same_origin(o, o ? strlen(o) : 0, r, r ? strlen(r) : 0, host, hl);
  };
  CHECK(so("http://jk-ble-gateway.local", nullptr));
  CHECK(so("https://jk-ble-gateway.local", nullptr));
  CHECK(!so("http://evil.example", nullptr));
  CHECK(!so("http://jk-ble-gateway.local.evil.example", nullptr));
  CHECK(!so("http://jk-ble-gateway.local/", nullptr));  // Origin never has a path
  CHECK(!so("null", nullptr));
  CHECK(so(nullptr, "http://jk-ble-gateway.local/admin"));
  CHECK(!so(nullptr, "http://jk-ble-gateway.localx/admin"));
  CHECK(!so(nullptr, "http://evil.example/jk-ble-gateway.local"));
  CHECK(so(nullptr, nullptr));  // curl: no ambient credentials
  CHECK(!same_origin("http://x", 8, nullptr, 0, "", 0));
}

static void test_mdns_name() {
  Config c;
  set_defaults(c, nullptr, nullptr, 0);
  char out[MDNS_NAME_MAX + 1];
  mdns_name(c, "jk-ble-gateway", out, sizeof(out));
  CHECK(strcmp(out, "jk-ble-gateway-setup") == 0);  // new board: never the shared default name
  copy_str(c.gateway_id, sizeof(c.gateway_id), "garage-gw");
  mdns_name(c, "jk-ble-gateway", out, sizeof(out));
  CHECK(strcmp(out, "jk-ble-gateway-setup") == 0);
  copy_str(c.mqtt_host, sizeof(c.mqtt_host), "broker.lan");
  mdns_name(c, "jk-ble-gateway", out, sizeof(out));
  CHECK(strcmp(out, "garage-gw") == 0);
  c.mqtt_host[0] = '\0';
  const std::string longest(80, 'a');
  mdns_name(c, longest.c_str(), out, sizeof(out));
  CHECK(strlen(out) == MDNS_NAME_MAX);

  const char *h = "jk-ble-gateway-setup.local";
  CHECK(host_allowed(h, strlen(h), "garage-gw", "jk-ble-gateway", "jk-ble-gateway-setup"));
  CHECK(!host_allowed(h, strlen(h), "garage-gw", "jk-ble-gateway"));
}

static void test_host_allowed() {
  auto ok = [](const char *h) { return host_allowed(h, strlen(h), "garage-gw", "jk-ble-gateway"); };
  CHECK(ok("192.168.1.50"));
  CHECK(ok("192.168.1.50:80"));
  CHECK(ok("10.0.0.1:8080"));
  CHECK(ok("[fe80::1]"));
  CHECK(ok("garage-gw"));
  CHECK(ok("garage-gw.local"));
  CHECK(ok("Garage-GW.LOCAL"));
  CHECK(ok("garage-gw.local."));
  CHECK(ok("garage-gw.local:80"));
  CHECK(ok("jk-ble-gateway.local"));
  CHECK(ok("jk-ble-gateway"));
  CHECK(!ok(""));
  CHECK(!ok(":80"));
  CHECK(!ok("attacker.example"));
  CHECK(!ok("garage-gw.attacker.example"));
  CHECK(!ok("garage-gw.localx"));
  CHECK(!ok("garage-gw.lan"));
  CHECK(!ok("garage-gwx.local"));
  CHECK(!ok("xgarage-gw.local"));
  CHECK(!ok("256.1.1.1"));
  CHECK(!ok("1.2.3"));
  CHECK(!ok("1.2.3.4.5"));
  CHECK(!ok("1.2.3.4x"));
  CHECK(!ok("01234.1.1.1"));
}

static void test_limiter() {
  LoginLimiter l;
  uint64_t t = 1000;
  CHECK(l.blocked_for(t) == 0);
  l.failure(t);
  l.failure(t);
  CHECK(l.blocked_for(t) == 0);
  l.failure(t);  // 3rd: 1 s lock
  CHECK(l.blocked_for(t) == 1000);
  CHECK(l.blocked_for(t + 1000) == 0);
  l.failure(t + 1000);  // 4th: 2 s
  CHECK(l.blocked_for(t + 1000) == 2000);
  for (int i = 0; i < 30; i++)
    l.failure(t);
  CHECK(l.blocked_for(t) == LoginLimiter::MAX_LOCK_MS);
  l.success();
  CHECK(l.blocked_for(t) == 0 && l.failures() == 0);
}

static void test_sessions() {
  Sessions s;
  uint8_t r1[32], r2[32];
  for (int i = 0; i < 32; i++) {
    r1[i] = static_cast<uint8_t>(i);
    r2[i] = static_cast<uint8_t>(0xF0 + (i & 0x0F));
  }
  const Session &a = s.create(r1, 0);
  CHECK(strcmp(a.token, "000102030405060708090a0b0c0d0e0f") == 0);
  CHECK(strcmp(a.csrf, "101112131415161718191a1b1c1d1e1f") == 0);
  std::string tok_a = a.token, csrf_a = a.csrf;
  Session *f = s.find(tok_a.c_str(), 32, 1000);
  CHECK(f != nullptr);
  CHECK(Sessions::csrf_ok(*f, csrf_a.c_str(), 32));
  CHECK(!Sessions::csrf_ok(*f, tok_a.c_str(), 32));
  CHECK(!Sessions::csrf_ok(*f, csrf_a.c_str(), 31));
  CHECK(s.find("000102030405060708090a0b0c0d0e0e", 32, 1000) == nullptr);
  CHECK(s.find(tok_a.c_str(), 31, 1000) == nullptr);
  // Idle timeout (refreshed by use)
  CHECK(s.find(tok_a.c_str(), 32, 1000 + Sessions::IDLE_MS) != nullptr);
  CHECK(s.find(tok_a.c_str(), 32, 1000 + 2 * Sessions::IDLE_MS + 1) == nullptr);
  CHECK(s.find(tok_a.c_str(), 32, 1000 + 2 * Sessions::IDLE_MS + 2) == nullptr);  // stays gone
  // Absolute age limit
  const Session &b = s.create(r2, 0);
  std::string tok_b = b.token;
  uint64_t t = 0;
  bool alive = true;
  while (t < Sessions::MAX_AGE_MS + Sessions::IDLE_MS && alive) {
    t += Sessions::IDLE_MS / 2;
    alive = s.find(tok_b.c_str(), 32, t) != nullptr;
  }
  CHECK(!alive && t > Sessions::MAX_AGE_MS);
  // Slots are recycled (LRU) and logout removes
  for (int i = 0; i < 5; i++) {
    r1[0] = static_cast<uint8_t>(i + 1);
    s.create(r1, 100 + i);
  }
  r1[0] = 5;
  std::string last = tohex(r1, 16);
  Session *l = s.find(last.c_str(), 32, 200);
  CHECK(l != nullptr);
  s.remove(l);
  CHECK(s.find(last.c_str(), 32, 200) == nullptr);
  s.clear();
  r1[0] = 4;
  CHECK(s.find(tohex(r1, 16).c_str(), 32, 200) == nullptr);
}

int main() {
  test_pbkdf2_vectors();
  test_password();
  test_record_roundtrip();
  test_record_validation();
  test_field_checks();
  test_mac();
  test_key();
  test_form();
  test_json_cookie_origin();
  test_host_allowed();
  test_mdns_name();
  test_limiter();
  test_sessions();
  printf("test_config: %d checks, %d failures\n", g_checks, g_failures);
  return g_failures == 0 ? 0 : 1;
}
