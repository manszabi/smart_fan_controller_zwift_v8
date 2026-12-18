#pragma once
#include <stdint.h>

// A restored automatic zone can be active without any prior BLE session.
struct OfflineTimer {
  bool armed = false;
  uint32_t since = 0;

  bool expired(uint32_t now, bool active, uint32_t limit) {
    if (!active) {
      armed = false;
      return false;
    }
    if (!armed) {
      since = now;
      armed = true;
    }
    return uint32_t(now - since) >= limit;
  }
};

// Track only contiguous payloads. Control traffic cannot extend the deadline.
struct OtaProgress {
  uint32_t last = 0;
  int bytes = 0;
  bool gap = false;

  void nextPart() {
    bytes = 0;
    gap = false;
  }

  bool accept(uint32_t now, int offset, int len, int mtu, int capacity) {
    if (gap || offset != bytes || len <= 0 || len > mtu || len > capacity - bytes) {
      gap = true;
      return false;
    }
    bytes += len;
    last = now;
    return true;
  }

  bool expired(uint32_t now) const {
    return uint32_t(now - last) >= 30000;
  }
};
