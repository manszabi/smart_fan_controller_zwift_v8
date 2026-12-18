"""Application entry point – coordinating the asyncio loop and the PySide6 HUD.

``main()`` starts the whole application:
  1. Windows-specific asyncio event loop policy
  2. Early logging (buffering before the settings load)
  3. Settings load (shared path policy or --settings)
  4. Logging finalized per global_settings.logging
  5. FanController asyncio run on a separate daemon thread
  6. PySide6 HUD on the main thread (headless mode runs without a HUD)
  7. Signal handling (SIGTERM/SIGINT) and clean shutdown

The domain logic lives in the smart_fan_controller submodules; this
module only manages the lifecycle and thread/Qt coordination.
"""
from __future__ import annotations

import argparse
import asyncio
import atexit
import os
import platform as _platform
import signal
import sys
import threading
import time
import warnings
from collections.abc import Callable, Coroutine
from typing import Any

# COM init threading model – Qt needs APARTMENTTHREADED (OLE/DnD), and it
# must be set BEFORE importing pywinauto/PySide6, otherwise COM conflicts.
if not hasattr(sys, "coinit_flags"):
    sys.coinit_flags = 2  # type: ignore[attr-defined]  # COINIT_APARTMENTTHREADED

# pywinauto warns at import time when coinit_flags was set externally (see
# above). That is intentional here, so the (harmless) UserWarning is
# silenced. The coinit_flags setting REMAINS in effect – only the warning
# text is hidden.
warnings.filterwarnings(
    "ignore",
    message="Apply externally defined coinit_flags",
    category=UserWarning,
    module="pywinauto",
)

# The Qt multimedia FFmpeg backend prints an info line at startup
# ("qt.multimedia.ffmpeg: Using Qt multimedia with FFmpeg ..."). It is
# silenced via a Qt logging rule. The existing QT_LOGGING_RULES is not
# overwritten, we append to it.
_qt_rule = "qt.multimedia.ffmpeg=false"
_existing_rules = os.environ.get("QT_LOGGING_RULES", "")
if _qt_rule not in _existing_rules:
    os.environ["QT_LOGGING_RULES"] = (
        f"{_existing_rules};{_qt_rule}" if _existing_rules else _qt_rule
    )

from smart_fan_controller.controller import FanController
from smart_fan_controller.core import (
    discard_early_logging,
    flush_early_logging,
    logger,
    setup_early_logging,
    setup_logging,
    user_logger,
)
from smart_fan_controller.earlylog import make_console_lossy

__all__ = ["main", "_PYSIDE6_AVAILABLE"]

# How long main() waits for the asyncio thread to finish. It has to cover
# FanController's bounded fan-stop sequence plus a little slack, otherwise
# the daemon thread is killed with the process before LEVEL:0 goes out.
SHUTDOWN_JOIN_TIMEOUT = FanController.SHUTDOWN_FAN_TIMEOUT + 3.0

# PySide6 availability: the HUD is optional (in headless mode, e.g. on a
# Raspberry Pi terminal, the app runs without a HUD). The flag drives the
# branch selection in main().
_PYSIDE6_AVAILABLE: bool = False
try:
    from PySide6.QtWidgets import QApplication  # noqa: F401  # type: ignore[import-untyped]
    from PySide6.QtCore import QtMsgType  # noqa: F401  # type: ignore[import-untyped]

    _PYSIDE6_AVAILABLE = True
except ImportError:
    pass

# The HUD window lives in the ui package; without PySide6 the import
# fails (stays None).
HUDWindow: Any = None
try:
    from smart_fan_controller.ui import HUDWindow  # type: ignore[assignment]
except ImportError:
    pass


# How long the controller coroutine may keep running after the shutdown
# event, to finish its own bounded fan-stop sequence (FanController.stop()
# has already cancelled its tasks by then). Must stay below
# SHUTDOWN_JOIN_TIMEOUT so the asyncio thread still exits in time.
CONTROLLER_DRAIN_TIMEOUT = FanController.SHUTDOWN_FAN_TIMEOUT + 1.0


# Windows kills the process about 5 s after a console close event, so the
# fan-stop sequence gets slightly less than that.
CONSOLE_CLOSE_TIMEOUT = 4.5

# CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT. Ctrl+C and
# Ctrl+Break are left to the Python signal handlers.
_CONSOLE_CLOSE_EVENTS = (2, 5, 6)

# The registered ctypes callback – it must never be garbage collected
_console_handler_ref: Any = None


def _install_console_close_handler(on_close: Callable[[], None]) -> bool:
    """Run *on_close* when the console window is closed (Windows only).

    Closing the window raises no Python signal: the process is simply
    terminated, without LEVEL:0 – the fan kept running until the firmware
    safety timeout (12 minutes). Windows calls the handler on its own
    thread and ends the process once it returns.
    """
    global _console_handler_ref
    if sys.platform != "win32":
        return False
    import ctypes

    def _handler(event: int) -> bool:
        if event not in _CONSOLE_CLOSE_EVENTS:
            return False
        try:
            on_close()
        except Exception as exc:
            logger.error(f"Leállítási hiba konzolbezáráskor: {exc}", exc_info=True)
        return True

    callback = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)(_handler)
    if not ctypes.windll.kernel32.SetConsoleCtrlHandler(callback, 1):
        logger.debug("SetConsoleCtrlHandler sikertelen")
        return False
    _console_handler_ref = callback
    return True


async def _run_until_shutdown(
    controller_coro: Coroutine[Any, Any, None],
    shutdown_event: asyncio.Event,
    drain_timeout: float = CONTROLLER_DRAIN_TIMEOUT,
) -> None:
    """Run the controller coroutine until it ends or shutdown_event is set.

    On shutdown the controller task is NOT cancelled right away: by the
    time the event is set, FanController.stop() has already cancelled the
    controller's own tasks, and run() is busy in its ``finally`` block
    sending ROLLER:0 / LEVEL:0 to the fan. Cancelling it at that moment
    aborted the fan-stop sequence and left the fan running at its last
    level. It gets ``drain_timeout`` seconds to finish on its own and is
    only cancelled after that.
    """
    controller_task = asyncio.create_task(controller_coro)
    shutdown_task = asyncio.create_task(shutdown_event.wait())
    await asyncio.wait(
        [controller_task, shutdown_task],
        return_when=asyncio.FIRST_COMPLETED,
    )
    if not controller_task.done():
        await asyncio.wait([controller_task], timeout=drain_timeout)
    for t in (controller_task, shutdown_task):
        if t.done():
            continue
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    # Surface a crash of the controller (run_asyncio logs it with the
    # traceback) instead of an unretrieved-exception warning at exit.
    if not controller_task.cancelled():
        controller_task.result()


def main(argv: list[str] | None = None) -> None:
    from smart_fan_controller.config.paths import resolve_settings_path

    make_console_lossy()
    parser = argparse.ArgumentParser(description="Smart Fan Controller", allow_abbrev=False)
    parser.add_argument("--settings", metavar="PATH", help="A settings.json elérési útja")
    args, qt_args = parser.parse_known_args(argv)
    # Early logging: logs before the settings load are buffered in memory
    # because the logging flag is not known yet. logging:false then creates
    # no stray log file, while logging:true loses no early warnings.
    setup_early_logging()

    _settings_path = resolve_settings_path(args.settings)
    controller = FanController(_settings_path)

    # Configure logging based on the loaded settings
    _gs = controller.settings["global_settings"]
    if not _gs.log_directory:
        _gs.log_directory = os.path.dirname(_settings_path)
    if not _gs.logging:
        # Logging disabled → total silence, early logs dropped
        setup_logging(_gs.log_directory, logging_enabled=False)
        discard_early_logging()
    else:
        setup_logging(_gs.log_directory)
        # Replay the early (pre-load) logs onto the real handlers
        flush_early_logging()

    controller.print_startup_info()

    # Windows: SelectorEventLoop is more reliable for threaded asyncio.
    # Explicit loop instantiation (not an event loop policy): the policy
    # API is deprecated (removed in Python 3.16), and the policy-based
    # solution no longer took effect on 3.14+ anyway.
    #
    # asyncio.set_event_loop() is NOT called either: it is deprecated in
    # 3.14 and removed in 3.16. There is no need for a "current loop"
    # here – the loop object is passed around explicitly, and everything
    # running inside it uses asyncio.get_running_loop().
    if _platform.system() == "Windows":
        loop: asyncio.AbstractEventLoop = asyncio.SelectorEventLoop()
    else:
        loop = asyncio.new_event_loop()
    cleaned_up = False
    # Shutdown event: stops the asyncio loop reliably
    shutdown_event = asyncio.Event()
    # Mutable container: the signal handler needs the HUD reference that
    # is created later. A list so it can be mutated without nonlocal.
    hud_ref: list[Any] = [None]

    def cleanup() -> None:
        nonlocal cleaned_up
        if cleaned_up:
            return
        cleaned_up = True
        controller.stop()

    def signal_handler(signum: int, frame: Any) -> None:
        user_logger.info(f"\nSignal {signum} fogadva, leállítás...")
        cleanup()
        # Shutdown goes through HUD close() so the shutdown sound can
        # play. The closeEvent timer performs the real close at the end
        # of the sound, which exits the Qt event loop.
        hud = hud_ref[0]
        if hud is not None:
            try:
                from PySide6.QtCore import QMetaObject, Qt
                QMetaObject.invokeMethod(
                    hud, "close", Qt.ConnectionType.QueuedConnection,
                )
            except Exception as exc:
                # Fallback: when invokeMethod does not work, quit() immediately
                logger.debug(f"HUD invokeMethod hiba: {exc}")
                try:
                    from PySide6.QtWidgets import QApplication as _QApp
                    _qapp = _QApp.instance()
                    if _qapp is not None:
                        _qapp.quit()
                except Exception as exc2:
                    logger.debug(f"QApplication quit hiba: {exc2}")
        try:
            loop.call_soon_threadsafe(shutdown_event.set)
        except Exception as exc:
            logger.debug(f"shutdown_event.set hiba: {exc}")

    # SIGTERM: reliable on Unix; on Windows Popen.terminate() gives no guarantee
    # SIGINT: Ctrl+C works on both platforms
    signal.signal(signal.SIGTERM, signal_handler)
    try:
        signal.signal(signal.SIGINT, signal_handler)
    except (OSError, ValueError):
        pass  # In some environments (e.g. non-main thread) SIGINT cannot be registered

    # Ctrl+Break: without a handler it kills the process immediately
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal_handler)

    atexit.register(cleanup)

    loop_ready = threading.Event()
    controller_failed = threading.Event()

    def run_asyncio() -> None:
        # Signal that the event loop runs and is ready to accept work
        loop.call_soon(loop_ready.set)
        try:
            loop.run_until_complete(
                _run_until_shutdown(controller.run(), shutdown_event)
            )
        except Exception as exc:
            controller_failed.set()
            if sys.stderr is not None:
                print("Vezérlési hiba, a program leáll.", file=sys.stderr)
            logger.error(f"AsyncioThread hiba: {exc}", exc_info=True)
        finally:
            loop_ready.set()  # On an error exit, never block forever

    asyncio_thread = threading.Thread(
        target=run_asyncio, daemon=True, name="AsyncioThread"
    )
    asyncio_thread.start()

    # Wait until the asyncio event loop has actually started (max 5 s)
    loop_ready.wait(timeout=5.0)

    # Filled by _urgent_shutdown()
    cleanup_threads: list[threading.Thread] = []

    def _urgent_shutdown() -> None:
        """Stop the fan while Windows is already ending the process.

        Runs when the console window is closed (on a Windows-owned thread)
        and on Qt's aboutToQuit, the last call of a Windows logoff or
        shutdown – code after app.exec() is not reached then. cleanup()
        may block for seconds (ANT+ thread, subprocess), hence the thread:
        the time left belongs to the fan-stop sequence.
        """
        if not cleanup_threads:
            t = threading.Thread(target=cleanup, daemon=True, name="Cleanup")
            cleanup_threads.append(t)
            t.start()
        deadline = time.monotonic() + CONSOLE_CLOSE_TIMEOUT
        asyncio_thread.join(timeout=CONSOLE_CLOSE_TIMEOUT)
        cleanup_threads[0].join(timeout=max(0.0, deadline - time.monotonic()))

    _install_console_close_handler(_urgent_shutdown)

    def _finish_shutdown() -> None:
        """Shared shutdown steps (HUD and headless branches)."""
        cleanup()
        for t in cleanup_threads:
            t.join(timeout=SHUTDOWN_JOIN_TIMEOUT)
        # Signal the shutdown event → the asyncio loop stops reliably
        try:
            loop.call_soon_threadsafe(shutdown_event.set)
        except Exception as exc:
            logger.debug(f"shutdown_event.set hiba: {exc}")
        # Long enough for the bounded shutdown fan sequence
        # (FanController.SHUTDOWN_FAN_TIMEOUT) to send ROLLER:0 / LEVEL:0
        # and disconnect. With the previous 3 s the thread was regularly
        # abandoned mid-sequence – as a daemon it died with the process,
        # leaving the fan running at its last level.
        asyncio_thread.join(timeout=SHUTDOWN_JOIN_TIMEOUT)
        if asyncio_thread.is_alive():
            # A running event loop must NOT be closed (it would raise a
            # RuntimeError on the exit path); the daemon thread dies with
            # the process.
            logger.warning(
                "AsyncioThread nem állt le %.0fs alatt – loop.close() kihagyva",
                SHUTDOWN_JOIN_TIMEOUT,
            )
        else:
            loop.close()
        user_logger.info("\nProgram leállítva.")

    # Fix #20: PySide6 is optional – headless mode runs without a HUD
    if _PYSIDE6_AVAILABLE:
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import qInstallMessageHandler

        # pywinauto already set the process DPI awareness, so the Qt
        # SetProcessDpiAwarenessContext() call fails with "access denied".
        # A harmless warning – suppressed to keep the console output clean.
        def _qt_message_filter(mode: QtMsgType, _context: Any, message: str) -> None:
            if "SetProcessDpiAwarenessContext" in message:
                return  # suppress
            if sys.stderr is not None:
                sys.stderr.write(message + "\n")

        qInstallMessageHandler(_qt_message_filter)
        app = QApplication([sys.argv[0], *qt_args])
        app.aboutToQuit.connect(_urgent_shutdown)
        qInstallMessageHandler(None)  # type: ignore[arg-type]  # restore the default handler
        hud = HUDWindow(controller, app)
        hud_ref[0] = hud
        # The worker may already have failed before the HUD was created.
        from PySide6.QtCore import QTimer
        failure_timer = QTimer(hud)

        def check_controller() -> None:
            if controller_failed.is_set():
                failure_timer.stop()
                hud.close()

        failure_timer.timeout.connect(check_controller)
        failure_timer.start(250)
        try:
            hud.run()
        except KeyboardInterrupt:
            user_logger.info("\nLeállítás (Ctrl+C)...")
        finally:
            failure_timer.stop()
            # If the HUD has not begun closing yet, start the shutdown sound
            if not getattr(hud, "_closing", False):
                hud.close()  # closeEvent phase 1: sound starts, event.ignore()
                # The Qt event loop no longer runs; pump the events manually
                # while the shutdown sound plays
                duration_ms = hud.sound.sound_duration_ms("hud_shutdown")
                if duration_ms > 0:
                    from PySide6.QtCore import QElapsedTimer
                    elapsed = QElapsedTimer()
                    elapsed.start()
                    while elapsed.elapsed() < duration_ms + 150:
                        app.processEvents()
            # Guarantee the final close in every case
            hud._close_done = True
            hud.cleanup_sound()
            hud.close()
            hud_ref[0] = None
            _finish_shutdown()
    else:
        logger.warning("PySide6 nem elérhető, HUD nélkül fut")
        user_logger.warning("⚠ PySide6 nem elérhető – HUD nélkül fut. Ctrl+C a leállításhoz.")
        try:
            asyncio_thread.join()
        except KeyboardInterrupt:
            user_logger.info("\nLeállítás (Ctrl+C)...")
        finally:
            _finish_shutdown()

    if controller_failed.is_set():
        if _PYSIDE6_AVAILABLE:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.critical(None, "Smart Fan Controller",
                                 "Vezérlési hiba miatt a program leállt. Ellenőrizd a ventilátort!")
        raise SystemExit(1)
