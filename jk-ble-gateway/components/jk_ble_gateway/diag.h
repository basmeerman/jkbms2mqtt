#pragma once
// Crash diagnostics for remote boards (no USB console): a record in RTC memory that survives panic, watchdog and
// software resets (not power-on), plus a ring of recent events. Served read-only as /diag.json. No secrets.
#ifdef USE_ESP32

#include <esp_attr.h>
#include <esp_heap_caps.h>
#include <esp_system.h>
#include <esp_timer.h>

#include <cstdint>
#include <cstring>

namespace esphome::jk_ble_gateway::diag {

enum Event : uint8_t {
  EV_BOOT = 1,
  EV_LINK_STATE = 2,     // arg = address << 4 | state (0 disc, 1 connecting, 2 connected)
  EV_FRAME = 3,          // arg = address << 4 | type
  EV_MQTT = 4,           // arg = 1 up, 0 down
  EV_HTTP_BEGIN = 5,     // arg = route (1 frames, 2 scan, 3 diag, 4 other)
  EV_HTTP_END = 6,       // arg = httpd stack high-water mark / 16
  EV_LINK_ENABLE = 7,    // arg = address
  EV_PUBLISH_FAIL = 8,   // arg = address
  EV_HEAP_LOW = 9,       // arg = internal free / 1024
  EV_GATT_OPEN = 10,     // arg = address << 12 | open status (esp_gatt_status_t, 0 = ok)
  EV_GATT_DISC = 11,     // arg = address << 12 | disconnect reason (esp_gatt_conn_reason_t)
  EV_GATT_SEARCH = 12,   // arg = address << 12 | 1 found / 0 characteristic missing
  EV_NOTIFY_REG = 13,    // arg = address << 12 | register_for_notify status
  EV_CONN_INT = 14,      // arg = address << 12 | connection interval (units of 1.25 ms) at connect / update
  EV_ENABLE_WAIT = 15,   // arg = address: enable postponed, another link is still connecting
  EV_HCI_CREATE_STATUS = 16,  // arg = HCI status of a refused LE Create Connection command
  EV_HCI_CONN_COMPLETE = 17,  // arg = HCI status of a failed LE Connection Complete event
  EV_ROTATE = 18,        // arg = parked address << 4 | address whose turn it is
};

static constexpr uint32_t MAGIC = 0x4A4B4447;  // "JKDG"
static constexpr size_t RING = 64;

struct Entry {
  uint32_t t_ms;
  uint8_t code;
  uint8_t pad;
  uint16_t arg;
};

struct Record {
  uint32_t magic;
  uint32_t boot_count;
  uint32_t uptime_ms;
  uint32_t heap_min;
  uint32_t block_min;
  uint32_t psram_min;
  uint32_t links_connected;
  uint32_t head;
  Entry ring[RING];
};

struct State {
  Record prev;
  bool prev_valid;
  int reset_reason;
};

Record &rtc();
State &state();

inline uint32_t now_ms() { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

inline void event(uint8_t code, uint16_t arg) {
  Record &r = rtc();
  uint32_t h = r.head;
  Entry &e = r.ring[h % RING];
  e.t_ms = now_ms();
  e.code = code;
  e.arg = arg;
  r.head = h + 1;
}

inline void boot() {
  Record &r = rtc();
  State &s = state();
  s.reset_reason = static_cast<int>(esp_reset_reason());
  s.prev_valid = r.magic == MAGIC;
  if (s.prev_valid) {
    memcpy(&s.prev, &r, sizeof(Record));
  } else {
    memset(&s.prev, 0, sizeof(Record));
  }
  const uint32_t count = s.prev_valid ? r.boot_count + 1 : 1;
  memset(&r, 0, sizeof(Record));
  r.magic = MAGIC;
  r.boot_count = count;
  r.heap_min = UINT32_MAX;
  r.block_min = UINT32_MAX;
  r.psram_min = UINT32_MAX;
  event(EV_BOOT, static_cast<uint16_t>(s.reset_reason));
}

inline void sample(uint32_t links_connected) {
  Record &r = rtc();
  r.uptime_ms = now_ms();
  const uint32_t f = heap_caps_get_free_size(MALLOC_CAP_INTERNAL);
  const uint32_t b = heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL);
  const uint32_t p = heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
  if (f < r.heap_min) {
    if (f < 20000 && (r.heap_min == UINT32_MAX || r.heap_min / 1024 != f / 1024))
      event(EV_HEAP_LOW, static_cast<uint16_t>(f / 1024));
    r.heap_min = f;
  }
  if (b < r.block_min)
    r.block_min = b;
  if (p < r.psram_min)
    r.psram_min = p;
  r.links_connected = links_connected;
}

inline const char *reset_reason_str(int r) {
  switch (r) {
    case ESP_RST_POWERON:
      return "poweron";
    case ESP_RST_EXT:
      return "external";
    case ESP_RST_SW:
      return "software";
    case ESP_RST_PANIC:
      return "panic";
    case ESP_RST_INT_WDT:
      return "int_wdt";
    case ESP_RST_TASK_WDT:
      return "task_wdt";
    case ESP_RST_WDT:
      return "other_wdt";
    case ESP_RST_DEEPSLEEP:
      return "deepsleep";
    case ESP_RST_BROWNOUT:
      return "brownout";
    case ESP_RST_SDIO:
      return "sdio";
    default:
      return "unknown";
  }
}

}  // namespace esphome::jk_ble_gateway::diag

#endif  // USE_ESP32
