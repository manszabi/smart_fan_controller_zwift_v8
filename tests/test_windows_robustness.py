"""Regressziós tesztek: kódolás, konzolbezárás, elveszett zóna, ANT+ 0 W,
a Zwift poller életciklusa, PyInstaller erőforrás-mappák."""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import pytest
import requests

from smart_fan_controller import app, controller, exitcodes
from smart_fan_controller.config import load_settings
from smart_fan_controller.config.loader import save_zwift_api_credentials
from smart_fan_controller.config.schemas import DEFAULT_SETTINGS
from smart_fan_controller.controller import FanController
from smart_fan_controller.earlylog import make_console_lossy
from smart_fan_controller.handlers import _ant, _ble
from smart_fan_controller.zwift_api import __main__ as poller

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestSettingsEncoding:
    """A settings.json kódolása nem vihet el minden beállítást, és nem omlaszthat."""

    def test_utf8_bom_is_accepted(self, tmp_path):
        p = tmp_path / "settings.json"
        p.write_text(json.dumps({"power_zones": {"ftp": 321}}), encoding="utf-8-sig")
        assert load_settings(str(p))["power_zones"].ftp == 321
        assert not (tmp_path / "settings.json.incorrect").exists()

    def test_saving_into_a_bom_file_keeps_the_settings(self, tmp_path):
        p = tmp_path / "settings.json"
        p.write_text(json.dumps({"power_zones": {"ftp": 321}}), encoding="utf-8-sig")
        assert save_zwift_api_credentials(str(p), "u", "p")
        assert json.loads(p.read_text(encoding="utf-8"))["power_zones"]["ftp"] == 321

    @pytest.mark.parametrize("encoding", ["cp1250", "utf-16"])
    def test_non_utf8_falls_back_with_backup(self, tmp_path, encoding):
        p = tmp_path / "settings.json"
        raw = json.dumps({"x": "Ventilátor"}, ensure_ascii=False).encode(encoding)
        p.write_bytes(raw)
        assert load_settings(str(p))["power_zones"] == DEFAULT_SETTINGS["power_zones"]
        assert (tmp_path / "settings.json.incorrect").read_bytes() == raw


@pytest.mark.skipif(sys.platform != "win32", reason="Windows fájlzárolás")
def test_save_waits_out_a_short_file_lock(tmp_path):
    """Víruskereső / indexelő által épp nyitva tartott fájl: a mentés kivárja."""
    p = tmp_path / "settings.json"
    p.write_text("{}", encoding="utf-8")
    fh = open(p, encoding="utf-8")
    timer = threading.Timer(0.15, fh.close)
    timer.start()
    try:
        assert save_zwift_api_credentials(str(p), "u", "p")
    finally:
        timer.join()
    assert sorted(os.listdir(tmp_path)) == ["settings.json", "settings.json.lock"]


def test_console_never_fails_on_emoji(monkeypatch):
    buf = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(buf, encoding="cp1250"))
    monkeypatch.setattr(sys, "stderr", None)  # GUI exe: nincs stderr
    make_console_lossy()
    print("🚀 Zwift indítása", flush=True)
    assert "Zwift indítása" in buf.getvalue().decode("cp1250")


def test_zone_requested_during_reconnect_write_is_sent():
    """A reconnect utáni írás közben érkező zóna nem veszhet el."""

    async def scenario():
        fan = _ble.BLEFanOutputController(DEFAULT_SETTINGS)
        fan.reconnect_interval = 0
        sent: list[int] = []
        started = asyncio.Event()

        async def write(zone):
            started.set()
            await asyncio.sleep(0.02)
            sent.append(zone)
            fan.last_sent = zone

        async def reconnect():
            fan.is_connected = True
            return True

        fan._write_level = write
        fan._reconnect_once = reconnect
        fan._desired_zone = 3
        task = asyncio.create_task(fan._reconnect_loop())
        await started.wait()
        await fan._send_zone(0)
        await asyncio.sleep(0.1)
        task.cancel()
        assert sent == [3, 0]

    asyncio.run(scenario())


class TestAntCoasting:
    """Ismétlődő esemény-számláló (nem teker) → 0 W."""

    @pytest.fixture
    def ant(self, monkeypatch):
        clock = SimpleNamespace(now=100.0)
        monkeypatch.setattr(_ant, "time", SimpleNamespace(monotonic=lambda: clock.now))
        monkeypatch.setattr(_ant, "_ANTPLUS_AVAILABLE", True)

        class FakePower:
            instantaneous_power = 200

        monkeypatch.setattr(_ant, "PowerData", FakePower)
        handler = _ant.ANTPlusInputHandler(DEFAULT_SETTINGS, None, None, None)
        sent: list[float] = []
        handler._put_power = sent.append
        return handler, clock, sent, FakePower()

    def test_zero_after_repeated_events(self, ant):
        handler, clock, sent, data = ant
        handler._on_data(0x10, "standard_power", data)
        for _ in range(24):  # 6 s, 4 Hz, új esemény nélkül
            clock.now += 0.25
            handler._on_power_broadcast([0x10] * 8)
        assert sent == [200, 0, 0, 0, 0]  # 3, 4, 5, 6 s
        assert handler.power_lastdata == clock.now

    def test_no_zero_while_pedaling_or_before_first_event(self, ant):
        handler, clock, sent, data = ant
        handler._on_power_broadcast([0x10] * 8)
        for _ in range(5):  # 30 rpm: 2 s-onként új esemény
            handler._on_data(0x10, "standard_power", data)
            for _ in range(8):
                clock.now += 0.25
                handler._on_power_broadcast([0x10] * 8)
        assert sent == [200] * 5

    def test_zero_heart_rate_is_no_measurement(self, ant, monkeypatch):
        """Az elcsúszott pánt 0-t küld: kiesésnek kell látszania, nem adatnak."""
        handler, clock, _sent, _power = ant
        beats: list[int] = []
        handler._put_hr = beats.append

        class FakeHeartRate:
            heart_rate = 131

        monkeypatch.setattr(_ant, "HeartRateData", FakeHeartRate, raising=False)
        strap = FakeHeartRate()
        handler._on_data(4, "heart_rate", strap)
        last = clock.now
        clock.now += 30
        strap.heart_rate = 0
        handler._on_data(4, "heart_rate", strap)
        assert beats == [131] and handler.hr_lastdata == last

    def test_background_pages_do_not_count(self, ant):
        handler, clock, sent, data = ant
        handler._on_data(0x10, "standard_power", data)
        clock.now += 10
        handler._on_power_broadcast([0x50] * 8)
        assert sent == [200]


def _http_error(status: int) -> requests.exceptions.HTTPError:
    resp = requests.Response()
    resp.status_code = status
    return requests.exceptions.HTTPError(response=resp)


class TestPollerStartupRetry:
    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch):
        self.sleeps: list[float] = []
        monkeypatch.setattr(poller.time, "sleep", self.sleeps.append)

    @pytest.mark.parametrize("exc", [
        requests.exceptions.ConnectionError(), requests.exceptions.ReadTimeout(),
        _http_error(503), _http_error(429),
    ])
    def test_transient_error_is_retried(self, exc):
        results = [exc, exc, None]

        def call():
            r = results.pop(0)
            if r is not None:
                raise r
            return "ok"

        assert poller._retry_transient(call) == "ok"
        assert len(self.sleeps) == 2

    def test_bad_password_fails_at_once(self):
        def call():
            raise _http_error(401)

        with pytest.raises(requests.exceptions.HTTPError):
            poller._retry_transient(call)
        assert self.sleeps == []

    def test_attempts_are_bounded(self):
        def call():
            raise requests.exceptions.ConnectionError()

        with pytest.raises(requests.exceptions.ConnectionError):
            poller._retry_transient(call)
        assert len(self.sleeps) == poller.STARTUP_ATTEMPTS - 1


@pytest.mark.parametrize("exit_code,zwift_running,restarts", [
    (exitcodes.EXIT_ZWIFT_GONE, True, True),      # Zwift kilépett, majd újraindult
    (exitcodes.EXIT_ZWIFT_GONE, False, False),    # Zwift még nem fut
    (exitcodes.EXIT_ERROR, True, False),          # hibás jelszó: csak ismétlődne
    (exitcodes.EXIT_NETWORK, True, True),         # nem volt internet az induláskor
    (exitcodes.EXIT_INTERRUPTED, True, False),    # a felhasználó állította le
    (None, True, False),   # még fut
])
def test_poller_supervisor(tmp_path, monkeypatch, exit_code, zwift_running, restarts):
    ctl = FanController(str(tmp_path / "settings.json"))
    ctl.ZWIFT_SUPERVISE_INTERVAL = 0.01
    ctl._zwift_proc = SimpleNamespace(poll=lambda: exit_code)
    monkeypatch.setattr(ctl, "is_process_running", lambda _name: zwift_running)
    started: list[str] = []

    def start(name):
        started.append(name)
        ctl._zwift_proc = SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(ctl, "_start_zwift_subprocess", start)

    async def scenario():
        task = asyncio.create_task(ctl._supervise_zwift_subprocess("zwift_api_polling"))
        await asyncio.sleep(0.1)
        task.cancel()

    asyncio.run(scenario())
    assert started == (["zwift_api_polling"] if restarts else [])


def test_helper_finds_the_package_from_any_directory(tmp_path, monkeypatch):
    """Parancsikonról, más munkakönyvtárból indítva is van Zwift-adat."""
    seen: dict = {}

    def popen(cmd, **kwargs):
        seen.update(kwargs, cmd=cmd)
        return SimpleNamespace(pid=1)

    with monkeypatch.context() as patch:
        patch.setattr(controller.subprocess, "Popen", popen)
        patch.setattr(controller, "kill_with_parent", lambda _proc: None)
        FanController(str(tmp_path / "settings.json"))._start_zwift_subprocess("x")
    assert seen["cmd"][1:3] == ["-m", "smart_fan_controller.zwift_api"]
    # -S: a fejlesztői telepítés (pip install -e) se segíthessen
    child = subprocess.run(
        [sys.executable, "-S", "-c", "import smart_fan_controller.exitcodes"],
        cwd=tmp_path, env=seen["env"], capture_output=True, text=True, timeout=60,
    )
    assert child.returncode == 0, child.stderr


@pytest.mark.parametrize("window_found", [False, True])
def test_closing_ends_the_launcher_wait(tmp_path, monkeypatch, window_found):
    """A Zwift indítóablakára / gombjára várás nem tarthatja életben a programot.

    A pywinauto saját várakozása nem szakítható meg: a program a bezárás után
    akár fél percig a háttérben maradt.
    """
    clicked: list[bool] = []

    class Button:
        def wait(self, _state, timeout):
            assert timeout <= 1
            raise TimeoutError

        def click(self):
            clicked.append(True)

    window = SimpleNamespace(descendants=list, child_window=lambda **_kw: Button())

    class Application:
        def __init__(self, backend):
            pass

        def connect(self, **kwargs):
            assert "timeout" not in kwargs
            if not window_found:
                raise RuntimeError("nincs ilyen ablak")
            return SimpleNamespace(top_window=lambda: window)

    launcher = tmp_path / "ZwiftLauncher.exe"
    launcher.touch()
    ctl = FanController(str(tmp_path / "settings.json"))
    ctl.settings["datasource"].zwift_auto_launch = True
    ctl.settings["datasource"].zwift_launcher_path = str(launcher)
    monkeypatch.setitem(
        sys.modules, "pywinauto", SimpleNamespace(Application=Application))
    monkeypatch.setattr(
        controller, "_platform", SimpleNamespace(system=lambda: "Windows"))
    monkeypatch.setattr(controller.subprocess, "Popen", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        ctl, "is_process_running", lambda name: name == "ZwiftLauncher.exe")

    async def scenario():
        launch = asyncio.create_task(ctl._auto_launch_zwift())
        await asyncio.sleep(0.3)
        assert ctl.zwift_launching   # addig a HUD sem zárhat be
        ctl._shutdown_evt.set()
        await asyncio.wait_for(launch, 5)
        assert not ctl.zwift_launching

    asyncio.run(scenario())
    assert not clicked


class TestOperationAbortedByWindows:
    """A bleak CancelledError-t dob, ha a Windows szakít meg egy műveletet.

    A program ezt a saját leállításának vélte, és a Bluetooth-kapcsolatot
    onnantól senki nem kezelte.
    """

    def test_fan_keeps_reconnecting(self, monkeypatch):
        fan = _ble.BLEFanOutputController(DEFAULT_SETTINGS)
        fan.reconnect_interval = 0
        fan._device_address = "AA"
        attempts: list[int] = []

        async def connect():
            attempts.append(1)
            if len(attempts) < 3:
                raise asyncio.CancelledError
            client.is_connected = True

        async def disconnect():
            client.is_connected = False
            raise asyncio.CancelledError

        async def reply(_uuid, data, response):
            if data.startswith(b"AUTH:"):
                client.notified(None, b"AUTH_OK")

        async def start_notify(_uuid, callback):
            client.notified = callback

        client = SimpleNamespace(
            is_connected=False, services=[], connect=connect, disconnect=disconnect,
            start_notify=start_notify, write_gatt_char=reply)
        monkeypatch.setattr(_ble, "_BLEAK_AVAILABLE", True)
        monkeypatch.setattr(_ble, "BleakClient", lambda *_a, **_kw: client, raising=False)

        async def scenario():
            loop = asyncio.create_task(fan._reconnect_loop())
            for _ in range(100):
                await asyncio.sleep(0.01)
                if fan.is_connected:
                    break
            assert fan.is_connected and len(attempts) == 3
            loop.cancel()   # a valódi leállítás viszont továbbra is leállítja
            with pytest.raises(asyncio.CancelledError):
                await loop

        asyncio.run(scenario())

    def test_sensor_keeps_reconnecting(self, monkeypatch):
        sensor = _ble.BLEHRInputHandler(DEFAULT_SETTINGS, None)
        sensor.reconnect_interval = 0
        rounds: list[int] = []

        async def scan_and_subscribe():
            rounds.append(1)
            if len(rounds) < 3:
                raise asyncio.CancelledError
            await asyncio.sleep(60)

        monkeypatch.setattr(_ble, "_BLEAK_AVAILABLE", True)
        monkeypatch.setattr(sensor, "_scan_and_subscribe", scan_and_subscribe)

        async def scenario():
            run = asyncio.create_task(sensor.run())
            await asyncio.sleep(0.1)
            assert len(rounds) == 3 and not run.done()
            run.cancel()
            with pytest.raises(asyncio.CancelledError):
                await run

        asyncio.run(scenario())


def test_frozen_resource_dirs(tmp_path, monkeypatch):
    """PyInstaller 6+: az adatok az _internal/ alatt vannak, nem az exe mellett."""
    # Fájlból betöltve: a ui csomag importja PySide6-ot igényelne
    spec = importlib.util.spec_from_file_location(
        "resources_under_test",
        os.path.join(REPO, "smart_fan_controller", "ui", "resources.py"),
    )
    resources = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(resources)

    package = tmp_path / "_internal" / "smart_fan_controller"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "SmartFanController.exe"))
    monkeypatch.setattr(resources, "__file__", str(package / "ui" / "resources.py"))
    assert resources.resource_dir("fonts") == str(package / "fonts")

    override = tmp_path / "smart_fan_controller" / "fonts"
    override.mkdir(parents=True)
    assert resources.resource_dir("fonts") == str(override)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows konzol")
def test_closing_the_console_window_runs_the_shutdown(tmp_path):
    """A konzolablak bezárásakor (CTRL_CLOSE_EVENT) lefut a leállítás."""
    ready, done = tmp_path / "ready", tmp_path / "done"
    script = tmp_path / "child.py"
    script.write_text(textwrap.dedent(f"""
        import ctypes, pathlib, sys, time
        sys.path.insert(0, {REPO!r})
        from smart_fan_controller import app
        def on_close():
            time.sleep(1)   # a BLE leállítás is időbe telik
            pathlib.Path({str(done)!r}).write_text("ok")
        assert app._install_console_close_handler(on_close)
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        pathlib.Path({str(ready)!r}).write_text(str(hwnd))
        time.sleep(30)
    """), encoding="utf-8")
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0  # SW_HIDE
    # conhost.exe: valódi konzolablak akkor is, ha a Windows Terminal az alap
    proc = subprocess.Popen(
        ["conhost.exe", sys.executable, str(script)],
        startupinfo=startup, creationflags=subprocess.CREATE_NEW_CONSOLE,
    )
    try:
        deadline = time.monotonic() + 20
        while not (ready.exists() and ready.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        hwnd = int(ready.read_text())
        if not hwnd:
            pytest.skip("nincs konzolablak ebben a környezetben")
        import ctypes
        ctypes.windll.user32.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, 0, 0)  # WM_CLOSE
        deadline = time.monotonic() + 10
        while not done.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert done.exists()
    finally:
        if proc.poll() is None:
            proc.kill()


def test_ctrl_c_is_left_to_the_signal_handler():
    assert 0 not in app._CONSOLE_CLOSE_EVENTS
    assert 1 not in app._CONSOLE_CLOSE_EVENTS
