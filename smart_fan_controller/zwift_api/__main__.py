"""Zwift API polling helper process – entry point.

Launched by the main app (FanController) as a subprocess, receiving the
settings.json path via ``--settings``. Reads the credentials, polling
interval and broadcast target from settings.json:

  - zwift_api.username / password / poll_interval   → login, cadence
  - datasource.zwift_udp_host / zwift_udp_port       → UDP broadcast target
  - global_settings.logging / log_directory          → logging

Credential priority: CLI (--username/--password) > environment variables
(ZWIFT_USERNAME/ZWIFT_PASSWORD) > the settings.json zwift_api section >
Windows Credential Manager (password) > interactive prompt (with a separate
window). After a successful login the password moves from settings.json to
the Credential Manager.

Standalone run: ``python -m smart_fan_controller.zwift_api --settings <path>``
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

import requests

from smart_fan_controller.config import ZwiftApiConfig, load_settings
from smart_fan_controller.config.paths import resolve_settings_path
from smart_fan_controller.config.loader import save_zwift_api_credentials
from smart_fan_controller.config.schemas import MIN_ZWIFT_POLL_INTERVAL
from smart_fan_controller.credstore import read_password, target_name, write_password
from smart_fan_controller.earlylog import make_console_lossy
from smart_fan_controller.exitcodes import (
    EXIT_ERROR,
    EXIT_INTERRUPTED,
    EXIT_NETWORK,
    EXIT_ZWIFT_GONE,
)

from . import logsetup
from .api import ZwiftAPIClient, ZwiftAuth
from .logsetup import log
from .runtime import (
    DEFAULT_POLL_INTERVAL,
    UDPBroadcaster,
    ZwiftDataStore,
    _backoff_seconds,
    run_polling_loop,
)

_T = TypeVar("_T")

# Login / profile attempts on a transient error (~4.5 minutes in total)
STARTUP_ATTEMPTS = 12

__version__ = "1.3.0"


def _is_transient(exc: Exception) -> bool:
    """Whether retrying may help (network down, server error, rate limit)."""
    if isinstance(exc, requests.exceptions.HTTPError):
        status = exc.response.status_code if exc.response is not None else 0
        return status == 429 or status >= 500
    return isinstance(exc, (
        requests.exceptions.ConnectionError,
        requests.exceptions.Timeout,
        requests.exceptions.ChunkedEncodingError,  # cut off mid-answer
    ))


def _retry_transient(func: Callable[[], _T]) -> _T:
    """Call *func*, retrying the transient network errors with a backoff.

    Giving up on the first failure (PC just woke up, Wi-Fi not connected
    yet) would only cost a restart of the process. Any other error (bad
    password) is raised at once.
    """
    attempt = 1
    while True:
        try:
            return func()
        except requests.RequestException as exc:
            if attempt >= STARTUP_ATTEMPTS or not _is_transient(exc):
                raise
            delay = _backoff_seconds(attempt)
            log.warning(
                f"⚠️  Hálózati hiba, újrapróbálkozás {delay:.0f}s múlva / "
                f"Network error, retrying in {delay:.0f}s "
                f"({attempt}/{STARTUP_ATTEMPTS}): {exc}"
            )
            time.sleep(delay)
            attempt += 1


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Zwift API Polling Monitor – polls Zwift HTTPS API and "
            "broadcasts to smart_fan_controller via UDP"
        )
    )
    parser.add_argument(
        "--settings",
        default=None,
        metavar="PATH",
        help="A settings.json elérési útja",
    )
    parser.add_argument("--username", default="", help="Zwift username / e-mail")
    parser.add_argument("--password", default="", help="Zwift password")
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=None,
        metavar="SECONDS",
        help="Polling interval in seconds (felülírja a settings.json értékét)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose debug output",
    )
    return parser


def resolve_credentials(
    args: argparse.Namespace,
    cfg: ZwiftApiConfig,
) -> tuple[str, str, bool]:
    """Return (username, password, save) from the first source that has them.

    Priority:
      1. CLI args (--username / --password)
      2. Environment variables (ZWIFT_USERNAME / ZWIFT_PASSWORD)
      3. The settings.json zwift_api section (a password there is new or
         changed – it takes precedence over the stored one)
      4. Password only: the Windows Credential Manager
      5. Interactive prompt (only with an interactive stdin)

    ``save`` is True when the data came from settings.json or the prompt:
    main() passes it to store_credentials() once the login has succeeded.

    When the data is missing AND stdin is not interactive (e.g. the main
    app launched it with a DEVNULL stdin, or there is no separate console
    window), it logs a clean error and returns empty strings –
    main() understands that and exits without a traceback.
    """
    username = (
        args.username
        or os.environ.get("ZWIFT_USERNAME", "")
        or cfg.username
    )
    password = args.password or os.environ.get("ZWIFT_PASSWORD", "")
    save = False
    if not password and cfg.password:
        password = cfg.password
        save = True
    if not password:
        password = read_password(username)

    if not username or not password:
        # Interactive prompt only on a real TTY. The main app launches the
        # subprocess with a DEVNULL stdin, and the separate console window
        # (CREATE_NEW_CONSOLE) only exists on Windows – in every other case
        # input() would raise EOFError.
        if not sys.stdin or not sys.stdin.isatty():
            log.error(
                "❌ Hiányzó Zwift bejelentkezési adat / Missing Zwift credentials. "
                "Töltsd ki a settings.json 'zwift_api' szekciójában a username és "
                "password mezőket, vagy add meg a ZWIFT_USERNAME / ZWIFT_PASSWORD "
                "környezeti változókat."
            )
            return "", "", False
        try:
            if not username:
                username = input("Zwift felhasználónév / Username: ").strip()
                # Nothing could be looked up without the username
                password = password or read_password(username)
                save = True
            if not password:
                password = getpass.getpass("Zwift jelszó / Password: ")
                save = True
        except EOFError:
            log.error(
                "❌ A bejelentkezési adat bekérése megszakadt (nincs interaktív "
                "bemenet). Add meg a username/password mezőket a settings.json "
                "'zwift_api' szekciójában."
            )
            return "", "", False

    return username, password, save


def store_credentials(
    settings_path: str, cfg: ZwiftApiConfig, username: str, password: str
) -> None:
    """Keep the credentials for the next start, the password encrypted.

    The password goes to the Windows Credential Manager, the plaintext one
    is cleared from settings.json. Only without the store (other platform,
    API failure) does settings.json hold the password.

    Call it after a successful login only: a mistyped password must stay
    visible in settings.json, and must not end up in the store, where it
    would be picked up at every start.
    """
    if write_password(username, password):
        # A CLI / environment username must not replace the configured one
        if save_zwift_api_credentials(settings_path, cfg.username or username, ""):
            log.info(
                "🔒 A Zwift jelszó a Windows Hitelesítőadat-kezelőbe került, a "
                "settings.json már nem tartalmazza / Password moved to the "
                "Windows Credential Manager"
            )
        return
    if (cfg.username, cfg.password) == (username, password):
        return  # already there
    if save_zwift_api_credentials(settings_path, username, password):
        log.info(f"✅ Bejelentkezési adatok mentve / Credentials saved to {settings_path}")
        log.warning(
            f"⚠️  A jelszó titkosítatlanul van mentve! / "
            f"Password is stored in plaintext in {settings_path}"
        )


def main(argv: list[str] | None = None) -> int:
    """Run the helper process and return its exit code (see exitcodes.py)."""
    try:
        return _run(argv)
    except KeyboardInterrupt:
        # At any point – also while waiting for the login to succeed
        log.info("Leállítás / Stopping …")
        return EXIT_INTERRUPTED


def _run(argv: list[str] | None) -> int:
    make_console_lossy()
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    settings_path = resolve_settings_path(args.settings)
    # The default directory of the log files is the settings.json folder.
    logsetup.set_base_dir(os.path.dirname(os.path.abspath(settings_path)))

    # Early logging: logs before the settings load are buffered in memory
    # because the "logging" flag is not known yet (same as the main app).
    logsetup.setup_early_logging()
    logsetup.forward_shared_loggers()

    log.info("=" * 60)
    log.info(f" Zwift API Polling Monitor v{__version__}")
    log.info(" HTTPS API lekérdezés + UDP broadcast")
    log.info("=" * 60)

    # Load the settings from settings.json (shared with the main app).
    settings = load_settings(settings_path)
    cfg: ZwiftApiConfig = settings["zwift_api"]
    gs = settings["global_settings"]
    ds = settings["datasource"]

    # Configure logging per global_settings (consistent with the main app).
    if gs.logging:
        logsetup.setup_logging(gs.log_directory, enabled=True, debug=args.debug)
        logsetup.flush_early_logging()
    else:
        logsetup.setup_logging(enabled=False)
        logsetup.discard_early_logging()

    # Poll interval: CLI > settings.json zwift_api section > hard-coded default
    poll_interval: float = float(
        args.poll_interval if args.poll_interval is not None
        else (cfg.poll_interval or DEFAULT_POLL_INTERVAL)
    )
    # The CLI bypasses the settings validation – the Zwift API floor holds
    # for it too (a faster cadence only earns 429 answers).
    if poll_interval < MIN_ZWIFT_POLL_INTERVAL:
        log.warning(
            f"⚠️  poll_interval {poll_interval}s túl alacsony – a Zwift API "
            f"nem szolgál ki {MIN_ZWIFT_POLL_INTERVAL:.0f}s-nál sűrűbb "
            f"lekérdezést; {MIN_ZWIFT_POLL_INTERVAL:.0f}s lesz használva."
        )
        poll_interval = MIN_ZWIFT_POLL_INTERVAL

    # Broadcast target: the datasource UDP host/port (no duplication).
    broadcast_host = ds.zwift_udp_host
    broadcast_port = ds.zwift_udp_port

    username, password, save_login = resolve_credentials(args, cfg)
    if not username or not password:
        # resolve_credentials already logged the cause – clean exit.
        return EXIT_ERROR

    auth = ZwiftAuth(username, password, debug=args.debug)
    log.info("Bejelentkezés folyamatban / Logging in …")
    try:
        _retry_transient(auth.login)
    except requests.exceptions.HTTPError as exc:
        log.error(f"❌ Bejelentkezés sikertelen / Login failed: {exc}")
        if _is_transient(exc):
            auth.close()
            return EXIT_NETWORK
        if not save_login and password == read_password(username):
            log.error(
                "   A Hitelesítőadat-kezelőben tárolt jelszóval próbáltam "
                f"({target_name(username)}). Ha megváltozott a Zwift jelszavad, "
                "írd az újat a settings.json 'zwift_api' → password mezőjébe."
            )
        auth.close()
        return EXIT_ERROR
    except (requests.RequestException, ValueError) as exc:
        # RequestException also covers the ConnectionError/Timeout/
        # JSONDecodeError cases (e.g. a captive portal serving HTML with
        # 200); ValueError is the token-less auth response. A clean error
        # message instead of a traceback.
        log.error(f"❌ Bejelentkezési hiba / Login error: {exc}")
        auth.close()
        return EXIT_NETWORK if _is_transient(exc) else EXIT_ERROR
    if save_login:
        store_credentials(settings_path, cfg, username, password)

    client = ZwiftAPIClient(auth, debug=args.debug)
    try:
        log.info("Profil lekérése / Fetching profile …")
        profile: dict[str, Any] = _retry_transient(client.get_profile)
    except Exception as exc:  # noqa: BLE001
        log.error(f"❌ Profil lekérése sikertelen / Failed to fetch profile: {exc}")
        client.close()
        auth.close()
        return EXIT_NETWORK if _is_transient(exc) else EXIT_ERROR

    try:
        rider_id = int(profile["id"])
    except (KeyError, TypeError, ValueError):  # unexpected answer
        rider_id = 0
    if not rider_id:
        log.error("❌ Rider ID nem található a profilban / Rider ID not found in profile")
        client.close()
        auth.close()
        return EXIT_ERROR

    log.info(f"✅ Rider ID: {rider_id}")
    log.info(
        f"🔄 Lekérdezési intervallum / Poll interval: {poll_interval}s  |  "
        f"📡 UDP cél: {broadcast_host}:{broadcast_port}  |  Press Ctrl+C to stop."
    )

    store = ZwiftDataStore()
    broadcaster = UDPBroadcaster(host=str(broadcast_host), port=int(broadcast_port))
    stop_event = threading.Event()

    try:
        run_polling_loop(
            client,
            auth,
            store,
            broadcaster,
            stop_event,
            rider_id,
            poll_interval=poll_interval,
            debug=args.debug,
        )
    finally:
        stop_event.set()
        broadcaster.close()
        client.close()
        auth.close()

    return EXIT_ZWIFT_GONE


if __name__ == "__main__":
    sys.exit(main())
