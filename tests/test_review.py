"""Regressziós próbák a vezérlő és a szenzorok közötti határfelületekhez."""

import asyncio
import copy
import json
import logging
import os
import sys
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from smart_fan_controller.config import DEFAULT_SETTINGS, BleConfig, loader
from smart_fan_controller.controller import FanController
from smart_fan_controller.core import (
    ControllerState,
    PowerAverager,
    calculate_power_zones,
)
from smart_fan_controller.handlers import _ant, _ble
from smart_fan_controller.processors import processors
from smart_fan_controller.zwift_api.decoder import _parse_protobuf_player_state


@pytest.fixture(autouse=True)
def capture_user_logs(monkeypatch):
    monkeypatch.setattr(logging.getLogger("user"), "propagate", True)


@pytest.fixture
def settings(tmp_path):
    s = copy.deepcopy(DEFAULT_SETTINGS)
    s["global_settings"].logging = False
    s["global_settings"].log_directory = str(tmp_path)
    return s


@pytest.mark.parametrize("before,after", [(248, 0), (0, 8)])
def test_crank_torque_uses_new_watts(settings, before, after):
    if not hasattr(_ant.PowerMeter, "on_data"):
        pytest.skip("OpenANT nincs telepítve")

    # A rádiót helyettesítjük, a dekóder a telepített OpenANT sajátja.
    async def scenario():
        power = asyncio.Queue()
        settings["datasource"].power_source = _ant.DataSource.ANTPLUS
        handler = _ant.ANTPlusInputHandler(
            settings, power, asyncio.Queue(), asyncio.get_running_loop()
        )
        meter = _ant.PowerMeter(MagicMock())
        meter.on_device_data = handler._meter_data
        meter.on_update = handler._on_power_broadcast

        def feed(frame):
            meter.on_data(frame)
            meter.on_update(frame)

        feed([0x12, 255, 1, 60, 0, before, 0, 252])
        feed([0x12, 0, 2, 60, 0, after, 0, 0])
        feed([0x12, 0, 2, 60, 0, after, 0, 0])
        feed([0x10, 1, 255, 60, 0, 0, 220, 0])
        feed([0x12, 1, 3, 60, 0, after + 8, 0, 4])
        await asyncio.sleep(0)
        samples = [power.get_nowait() for _ in range(power.qsize())]
        assert samples == [201, 220]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "reply", [None, b"OTHER", b"AUTH_OK", b"AUTH_LOCKED", b"AUTH_FAIL"]
)
def test_auth_requires_confirmation(settings, monkeypatch, reply):
    async def scenario():
        client = MagicMock(is_connected=True, services=[])
        client.connect = AsyncMock()
        client.disconnect = AsyncMock()
        client.start_notify = AsyncMock()
        client.stop_notify = AsyncMock()
        writes = []

        async def write(uuid, data, **kwargs):
            if data.startswith(b"AUTH:"):
                if reply:
                    client.start_notify.call_args.args[1](uuid, reply)
            else:
                assert kwargs["response"] is True
                writes.append(data)
                if data == b"ROLLER:0":
                    client.start_notify.call_args.args[1](uuid, b"ROLLER_OFF")

        client.write_gatt_char = write
        monkeypatch.setattr(_ble, "BleakClient", MagicMock(return_value=client))
        fan = _ble.BLEFanOutputController(settings)
        fan.command_timeout = 0.05
        fan._device_address = "simulation"
        result = await fan._connect()
        await fan._send_zone(3)
        assert fan.auth_failed == (reply == b"AUTH_FAIL")
        if reply == b"AUTH_LOCKED":
            assert fan._locked_until > _ble.time.monotonic()
            assert not await fan._reconnect_once()
        if reply == b"AUTH_OK":
            assert result and writes == [b"ROLLER:1", b"LEVEL:3"]
            assert await fan._write_raw("ROLLER:0")
            assert fan.off_confirmed.is_set()
        else:
            assert (result, writes, fan.last_sent) == (False, [], None)

    asyncio.run(scenario())


def _firmware(pin):
    """Hamis kliens: PIN nélkül a firmware-hez hasonlóan mindent visszautasít."""
    client = MagicMock(is_connected=False, services=[], accepted=[], authed=pin is None)

    async def connect():
        client.is_connected = True

    async def disconnect():
        client.is_connected = False

    async def start_notify(_uuid, callback):
        client.reply = lambda data: asyncio.get_running_loop().call_soon(
            callback, None, bytearray(data))

    async def write(_uuid, data, response):
        if not client.authed:
            client.reply(b"AUTH_REQUIRED")
            return
        client.accepted.append(data)
        if data == b"ROLLER:0":
            client.reply(b"ROLLER_OFF")

    client.connect, client.disconnect = connect, disconnect
    client.start_notify, client.write_gatt_char = start_notify, write
    return client


@pytest.mark.parametrize("device_pin", ["123456", None])
def test_missing_pin_is_not_a_working_connection(settings, monkeypatch, caplog, device_pin):
    """pin_code nélkül a HUD ONLINE-t mutatott, a ventilátor pedig nem mozdult."""
    async def scenario():
        client = _firmware(device_pin)
        monkeypatch.setattr(_ble, "BleakClient", MagicMock(return_value=client))
        settings["ble_fan"].pin_code = None
        fan = _ble.BLEFanOutputController(settings)
        fan._device_address = "simulation"
        await fan._connect()
        await fan._send_zone(3)
        await asyncio.sleep(0.05)
        if device_pin:
            assert (fan.is_connected, fan.auth_failed) == (False, True)
            assert not client.accepted and not client.is_connected
        else:
            assert (fan.is_connected, fan.auth_failed) == (True, False)
            assert client.accepted == [b"ROLLER:1", b"LEVEL:3"]
            assert await fan._write_raw("ROLLER:0")
            await asyncio.wait_for(fan.off_confirmed.wait(), 1)

    with caplog.at_level(logging.WARNING, logger="user"):
        asyncio.run(scenario())
    assert ("PIN-kódot kér" in caplog.text) == bool(device_pin)


@pytest.mark.parametrize("data,bpm", [
    ([0x00, 131], 131), ([0x01, 0x04, 0x01], 260),
    ([0x00, 0], None), ([0x01, 0, 0], None),   # elcsúszott pánt
])
def test_ble_heart_rate_zero_is_no_measurement(settings, data, bpm):
    sensor = _ble.BLEHRInputHandler(settings, None)
    assert sensor._parse_notification(bytes(data)) == bpm


def test_fan_is_searched_again_after_a_failed_round(settings, monkeypatch):
    """Kicserélt vezérlőt / rosszul választott eszközt újraindítás nélkül megtalál."""
    async def scenario():
        scans = []

        async def scan(*_args, **_kwargs):
            scans.append(1)
            return None, []

        gone = MagicMock(is_connected=False, services=[])
        gone.connect = AsyncMock(side_effect=OSError("nincs a közelben"))
        gone.disconnect = AsyncMock()
        old_address = MagicMock(return_value=gone)
        monkeypatch.setattr(_ble, "BleakClient", old_address)
        monkeypatch.setattr(_ble, "_scan_ble_with_autodiscovery", scan)
        settings["ble_fan"].device_name = None
        settings["ble_fan"].max_retries = 3
        fan = _ble.BLEFanOutputController(settings)
        fan.RETRY_RESET_SECONDS = 0
        fan._device_address = "régi"
        for _ in range(5):
            assert not await fan._reconnect_once()
        assert old_address.call_count == 3 and scans == [1]

    asyncio.run(scenario())


def test_shutdown_without_client_reports_no_success(settings, caplog):
    controller = FanController.__new__(FanController)
    controller._ble_fan = _ble.BLEFanOutputController(settings)
    with caplog.at_level(logging.INFO, logger="user"):
        asyncio.run(controller._shutdown_fan())
    assert "leállítva (" not in caplog.text
    assert "nem igazolta" in caplog.text


@pytest.mark.parametrize("interval", [3, 15, 20, 60])
def test_valid_polling_produces_a_decision(tmp_path, monkeypatch, interval):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"zwift_api": {"poll_interval": interval}}))
    s = loader.load_settings(str(path))
    buf = loader._resolve_buffer_settings(s, "power")
    assert buf["dropout_timeout"] == (15 if interval < 15 else 2 * interval + 5)
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(
        processors, "time", SimpleNamespace(monotonic=lambda: clock.now)
    )

    async def scenario():
        raw = asyncio.Queue()
        state = ControllerState()
        event = asyncio.Event()
        avg = PowerAverager(
            buf["buffer_seconds"], buf["minimum_samples"], buf["buffer_rate_hz"]
        )
        task = asyncio.create_task(
            processors.power_processor_task(
                raw,
                state,
                event,
                avg,
                MagicMock(),
                s,
                calculate_power_zones(200, 0, 1000, 60, 89),
            )
        )
        try:
            for _ in range(10):
                raw.put_nowait(250)
                await asyncio.sleep(0)
                clock.now += s["zwift_api"].poll_interval
            assert event.is_set() and state.current_power_zone == 3, state
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_truncated_zwift_sample_is_not_coasting():
    # Az azonosító még olvasható, a watt mező értéke félbeszakadt.
    assert _parse_protobuf_player_state(bytes([8, 42, 96, 128])) is None


def test_explicit_zero_is_valid():
    assert _parse_protobuf_player_state(bytes([8, 42, 96, 0]))["power"] == 0


def test_hud_save_does_not_restore_cleared_password(tmp_path):
    path = str(tmp_path / "settings.json")
    Path(path).write_text(
        json.dumps({"zwift_api": {"username": "demo", "password": "dummy"}})
    )
    # The helper holds the exact same lock while clearing the password.
    # A real second process attempts a HUD save before the helper publishes.
    script = """
import sys
from smart_fan_controller.config import HudConfig, loader
print("ready", flush=True)
if not loader.save_hud_settings_only(sys.argv[1], HudConfig(save_hud_settings=True)):
    sys.exit(1)
"""
    with loader._settings_lock(path):
        child = subprocess.Popen(
            [sys.executable, "-c", script, path], stdout=subprocess.PIPE, text=True
        )
        assert child.stdout.readline().strip() == "ready"
        with pytest.raises(subprocess.TimeoutExpired):
            child.wait(timeout=0.15)
        loader._write_json_atomic(
            path, {"zwift_api": {"username": "demo", "password": ""}}
        )
    assert child.wait(timeout=5) == 0
    data = json.loads(Path(path).read_text())
    assert data["zwift_api"]["password"] == ""
    assert data["hud"]["save_hud_settings"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX mód")
def test_private_settings_stay_private(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{}")
    path.chmod(0o600)
    previous = os.umask(0o022)
    try:
        assert loader.save_zwift_api_credentials(str(path), "demo", "dummy")
    finally:
        os.umask(previous)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_pin_hidden_in_warnings(caplog):
    with caplog.at_level(logging.WARNING, logger="user"):
        BleConfig.from_dict({"pin_code": 7342})
    assert "PIN" in caplog.text and "7342" not in caplog.text


def test_stale_activity_does_not_hide_profile_world(monkeypatch):
    from smart_fan_controller.zwift_api import runtime
    from smart_fan_controller.zwift_api.api import ZwiftAPIClient

    client = ZwiftAPIClient(MagicMock())
    attempts = []

    def fetch(url, **kwargs):
        response = MagicMock(
            status_code=200, headers={"Content-Type": "application/json"}
        )
        if url.endswith("/activities"):
            response.json.return_value = [{"worldId": 1}]
        elif url.endswith("/profiles/42"):
            response.json.return_value = {"worldId": 2}
        elif "/worlds/" in url:
            attempts.append(int(url.split("/worlds/")[1].split("/")[0]))
            if attempts[-1] == 1:
                response.status_code = 404
            else:
                response.content = bytes([8, 42, 96, 100])
        return response

    monkeypatch.setattr(client._session, "get", fetch)
    monkeypatch.setattr(runtime, "_is_zwift_running", lambda: True)
    stop = MagicMock()
    stop.is_set.side_effect = [False] * 5 + [True]
    sender = MagicMock()
    try:
        runtime.run_polling_loop(
            client, MagicMock(), runtime.ZwiftDataStore(), sender, stop, 42
        )
        assert sender.send.called and attempts == [1, 2, 2, 2, 2], attempts
    finally:
        client.close()


@pytest.mark.parametrize("retry_after,expected", [
    (None, [5, 10, 20, 40, 60, 60]),
    ("30", [30, 30, 30, 40, 60, 60]),
    ("3600", [120] * 6),
    ("Wed, 21 Oct 2026 07:28:00 GMT", [5, 10, 20, 40, 60, 60]),
])
def test_rate_limit_backs_off(monkeypatch, retry_after, expected):
    """429 után egyre ritkábban kérdez, és betartja a szerver Retry-After kérését."""
    from smart_fan_controller.zwift_api import runtime
    from smart_fan_controller.zwift_api.api import ZwiftAPIClient

    waits = []

    class Stop:
        def is_set(self):
            return len(waits) >= 7

        def wait(self, seconds):
            waits.append(seconds)

    limited = MagicMock(
        status_code=429, headers={"Retry-After": retry_after} if retry_after else {})
    riding = MagicMock(status_code=200, headers={"Content-Type": "application/json"})
    riding.json.return_value = {"worldId": 1}
    client = ZwiftAPIClient(MagicMock())
    replies = [limited] * 6 + [riding] + [limited] * 9
    monkeypatch.setattr(client._session, "get", lambda *_a, **_kw: replies.pop(0))
    monkeypatch.setattr(runtime, "_is_zwift_running", lambda: True)
    try:
        runtime.run_polling_loop(
            client, MagicMock(), runtime.ZwiftDataStore(), MagicMock(), Stop(), 42)
    finally:
        client.close()
    assert waits[:6] == expected
    assert waits[6] == expected[0]   # egy sikeres válasz után elölről


def test_full_capacity_average():
    avg = PowerAverager(buffer_seconds=3, buffer_rate_hz=2, minimum_samples=6)
    for n in range(5):
        assert avg.add_sample(n, now=n / 2) is None
    assert avg.add_sample(5, now=2.5) == 2.5
    assert avg.add_sample(6, now=3) == 3.5


def test_settings_paths(monkeypatch, tmp_path):
    from smart_fan_controller.config import paths
    from smart_fan_controller.zwift_api import __main__ as helper

    monkeypatch.chdir(tmp_path)
    assert paths.default_settings_dir() == Path(__file__).resolve().parents[1]
    explicit = tmp_path / "custom" / "manual.json"
    assert helper.resolve_settings_path("custom/manual.json") == str(explicit)
    assert explicit.parent.is_dir()

    monkeypatch.setattr(paths, "__file__", str(tmp_path / "pkg/config/paths.py"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert paths.resolve_settings_path() == str(tmp_path / "smart-fan-controller/settings.json")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert helper.resolve_settings_path() == str(tmp_path / "SmartFanController/settings.json")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "app.exe"))
    assert helper.resolve_settings_path() == str(tmp_path / "settings.json")


@pytest.mark.parametrize("task", ["zone_controller_task", "dropout_checker_task"])
@pytest.mark.parametrize("crash", [True, False])
def test_critical_task_stops_everything(task, crash, monkeypatch, tmp_path):
    import smart_fan_controller.controller as mod

    async def scenario():
        actions = []
        controller = FanController(str(tmp_path / "settings.json"))
        controller.settings["datasource"].power_source = None
        controller.settings["datasource"].hr_source = None
        monkeypatch.setattr(controller, "_ensure_zwift_running", lambda: None)

        async def broken(*args):
            await asyncio.sleep(0)
            if crash:
                raise RuntimeError("deliberate failure")

        async def output(*args):
            try:
                await asyncio.Event().wait()
            finally:
                actions.append("cancelled")

        class Fan:
            run = output

            async def _write_raw(self, cmd):
                actions.append(cmd)
                return True

            async def _write_level(self, level):
                actions.append(level)
                return True

            async def disconnect(self):
                actions.append("disconnect")

        monkeypatch.setattr(mod, "BLEFanOutputController", lambda s: Fan())
        monkeypatch.setattr(mod, task, broken)
        with pytest.raises(ExceptionGroup) as error:
            await asyncio.wait_for(controller.run(), 2)
        assert error.value.subgroup(RuntimeError)
        assert actions == ["cancelled", "ROLLER:0", 0, "disconnect"]
        assert controller._shutdown_evt.is_set()
        assert all(t.done() for t in controller._tasks)

    asyncio.run(scenario())


@pytest.mark.skipif(os.name != "nt", reason="Windows DACL")
def test_settings_dacl_is_owner_only(tmp_path):
    path = tmp_path / "settings.json"
    loader.load_settings(str(path))
    assert loader.save_zwift_api_credentials(str(path), "user", "")
    script = """
    $ErrorActionPreference = 'Stop'
    $acl = [System.IO.File]::GetAccessControl($env:CHECK_PATH)
    $rules = $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    if (!$acl.AreAccessRulesProtected -or $rules.Count -ne 1 -or
        $rules[0].IdentityReference.Value -ne 'S-1-3-4') { exit 1 }
    """
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "CHECK_PATH": str(path)}, check=True, timeout=30,
    )


@pytest.mark.parametrize("reply", [401, 429])
def test_world_fallback_respects_api_errors(reply, monkeypatch):
    from smart_fan_controller.zwift_api.api import AuthExpiredError, RateLimitError, ZwiftAPIClient
    client = ZwiftAPIClient(MagicMock())
    responses = [MagicMock(status_code=status) for status in (404, reply)]
    get = MagicMock(side_effect=responses)
    monkeypatch.setattr(client._session, "get", get)
    try:
        assert client.get_player_state(1, 42) is None
        with pytest.raises(AuthExpiredError if reply == 401 else RateLimitError):
            client.get_active_world(42)
        assert get.call_count == 2
    finally:
        client.close()


def test_shutdown_falls_back_after_write_failure(settings, caplog):
    controller = FanController.__new__(FanController)
    fan = _ble.BLEFanOutputController(settings)
    client = MagicMock(is_connected=True, disconnect=AsyncMock())
    client.write_gatt_char = AsyncMock(side_effect=[OSError(), None])
    fan._client = client
    controller._ble_fan = fan
    controller.SHUTDOWN_FAN_TIMEOUT = 1
    with caplog.at_level(logging.INFO, logger="user"):
        asyncio.run(controller._shutdown_fan())
    assert [c.args[1] for c in client.write_gatt_char.await_args_list] == [b"ROLLER:0", b"LEVEL:0"]
    client.disconnect.assert_awaited_once()
    assert "nem igazolta" in caplog.text
    assert "GATT írás sikeres (ROLLER:0)" not in caplog.text
