"""The PC tools without a radio, a board or a serial port."""

import asyncio
import hashlib
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(Path(name).stem, ROOT / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def firmware(chip=5, descriptor=bytes.fromhex("3254cdab"), size=4096):
    image = bytearray(size - 32)
    image[0] = 0xE9
    image[12] = chip
    image[0x20:0x24] = descriptor
    return bytes(image) + hashlib.sha256(image).digest()


FILES = {
    "c3": (firmware(), "ESP32-C3"),
    "c6": (firmware(13), "ESP32-C6"),
    "full": (firmware(size=0x150000), "ESP32-C3"),
    "other board": (firmware(9), None),
    "bootloader": (firmware(descriptor=b"\x50\0\0\0"), None),
    "truncated": (firmware()[:-100], None),
    "too big": (firmware(size=0x150001), None),
    "partitions": (b"\xaa\x50" + bytes(3070), None),
    "gzip": (b"\x1f\x8b" + bytes(100), None),
    "short": (b"\xe9", None),
    "empty": (b"", None),
}


@pytest.mark.parametrize("name", FILES)
def test_firmware_file_check(tmp_path, name):
    """The checker and the sender must agree on what may be uploaded."""
    image, board = FILES[name]
    file = tmp_path / "firmware.bin"
    file.write_bytes(image)
    result = subprocess.run(
        [sys.executable, str(ROOT / "ota_diagnostic.py"), str(file)],
        capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == (0 if board else 1), result.stdout
    ota = load("sender/ota.py")
    if board:
        assert board.encode() in result.stdout and board in ota.check_image(image)
    else:
        with pytest.raises(ValueError):
            ota.check_image(image)


def test_sender_tells_why_the_file_is_wrong(tmp_path, capsys):
    file = tmp_path / "bootloader.bin"
    file.write_bytes(FILES["bootloader"][0])
    assert load("sender/ota.py").main(["AA:BB:CC:DD:EE:FF", str(file)]) == 1
    assert "*.ino.bin" in capsys.readouterr().out


class Controller:
    """Answers like the firmware; drops the link at every `drop`-th LEVEL command."""

    def __init__(self, pin="123456", drop=0):
        self.pin, self.drop = pin, drop
        self.commands, self.log, self.connections = [], ["[ver] 7.22.0"], 0

    def count(self, prefix):
        return sum(command.startswith(prefix) for command in self.commands)


@pytest.fixture
def stress(monkeypatch, tmp_path):
    tool = load("fan_stress.py")

    class Client:
        def __init__(self, _address, disconnected_callback):
            self.lost, self.is_connected = disconnected_callback, False

        async def connect(self):
            self.is_connected = True
            tool.controller.connections += 1

        async def disconnect(self):
            self.is_connected = False

        async def start_notify(self, _uuid, callback):
            self.notify = callback

        async def stop_notify(self, _uuid):
            pass

        async def write_gatt_char(self, _uuid, data, response):
            assert response
            device, command = tool.controller, bytes(data).decode()
            device.commands.append(command)
            if command.startswith("AUTH:"):
                self.notify(0, b"AUTH_OK" if command[5:] == device.pin else b"AUTH_FAIL")
            elif command == "DIAG?":
                for part in (tool.BEGIN, "\n".join(device.log).encode() + b"\n", tool.END):
                    self.notify(0, part)
            elif command.startswith("LEVEL:") and device.drop and device.count("LEVEL:") % device.drop == 0:
                self.is_connected = False
                self.lost(self)
                raise OSError("link lost")
            await asyncio.sleep(0)

    monkeypatch.setattr(tool, "BleakClient", Client)

    def run(controller, *args):
        tool.controller = controller
        log = tmp_path / "stress.log"
        monkeypatch.setattr(sys, "argv", [
            "fan_stress.py", "--address", "x", "--dwell", "0.001", "--reconnect-wait", "0", "--log", str(log), *args])
        code = asyncio.run(asyncio.wait_for(tool.main(), 20))
        return code, log.read_text(encoding="utf-8")

    return run


def test_stress_stops_at_a_wrong_pin(stress):
    controller = Controller(pin="999999")
    assert stress(controller, "--reconnect")[0] == 1
    assert controller.connections == 1  # five attempts would lock the controller


def test_stress_counts_cycles_across_reconnections(stress):
    controller = Controller(drop=7)
    assert stress(controller, "--cycles", "3", "--reconnect")[0] == 0
    assert controller.connections > 1 and controller.count("LEVEL:") < 30
    assert stress(Controller(drop=7), "--cycles", "3")[0] == 1


def test_stress_notices_a_reset_when_the_log_is_full(stress, monkeypatch):
    controller = Controller()
    controller.log += [f"[boot] reason=BROWNOUT(9) heap={i}" for i in range(8)]
    count = controller.count

    def reset_during_the_run(prefix):
        # the controller drops the oldest entry, so the number of lines stays the same
        if controller.commands.count("DIAG?") == 1:
            controller.log = controller.log[:1] + controller.log[2:] + ["[boot] reason=PANIC(4) heap=9"]
            controller.count = count
        return count(prefix)

    controller.drop = 10**6
    controller.count = reset_during_the_run
    code, log = stress(controller, "--cycles", "2", "--check-interval", "0.0001")
    assert code == 0
    assert log.count("ÚJ RESET") == 1 and "PANIC(4)" in log


@pytest.mark.skipif(sys.platform == "win32", reason="pty szükséges")
def test_monitor_joins_lines_and_reconnects(tmp_path, capsys):
    pytest.importorskip("serial")
    import pty

    monitor_tool = load("serial_monitor.py")
    port = tmp_path / "tty"

    def plug_in():
        master, slave = pty.openpty()
        port.symlink_to(os.ttyname(slave))
        return master, slave

    def wait_for(text):
        seen = ""
        for _ in range(200):
            seen += capsys.readouterr().out
            if text in seen:
                return
            time.sleep(0.05)
        raise AssertionError((text, seen))

    ends = plug_in()
    monitor = monitor_tool.SerialMonitor(port=str(port))
    monitor.reconnect_delay = 0.05
    assert monitor.connect()
    try:
        os.write(ends[0], b"[boot] reason=BROWN")
        time.sleep(0.2)
        os.write(ends[0], b"OUT(9)\n")
        wait_for("RX: [boot] reason=BROWNOUT(9)\n")
        port.unlink()
        for end in ends:
            os.close(end)
        wait_for("Újracsatlakozás")
        ends = plug_in()
        wait_for("Csatlakozva")
        os.write(ends[0], b"[ver] 7.22.0\n")
        wait_for("RX: [ver] 7.22.0")
    finally:
        monitor.close()
