// The whole sketch on a PC: real program logic, simulated board, relays, mains and phone.
// Usage: firmware_sim            all scenarios
//        firmware_sim NAME...    selected ones; firmware_sim --list
// Compiled and started by test_firmware.py.
#include "sim_stubs.h"

World& w = *new World;
static void suspendBle();  // the Arduino builder generates this prototype
#define long int           // 32 bits, as on the ESP32: time arithmetic must wrap here too
#include "../FanController_OTA_debug.ino"
#undef long

// ----------------------------------------------------------------- board
static BLEServer::ConnectHandler& onConnectCb = *new BLEServer::ConnectHandler{};
static BLEServer::DisconnectHandler& onDisconnectCb = *new BLEServer::DisconnectHandler{};
static BLECharacteristic::WriteHandler* const writeCb = new BLECharacteristic::WriteHandler[4]{};
void BLEServer::onConnect(ConnectHandler h) { onConnectCb = h; }
void BLEServer::onDisconnect(DisconnectHandler h) { onDisconnectCb = h; }
void BLECharacteristic::onWrite(WriteHandler h) { writeCb[kind] = h; }

static const int fanPin[3] = { RELAY_FAN1, RELAY_FAN2, RELAY_FAN3 };
static bool powered() { return w.isOut[RELAY_EN] && w.out[RELAY_EN] == HIGH; }
static bool relay(int pin) { return powered() && w.isOut[pin] && w.out[pin] == LOW; }
static bool rollerOn() { return w.mainWelded || (relay(RELAY_MAIN) && !w.mainDead); }
static bool fanRelay(int i) { return w.fanWelded[i] || (relay(fanPin[i]) && !w.fanDead[i]); }
static int fanSpeed() {  // 0 = not running
  for (int i = 0; i < 3; i++) if (w.mains && rollerOn() && fanRelay(i)) return i + 1;
  return 0;
}

int digitalRead(int pin) {
  if (pin == BUTTON_PIN) return w.button ? LOW : HIGH;
  for (int i = 0; i < 3; i++) {
    if (pin != fanSensePins[i]) continue;
    const bool ac = w.mains && rollerOn() && !fanRelay(i);  // opto on the normally closed contact
    return ac && w.us / 1000 % 10 ? LOW : HIGH;             // short HIGH at every zero crossing
  }
  return w.isOut[pin] ? w.out[pin] : HIGH;
}

struct Checks {
  int failures = 0, zone = 0;
  long wrong = 0;
  uint64_t since = 0;
  std::vector<std::string> bad;
};
static Checks& chk = *new Checks;
static void violation(const char* text) {
  char line[160];
  snprintf(line, sizeof line, "%.3f s: %s (roller=%d fan=%d zone=%d)", w.totalMs / 1000.0, text, rollerOn(), fanSpeed(), currentZone);
  if (chk.bad.empty() || chk.bad.back().find(text) == std::string::npos) chk.bad.push_back(line);
}
static void check(bool ok, const char* text) {
  printf("  %s %s\n", ok ? "OK  " : "FAIL", text);
  if (!ok) chk.failures++;
}

void digitalWrite(int pin, int level) {
  w.out[pin] = level;
  if (relay(RELAY_FAN1) + relay(RELAY_FAN2) + relay(RELAY_FAN3) > 1) violation("two fan relays driven at once");
}

enum { RUNNING, ASLEEP };
static int& state = *new int(RUNNING);

// Rules that must hold at any moment, whatever the user and the phone do.
static void observe() {
  if (state != RUNNING) return;
  if (!mainActive && relay(RELAY_MAIN)) violation("roller driven while the program believes it is off");
  if (currentZone != chk.zone || !mainActive || zoneChangeInProgress || currentState != STATE_NORMAL || otaIsRunning()) {
    chk.zone = currentZone;
    chk.since = w.totalMs;
  }
  if (mainActive && w.totalMs - chk.since > 200 && !w.mainDead && w.mains) {
    const int z = currentZone;
    if (z && !w.fanDead[z - 1] && !relay(fanPin[z - 1])) violation("roller on, level selected, fan relay not driven");
  }
}

static void dropConnection() {
  if (w.peer == 0xffff) return;
  const BLEConnInfo c{ w.peer };
  w.peer = 0xffff;
  w.dropPeer = false;
  if (onDisconnectCb) onDisconnectCb(server, c, 0x13);
}

void advance(uint64_t us) {
  const uint64_t end = w.us + us;
  while (w.us < end) {
    w.us = std::min(end, (w.us / 1000 + 1) * 1000);
    if (w.us % 1000) continue;
    w.totalMs++;
    if (w.wdtOn && w.us - w.wdtFed > w.wdtMs * 1000ull) throw Reset{ ESP_RST_TASK_WDT };
    if (w.dropPeer) dropConnection();
    if (w.every) w.every();
    observe();
  }
}

// ----------------------------------------------------------------- reset
// A reset restores every global of the sketch, except the RTC_NOINIT ones.
extern "C" char __data_start[], _end[], __start_rtcnoinit[], __stop_rtcnoinit[];
static std::string& image = *new std::string;
static std::vector<int>& boots = *new std::vector<int>;

static void step(void (*code)()) {
  try {
    code();
  } catch (Sleep&) {
    state = ASLEEP;
    w.wdtOn = false;
    dropConnection();
    w.advertising = w.radioOn = false;
  }
}
static void boot(int reason, bool gpioWake = false) {
  for (;;) {
    dropConnection();
    const std::string rtc(__start_rtcnoinit, __stop_rtcnoinit);
    memcpy(__data_start, image.data(), image.size());
    memcpy(__start_rtcnoinit, rtc.data(), rtc.size());
    asm volatile("" ::: "memory");
    for (int p = 0; p < 32; p++) w.out[p] = w.isOut[p] = 0;
    onConnectCb = nullptr;
    onDisconnectCb = nullptr;
    for (int i = 0; i < 4; i++) writeCb[i] = nullptr;
    w.us = 0;
    w.wdtOn = w.advertising = w.radioOn = false;
    w.reason = reason;
    w.gpioWake = gpioWake;
    state = RUNNING;
    boots.push_back(reason);
    try {
      step(setup);
      return;
    } catch (Reset& r) {
      reason = r.reason;
      gpioWake = false;
    }
  }
}
static void run(uint64_t ms) {
  const uint64_t end = w.totalMs + ms;
  while (w.totalMs < end) {
    if (state == ASLEEP) {
      if (w.button) boot(ESP_RST_DEEPSLEEP, true);
      else w.totalMs++;
      continue;
    }
    try {
      step(loop);
      if (state == RUNNING) advance(1000);
    } catch (Reset& r) {
      boot(r.reason);
    }
  }
}
static void powerOn() {  // mains cable plugged in: RTC memory holds garbage
  for (char* p = __start_rtcnoinit; p < __stop_rtcnoinit; p++) *p = char(rand());
  boot(ESP_RST_POWERON);
}

// ----------------------------------------------------------------- user and phone
static void press(int ms = 120) { w.button = true; run(ms); w.button = false; }
static void clicks(int n) {
  for (int i = 0; i < n; i++) { press(); run(150); }
  run(700);
}
static void wake() { press(); run(2500); }  // boot + relay self-test
static void send(int kind, const std::string& data) {
  if (w.peer == 0xffff || !writeCb[kind]) return;
  BLECharacteristic c;
  c.kind = kind;
  w.value[kind] = data;
  writeCb[kind](c, BLEConnInfo{ w.peer });
}
static bool link(uint16_t id = 1) {
  if (!w.advertising || w.peer != 0xffff) return false;
  w.advertising = false;
  w.peer = id;
  w.subscribed = true;
  onConnectCb(server, BLEConnInfo{ id });
  return true;
}
static bool app(int level = -1) {  // what the PC program does after connecting
  if (!link()) return false;
  send(1, "AUTH:" BLE_AUTH_PIN);
  run(40);
  send(1, "ROLLER:1");
  run(150);
  if (level >= 0) { send(1, "LEVEL:" + std::to_string(level)); run(150); }
  return true;
}
static void level(int n) { send(1, "LEVEL:" + std::to_string(n)); run(150); }
static const std::string& diag() { return w.files["/diag.log"]; }
static bool logged(const char* text) { return diag().find(text) != std::string::npos; }
static bool got(std::vector<std::string>& messages, const std::string& start) {
  for (auto& m : messages) if (m.compare(0, start.size(), start) == 0) return true;
  return false;
}
static bool allOff() { return !rollerOn() && !fanSpeed() && !powered(); }

// ----------------------------------------------------------------- scenarios
static void normal_ride() {
  check(state == ASLEEP && allOff(), "plugged in: sleeping, everything off");
  wake();
  check(state == RUNNING && allOff() && w.advertising, "button: awake, advertising, outputs off");
  check(app(2) && rollerOn() && fanSpeed() == 2, "app: roller on, level 2");
  level(3);
  check(fanSpeed() == 3, "level 3");
  level(0);
  check(rollerOn() && fanSpeed() == 0, "level 0: only the roller runs");
  level(1);
  send(1, "ROLLER:0");
  run(100);
  check(allOff() && got(w.fanMsg, "ROLLER_OFF"), "ROLLER:0: everything off, confirmed");
}
static void button_only() {
  wake();
  clicks(1);
  check(rollerOn() && fanSpeed() == 0, "click: roller on");
  clicks(2);
  check(fanSpeed() == 1 && !w.advertising, "double click: manual mode, level 1, radio off");
  clicks(2);
  clicks(2);
  check(fanSpeed() == 3, "two more double clicks: level 3");
  clicks(1);
  check(rollerOn() && fanSpeed() == 0, "click: fan off, roller stays on");
  clicks(1);
  check(allOff(), "click: everything off");
  clicks(3);
  run(1000);
  check(w.advertising, "triple click: automatic mode, advertising again");
}
static void pause_with_button() {
  wake();
  app(2);
  clicks(1);
  clicks(1);
  check(allOff(), "two clicks: fan, then roller off");
  run(2000);  // right after a click the button has priority
  level(3);
  check(allOff(), "the app asks for level 3 meanwhile: still off");
  clicks(1);
  check(rollerOn() && fanSpeed() == 3, "click: the roller starts and so does the requested level 3");
}
static void back_to_automatic() {
  wake();
  clicks(1);
  clicks(2);
  check(fanSpeed() == 1 && !w.advertising, "manual mode, level 1");
  clicks(3);
  check(app(2) && fanSpeed() == 2, "triple click, the app reconnects at once: its level is not lost");
}
static void manual_before_roller() {
  wake();
  clicks(2);
  check(allOff(), "double click with everything off: only selects level 1");
  clicks(1);
  check(rollerOn() && fanSpeed() == 1, "click: roller and the selected level 1");
}
static void restore_after_brownout() {
  wake();
  app(2);
  run(5000);
  boot(ESP_RST_BROWNOUT);
  check(rollerOn() && fanSpeed() == 2, "brownout while riding: roller and level 2 are back");
  check(logged("reason=BROWNOUT"), "logged");
  run(60000);
  send(1, "ROLLER:0");
  app();
  send(1, "ROLLER:0");
  run(500);
  boot(ESP_RST_BROWNOUT);
  check(allOff(), "brownout after switching off: stays off");
}
static void power_glitch() {
  wake();
  app(2);
  run(5000);
  boot(ESP_RST_PWR_GLITCH);
  check(rollerOn() && fanSpeed() == 2, "power glitch reset while riding: roller and level 2 are back");
  check(logged("PWR_GLITCH"), "the log names the reason");
}
static void no_start_after_loop_break() {
  wake();
  app(2);
  run(35000);
  for (int i = 0; i < 3; i++) { boot(ESP_RST_BROWNOUT); run(3000); }
  check(allOff() && logged("loop-break"), "third brownout in a row: stays off");
  run(60000);
  boot(ESP_RST_BROWNOUT);
  run(1000);
  check(allOff(), "a later reset must not start the roller by itself");
}
static void no_start_after_crash() {
  wake();
  app(3);
  run(35000);
  boot(ESP_RST_PANIC);
  run(60000);
  check(allOff(), "program crash: stays off");
  boot(ESP_RST_TASK_WDT);
  run(1000);
  check(allOff(), "a later reset must not start the roller by itself");
}
static void nvs_only_restore() {  // RTC memory lost with the supply voltage
  wake();
  app(3);
  run(40000);
  level(0);
  send(1, "ROLLER:0");
  run(2000);
  send(1, "ROLLER:1");
  run(2000);
  check(rollerOn() && fanSpeed() == 0, "only the roller runs");
  for (char* p = __start_rtcnoinit; p < __stop_rtcnoinit; p++) *p = char(rand());
  boot(ESP_RST_BROWNOUT);
  run(500);
  check(rollerOn() && fanSpeed() == 0, "restored from flash: the fan does not start at the old level");
}
static void flash_wear() {
  wake();
  app(2);
  run(600000);
  const size_t n = w.nvsWrites.size();
  level(3);
  run(1000);
  check(w.nvsWrites.size() == n, "level change: no flash write while the relay switches");
  run(31000);
  check(w.nvsWrites.size() == n + 1 && w.nvs["fan/zone"] == 3, "saved after 30 stable seconds");
  const uint64_t start = w.totalMs;
  size_t before = w.nvsWrites.size();
  for (int i = 0; i < 31; i++) { level(i % 2 + 1); run(9850); }
  check(w.nvsWrites.size() == before + 1 && w.totalMs - start >= 300000, "constantly changing levels: one save in 5 minutes");
}
static void welded_fan_relay() {
  wake();
  app(2);
  run(1000);
  w.fanWelded[0] = true;
  run(1000);
  check(logged("[relay] 1 STUCK") && !rollerOn() && !powered(), "welded fan relay: fault, everything off");
  run(11000);
  check(state == ASLEEP && w.nvs["fan/main"] == 0, "asleep after 10 s");
}
static void welded_main_relay() {
  w.mainWelded = true;
  wake();
  check(logged("main stuck") && currentState == STATE_FAILSAFE, "self-test finds the welded main relay");
}
static void dead_fan_relay() {
  wake();
  app(1);
  w.fanDead[1] = true;
  level(2);
  run(2000);
  check(rollerOn() && currentState == STATE_NORMAL, "fan relay does not pull in: keeps running");
  check(logged("[relay] 2 NOAC"), "logged, as the documentation promises");
  const size_t n = diag().size();
  run(60000);
  check(diag().size() == n, "only once");
}
static void no_mains() {
  wake();
  app(2);
  run(1000);
  w.mains = false;
  run(1000);
  check(currentState == STATE_FAILSAFE && !powered(), "mains lost: outputs off");
  check(!logged("STUCK") && logged("no AC"), "logged as missing mains, not as a welded relay");
}
static void phone_lost() {
  wake();
  app(2);
  dropConnection();
  run(719000);
  check(rollerOn() && fanSpeed() == 2, "connection lost: keeps running for 12 minutes");
  run(3000);
  check(allOff(), "then everything off");
  run(3600000);
  check(state == ASLEEP, "asleep after an hour");
}
static void hold_to_sleep() {
  wake();
  app(2);
  press(2500);
  run(1500);
  check(state == ASLEEP && allOff(), "long press: sleeping, everything off");
  run(60000);
  boot(ESP_RST_BROWNOUT);
  run(1000);
  check(allOff(), "brownout during sleep: stays off");
}
static void long_wake_press() {
  press(2800);
  run(1500);
  check(state == RUNNING && allOff(), "a longer press that wakes the device does not start the roller");
  clicks(1);
  check(rollerOn(), "the next click does");
}
static void blocked_client() {
  wake();
  link(5);
  run(59000);
  check(w.peer == 5, "client without PIN: may try for a minute");
  run(3000);
  check(w.peer == 0xffff && w.advertising, "then disconnected, the app can connect again");
  check(app(1) && fanSpeed() == 1, "the app works");
  run(180000);
  check(w.peer == 1, "an authenticated client is not disconnected");
}
static void millis_wrap() {
  wake();
  app(2);
  run(1000);
  w.bootOffsetMs = 0x100000000ull - 60000 - w.us / 1000;  // as if it had been running for 49.7 days
  for (int i = 0; i < 60; i++) { level(i % 4); run(850); }
  level(3);
  run(30000);
  check(rollerOn() && fanSpeed() == 3 && currentState == STATE_NORMAL, "works through the 49.7-day counter wrap");
}

// ----------------------------------------------------------------- OTA
struct Uploader {
  std::string img;
  int badPart = -1, dropChunk = -1, sent = 0;
  size_t seen = 0;
  bool done = false;
  std::string result;
  void start() {
    const uint32_t n = img.size();
    const int parts = (n + OTA_BUF_SIZE - 1) / OTA_BUF_SIZE;
    send(3, std::string("\xFD", 1));
    send(3, { char(0xFE), char(n >> 24), char(n >> 16), char(n >> 8), char(n) });
    send(3, { char(0xFF), char(parts >> 8), char(parts), 0, 100 });
  }
  void part(int p) {
    const std::string d = img.substr(size_t(p) * OTA_BUF_SIZE, OTA_BUF_SIZE);
    for (size_t i = 0; i * 100 < d.size(); i++) {
      if (p == badPart && int(i) == dropChunk) { badPart = -1; continue; }
      send(3, std::string{ char(0xFB), char(i) } + d.substr(i * 100, 100));
      if (i % 8 == 7) run(2);
    }
    uint32_t crc = crc32_zlib((const uint8_t*)d.data(), d.size());
    if (p == badPart && dropChunk < 0) { crc ^= 1; badPart = -1; }
    send(3, { char(0xFC), char(d.size() >> 8), char(d.size()), char(p >> 8), char(p),
              char(crc >> 24), char(crc >> 16), char(crc >> 8), char(crc) });
    sent++;
  }
  void go() {
    start();
    for (int guard = 0; guard < 60000 && !done && w.peer != 0xffff; guard++) {
      run(1);
      while (seen < w.otaMsg.size()) {
        const std::string m = w.otaMsg[seen++];
        if (uint8_t(m[0]) == 0xF1) part(uint8_t(m[1]) * 256 + uint8_t(m[2]));
        if (m[0] == 0x0F) { result = m.substr(1); done = true; }
      }
    }
  }
};
static std::string firmwareImage(size_t n) {
  std::string s(n, 0);
  for (size_t i = 0; i < n; i++) s[i] = char(i * 7 + (i >> 8));
  s[0] = char(0xE9);
  return s;
}
static void ota_link() {
  link();
  send(1, "AUTH:" BLE_AUTH_PIN);
  run(100);
}
static void ota_update() {
  wake();
  ota_link();
  Uploader u;
  u.img = firmwareImage(100000);
  u.badPart = 3;
  u.go();
  check(u.result == "OTA done\n" && w.flashed == u.img, "image transferred and written, one damaged part repeated");
  check(u.sent == 8 && logged("crc retry"), "exactly one retry, logged");
  w.imageState = ESP_OTA_IMG_PENDING_VERIFY;
  const size_t n = boots.size();
  run(8000);
  check(boots.size() == n + 1 && boots.back() == ESP_RST_SW, "restarted");
  run(20000);
  check(!w.markedValid, "new program on trial");
  run(15000);
  check(w.markedValid && state == RUNNING, "accepted after 30 s");
}
static void ota_lost_chunk() {
  wake();
  ota_link();
  Uploader u;
  u.img = firmwareImage(40000);
  u.badPart = 1;
  u.dropChunk = 50;
  u.go();
  check(u.result == "OTA done\n" && w.flashed == u.img && u.sent == 4, "lost packet: the part is repeated");
}
static void ota_refused() {
  wake();
  app(1);
  Uploader u;
  u.img = firmwareImage(20000);
  u.go();
  check(u.result.find("outputs busy") != std::string::npos && fanSpeed() == 1, "refused while the outputs are on");
  level(0);
  send(1, "ROLLER:0");
  run(300);
  dropConnection();
  run(700);
  ota_link();
  Uploader bad;
  bad.seen = w.otaMsg.size();
  bad.img = firmwareImage(20000);
  bad.img[0] = 'X';
  bad.go();
  check(bad.result.find("ERR") != std::string::npos && !otaIsRunning(), "not a firmware image: refused");
  level(1);
  send(1, "ROLLER:1");
  run(200);
  check(rollerOn() && fanSpeed() == 1, "normal use continues");
}
static void ota_sleep_in_trial() {
  wake();
  w.imageState = ESP_OTA_IMG_PENDING_VERIFY;
  boot(ESP_RST_SW);
  run(5000);
  press(2500);
  run(2000);
  check(state == RUNNING && !w.markedValid && allOff(), "long press during the trial: outputs off, trial goes on");
  run(30000);
  check(w.markedValid && state == ASLEEP, "accepted, then asleep");
}

// ----------------------------------------------------------------- random use
static void random_use() {
  srand(1);
  for (int day = 0; day < 40; day++) {
    if (state == ASLEEP) wake();
    for (int i = 0; i < 120; i++) {
      switch (rand() % 16) {
        case 0: clicks(1); break;
        case 1: clicks(2); break;
        case 2: clicks(3); break;
        case 3: app(rand() % 4); break;
        case 4: dropConnection(); break;
        case 5: case 6: case 7: case 8: case 9: level(rand() % 4); break;
        case 10: send(1, rand() % 2 ? "ROLLER:1" : "ROLLER:0"); break;
        case 11: send(1, "DIAG?"); break;
        case 12: if (rand() % 8 == 0) press(2500); break;
        case 13: if (rand() % 6 == 0) boot(rand() % 2 ? ESP_RST_BROWNOUT : ESP_RST_TASK_WDT); break;
        case 14: run(rand() % 60000); break;
        case 15: if (rand() % 6 == 0) press(rand() % 3000); break;
      }
      run(rand() % 1500);
      if (state == ASLEEP && !allOff()) violation("outputs on while asleep");
    }
  }
  check(currentState == STATE_NORMAL, "no false alarm in random use");
}

struct Scenario { const char* name; void (*run)(); };
static const Scenario scenarios[] = {
#define S(n) { #n, n }
  S(normal_ride), S(button_only), S(pause_with_button), S(back_to_automatic), S(manual_before_roller),
  S(restore_after_brownout), S(power_glitch), S(no_start_after_loop_break), S(no_start_after_crash),
  S(nvs_only_restore), S(flash_wear), S(welded_fan_relay), S(welded_main_relay), S(dead_fan_relay),
  S(no_mains), S(phone_lost), S(hold_to_sleep), S(long_wake_press), S(blocked_client), S(millis_wrap),
  S(ota_update), S(ota_lost_chunk), S(ota_refused), S(ota_sleep_in_trial), S(random_use),
};

int main(int argc, char** argv) {
  if (argc > 1 && !strcmp(argv[1], "--list")) {
    for (auto& s : scenarios) puts(s.name);
    return 0;
  }
  image.assign(__data_start, _end);
  int failed = 0;
  for (auto& s : scenarios) {
    bool wanted = argc == 1;
    for (int i = 1; i < argc; i++) wanted |= !strcmp(argv[i], s.name);
    if (!wanted) continue;
    printf("%s\n", s.name);
    w = World();
    chk = Checks();
    boots.clear();
    srand(7);
    powerOn();
    s.run();
    for (size_t i = 0; i < chk.bad.size() && i < 5; i++) printf("  RULE %s\n", chk.bad[i].c_str());
    const bool ok = !chk.failures && chk.bad.empty();
    printf("%s: %s\n", s.name, ok ? "passed" : "FAILED");
    failed += !ok;
  }
  return failed != 0;
}
