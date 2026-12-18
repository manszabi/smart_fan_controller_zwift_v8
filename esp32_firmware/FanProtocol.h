#pragma once

#include <atomic>
#include <stdint.h>
#include <string.h>

// One controlling client. The BLE host owns the handle and PIN attempts.
// loop() can revoke access before suspending the radio.
class FanSession {
 public:
  static constexpr unsigned maxAttempts = 5;
  static constexpr uint32_t lockoutMs = 60000;
  static constexpr uint16_t none = UINT16_MAX;

  uint16_t peer() const { return handle.load(); }
  bool connected() const { return peer() != none; }

  void connect(uint16_t id) {
    if (connected() || id == none) return;
    authenticated = false;
    handle.store(id);
  }

  bool disconnect(uint16_t id) {
    if (!owns(id)) return false;
    authenticated = false;
    handle.store(none);
    // Failed attempts and the lockout survive reconnects.
    return true;
  }

  void revoke() { authenticated = false; }
  bool ready() const { return connected() && authenticated.load(); }
  bool owns(uint16_t id) const { return id != none && peer() == id; }
  bool authorized(uint16_t id) const { return owns(id) && authenticated; }

  const char* authenticate(uint16_t id, const char* pin, const char* expected, uint32_t now) {
    if (!owns(id)) return "AUTH_REQUIRED";
    authenticated = false;
    if (attempts >= maxAttempts) {
      if (uint32_t(now - lockedAt) < lockoutMs) return "AUTH_LOCKED";
      attempts = 0;
    }
    if (*expected && strcmp(pin, expected) == 0) {
      authenticated = true;
      attempts = 0;
      return "AUTH_OK";
    }
    if (++attempts >= maxAttempts) {
      lockedAt = now;
      return "AUTH_LOCKED";
    }
    return "AUTH_FAIL";
  }

 private:
  std::atomic<uint16_t> handle{none};
  std::atomic<bool> authenticated{false};
  unsigned attempts = 0;
  uint32_t lockedAt = 0;
};

// One ASCII digit only. Never accept a truncated or suffixed command.
inline int commandDigit(const char* value, const char* prefix, int maximum) {
  const size_t n = strlen(prefix);
  if (strncmp(value, prefix, n) != 0 || !value[n] || value[n + 1]) return -1;
  const int digit = value[n] - '0';
  return digit >= 0 && digit <= maximum ? digit : -1;
}

template <size_t N>
bool copyCommand(char (&cmd)[N], const uint8_t* data, size_t len) {
  if (!data || !len || len >= N || memchr(data, 0, len)) return false;
  while (len && (data[len - 1] == '\r' || data[len - 1] == '\n')) --len;
  if (!len) return false;
  memcpy(cmd, data, len);
  cmd[len] = 0;
  return true;
}

struct BleCommand {
  bool hasCommand;
  int zone;
  bool hasMainCommand;
  int mainCommand;

  // Called under bleCmdMux. Keep shutdown commands even after a disconnect.
  void discardStarts() volatile {
    if (zone != 0) hasCommand = false;
    if (mainCommand != 0) hasMainCommand = false;
  }
};
