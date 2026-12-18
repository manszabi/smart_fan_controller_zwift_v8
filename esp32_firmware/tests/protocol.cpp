#include "../FanProtocol.h"
#include "../FanSafety.h"
#include <cassert>

int main() {
  FanSession s;
  s.connect(FanSession::none);
  assert(!s.connected() && !s.ready());
  s.connect(0);
  assert(s.owns(0) && !s.ready());
  s.connect(7);
  assert(!s.owns(7) && !s.disconnect(7));
  assert(!strcmp(s.authenticate(7, "ok", "ok", 1), "AUTH_REQUIRED"));
  assert(!strcmp(s.authenticate(0, "ok", "ok", 1), "AUTH_OK"));
  assert(s.ready() && s.authorized(0) && !s.authorized(7));
  s.revoke();
  assert(!s.ready());
  assert(s.disconnect(0));
  s.connect(42);
  assert(!s.ready());
  constexpr uint32_t start = UINT32_MAX - 100;
  for (int i = 0; i < 4; ++i) {
    assert(!strcmp(s.authenticate(42, "ok!", "ok", start), "AUTH_FAIL"));
    assert(s.disconnect(42));
    s.connect(42);
  }
  assert(!strcmp(s.authenticate(42, "NO", "ok", start), "AUTH_LOCKED"));
  assert(s.disconnect(42));
  s.connect(5);
  assert(!strcmp(s.authenticate(5, "ok", "ok", start + 59999), "AUTH_LOCKED"));
  assert(!strcmp(s.authenticate(5, "ok", "ok", start + 60000), "AUTH_OK"));
  assert(s.disconnect(5));
  s.connect(5);
  assert(!s.ready());

  char cmd[12];
  const uint8_t bytes[] = "LEVEL:3\r\n";
  assert(copyCommand(cmd, bytes, 9));
  assert(commandDigit(cmd, "LEVEL:", 3) == 3);
  assert(!copyCommand(cmd, bytes, sizeof(bytes)));
  assert(!copyCommand(cmd, nullptr, 0));
  const uint8_t injected[] = "ROLLER:1\0x";
  assert(!copyCommand(cmd, injected, sizeof(injected)-1));
  assert(!copyCommand(cmd, (const uint8_t*)"123456789012", 12));
  assert(commandDigit("LEVEL:4", "LEVEL:", 3) == -1);
  assert(commandDigit("LEVEL:", "LEVEL:", 3) == -1);
  assert(commandDigit("ROLLER:0", "ROLLER:", 1) == 0);
  assert(commandDigit("ROLLER:1", "ROLLER:", 1) == 1);
  assert(commandDigit("ROLLER:12", "ROLLER:", 1) == -1);
  assert(commandDigit("ROLLER:2", "ROLLER:", 1) == -1);
  BleCommand on{true, 2, true, 1};
  on.discardStarts();
  assert(!on.hasCommand && !on.hasMainCommand);
  BleCommand off{true, 0, true, 0};
  off.discardStarts();
  assert(off.hasCommand && off.hasMainCommand);

  assert(!otaTrialPassed(start + 29999, start, true, true));
  assert(!otaTrialPassed(start + 30000, start, false, true));
  assert(!otaTrialPassed(start + 30000, start, true, false));
  assert(otaTrialPassed(start + 30000, start, true, true));
}
