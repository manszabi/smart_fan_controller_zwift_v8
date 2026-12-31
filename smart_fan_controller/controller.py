"""Smart Fan Controller orchestrator – component wiring and lifecycle.

Responsibilities of FanController:
  1. Loading and validating the settings
  2. Starting the asyncio tasks and the ANT+ thread
  3. Managing the BLE fan, power input (BLE/ANT+/UDP) and HR input
  4. Auto-launching the Zwift application (on Windows)
  5. Graceful shutdown: task cancel, BLE disconnect, ANT+ stop, process kill
"""

import asyncio
import os
import platform as _platform
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

from smart_fan_controller.config import (
    BleConfig,
    DataSource,
    DatasourceConfig,
    HeartRateZonesConfig,
    PowerZonesConfig,
    get_effective_zone_mode,
    load_settings,
)
from smart_fan_controller.config.loader import _resolve_buffer_settings
from smart_fan_controller.core import (
    CooldownController,
    ConsolePrinter,
    ControllerState,
    HRAverager,
    PowerAverager,
    calculate_hr_zones,
    calculate_power_zones,
    is_logging_enabled,
    logger,
    user_logger,
)
from smart_fan_controller.handlers import (
    ANTPlusInputHandler,
    BLECombinedSensor,
    BLEFanOutputController,
    BLEHRInputHandler,
    BLEPowerInputHandler,
    ZwiftUDPInputHandler,
    _ANTPLUS_AVAILABLE,
    send_zone,
)
from smart_fan_controller.credstore import read_password
from smart_fan_controller.exitcodes import EXIT_NETWORK, EXIT_ZWIFT_GONE
from smart_fan_controller.procjob import kill_with_parent
from smart_fan_controller.procwatch import process_running
from smart_fan_controller.processors import (
    _guarded_task,
    dropout_checker_task,
    hr_processor_task,
    power_processor_task,
    zone_controller_task,
)

from smart_fan_controller import __version__  # single source of the version

__all__ = ["FanController"]

_T = TypeVar("_T")


def _helper_env() -> dict[str, str]:
    """Environment of the helper process, with this package importable.

    ``python -m`` finds a source checkout only from its own directory, while
    the main script runs from anywhere: started by a shortcut or a scheduled
    task with another working directory, the helper died with "No module
    named 'smart_fan_controller'" and no Zwift data ever arrived.
    """
    env = dict(os.environ)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.isfile(os.path.join(root, "pyproject.toml")):
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (root, env.get("PYTHONPATH")))
        )
    return env


class FanController:
    """The main orchestrator of the Smart Fan Controller.

    Wires all the components together, starts the asyncio tasks and
    threads, and takes care of the clean shutdown.

    Startup order:
        1. Load the settings
        2. Compute the zone boundaries
        3. Create the averagers, cooldown, printer
        4. Start the BLE fan output asyncio task
        5. Start the BLE power/HR input asyncio tasks (when needed)
        6. Start the Zwift UDP input asyncio task (when needed)
        7. Start the ANT+ thread (when needed)
        8. Start the power/HR processor asyncio tasks
        9. Start the zone controller asyncio task
        10. Start the dropout checker asyncio task
        11. Main loop: wait for Ctrl+C / SIGTERM
        12. Shutdown: stop every task and thread
    """

    # Upper bound on the shutdown fan sequence (LEVEL:0 + ROLLER:0 +
    # disconnect). Each BLE step has its own timeout, and their sum could
    # exceed the time main() waits for the asyncio thread – the thread
    # would then be abandoned as a daemon with the fan still spinning at
    # its last level. One shared budget keeps the sequence inside that
    # window; see SHUTDOWN_JOIN_TIMEOUT in app.py.
    SHUTDOWN_FAN_TIMEOUT = 5.0

    # How often the exited polling process is checked for a needed restart
    ZWIFT_SUPERVISE_INTERVAL = 10.0

    def __init__(self, settings_file: str = "settings.json") -> None:
        self.settings_file = settings_file
        self.settings = load_settings(settings_file)
        self._antplus_handler: ANTPlusInputHandler | None = None
        self._antplus_thread: threading.Thread | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._running = True
        self._zwift_proc: subprocess.Popen[Any] | None = None
        # Handler refs (for the HUD and the shutdown)
        self._ble_fan: BLEFanOutputController | None = None
        self._ble_power: BLEPowerInputHandler | None = None
        self._ble_hr: BLEHRInputHandler | None = None
        self._zwift_udp: ZwiftUDPInputHandler | None = None
        self._state: ControllerState | None = None
        self._cooldown_ctrl: CooldownController | None = None
        # Fan command queue and zone recalculation event – kept for the
        # manual mode (HUD context menu), see set_manual_mode()
        self._zone_cmd_queue: asyncio.Queue[int] | None = None
        self._zone_event: asyncio.Event | None = None
        self._ble_sensor_handler: BLECombinedSensor | None = None
        # The event loop running under run() – stop() is called from another
        # thread (Qt main thread / signal handler), and Task.cancel() is not
        # thread-safe, so the cancels must be scheduled onto this loop.
        self._loop: asyncio.AbstractEventLoop | None = None
        # Shutdown signal for the blocking waits (running in to_thread):
        # executor threads are NOT daemon threads, exit would wait for them
        # – the wait(...) calls break immediately on this event.
        self._shutdown_evt = threading.Event()
        # True while _ensure_zwift_running() is still at work
        self._zwift_launching = False

    @property
    def state(self) -> ControllerState | None:
        """Current controller state (None before run() has started)."""
        return self._state

    @property
    def ble_fan(self) -> BLEFanOutputController | None:
        """BLE fan output controller (None when absent)."""
        return self._ble_fan

    @property
    def cooldown_ctrl(self) -> CooldownController | None:
        """Cooldown controller (None before run() has started)."""
        return self._cooldown_ctrl

    @property
    def zwift_launching(self) -> bool:
        """True while the auto-launch is still waiting for Zwift to start.

        A Zwift update can take longer than the HUD's grace period – the
        HUD must not close the program in the meantime.
        """
        return self._zwift_launching

    # ────────── MANUAL MODE (HUD context menu) ──────────

    @property
    def manual_mode(self) -> bool:
        """True while the fan zone is set by hand from the HUD."""
        state = self._state
        return state is not None and state.manual_mode

    def set_manual_mode(self, enabled: bool) -> bool:
        """Switch between automatic and manual fan control (thread-safe).

        Entering manual mode keeps the zone the fan is currently on as the
        selected one (0 when there was no decision yet). Leaving it hands
        the control back to the automatic zone logic immediately.

        Returns False when the controller is not running yet.
        """
        return self._schedule_manual(enabled, None)

    def set_manual_zone(self, zone: int) -> bool:
        """Put the fan on ``zone`` (0–3) – only takes effect in manual mode.

        Thread-safe; called from the Qt main thread. Returns False when the
        request was not scheduled (not running, not manual, bad zone).
        """
        if zone not in (0, 1, 2, 3) or not self.manual_mode:
            return False
        return self._schedule_manual(True, zone)

    def _schedule_manual(self, manual: bool, zone: int | None) -> bool:
        loop = self._loop
        if loop is None or not loop.is_running() or self._state is None:
            return False
        try:
            asyncio.run_coroutine_threadsafe(
                self._apply_manual(manual, zone), loop
            )
        except RuntimeError as exc:  # loop closed meanwhile
            logger.debug(f"Manuális mód ütemezési hiba: {exc}")
            return False
        return True

    async def _apply_manual(self, manual: bool, zone: int | None) -> None:
        """Apply a mode / zone change on the asyncio loop."""
        state = self._state
        queue = self._zone_cmd_queue
        if state is None or queue is None or not self._running:
            return
        send: int | None = None
        async with state.lock:
            if manual:
                if zone is None:
                    if state.manual_mode:
                        return
                    zone = state.current_zone or 0
                    user_logger.info(f"🖐 Manuális mód BE (zóna: {zone})")
                elif not state.manual_mode:
                    return  # left manual mode in the meantime
                state.manual_mode = True
                if self._cooldown_ctrl is not None:
                    self._cooldown_ctrl.reset()
                state.current_zone = zone
                state.ui_snapshot.update(
                    zone, state.current_avg_power, state.current_avg_hr,
                )
                send = zone
            else:
                if not state.manual_mode:
                    return
                state.manual_mode = False
                if self._cooldown_ctrl is not None:
                    self._cooldown_ctrl.reset()
                user_logger.info("🤖 Automatikus mód BE")
        if send is not None:
            await send_zone(send, queue)
            user_logger.info(f"→ Zóna sorba állítva (manuális): LEVEL:{send}")
        elif self._zone_event is not None:
            # Let the zone controller decide from the current data at once
            self._zone_event.set()

    def __repr__(self) -> str:
        ds: DatasourceConfig = self.settings["datasource"]
        return (
            f"FanController(running={self._running}, "
            f"power_src={ds.power_source}, "
            f"hr_src={ds.hr_source}, "
            f"tasks={len(self._tasks)})"
        )

    @staticmethod
    def is_process_running(process_name: str) -> bool | None:
        """Check whether a Windows process with the given name is running.

        Backed by :func:`smart_fan_controller.procwatch.process_running`, which
        reads the process list in-process (Toolhelp32) and only falls back
        to spawning ``tasklist`` when that is unavailable. No ``psutil``
        required either way.

        An unreadable process list (non-Windows platform, both back ends
        failing) answers None. The launch logic here takes it for "not
        running"; the HUD must not, it would close the program mid-ride.
        """
        return process_running(process_name)

    @staticmethod
    def _find_zwift_launcher() -> str | None:
        """Locate the path of ZwiftLauncher.exe.

        Search order:
          1. Windows Registry (Uninstall keys)
          2. Known install paths
        """
        if _platform.system() != "Windows":
            return None

        # --- 1. Registry search ---
        try:
            import winreg

            uninstall_key = (
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
            )
            for root_key in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                for view_flag in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                    try:
                        with winreg.OpenKey(
                            root_key, uninstall_key, 0, winreg.KEY_READ | view_flag
                        ) as key:
                            i = 0
                            while True:
                                try:
                                    subkey_name = winreg.EnumKey(key, i)
                                except OSError:
                                    break  # no more subkeys
                                i += 1
                                try:
                                    with winreg.OpenKey(key, subkey_name) as subkey:
                                        try:
                                            display_name = winreg.QueryValueEx(
                                                subkey, "DisplayName"
                                            )[0]
                                        except OSError:
                                            continue
                                        if "zwift" not in str(display_name).lower():
                                            continue
                                        try:
                                            install_loc = winreg.QueryValueEx(
                                                subkey, "InstallLocation"
                                            )[0]
                                        except OSError:
                                            continue
                                        launcher = os.path.join(
                                            str(install_loc).strip(' "'),
                                            "ZwiftLauncher.exe",
                                        )
                                        if os.path.isfile(launcher):
                                            return launcher
                                except OSError:
                                    continue  # unreadable entry → next one
                    except OSError:
                        continue
        except ImportError:
            pass  # winreg unavailable (not Windows)

        # --- 2. Known paths ---
        known_paths = [
            os.path.join(
                os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                "Zwift", "ZwiftLauncher.exe",
            ),
            os.path.join(
                os.environ.get("ProgramFiles", r"C:\Program Files"),
                "Zwift", "ZwiftLauncher.exe",
            ),
        ]
        for path in known_paths:
            if os.path.isfile(path):
                return path

        return None

    def _retry_until(self, action: Callable[[], _T], timeout: float) -> _T:
        """Repeat *action* every second until it succeeds.

        Gives up (re-raising the last error) after ``timeout`` seconds or on
        shutdown. pywinauto's own waits cannot be interrupted: the process
        stayed alive for up to half a minute after closing the program.
        """
        deadline = time.monotonic() + timeout
        while True:
            try:
                return action()
            except Exception:
                if time.monotonic() >= deadline or self._shutdown_evt.wait(1.0):
                    raise

    async def _auto_launch_zwift(self) -> None:
        """Run _ensure_zwift_running() on a worker thread, tracking its state."""
        self._zwift_launching = True
        try:
            await asyncio.to_thread(self._ensure_zwift_running)
        finally:
            self._zwift_launching = False

    def _ensure_zwift_running(self) -> None:
        """Ensure that the Zwift application is running.

        When ZwiftApp.exe is not running:
          1. Locate and start ZwiftLauncher.exe
          2. Wait for the launcher window via pywinauto
          3. Handle a potential update (wait for the "Let's Go" button)
          4. Click the "Let's Go" button
          5. Wait until ZwiftApp.exe starts
        """
        try:
            from pywinauto import Application as WinAutoApp  # type: ignore[import-untyped]
            _PYWINAUTO_AVAILABLE = True
        except ImportError:
            WinAutoApp = None  # type: ignore[assignment]
            _PYWINAUTO_AVAILABLE = False

        ds: DatasourceConfig = self.settings["datasource"]
        if not ds.zwift_auto_launch:
            logger.info("Zwift auto-launch kikapcsolva a beállításokban.")
            return

        if _platform.system() != "Windows":
            logger.info("Zwift auto-launch csak Windows-on támogatott.")
            return

        # Already running?
        if self.is_process_running("ZwiftApp.exe"):
            logger.info("ZwiftApp.exe már fut, auto-launch kihagyva.")
            return

        # Determine the launcher path
        launcher_path: str | None = ds.zwift_launcher_path
        if not launcher_path:
            launcher_path = self._find_zwift_launcher()
        if not launcher_path:
            logger.warning(
                "ZwiftLauncher.exe nem található! "
                "Állítsd be a 'zwift_launcher_path' értéket a settings.json-ben."
            )
            return

        if not os.path.isfile(launcher_path):
            logger.warning(f"ZwiftLauncher.exe nem található: {launcher_path}")
            return

        logger.info(f"Zwift indítása: {launcher_path}")
        user_logger.info(f"🚀 Zwift indítása: {launcher_path}")

        # Start the launcher
        try:
            subprocess.Popen(
                [launcher_path],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            logger.error(f"ZwiftLauncher.exe indítása sikertelen: {exc}")
            return

        # UI automation (pywinauto)
        if not _PYWINAUTO_AVAILABLE:
            logger.warning(
                "pywinauto nincs telepítve – a 'Let's Go' gombra manuálisan kell "
                "kattintani. Telepítés: pip install pywinauto"
            )
            # Fallback: simply wait for ZwiftApp.exe to appear
            user_logger.info("⏳ Várakozás a ZwiftApp.exe indulására (kattints a 'Let's Go' gombra)...")
            for _ in range(180):  # max 6 minutes
                if self._shutdown_evt.wait(2):
                    return  # shutdown requested – stop waiting
                if self.is_process_running("ZwiftApp.exe"):
                    logger.info("ZwiftApp.exe elindult.")
                    user_logger.info("✅ ZwiftApp.exe elindult!")
                    return
            logger.warning("ZwiftApp.exe nem indult el 6 perc alatt.")
            user_logger.warning("⚠️  ZwiftApp.exe nem indult el 6 perc alatt.")
            return

        # --- pywinauto automation with a retry loop ---
        # The launcher may close and reopen its window during an update, so
        # a retry loop is used instead of relying on a single connect + wait.
        max_attempts = 10
        attempt_interval = 30  # seconds between attempts
        for attempt in range(1, max_attempts + 1):
            # ZwiftApp.exe may have started meanwhile (e.g. already logged in)
            if self.is_process_running("ZwiftApp.exe"):
                logger.info("ZwiftApp.exe elindult (frissítés/auto-login után).")
                user_logger.info("✅ ZwiftApp.exe elindult!")
                return

            # Check whether the launcher process is still running
            if not self.is_process_running("ZwiftLauncher.exe"):
                logger.info(
                    f"ZwiftLauncher.exe nem fut (próba {attempt}/{max_attempts}). "
                    f"Lehet hogy újraindul frissítés után..."
                )
                if attempt < max_attempts:
                    if self._shutdown_evt.wait(attempt_interval):
                        return  # shutdown requested
                    continue
                else:
                    logger.warning("ZwiftLauncher.exe nem indult újra.")
                    break

            try:
                user_logger.info(
                    f"⏳ Zwift Launcher ablak keresése "
                    f"(próba {attempt}/{max_attempts})..."
                )
                app = self._retry_until(
                    lambda: WinAutoApp(backend="uia").connect(  # type: ignore[reportOptionalCall]
                        title="Zwift Launcher"
                    ),
                    timeout=attempt_interval,
                )
                window = app.top_window()  # type: ignore[reportOptionalCall]
                logger.info("Zwift Launcher ablak megtalálva.")

                # Debug: list every child control of the window (incl. web content)
                try:
                    children = window.descendants()  # type: ignore[reportOptionalCall]
                    child_info = [
                        (c.window_text()[:50], c.friendly_class_name(), c.element_info.control_type)
                        for c in children
                    ]
                    logger.info(f"Zwift Launcher kontrollok ({len(child_info)} db): {child_info}")
                    user_logger.info(f"   🔍 Kontrollok ({len(child_info)} db):")
                    for text, cls, ctype in child_info:
                        if text.strip():
                            user_logger.info(f"      [{ctype}] {cls}: '{text}'")
                except Exception as debug_exc:
                    logger.debug(f"Kontroll lista lekérés sikertelen: {debug_exc}")

                # Find the "LET'S GO" button (regex: any apostrophe variant)
                user_logger.info("⏳ Várakozás a 'LET'S GO' gombra (frissítés esetén ez eltarthat)...")
                button = window.child_window(  # type: ignore[reportOptionalCall]
                    title_re="LET.S GO", control_type="Button"
                )
                self._retry_until(
                    lambda: button.wait("visible", timeout=1),  # type: ignore[reportOptionalCall]
                    timeout=attempt_interval,
                )
                if self._shutdown_evt.is_set():
                    return  # closing: do not start Zwift anymore
                logger.info("'Let's Go' gomb megtalálva, kattintás...")
                button.click()  # type: ignore[reportOptionalCall]
                user_logger.info("✅ 'Let's Go' gomb megnyomva, várakozás a Zwift indulására...")
                break

            except Exception as exc:
                if self._shutdown_evt.is_set():
                    return  # closing: the wait was cut short
                # Debug: list the titles of every visible window
                try:
                    from pywinauto import Desktop  # type: ignore[import-untyped]
                    desktop = Desktop(backend="uia")
                    windows = desktop.windows()
                    win_titles = [w.window_text() for w in windows if w.window_text()]
                    logger.info(f"Látható ablakok: {win_titles}")
                    user_logger.info(f"   🔍 Látható ablakok: {win_titles}")
                except Exception as debug_exc:
                    logger.debug(f"Ablak lista lekérés sikertelen: {debug_exc}")
                logger.info(
                    f"Launcher ablak/gomb nem elérhető (próba {attempt}/{max_attempts}): "
                    f"{exc}"
                )
                if attempt < max_attempts:
                    user_logger.info(
                        f"⏳ Újrapróbálkozás {attempt_interval}s múlva "
                        f"({attempt}/{max_attempts})..."
                    )
                    if self._shutdown_evt.wait(attempt_interval):
                        return  # shutdown requested
                else:
                    logger.warning(
                        f"Zwift Launcher UI automatizáció sikertelen {max_attempts} "
                        f"próba után: {exc}"
                    )
                    user_logger.warning(f"⚠️  Launcher automatizáció sikertelen: {exc}")
                    user_logger.info("    Kattints manuálisan a 'Let's Go' gombra!")

        # Wait for ZwiftApp.exe to appear (after a manual or auto click)
        if not self.is_process_running("ZwiftApp.exe"):
            user_logger.info("⏳ Várakozás a ZwiftApp.exe indulására...")
            for _ in range(120):  # max 4 minutes
                if self._shutdown_evt.wait(2):
                    return  # shutdown requested
                if self.is_process_running("ZwiftApp.exe"):
                    logger.info("ZwiftApp.exe sikeresen elindult.")
                    user_logger.info("✅ ZwiftApp.exe elindult!")
                    return
            logger.warning("ZwiftApp.exe nem indult el 4 perc alatt.")
            user_logger.warning("⚠️  ZwiftApp.exe nem indult el 4 perc alatt.")

    def _start_zwift_subprocess(self, script_name: str) -> None:
        """Start a Zwift subprocess (zwift_api_polling).

        Stops a possibly still-running previous process, then starts the
        new one. The result is kept in self._zwift_proc.
        """
        # Stop a possible previous process
        if self._zwift_proc is not None and self._zwift_proc.poll() is None:
            try:
                self._zwift_proc.terminate()
                self._zwift_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self._zwift_proc.kill()
                self._zwift_proc.wait()  # avoid a zombie
            except OSError:
                pass
            finally:
                self._zwift_proc = None

        # Pass the settings.json path – the subprocess reads the credentials
        # and settings from the "zwift_api" section.
        settings_arg = ["--settings", os.path.abspath(self.settings_file)]
        # Separate window (own console) per the zwift_api.separate_window flag.
        zwift_cfg = self.settings.get("zwift_api")
        separate_window = getattr(zwift_cfg, "separate_window", True)

        popen_kwargs: dict[str, Any] = dict(
            stdin=subprocess.DEVNULL,
        )

        try:
            if getattr(sys, "frozen", False):
                exe_dir = os.path.dirname(os.path.abspath(sys.executable))
                cmd = [os.path.join(exe_dir, f"{script_name}.exe"), *settings_arg]
            else:
                # -m module run: independent of the script path (the package
                # is importable), instead of the thin shim (zwift_api_polling.py).
                cmd = [sys.executable, "-m", "smart_fan_controller.zwift_api", *settings_arg]
                popen_kwargs["env"] = _helper_env()

            if _platform.system() == "Windows" and separate_window:
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 4  # SW_SHOWNOACTIVATE
                creation_flags = subprocess.CREATE_NEW_CONSOLE
            else:
                # No separate window: the subprocess runs in the background (or non-Windows).
                startupinfo = None
                creation_flags = 0

            if startupinfo is not None:
                popen_kwargs["startupinfo"] = startupinfo
                popen_kwargs["creationflags"] = creation_flags
            else:
                popen_kwargs["close_fds"] = True

            self._zwift_proc = subprocess.Popen(cmd, **popen_kwargs)
            # stop() does not run on a crash / Task Manager kill: Windows ends
            # the helper then, instead of leaving it polling on its own
            kill_with_parent(self._zwift_proc)
            logger.info(f"{script_name} elindítva (PID: {self._zwift_proc.pid})")

        except FileNotFoundError as exc:
            logger.error(f"{script_name} nem található: {exc}")
        except OSError as exc:
            logger.error(f"{script_name} indítása sikertelen: {exc}")
        except Exception as exc:
            logger.error(f"Váratlan hiba {script_name} indításakor: {exc}")

    async def _supervise_zwift_subprocess(self, script_name: str) -> None:
        """Restart the polling process when it can deliver data again.

        Two exit codes are worth a restart: EXIT_ZWIFT_GONE (ZwiftApp.exe
        quit, or did not start within the grace period) once Zwift is
        running, and EXIT_NETWORK (the login gave up on a network or server
        error – without a restart a five-minute outage at startup meant no
        Zwift data for the whole ride). Any other one (bad credentials,
        window closed by the user) would only repeat – left alone.
        """
        while True:
            await asyncio.sleep(self.ZWIFT_SUPERVISE_INTERVAL)
            proc = self._zwift_proc
            code = proc.poll() if proc is not None else None
            if code == EXIT_ZWIFT_GONE:
                # On a thread: the tasklist fallback may block for seconds
                if not await asyncio.to_thread(self.is_process_running, "ZwiftApp.exe"):
                    continue
                reason = "a ZwiftApp.exe újra fut"
            elif code == EXIT_NETWORK:
                reason = "hálózati hiba miatt állt le"
            else:
                continue
            if self._shutdown_evt.is_set():
                return
            logger.info("%s újraindítása (%s)", script_name, reason)
            self._start_zwift_subprocess(script_name)
            # stop() (Qt thread) may have run meanwhile, missing the new process
            started = self._zwift_proc
            if self._shutdown_evt.is_set() and started is not None:
                started.terminate()
                return

    def print_startup_info(self) -> None:
        """Print the startup configuration summary.

        When logging is disabled (``global_settings.logging`` false) it
        writes via ``print()`` so the startup info still appears.
        """
        # Logging disabled → print(); user_logger.info otherwise
        emit = user_logger.info if is_logging_enabled() else print

        s = self.settings
        ds: DatasourceConfig = s["datasource"]
        hrz: HeartRateZonesConfig = s["heart_rate_zones"]

        power_buf = _resolve_buffer_settings(s, "power")
        hr_buf = _resolve_buffer_settings(s, "hr")

        zone_mode = get_effective_zone_mode(s)

        emit("-" * 60)
        emit(f"  Smart Fan Controller v{__version__}  |  Power+HR → BLE Fan")
        emit("-" * 60)
        zt = s["power_zones"]
        emit(f"FTP: {zt.ftp}W | Érvényes tartomány: 0–{zt.max_watt}W")

        power_zones = calculate_power_zones(
            zt.ftp,
            zt.min_watt,
            zt.max_watt,
            zt.z1_max_percent,
            zt.z2_max_percent,
        )
        emit(f"Zóna határok: {power_zones}")

        if ds.power_source is not None:
            emit(
                f"💪 Power buffer ({ds.power_source.upper()}): "
                f"{power_buf['buffer_seconds']}s | "
                f"minimum minta: {power_buf['minimum_samples']} | "
                f"rate: {power_buf['buffer_rate_hz']}Hz | "
                f"dropout: {power_buf['dropout_timeout']}s"
            )
        else:
            emit("💪 Power forrás: KIKAPCSOLVA (null)")
        if ds.hr_source is not None:
            emit(
                f"❤️  HR buffer    ({ds.hr_source.upper()}): "
                f"{hr_buf['buffer_seconds']}s | "
                f"minimum minta: {hr_buf['minimum_samples']} | "
                f"rate: {hr_buf['buffer_rate_hz']}Hz | "
                f"dropout: {hr_buf['dropout_timeout']}s"
            )
        else:
            emit("❤️  HR forrás:    KIKAPCSOLVA (null)")

        emit(
            f"Cooldown: {s['global_settings'].cooldown_seconds}s  |  "
            f"0W azonnali: {'Igen' if s['power_zones'].zero_power_immediate else 'Nem'}  |  "
            f"0HR azonnali: {'Igen' if hrz.zero_hr_immediate else 'Nem'}"
        )
        ble_cfg: BleConfig = s["ble_fan"]
        if ble_cfg.device_name:
            emit(f"BLE Fan: {ble_cfg.device_name}")
        else:
            emit("BLE Fan: (auto-discovery – service UUID alapján)")
        if ble_cfg.pin_code:
            emit(f"BLE PIN: {'*' * len(ble_cfg.pin_code)}")

        # BLE sensor auto-discovery notice
        if ds.power_source == DataSource.BLE and not ds.ble_power_device_name:
            emit("BLE Power: (auto-discovery – Cycling Power Service)")
        if ds.hr_source == DataSource.BLE and not ds.ble_hr_device_name:
            emit("BLE HR: (auto-discovery – Heart Rate Service)")

        emit(f"Zónamód: {zone_mode}")
        emit("-" * 60)

    async def run(self) -> None:
        """The controller's main asyncio coroutine – starts everything and waits."""
        self._loop = asyncio.get_running_loop()
        self._tasks = []
        try:
            async with asyncio.TaskGroup() as group:
                if self._running:
                    self._start_tasks(group)
        except asyncio.CancelledError:
            pass
        except Exception:
            user_logger.critical("Vezérlési hiba, a ventilátor leállítását kérem.")
            raise
        finally:
            self._running = False
            self._shutdown_evt.set()
            await self._shutdown_fan()

    def _start_tasks(self, group: asyncio.TaskGroup) -> None:
        s = self.settings
        ds: DatasourceConfig = s["datasource"]
        hrz_cfg: HeartRateZonesConfig = s["heart_rate_zones"]
        hr_enabled = hrz_cfg.enabled
        zone_mode = get_effective_zone_mode(s)

        # --- Compute the zone boundaries ---
        pz: PowerZonesConfig = s["power_zones"]
        power_zones = calculate_power_zones(
            pz.ftp, pz.min_watt, pz.max_watt, pz.z1_max_percent, pz.z2_max_percent,
        )
        hr_zones = (
            calculate_hr_zones(
                hrz_cfg.max_hr,
                hrz_cfg.resting_hr,
                hrz_cfg.z1_max_percent,
                hrz_cfg.z2_max_percent,
            )
            if hr_enabled
            else {"resting": 60, "z1_max": 130, "z2_max": 148}
        )

        # --- Auto-launch the Zwift application (for any data source) ---
        # to_thread: does not block the asyncio event loop (signal handling,
        # etc.). It is NOT awaited here either: _ensure_zwift_running waits
        # for the launcher window, a possible update and the ZwiftApp.exe
        # start, which can take many minutes. Awaited inline, that delayed
        # the whole controller – no BLE fan connection, no sensor data and
        # a dead HUD until Zwift finished starting. The launch now runs
        # beside everything else; its blocking waits break on _shutdown_evt.
        self._tasks.append(
            group.create_task(
                _guarded_task(self._auto_launch_zwift(), "ZwiftAutoLaunch"),
                name="ZwiftAutoLaunch",
            )
        )

        # --- Create the components ---
        raw_power_queue: asyncio.Queue[float] = asyncio.Queue(maxsize=100)
        raw_hr_queue: asyncio.Queue[float] = asyncio.Queue(maxsize=100)
        zone_cmd_queue: asyncio.Queue[int] = asyncio.Queue(maxsize=1)
        zone_event = asyncio.Event()
        self._zone_cmd_queue = zone_cmd_queue
        self._zone_event = zone_event

        state = ControllerState()
        self._state = state
        power_buf = _resolve_buffer_settings(s, "power")
        hr_buf = _resolve_buffer_settings(s, "hr")

        power_averager = PowerAverager(
            power_buf["buffer_seconds"],
            power_buf["minimum_samples"],
            power_buf["buffer_rate_hz"],
        )
        hr_averager = HRAverager(
            hr_buf["buffer_seconds"],
            hr_buf["minimum_samples"],
            hr_buf["buffer_rate_hz"],
        )
        cooldown_ctrl = CooldownController(s["global_settings"].cooldown_seconds)
        self._cooldown_ctrl = cooldown_ctrl
        printer = ConsolePrinter()

        # --- BLE Fan Output ---
        ble_fan = BLEFanOutputController(s)
        self._ble_fan = ble_fan
        self._tasks.append(
            group.create_task(
                _guarded_task(
                    ble_fan.run(zone_cmd_queue),
                    "BLEFanOutput",
                    max_retries=3,
                    retry_delay=5.0,
                    coro_factory=lambda: ble_fan.run(zone_cmd_queue),
                ),
                name="BLEFanOutput",
            )
        )

        # --- Input data sources ---
        power_source = ds.power_source
        hr_source = ds.hr_source

        if power_source == DataSource.BLE:
            ble_power = BLEPowerInputHandler(s, raw_power_queue)
            self._ble_power = ble_power
            self._tasks.append(
                group.create_task(
                    _guarded_task(
                        ble_power.run(),
                        "BLEPowerInput",
                        max_retries=3,
                        retry_delay=5.0,
                        coro_factory=lambda: ble_power.run(),
                    ),
                    name="BLEPowerInput",
                )
            )

        if hr_source == DataSource.BLE and hr_enabled:
            ble_hr = BLEHRInputHandler(s, raw_hr_queue)
            self._ble_hr = ble_hr
            self._tasks.append(
                group.create_task(
                    _guarded_task(
                        ble_hr.run(),
                        "BLEHRInput",
                        max_retries=3,
                        retry_delay=5.0,
                        coro_factory=lambda: ble_hr.run(),
                    ),
                    name="BLEHRInput",
                )
            )

        self._ble_sensor_handler = BLECombinedSensor(
            power_handler=self._ble_power, hr_handler=self._ble_hr
        )

        needs_zwift = (power_source == DataSource.ZWIFTUDP) or (
            hr_source == DataSource.ZWIFTUDP and hr_enabled
        )
        if needs_zwift:
            # Proactive warning into the visible (main app) log when the Zwift
            # credentials are missing: without them the subprocess cannot fetch
            # data, and its error in a separate window / background easily
            # escapes the user's attention. The subprocess itself exits cleanly.
            zcfg = s.get("zwift_api")
            username = os.environ.get("ZWIFT_USERNAME") or getattr(zcfg, "username", "")
            has_password = bool(
                os.environ.get("ZWIFT_PASSWORD")
                or getattr(zcfg, "password", "")
                or read_password(username)
            )
            if not username or not has_password:
                user_logger.warning(
                    "⚠ Zwift API: nincs megadva username/password a settings.json "
                    "'zwift_api' szekciójában (és nincs mentett jelszó vagy "
                    "ZWIFT_USERNAME/ZWIFT_PASSWORD környezeti változó sem) – "
                    "a Zwift adatlekérés nem fog elindulni."
                )

            # Start the Zwift API polling subprocess
            self._start_zwift_subprocess("zwift_api_polling")
            self._tasks.append(
                group.create_task(
                    _guarded_task(
                        self._supervise_zwift_subprocess("zwift_api_polling"),
                        "ZwiftSupervisor",
                    ),
                    name="ZwiftSupervisor",
                )
            )

            # UDP handler receiving the packets from zwift_api_polling.py
            zwiftudp = ZwiftUDPInputHandler(s, raw_power_queue, raw_hr_queue)
            self._zwift_udp = zwiftudp
            self._tasks.append(
                group.create_task(
                    _guarded_task(
                        zwiftudp.run(),
                        "ZwiftUDPInput",
                        max_retries=3,
                        retry_delay=5.0,
                        coro_factory=lambda: zwiftudp.run(),
                    ),
                    name="ZwiftUDPInput",
                )
            )

        needs_antplus = (power_source == DataSource.ANTPLUS) or (
            hr_source == DataSource.ANTPLUS and hr_enabled
        )
        if needs_antplus:
            if _ANTPLUS_AVAILABLE:
                self._antplus_handler = ANTPlusInputHandler(
                    s, raw_power_queue, raw_hr_queue, asyncio.get_running_loop()
                )
                self._antplus_thread = self._antplus_handler.start()
            else:
                logger.warning(
                    "ANT+ forrás kérve, de az openant könyvtár nem elérhető!"
                )

        # --- Processing and controller coroutines ---
        if power_source is not None:
            self._tasks.append(
                group.create_task(
                    _guarded_task(
                        power_processor_task(
                            raw_power_queue,
                            state,
                            zone_event,
                            power_averager,
                            printer,
                            s,
                            power_zones,
                        ),
                        "PowerProcessor",
                        critical=True,
                    ),
                    name="PowerProcessor",
                )
            )
        else:
            logger.info("Power processor kihagyva (power_source: null)")

        if hr_source is not None and hr_enabled:
            self._tasks.append(
                group.create_task(
                    _guarded_task(
                        hr_processor_task(
                            raw_hr_queue,
                            state,
                            zone_event,
                            hr_averager,
                            printer,
                            s,
                            hr_zones,
                        ),
                        "HRProcessor",
                        critical=True,
                    ),
                    name="HRProcessor",
                )
            )
        else:
            logger.info("HR processor kihagyva (hr_source: %s, hr_enabled: %s)",
                        hr_source, hr_enabled)
        self._tasks.append(
            group.create_task(
                _guarded_task(
                    zone_controller_task(
                        state,
                        zone_cmd_queue,
                        cooldown_ctrl,
                        s,
                        zone_event,
                    ),
                    "ZoneController",
                    critical=True,
                ),
                name="ZoneController",
            )
        )
        self._tasks.append(
            group.create_task(
                _guarded_task(
                    dropout_checker_task(
                        state,
                        zone_cmd_queue,
                        s,
                        power_averager,
                        hr_averager,
                        power_buf["dropout_timeout"],
                        hr_buf["dropout_timeout"],
                        zone_mode,
                        cooldown_ctrl,
                    ),
                    "DropoutChecker",
                    critical=True,
                ),
                name="DropoutChecker",
            )
        )

        user_logger.info("")
        user_logger.info("🚴 Figyelés elindítva... (Ctrl+C a leállításhoz)")
        user_logger.info("")

    async def _shutdown_fan(self) -> None:
        """Stop the fan and the roller, then release the BLE link.

        Bounded by SHUTDOWN_FAN_TIMEOUT so a wedged BLE stack cannot hold
        up the shutdown. Runs on the cancellation path of run(), hence
        every step is individually guarded – one failure must not skip
        the ones after it.
        """
        # Guard against None if setup crashed before ble_fan init
        ble_fan = self._ble_fan
        if ble_fan is None:
            return
        self._ble_fan = None

        async def _sequence() -> None:
            # ROLLER:0 cancels any pending transition and cuts both outputs.
            # Reserve time for LEVEL:0 on older firmware and for disconnect.
            for command in ("ROLLER:0", "LEVEL:0"):
                try:
                    async with asyncio.timeout(self.SHUTDOWN_FAN_TIMEOUT * 0.35):
                        written = (await ble_fan._write_raw(command) if command == "ROLLER:0"
                                   else await ble_fan._write_level(0))
                    if written:
                        user_logger.info("GATT írás sikeres (%s)", command)
                    else:
                        user_logger.warning("Nem igazolt GATT írás (%s)", command)
                except Exception as exc:
                    logger.warning("BLE leállítási hiba (%s) %s", command, exc)
            ack = getattr(ble_fan, "off_confirmed", None)
            if ack is not None and not ack.is_set():
                try:
                    await asyncio.wait_for(ack.wait(), self.SHUTDOWN_FAN_TIMEOUT * 0.1)
                except TimeoutError:
                    pass
            if ack is not None and ack.is_set():
                user_logger.info("✓ A firmware visszaigazolta a kimenetek kikapcsolását.")
            else:
                user_logger.warning("A leállítást az eszköz nem igazolta vissza.")
            await ble_fan.disconnect()

        try:
            await asyncio.wait_for(_sequence(), timeout=self.SHUTDOWN_FAN_TIMEOUT)
        except TimeoutError:
            user_logger.warning(
                f"⚠ A ventilátor leállítása nem fejeződött be "
                f"{self.SHUTDOWN_FAN_TIMEOUT:.0f}s alatt – a BLE kapcsolat "
                f"bontása kimaradhatott."
            )
        except Exception as exc:
            logger.warning(f"Ventilátor leállítási hiba: {exc}", exc_info=True)

    def stop(self) -> None:
        """Stop every task and thread.

        Note: task.cancel() only sends a request to the event loop; the
        actual cancellation happens on the next iteration of the asyncio
        loop. run() then performs the bounded fan-stop sequence in its
        ``finally`` block; main() waits for it (app.CONTROLLER_DRAIN_TIMEOUT
        inside the loop, SHUTDOWN_JOIN_TIMEOUT for the thread).
        """
        self._running = False
        # Break the blocking waits running in to_thread (Zwift launch watch)
        # immediately – exit would otherwise wait for them
        self._shutdown_evt.set()
        loop = self._loop
        for task in self._tasks:
            if task.done():
                continue
            try:
                if loop is not None and loop.is_running():
                    # stop() is typically called from the Qt main thread while
                    # the tasks live on the asyncio thread's loop – Task.cancel()
                    # is not thread-safe, it must be scheduled onto the loop.
                    loop.call_soon_threadsafe(task.cancel)
                else:
                    task.cancel()
            except Exception as exc:
                logger.debug(f"Task cancel hiba: {exc}")
        if self._antplus_handler:
            self._antplus_handler.stop()
        if self._antplus_thread and self._antplus_thread.is_alive():
            self._antplus_thread.join(timeout=5.0)
            if self._antplus_thread.is_alive():
                logger.warning("ANT+ szál nem állt le 5s alatt!")

        # Fix #17: close the Zwift UDP transport. Transports are not
        # thread-safe either (stop() runs on the Qt main thread), so the
        # close is scheduled onto the loop the transport belongs to.
        if self._zwift_udp is not None:
            t = getattr(self._zwift_udp, "_transport", None)
            if t is not None:
                try:
                    if loop is not None and loop.is_running():
                        loop.call_soon_threadsafe(t.close)
                    else:
                        t.close()
                except Exception as exc:
                    logger.debug(f"Zwift UDP transport bezárási hiba: {exc}")

        # Stop the Zwift subprocess
        if self._zwift_proc is not None:
            if self._zwift_proc.poll() is None:  # only when still running
                logger.info(f"zwift_api_polling.py leállítása (PID: {self._zwift_proc.pid})...")
                try:
                    self._zwift_proc.terminate()
                    self._zwift_proc.wait(timeout=5.0)
                    logger.info("zwift_api_polling.py leállítva")
                except subprocess.TimeoutExpired:
                    logger.warning("zwift_api_polling.py nem állt le 5s alatt, kill...")
                    self._zwift_proc.kill()
                    # wait() after kill: without reaping it, the child stays
                    # a zombie on POSIX (_start_zwift_subprocess does the same)
                    try:
                        self._zwift_proc.wait(timeout=5.0)
                    except (subprocess.TimeoutExpired, OSError) as exc:
                        logger.debug(f"zwift_api_polling.py wait hiba kill után: {exc}")
                except OSError as exc:
                    logger.error(f"zwift_api_polling.py leállítása sikertelen: {exc}")
                finally:
                    self._zwift_proc = None
