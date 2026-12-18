#include "../FanSafety.h"
#include <cassert>

int main() {
  constexpr uint32_t limit = 720000;
  OfflineTimer timer;
  // Restored and active at boot. Zero is a valid starting time.
  assert(!timer.expired(0, true, limit));
  assert(!timer.expired(limit - 1, true, limit));
  assert(timer.expired(limit, true, limit));
  // Reconnect, manual mode or zone zero disarms and resets the deadline.
  assert(!timer.expired(limit + 1, false, limit));
  assert(!timer.expired(limit + 2, true, limit));
  assert(!timer.expired(2 * limit, false, limit));
  constexpr uint32_t start = UINT32_MAX - 100;
  assert(!timer.expired(start, true, limit));
  assert(!timer.expired(start + limit - 1, true, limit));
  assert(timer.expired(start + limit, true, limit));

  OtaProgress part;
  part.last = start;
  assert(part.accept(start + 10, 0, 100, 100, 150));
  assert(!part.accept(start + 15, 200, 50, 100, 150)); // missing chunk
  assert(!part.accept(start + 20, 100, 50, 100, 150)); // inconsistent part
  assert(part.gap && part.bytes == 100);
  part.nextPart();
  assert(!part.expired(start + 30009));
  assert(part.expired(start + 30010)); // retry alone is not progress
  assert(part.accept(1000, 0, 100, 100, 150));
  assert(!part.accept(1001, 100, 51, 100, 150)); // overflow
  part.nextPart();
  assert(part.accept(2000, 0, 100, 100, 150));
  assert(part.accept(2001, 100, 50, 100, 150));
  assert(!part.gap && part.bytes == 150);
}
