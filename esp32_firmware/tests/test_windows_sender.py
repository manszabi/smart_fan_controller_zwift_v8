"""Exercise the actual launchers without an image, Bluetooth or a controller."""
from pathlib import Path
import shutil
import subprocess
import sys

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
    for name in ("ota.py", "run.bat", "setup_ota.bat"):
        shutil.copyfile(SENDER / name, sender / name)
    launcher = (sender / "run.bat").read_bytes()

    def run(name, code, message):
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", name], cwd=sender, input=b"\r\n",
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
    # Also cover a checkout nested inside the application.
    (firmware.parent / "smart_fan_controller").mkdir()
    (firmware.parent / "smart_fan_controller" / "__init__.py").touch()
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", firmware.parent / ".venv"], check=True)
    run("run.bat", 2, b"File not found")
    shutil.rmtree(firmware / ".venv")
    run("run.bat", 1, b"setup_ota.bat")
