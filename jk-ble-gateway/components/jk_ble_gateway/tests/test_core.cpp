// Host unit tests for gateway_core.h (no ESPHome). Build and run: see README.md in this directory.
#include "../gateway_core.h"
#include "sha256_ref.h"

#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

static int g_failures = 0;
static int g_checks = 0;
#define CHECK(cond)                                                     \
  do {                                                                  \
    g_checks++;                                                         \
    if (!(cond)) {                                                      \
      g_failures++;                                                     \
      fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);   \
    }                                                                   \
  } while (0)
#define CHECK_STR(a, b)                                                                              \
  do {                                                                                               \
    g_checks++;                                                                                      \
    const char *_a = (a);                                                                            \
    const char *_b = (b);                                                                            \
    if ((_a == nullptr) != (_b == nullptr) || (_a && strcmp(_a, _b) != 0)) {                         \
      g_failures++;                                                                                  \
      fprintf(stderr, "FAIL %s:%d: got '%s' want '%s'\n", __FILE__, __LINE__, _a ? _a : "(null)",     \
              _b ? _b : "(null)");                                                                   \
    }                                                                                                \
  } while (0)

static std::vector<uint8_t> hex(const std::string &h) {
  std::vector<uint8_t> v;
  for (size_t i = 0; i + 1 < h.size(); i += 2)
    v.push_back((uint8_t) strtoul(h.substr(i, 2).c_str(), nullptr, 16));
  return v;
}
static std::string tohex(const uint8_t *d, size_t n) {
  std::string s(n * 2, '0');
  jkgw::to_hex(d, n, &s[0]);
  return s;
}

// JK02_32S device-info example frame from syssi jk_bms_ble.cpp:2083-2095 (pinned SHA). Contains the factory
// device password "1234" at 62, passcode "0000" at 97 and settings password "123457" at 118.
static const char *DEVICE_INFO_32S =
    "55aaeb9003c94a4b5f5042324131365331355000000031342e584100000031342e323000000054e601009c0000004a4b5f50423241313653"
    "31355000000031323334000000000000000000000000323331313138000033303932353732313334003030303000496e7075742055736572"
    "64617461000031323334353700000000000000000000496e7075742055736572646174610000feffffffafe9010200000000901f00000000"
    "c0d8e7fe1f00000100000000000000000104cf030000000000000000000000000000df07000000000000000000000000000001cf03000000"
    "00000000000000000000000b00010000000000000000090000000b0000000000000000000000805100000a50010000000000000000000000"
    "00000000000000fe9fe9fe03000000000000001b";

static std::vector<uint8_t> make_frame(uint8_t type, uint8_t counter, uint8_t fill) {
  std::vector<uint8_t> f(300, fill);
  f[0] = 0x55;
  f[1] = 0xAA;
  f[2] = 0xEB;
  f[3] = 0x90;
  f[4] = type;
  f[5] = counter;
  f[299] = jkgw::sum8(f.data(), 299);
  return f;
}

static void test_sum8_and_request() {
  uint8_t req[20];
  jkgw::build_request(0x97, req);
  // Expected per build_frame (cpp:911-919): AA 55 90 EB 97 00 ... sum8
  CHECK(tohex(req, 20) == "aa5590eb970000000000000000000000000000" + std::string("11"));
  CHECK(jkgw::command_checksum_ok(req));
  jkgw::build_request(0x96, req);
  CHECK(req[19] == (uint8_t) (0xAA + 0x55 + 0x90 + 0xEB + 0x96));
  auto f = hex(DEVICE_INFO_32S);
  CHECK(f.size() == 300);
  CHECK(jkgw::frame_checksum_ok(f.data()));
  f[100] ^= 1;
  CHECK(!jkgw::frame_checksum_ok(f.data()));
}

static void test_ack() {
  uint8_t ack[20] = {0xAA, 0x55, 0x90, 0xEB, 0xC8, 0x01, 0x01};
  ack[19] = jkgw::sum8(ack, 19);
  std::vector<uint8_t> n = {'A', 'T', '\r', '\n'};
  n.insert(n.end(), ack, ack + 20);
  CHECK(jkgw::find_acknowledgement(n.data(), n.size()) == 1);
  ack[19] ^= 0xFF;
  CHECK(jkgw::find_acknowledgement(ack, 20) == -1);
}

static void test_assembler() {
  jkgw::FrameAssembler a;
  std::vector<std::vector<uint8_t>> got;
  auto cb = [&](const uint8_t *f) { got.emplace_back(f, f + 300); };

  // 1. A frame split into 128+128+44 notifications (cpp:1069) with "AT\r\n" junk before it
  auto f1 = make_frame(0x02, 0x8C, 0x11);
  std::vector<uint8_t> junk = {'A', 'T', '\r', '\n'};
  a.feed(junk.data(), junk.size(), cb);
  a.feed(f1.data(), 128, cb);
  a.feed(f1.data() + 128, 128, cb);
  CHECK(got.empty());
  a.feed(f1.data() + 256, 44, cb);
  CHECK(got.size() == 1 && got[0] == f1);

  // 2. 320-byte variant: 20 trailing bytes after the checksum are dropped (cpp:1001-1003)
  got.clear();
  std::vector<uint8_t> f320 = make_frame(0x01, 0x01, 0x22);
  uint8_t ack[20] = {0xAA, 0x55, 0x90, 0xEB, 0xC8, 0x01, 0x01};
  ack[19] = jkgw::sum8(ack, 19);
  f320.insert(f320.end(), ack, ack + 20);
  a.feed(f320.data(), 160, cb);
  a.feed(f320.data() + 160, 160, cb);
  CHECK(got.size() == 1 && got[0][4] == 0x01);
  CHECK(a.pending() == 0);

  // 3. Bad checksum is counted, not delivered
  got.clear();
  auto bad = make_frame(0x02, 0x10, 0x33);
  bad[299] ^= 0xFF;
  uint32_t crc_before = a.stats().crc_errors;
  a.feed(bad.data(), bad.size(), cb);
  CHECK(got.empty());
  CHECK(a.stats().crc_errors == crc_before + 1);

  // 4. A new preamble drops an incomplete frame
  got.clear();
  auto f2 = make_frame(0x02, 0x20, 0x44);
  uint32_t drop_before = a.stats().dropped_incomplete;
  a.feed(f2.data(), 100, cb);
  a.feed(f2.data(), 300, cb);
  CHECK(got.size() == 1 && got[0] == f2);
  CHECK(a.stats().dropped_incomplete == drop_before + 1);

  // 5. End of one frame and start of the next in one notification
  got.clear();
  auto f3 = make_frame(0x02, 0x30, 0x55);
  auto f4 = make_frame(0x02, 0x31, 0x66);
  std::vector<uint8_t> joined(f3.begin() + 200, f3.end());
  joined.insert(joined.end(), f4.begin(), f4.begin() + 50);
  a.feed(f3.data(), 200, cb);
  a.feed(joined.data(), joined.size(), cb);
  CHECK(got.size() == 1 && got[0] == f3);
  a.feed(f4.data() + 50, 250, cb);
  CHECK(got.size() == 2 && got[1] == f4);

  // 6. Two whole frames in one large notification (MTU 517)
  got.clear();
  std::vector<uint8_t> two(f3);
  two.insert(two.end(), f4.begin(), f4.begin() + 200);
  a.feed(two.data(), two.size(), cb);
  a.feed(f4.data() + 200, 100, cb);
  CHECK(got.size() == 2 && got[0] == f3 && got[1] == f4);

  // 7. Bytes without preamble and no frame in progress are ignored
  got.clear();
  std::vector<uint8_t> noise(50, 0x99);
  a.feed(noise.data(), noise.size(), cb);
  CHECK(got.empty() && a.pending() == 0);

  // 8. Real device-info example passes through unchanged
  got.clear();
  auto di = hex(DEVICE_INFO_32S);
  a.feed(di.data(), di.size(), cb);
  CHECK(got.size() == 1 && got[0] == di);
}

static void test_redaction() {
  auto f = hex(DEVICE_INFO_32S);
  CHECK(memcmp(f.data() + 62, "1234", 4) == 0);
  CHECK(memcmp(f.data() + 97, "0000", 4) == 0);
  CHECK(memcmp(f.data() + 118, "123457", 6) == 0);
  auto before = f;
  CHECK(jkgw::redact_secrets(f.data()));
  for (int i = 62; i < 78; i++)
    CHECK(f[i] == 0);
  for (int i = 97; i < 102; i++)
    CHECK(f[i] == 0);
  for (int i = 118; i < 134; i++)
    CHECK(f[i] == 0);
  // Neighbours untouched: device name 46..61, manufacturing date 78.., serial 86..96, user data 102..117, 134..
  CHECK(memcmp(f.data() + 46, before.data() + 46, 16) == 0);
  CHECK(memcmp(f.data() + 78, before.data() + 78, 19) == 0);
  CHECK(memcmp(f.data() + 102, before.data() + 102, 16) == 0);
  CHECK(memcmp(f.data() + 134, before.data() + 134, 165) == 0);
  CHECK(jkgw::frame_checksum_ok(f.data()));
  // The hex string must not contain the ASCII of the passwords any more
  std::string h = tohex(f.data(), 300);
  CHECK(h.find("31323334") == std::string::npos);
  CHECK(h.find("313233343537") == std::string::npos);
  // Other frame types are not modified
  auto c = make_frame(0x02, 1, 0x31);
  auto c0 = c;
  CHECK(!jkgw::redact_secrets(c.data()));
  CHECK(c == c0);
}

static void test_frames_differ() {
  auto a = make_frame(0x01, 1, 0x10);
  auto b = make_frame(0x01, 2, 0x10);  // only counter + checksum differ
  CHECK(!jkgw::frames_differ(a.data(), b.data()));
  b[50] = 0x11;
  CHECK(jkgw::frames_differ(a.data(), b.data()));
  auto d1 = hex(DEVICE_INFO_32S);
  auto d2 = d1;
  d2[38] ^= 0xFF;  // uptime
  d2[41] ^= 0x01;
  CHECK(!jkgw::frames_differ(d1.data(), d2.data()));
  d2[42] ^= 0x01;  // power-on count
  CHECK(jkgw::frames_differ(d1.data(), d2.data()));
}

static void test_hmac_ref() {
  uint8_t out[32];
  sha256ref::sha256((const uint8_t *) "abc", 3, out);
  CHECK(tohex(out, 32) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  // RFC 4231 test case 1
  std::vector<uint8_t> key(20, 0x0b);
  sha256ref::hmac(key.data(), key.size(), (const uint8_t *) "Hi There", 8, out);
  CHECK(tohex(out, 32) == "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7");
  // RFC 4231 test case 2
  sha256ref::hmac((const uint8_t *) "Jefe", 4, (const uint8_t *) "what do ya want for nothing?", 28, out);
  CHECK(tohex(out, 32) == "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843");
}

// --- command verification ---------------------------------------------------------------------------------------

static const uint8_t KEY[32] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16,
                                17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32};
static const int64_t NOW = 1765900000;

static std::string write_frame_hex(uint8_t reg, uint32_t value) {
  uint8_t f[20] = {0xAA, 0x55, 0x90, 0xEB, reg, 0x04};
  f[6] = value & 0xFF;
  f[7] = (value >> 8) & 0xFF;
  f[8] = (value >> 16) & 0xFF;
  f[9] = (value >> 24) & 0xFF;
  f[19] = jkgw::sum8(f, 19);
  return tohex(f, 20);
}

static std::string sign(int v, const std::string &id, int addr, unsigned long long counter, long long expires,
                        const std::string &frame) {
  char canon[256];
  snprintf(canon, sizeof(canon), "%d|%s|%d|%llu|%lld|%s", v, id.c_str(), addr, counter, expires, frame.c_str());
  uint8_t mac[32];
  sha256ref::hmac(KEY, 32, (const uint8_t *) canon, strlen(canon), mac);
  return tohex(mac, 32);
}

static std::string cmd_json(int v, const std::string &id, int addr, unsigned long long counter, long long expires,
                            const std::string &frame, const std::string &mac) {
  char buf[600];
  snprintf(buf, sizeof(buf),
           "{\"v\":%d,\"command_id\":\"%s\",\"address\":%d,\"counter\":%llu,\"expires\":%lld,\"frame\":\"%s\","
           "\"hmac\":\"%s\"}",
           v, id.c_str(), addr, counter, expires, frame.c_str(), mac.c_str());
  return buf;
}

static jkgw::VerifyContext ctx(int topic_addr = 3) {
  jkgw::VerifyContext c;
  c.key = KEY;
  c.key_len = 32;
  c.hmac = sha256ref::hmac;
  c.topic_address = topic_addr;
  c.link_configured = true;
  c.link_connected = true;
  c.now_unix = NOW;
  c.boot_unix = NOW - 3600;
  c.last_counter = 100;
  return c;
}

static const char *run(const std::string &json, const jkgw::VerifyContext &c, jkgw::CommandMessage *out = nullptr) {
  jkgw::CommandMessage m;
  const char *err = jkgw::parse_command(json.data(), json.size(), m);
  if (err)
    return err;
  err = jkgw::verify_command(m, c);
  if (out)
    *out = m;
  return err;
}

static std::string good(unsigned long long counter = 101, long long expires = NOW + 30, int addr = 3,
                        uint8_t reg = 0x1D, const std::string &id = "6f1c2a9e-0b7d-4f6e-9c1a-2b3c4d5e6f70") {
  std::string fr = write_frame_hex(reg, 1);
  return cmd_json(2, id, addr, counter, expires, fr, sign(2, id, addr, counter, expires, fr));
}

static void test_commands() {
  // Valid write of "charging switch" (0x1D, cpp:377)
  jkgw::CommandMessage m;
  CHECK_STR(run(good(), ctx(), &m), nullptr);
  CHECK(m.frame[4] == 0x1D && m.counter == 101 && m.address == 3);

  // Whitespace and key order do not matter
  {
    std::string id = "abc";
    std::string fr = write_frame_hex(0x1D, 0);
    std::string mac = sign(2, id, 3, 200, NOW + 10, fr);
    std::string j = " { \"hmac\" : \"" + mac + "\", \"frame\":\"" + fr + "\" ,\"expires\":" + std::to_string(NOW + 10) +
                    ",\"counter\":200,\"address\":3,\"command_id\":\"abc\",\"v\":2 } ";
    CHECK_STR(run(j, ctx()), nullptr);
  }

  // HMAC tampering: any changed field invalidates the signature
  {
    std::string j = good();
    std::string t = j;
    t.replace(t.find("\"counter\":101"), 13, "\"counter\":102");
    CHECK_STR(run(t, ctx()), "bad_hmac");
    t = j;
    size_t p = t.find("\"hmac\":\"") + 8;
    t[p] = t[p] == '0' ? '1' : '0';
    CHECK_STR(run(t, ctx()), "bad_hmac");
    // Uppercase hmac is not accepted (lowercase hex per contract)
    t = j;
    for (size_t i = p; i < p + 64; i++)
      t[i] = (char) toupper(t[i]);
    const char *r = run(t, ctx());
    CHECK(r != nullptr);
    // Wrong key
    jkgw::VerifyContext c = ctx();
    uint8_t other[32] = {0};
    c.key = other;
    CHECK_STR(run(j, c), "bad_hmac");
  }

  // Addressing
  CHECK_STR(run(good(101, NOW + 30, 3), ctx(4)), "address_mismatch");
  CHECK_STR(run(good(101, NOW + 30, 16), ctx(16)), "address_mismatch");
  {
    auto c = ctx();
    c.link_configured = false;
    CHECK_STR(run(good(), c), "unknown_address");
    c = ctx();
    c.link_connected = false;
    CHECK_STR(run(good(), c), "link_not_connected");
  }

  // Time
  {
    auto c = ctx();
    c.now_unix = 0;
    CHECK_STR(run(good(), c), "time_not_synced");
  }
  CHECK_STR(run(good(101, NOW), ctx()), "expired");
  CHECK_STR(run(good(101, NOW - 5), ctx()), "expired");
  CHECK_STR(run(good(101, NOW + 60), ctx()), nullptr);
  CHECK_STR(run(good(101, NOW + 61), ctx()), "expiry_too_far");
  {
    auto c = ctx();
    c.boot_unix = NOW - 10;  // booted 10 s ago: a command expiring in 30 s may have been issued 30 s ago
    CHECK_STR(run(good(101, NOW + 30), c), "issued_before_boot");
    CHECK_STR(run(good(101, NOW + 55), c), nullptr);
  }

  // Counter monotonic
  CHECK_STR(run(good(100), ctx()), "replayed_counter");
  CHECK_STR(run(good(5), ctx()), "replayed_counter");
  CHECK_STR(run(good(100000), ctx()), nullptr);

  // Deny list and reserved reads
  const uint8_t denied[] = {0x65, 0x66, 0x9D, 0xA3, 0x9C, 0xA0, 0x68, 0x69, 0x6A, 0x6B, 0x6D};
  for (uint8_t r : denied)
    CHECK_STR(run(good(101, NOW + 30, 3, r), ctx()), "denied_command");
  const uint8_t reserved[] = {0x96, 0x97, 0xA1, 0xA7, 0xC8};
  for (uint8_t r : reserved)
    CHECK_STR(run(good(101, NOW + 30, 3, r), ctx()), "reserved_command");
  // Ordinary settings stay allowed (e.g. cell OVP 0x04, max charge current 0x0C, balancer 0x1F, time sync 0x6C)
  const uint8_t allowed[] = {0x04, 0x0C, 0x1F, 0x6C, 0xB3};
  for (uint8_t r : allowed)
    CHECK_STR(run(good(101, NOW + 30, 3, r), ctx()), nullptr);

  // Frame validation (signed correctly, content invalid)
  auto signed_with_frame = [](const std::string &fr) {
    std::string id = "x1";
    return cmd_json(2, id, 3, 101, NOW + 30, fr, sign(2, id, 3, 101, NOW + 30, fr));
  };
  {
    std::string fr = write_frame_hex(0x1D, 1);
    std::string bad_sum = fr;
    bad_sum[39] = bad_sum[39] == '0' ? '1' : '0';
    CHECK_STR(run(signed_with_frame(bad_sum), ctx()), "bad_frame_checksum");
    std::string bad_pre = fr;
    bad_pre[0] = 'b';
    CHECK_STR(run(signed_with_frame(bad_pre), ctx()), "bad_frame_preamble");
    CHECK_STR(run(signed_with_frame(fr.substr(0, 38)), ctx()), "bad_frame");
    std::string upper = fr;
    for (auto &ch : upper)
      ch = (char) toupper(ch);
    CHECK_STR(run(signed_with_frame(upper), ctx()), "bad_frame");
  }

  // Version
  {
    std::string id = "v1";
    std::string fr = write_frame_hex(0x1D, 1);
    CHECK_STR(run(cmd_json(1, id, 3, 101, NOW + 30, fr, sign(1, id, 3, 101, NOW + 30, fr)), ctx()), "bad_version");
  }

  // Parser robustness
  CHECK_STR(run("", ctx()), "payload_size");
  CHECK_STR(run(std::string(600, ' '), ctx()), "payload_size");
  CHECK_STR(run("[]", ctx()), "malformed_json");
  CHECK_STR(run("{\"v\":2}", ctx()), "missing_field");
  CHECK_STR(run("{\"v\":2,\"evil\":1}", ctx()), "unexpected_key");
  CHECK_STR(run("{\"v\":2,\"v\":2}", ctx()), "unexpected_key");
  CHECK_STR(run("{\"v\":2.5}", ctx()), "malformed_json");
  CHECK_STR(run("{\"command_id\":\"a\\\"b\"}", ctx()), "bad_command_id");
  CHECK_STR(run("{\"command_id\":\"a b\"}", ctx()), "bad_command_id");
  CHECK_STR(run("{\"counter\":-1}", ctx()), "bad_counter");
  CHECK_STR(run(good() + "x", ctx()), "malformed_json");
  {
    std::string j = good();
    j.pop_back();  // missing closing brace
    CHECK_STR(run(j, ctx()), "malformed_json");
  }
  CHECK(jkgw::constant_time_equal(KEY, KEY, 32));
  uint8_t k2[32];
  memcpy(k2, KEY, 32);
  k2[31] ^= 1;
  CHECK(!jkgw::constant_time_equal(KEY, k2, 32));
}

static void test_backoff() {
  jkgw::Backoff b(5000, 300000);
  CHECK(b.next_delay(0) == 5000);
  CHECK(b.next_delay(0) == 10000);
  CHECK(b.next_delay(0) == 20000);
  uint32_t d = 0;
  for (int i = 0; i < 40; i++)
    d = b.next_delay(0xFFFFFFFF);
  CHECK(d >= 300000 && d <= 375000);  // capped, jitter <= 25 %
  b.reset();
  uint32_t j = b.next_delay(0xFFFFFFFF);
  CHECK(j >= 5000 && j <= 6250);
}

static void test_age() {
  CHECK(jkgw::age_ms(1000, 400) == 600);
  CHECK(jkgw::age_ms(1000, 1000) == 0);
  CHECK(jkgw::age_ms(1000, 1004) == 0);  // frame newer than `now`: 0, not 2^64 - 4
}

int main() {
  test_age();
  test_sum8_and_request();
  test_ack();
  test_assembler();
  test_redaction();
  test_frames_differ();
  test_hmac_ref();
  test_commands();
  test_backoff();
  printf("%d checks, %d failures\n", g_checks, g_failures);
  return g_failures == 0 ? 0 : 1;
}
