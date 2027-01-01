// Host stand-ins for the Arduino-ESP32 calls used by the sketch (see firmware_sim.cpp).
// Everything the board keeps across a reset (NVS, files, partitions) and everything
// outside the chip (relays, mains, button, phone) lives in World, on the heap.
#pragma once
#include <algorithm>
#include <atomic>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <functional>
#include <map>
#include <string>
#include <vector>

#define HIGH 1
#define LOW 0
#define INPUT 1
#define OUTPUT 3
#define INPUT_PULLUP 5
#define HEX 16
#define F(x) x
#define BIT(n) (1UL << (n))
#define RTC_NOINIT_ATTR __attribute__((section("rtcnoinit")))
#define ESP_ARDUINO_VERSION_MAJOR 4

struct Reset { int reason; };  // thrown when the chip restarts, crashes or sleeps
struct Sleep {};

struct World {
  // time
  uint64_t us = 0;  // since this boot
  uint64_t bootOffsetMs = 0;  // added to millis(): lets a scenario jump close to the wrap-around
  uint64_t totalMs = 0;       // since power-on
  // pins
  int out[32] = {};
  bool isOut[32] = {};
  // hardware
  bool mains = true, button = false, mainWelded = false, mainDead = false;
  bool fanWelded[3] = {}, fanDead[3] = {};
  // chip
  int reason = 1;
  bool gpioWake = false, wakeOk = true;
  bool wdtOn = false;
  uint64_t wdtFed = 0;
  uint32_t wdtMs = 0, heap = 180000;
  // storage
  std::map<std::string, int> nvs;
  std::map<std::string, std::string> files;
  std::vector<uint64_t> nvsWrites;  // totalMs of every flash write
  bool fsBroken = false;
  // OTA slots
  int imageState = 2;
  bool markedValid = false, rolledBack = false;
  uint32_t slotSize = 0x150000;
  std::string flashed;
  bool updateFails = false;
  // radio
  bool bleFails = false, advertising = false, radioOn = false, notifyFails = false;
  uint16_t peer = 0xffff;
  bool subscribed = false, dropPeer = false;
  std::string value[4];  // last write per characteristic
  std::vector<std::string> fanMsg, otaMsg;
  std::function<void()> every;  // scenario hook, called once per millisecond
};
extern World& w;
void advance(uint64_t us);

// ----------------------------------------------------------------- Arduino
inline uint32_t millis_() { return uint32_t(w.bootOffsetMs + w.us / 1000); }
#define millis() millis_()
inline void delay(uint32_t ms) { advance(uint64_t(ms) * 1000); }
inline void delayMicroseconds(uint32_t us) { advance(us); }
inline void yield() {}
inline void pinMode(int pin, int mode) { w.isOut[pin] = mode == OUTPUT; }
int digitalRead(int pin);
void digitalWrite(int pin, int level);

class String {
 public:
  std::string s;
  String() {}
  String(const char* t) : s(t ? t : "") {}
  explicit String(char c) : s(1, c) {}
  explicit String(int n) : s(std::to_string(n)) {}
  const char* c_str() const { return s.c_str(); }
  size_t length() const { return s.size(); }
  bool startsWith(const char* p) const { return s.compare(0, strlen(p), p) == 0; }
  String& operator+=(const String& o) { s += o.s; return *this; }
  String& operator+=(char c) { s += c; return *this; }
  bool operator==(const char* o) const { return s == o; }
};
inline String operator+(const String& a, const String& b) { String r = a; r += b; return r; }

struct SerialStub {
  void begin(int) {}
  void flush() {}
  template <class... A> void print(A...) {}
  template <class... A> void println(A...) {}
  void write(int) {}
};
static SerialStub Serial [[maybe_unused]];

struct Stream {
  virtual ~Stream() = default;
  virtual int peek() = 0;
  virtual std::string rest() = 0;
};

// ----------------------------------------------------------------- FreeRTOS
typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(m) ((void)(m))
#define portEXIT_CRITICAL(m) ((void)(m))
#define pdTRUE 1
struct Queue { size_t depth, size; std::deque<std::string> q; };
typedef Queue* QueueHandle_t;
inline QueueHandle_t xQueueCreate(size_t depth, size_t size) { return new Queue{depth, size, {}}; }
inline int xQueueSend(QueueHandle_t h, const void* p, int) {
  if (h->q.size() >= h->depth) return 0;
  h->q.emplace_back((const char*)p, h->size);
  return pdTRUE;
}
inline int xQueueReceive(QueueHandle_t h, void* p, int) {
  if (h->q.empty()) return 0;
  memcpy(p, h->q.front().data(), h->size);
  h->q.pop_front();
  return pdTRUE;
}
inline void xQueueReset(QueueHandle_t h) { h->q.clear(); }

// ----------------------------------------------------------------- chip
typedef int esp_err_t;
#define ESP_OK 0
#define ESP_ERR_INVALID_STATE 0x103
inline const char* esp_err_to_name(int) { return "ERR"; }
typedef enum {
  ESP_RST_UNKNOWN, ESP_RST_POWERON, ESP_RST_EXT, ESP_RST_SW, ESP_RST_PANIC, ESP_RST_INT_WDT,
  ESP_RST_TASK_WDT, ESP_RST_WDT, ESP_RST_DEEPSLEEP, ESP_RST_BROWNOUT, ESP_RST_SDIO, ESP_RST_USB,
  ESP_RST_JTAG, ESP_RST_EFUSE, ESP_RST_PWR_GLITCH, ESP_RST_CPU_LOCKUP
} esp_reset_reason_t;
inline esp_reset_reason_t esp_reset_reason() { return (esp_reset_reason_t)w.reason; }
struct EspStub {
  uint32_t getFreeHeap() { return w.heap; }
  uint32_t getMinFreeHeap() { return w.heap; }
  [[noreturn]] void restart() { throw Reset{ESP_RST_SW}; }
};
static EspStub ESP [[maybe_unused]];

typedef enum { GPIO_NUM_0 } gpio_num_t;
inline void gpio_hold_en(gpio_num_t) {}
inline void gpio_hold_dis(gpio_num_t) {}
inline void gpio_deep_sleep_hold_en() {}
inline void gpio_deep_sleep_hold_dis() {}
#define SOC_GPIO_HP_PERIPH_PD_SLEEP_WAKEABLE_MASK 0x3FULL
#define ESP_SLEEP_WAKEUP_GPIO 7
#define ESP_SLEEP_WAKEUP_ALL 0
#define ESP_GPIO_WAKEUP_GPIO_LOW 0
inline uint32_t esp_sleep_get_wakeup_causes() { return w.gpioWake ? BIT(ESP_SLEEP_WAKEUP_GPIO) : 0; }
inline int esp_sleep_enable_gpio_wakeup_on_hp_periph_powerdown(uint64_t, int) { return w.wakeOk ? ESP_OK : 1; }
inline void esp_sleep_disable_wakeup_source(int) {}
[[noreturn]] inline void esp_deep_sleep_start() { throw Sleep{}; }

struct esp_task_wdt_config_t { uint32_t timeout_ms; uint32_t idle_core_mask; bool trigger_panic; };
inline int esp_task_wdt_reconfigure(const esp_task_wdt_config_t* c) { w.wdtMs = c->timeout_ms; return ESP_OK; }
inline int esp_task_wdt_init(const esp_task_wdt_config_t* c) { return esp_task_wdt_reconfigure(c); }
inline int esp_task_wdt_add(void*) { w.wdtOn = true; w.wdtFed = w.us; return ESP_OK; }
inline int esp_task_wdt_delete(void*) { w.wdtOn = false; return ESP_OK; }
inline int esp_task_wdt_reset() { w.wdtFed = w.us; return ESP_OK; }

struct esp_partition_t { uint32_t type, subtype, address, size; const char* label; };
typedef enum {
  ESP_OTA_IMG_NEW, ESP_OTA_IMG_PENDING_VERIFY, ESP_OTA_IMG_VALID, ESP_OTA_IMG_INVALID, ESP_OTA_IMG_ABORTED
} esp_ota_img_states_t;
inline const esp_partition_t* slotOf(int n) {
  static esp_partition_t p[2] = {{0, 16, 0x10000, 0, "app0"}, {0, 17, 0x160000, 0, "app1"}};
  p[n].size = w.slotSize;
  return &p[n];
}
inline const esp_partition_t* esp_ota_get_running_partition() { return slotOf(0); }
inline const esp_partition_t* esp_ota_get_boot_partition() { return slotOf(0); }
inline const esp_partition_t* esp_ota_get_next_update_partition(const void*) { return slotOf(1); }
inline int esp_ota_get_state_partition(const esp_partition_t*, esp_ota_img_states_t* s) {
  *s = (esp_ota_img_states_t)w.imageState;
  return ESP_OK;
}
inline int esp_ota_mark_app_valid_cancel_rollback() {
  w.imageState = ESP_OTA_IMG_VALID;
  w.markedValid = true;
  return ESP_OK;
}
inline int esp_ota_mark_app_invalid_rollback_and_reboot() {
  w.rolledBack = true;
  throw Reset{ESP_RST_SW};
}

struct UpdateStub {
  size_t size = 0;
  bool done = false;
  bool begin(size_t n) { size = n; done = false; return !w.updateFails; }
  size_t writeStream(Stream& in) { w.flashed = in.rest(); advance(8000000); return w.flashed.size(); }
  bool end() { return done = w.flashed.size() == size; }
  void abort() {}
  bool isFinished() { return done; }
  int getError() { return 0; }
  const char* errorString() { return "stub"; }
};
static UpdateStub Update;

// ----------------------------------------------------------------- storage
#define FILE_READ "r"
#define FILE_WRITE "w"
#define FILE_APPEND "a"
struct File : Stream {
  bool ok = false;
  char name[24] = {};
  size_t pos = 0;
  File() = default;
  std::string& data() const { return w.files[name]; }
  explicit operator bool() const { return ok; }
  bool isDirectory() const { return false; }
  size_t size() const { return data().size(); }
  size_t available() const { return data().size() - std::min(pos, data().size()); }
  void close() { ok = false; }
  void seek(size_t p) { pos = p; }
  int read(uint8_t* b, size_t n) {
    n = std::min(n, available());
    memcpy(b, data().data() + pos, n);
    pos += n;
    return int(n);
  }
  int read() { uint8_t c; return read(&c, 1) ? c : -1; }
  int peek() override { return available() ? uint8_t(data()[pos]) : -1; }
  std::string rest() override { return data().substr(pos); }
  size_t write(const uint8_t* b, size_t n) { w.nvsWrites.push_back(w.totalMs); data().append((const char*)b, n); return n; }
  size_t print(const char* t) { return write((const uint8_t*)t, strlen(t)); }
  size_t print(char c) { return write((const uint8_t*)&c, 1); }
  size_t print(const String& t) { return print(t.c_str()); }
  String readStringUntil(char end) {
    String r;
    for (int c; (c = read()) >= 0 && c != end;) r += char(c);
    return r;
  }
};
namespace fs {
struct FS {
  bool begin(bool format) {
    if (w.fsBroken && !format) return false;
    if (w.fsBroken) w.files.clear();
    w.fsBroken = false;
    return true;
  }
  bool format() { w.files.clear(); return true; }
  bool exists(const char* n) { return w.files.count(n) != 0; }
  bool remove(const char* n) { return w.files.erase(n) != 0; }
  size_t totalBytes() { return 0x150000; }
  size_t usedBytes() { size_t n = 8192; for (auto& f : w.files) n += f.second.size(); return n; }
  File open(const char* n, const char* mode = FILE_READ) {
    File f;
    if (*mode == 'r' && !exists(n)) return f;
    f.ok = true;
    snprintf(f.name, sizeof f.name, "%s", n);
    if (*mode == 'w') w.files[n].clear();
    if (*mode == 'a') f.pos = w.files[n].size();
    return f;
  }
};
}  // namespace fs
static fs::FS LittleFS;

struct Preferences {
  char ns[8] = {};
  bool begin(const char* n, bool) { snprintf(ns, sizeof ns, "%s", n); return true; }
  void end() {}
  std::string key(const char* k) const { return std::string(ns) + "/" + k; }
  int getInt(const char* k, int d) { auto i = w.nvs.find(key(k)); return i == w.nvs.end() ? d : i->second; }
  void putInt(const char* k, int v) { w.nvs[key(k)] = v; w.nvsWrites.push_back(w.totalMs); }
  bool getBool(const char* k, bool d) { return getInt(k, d); }
  void putBool(const char* k, bool v) { putInt(k, v); }
};

// ----------------------------------------------------------------- BLE
struct BLEUUID {
  BLEUUID(uint16_t) {}
  BLEUUID(const char*) {}
};
struct BLEConnInfo {
  uint16_t id;
  uint16_t getHandle() const { return id; }
};
struct BLECharacteristic {
  typedef void (*WriteHandler)(BLECharacteristic&, const BLEConnInfo&);
  int kind = 0;  // 1 = fan, 2 = OTA TX, 3 = OTA RX
  WriteHandler handler = nullptr;
  explicit operator bool() const { return kind != 0; }
  void onWrite(WriteHandler h);
  bool isSubscribed(uint16_t id) const { return id == w.peer && w.subscribed; }
  bool notify(uint16_t id, const uint8_t* d, size_t n) {
    if (id != w.peer || w.notifyFails) return false;
    (kind == 1 ? w.fanMsg : w.otaMsg).emplace_back((const char*)d, n);
    return true;
  }
  const uint8_t* getValue(size_t* n) const {
    *n = w.value[kind].size();
    return (const uint8_t*)w.value[kind].data();
  }
  void setValue(const String& v) { w.value[kind] = v.s; }
};
struct BLEProps {
  int v;
  BLEProps operator|(BLEProps o) const { return {v | o.v}; }
};
struct BLEProperty {
  static constexpr BLEProps Read{1}, Write{2}, Notify{4}, WriteNR{8};
};
struct BLEPermission { enum { ReadWriteOpen, None, WriteOpen }; };
struct BLEService {
  bool ok = false;
  explicit operator bool() const { return ok; }
  BLECharacteristic createCharacteristic(const char* uuid, BLEProps, int) {
    BLECharacteristic c;
    c.kind = uuid[4] == 'f' ? 1 : uuid[7] == '3' ? 2 : 3;
    return c;
  }
};
struct BLEServer {
  typedef void (*ConnectHandler)(BLEServer&, const BLEConnInfo&);
  typedef void (*DisconnectHandler)(BLEServer&, const BLEConnInfo&, uint8_t);
  bool ok = false;
  explicit operator bool() const { return ok; }
  void advertiseOnDisconnect(bool) {}
  void onConnect(ConnectHandler h);
  void onDisconnect(DisconnectHandler h);
  BLEService createService(const char*) { BLEService s; s.ok = true; return s; }
  bool start() { return true; }
  void disconnect(uint16_t id) { w.dropPeer = id == w.peer; }  // the event follows from the radio task
};
struct BLEAdvertising {
  bool ok = false;
  explicit operator bool() const { return ok; }
  void addServiceUUID(const BLEUUID&) {}
  void setScanResponse(bool) {}
  void setMinPreferred(int) {}
  void setMaxPreferred(int) {}
  bool start() { w.advertising = w.radioOn; return w.advertising; }
  void stop() { w.advertising = false; }
  bool isAdvertising() { return w.advertising; }
};
struct BLEStub {
  bool begin(const char*) { return w.radioOn = !w.bleFails; }
  bool setMTU(int) { return true; }
  BLEServer createServer() { BLEServer s; s.ok = true; return s; }
  BLEAdvertising getAdvertising() { BLEAdvertising a; a.ok = true; return a; }
};
static BLEStub BLE;

// ----------------------------------------------------------------- OneButton 2.6
// Same states and timing as the library: 50 ms debounce, click counted after 400 ms.
class OneButton {
 public:
  typedef void (*Handler)();
  OneButton(int pin, bool, bool) : pin(pin) { pinMode(pin, INPUT_PULLUP); }
  void attachClick(Handler h) { click = h; }
  void attachDoubleClick(Handler h) { twice = h; }
  void attachMultiClick(Handler h) { many = h; }
  void attachLongPressStop(Handler h) { released = h; }
  void setPressMs(unsigned ms) { pressMs = ms; }
  void setClickMs(unsigned ms) { clickMs = ms; }
  int getNumberClicks() const { return clicks; }
  void tick() {
    const unsigned long now = millis();
    const bool raw = digitalRead(pin) == LOW;
    if (raw != last) { last = raw; changed = now; }
    else if (now - changed >= 50) down = raw;
    const unsigned long wait = now - since;
    switch (state) {
      case IDLE: if (down) { state = DOWN; since = now; clicks = 0; } break;
      case DOWN: if (!down) { state = UP; since = now; } else if (wait > pressMs) state = PRESS; break;
      case UP: clicks++; state = COUNT; break;
      case COUNT:
        if (down) { state = DOWN; since = now; }
        else if (wait >= clickMs) {
          (clicks == 1 ? click : clicks == 2 ? twice : many)();
          state = IDLE; clicks = 0; since = millis();
        }
        break;
      case PRESS: if (!down) state = END; break;
      case END: released(); state = IDLE; clicks = 0; since = millis(); break;
    }
  }

 private:
  enum { IDLE, DOWN, UP, COUNT, PRESS, END } state = IDLE;
  int pin, clicks = 0;
  bool last = false, down = false;
  unsigned pressMs = 800, clickMs = 400;
  unsigned long changed = 0, since = 0;
  Handler click = nullptr, twice = nullptr, many = nullptr, released = nullptr;
};
