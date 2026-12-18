"""Exercise the actual launchers without an image, Bluetooth or a controller."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SENDER = Path(__file__).resolve().parents[1] / "sender"


def test_missing_bleak_explains_installation():
    result = subprocess.run(
        [sys.executable, "-S", str(SENDER / "ota.py"), "--help"],
        cwd=SENDER, capture_output=True, timeout=15,
    )
    assert result.returncode == 1
    assert b"setup_ota.bat" in result.stderr
    assert b"-m pip install" in result.stderr
    assert b"Traceback" not in result.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe required")
def test_windows_setup_and_launch(tmp_path):
    firmware = tmp_path / "Arduino & OTA!" / "FanController_OTA_debug"
    sender = firmware / "sender"
    sender.mkdir(parents=True)
    for name in ("ota.py", "discover.py", "run.bat", "setup_ota.bat"):
        shutil.copyfile(SENDER / name, sender / name)
    launcher = (sender / "run.bat").read_bytes()

    def run(name, code, message, *args):
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", name, *args], cwd=sender, input=b"\r\n",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180,
        )
        assert result.returncode == code, result.stdout
        assert message in result.stdout, result.stdout
        assert b"Traceback" not in result.stdout

    run("setup_ota.bat", 0, b"OK - bleak")
    python = firmware / ".venv" / "Scripts" / "python.exe"
    assert python.is_file()
    run("setup_ota.bat", 0, b"OK - bleak")
    assert (sender / "run.bat").read_bytes() == launcher
    run("run.bat", 2, b"File not found")
    # Use a fake radio in this disposable copy. No connections are permitted.
    fake = sender / "bleak.py"
    fake.write_text(FAKE_RADIO)
    run("run.bat", 0, b"-52 dBm", "--scan")
    run("run.bat", 2, b"File not found", "--debug")
    run("run.bat", 2, b"Hasznalat", "--typo")
    (sender / "run.bat").write_bytes(launcher.replace(b"MODE=ota", b"MODE=scan"))
    run("run.bat", 0, b"FanController  <<")
    (sender / "run.bat").write_bytes(launcher)
    fake.unlink()
    # Also cover a checkout nested inside the application.
    (firmware.parent / "smart_fan_controller").mkdir()
    (firmware.parent / "smart_fan_controller" / "__init__.py").touch()
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", firmware.parent / ".venv"], check=True)
    run("run.bat", 2, b"File not found")
    shutil.rmtree(firmware / ".venv")
    run("run.bat", 1, b"setup_ota.bat")


FAKE_RADIO = """
from types import SimpleNamespace

class BleakScanner:
    @classmethod
    async def discover(cls, *, timeout, return_adv):
        assert timeout == 10 and return_adv
        device = SimpleNamespace(address="D4:F9:8D:03:6D:6A", name="FanController")
        data = SimpleNamespace(local_name=None, rssi=-52)
        return {device.address: (device, data)}

def BleakClient(*args, **kwargs):
    raise AssertionError("Unexpected BLE connection")
"""


@pytest.mark.parametrize("script,args", [("discover.py", []), ("ota.py", ["--scan"])])
def test_scan_entry_points(tmp_path, script, args):
    for name in ("ota.py", "discover.py"):
        shutil.copyfile(SENDER / name, tmp_path / name)
    (tmp_path / "bleak.py").write_text(FAKE_RADIO)
    result = subprocess.run(
        [sys.executable, "-S", script, *args], cwd=tmp_path, capture_output=True, timeout=15
    )
    assert result.returncode == 0, result.stderr
    assert b"-52 dBm  FanController" in result.stdout
