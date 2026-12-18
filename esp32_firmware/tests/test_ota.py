"""Radio-free tests for the shipped OTA sender and shared firmware logic."""

import asyncio
import importlib.util
import re
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sender_ota", ROOT / "sender" / "ota.py")
ota = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ota)


def test_cli_failure_has_nonzero_status(tmp_path):
    result = subprocess.run(
        [sys.executable, ota.__file__, "invalid", str(tmp_path / "missing.bin")],
        capture_output=True,
        input="",
        text=True,
        timeout=10,
        check=False,
    )
    assert "Invalid Address" in result.stdout
    assert result.returncode == 2


def test_retransmit_and_tail_crc():
    async def scenario():
        image = b"x" * ota.PART + b"tail"
        events = asyncio.Queue()
        for part in (0, 0, 1):
            events.put_nowait(struct.pack(">BH", 0xF1, part))
        events.put_nowait(bytes([0xF2, 0, 2]))
        events.put_nowait(bytes([15]) + b"OTA done\n")
        client = MagicMock(write_gatt_char=AsyncMock())
        assert await ota.transfer(client, image, events)
        frames = [c.args[1] for c in client.write_gatt_char.await_args_list]
        assert [f[0] for f in frames[:3]] == [0xFD, 0xFE, 0xFF]
        assert frames[3:164] == frames[164:325]
        assert frames[-1] == struct.pack(">BHHI", 0xFC, 4, 1, zlib.crc32(b"tail"))

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "event,error",
    [
        (None, ConnectionError),
        (bytes([241]), ValueError),
        (bytes([241, 0, 2]), ValueError),
        ("silent", asyncio.TimeoutError),
    ],
)
def test_bad_update_cannot_hang(event, error, monkeypatch):
    async def scenario():
        events = asyncio.Queue()
        if event != "silent":
            events.put_nowait(event)
        monkeypatch.setattr(ota, "PROGRESS_TIMEOUT", 0.1)
        with pytest.raises(error):
            await ota.transfer(MagicMock(write_gatt_char=AsyncMock()), b"x", events)

    asyncio.run(scenario())


def test_error_result_and_retry_limit():
    async def scenario():
        client = MagicMock(write_gatt_char=AsyncMock())
        q = asyncio.Queue()
        q.put_nowait(bytes([15]) + b"ERR: outputs busy")
        assert not await ota.transfer(client, b"x", q)
        for _ in range(ota.MAX_RETRIES + 2):
            q.put_nowait(bytes([241, 0, 0]))
        with pytest.raises(RuntimeError):
            await ota.transfer(client, b"x", q)

    asyncio.run(scenario())


@pytest.mark.skipif(not shutil.which("g++"), reason="g++ szükséges")
@pytest.mark.parametrize("name", ["timer", "protocol"])
def test_firmware_logic(tmp_path, name):
    binary = tmp_path / (name + (".exe" if sys.platform == "win32" else ""))
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-Wall",
            "-Werror",
            str(ROOT / "tests" / f"{name}.cpp"),
            "-o",
            str(binary),
        ],
        check=True,
    )
    subprocess.run([binary], check=True)


def test_sender_uuids_match_firmware():
    sketch = (ROOT / "FanController_OTA_debug.ino").read_text(encoding="utf-8")
    uuids = dict(re.findall(r'^#define (\w*UUID\w*) "([0-9a-f-]+)"', sketch, re.M))
    assert uuids["CHARACTERISTIC_UUID"] == ota.FAN_CHAR_UUID
    assert uuids["OTA_SERVICE_UUID"] == ota.UART_SERVICE_UUID
    assert uuids["OTA_CHARACTERISTIC_UUID_RX"] == ota.UART_RX_CHAR_UUID
    assert uuids["OTA_CHARACTERISTIC_UUID_TX"] == ota.UART_TX_CHAR_UUID
