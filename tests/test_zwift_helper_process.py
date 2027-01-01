"""A Zwift segédprocessz: jelszó a Hitelesítőadat-kezelőben, Job Object."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
import uuid

import pytest
import requests

from smart_fan_controller import credstore, exitcodes, procjob
from smart_fan_controller.zwift_api import __main__ as poller

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows API")


class TestCredentialFlow:
    """main() a bejelentkezésig – hamis tárolóval és hamis Zwift API-val."""

    @pytest.fixture(autouse=True)
    def _env(self, tmp_path, monkeypatch):
        self.path = tmp_path / "settings.json"
        self.store: dict[str, str] = {}
        self.store_works = True
        self.accepted = "good"
        self.login_error: BaseException | None = None
        self.profile: object = {}
        self.tried: list[tuple[str, str]] = []
        self.errors: list[str] = []
        test = self

        def write(username, password):
            if test.store_works:
                test.store[username] = password
            return test.store_works

        class Auth:
            def __init__(self, username, password, debug=False):
                test.tried.append((username, password))
                self.ok = password == test.accepted

            def login(self):
                if test.login_error is not None:
                    raise test.login_error
                if not self.ok:
                    resp = requests.Response()
                    resp.status_code = 401
                    raise requests.exceptions.HTTPError(response=resp)

            def close(self):
                pass

        class Client:
            def __init__(self, auth, debug=False):
                pass

            def get_profile(self):
                if isinstance(test.profile, Exception):
                    raise test.profile
                return test.profile  # nincs rider ID: main() itt kilép

            def close(self):
                pass

        monkeypatch.delenv("ZWIFT_USERNAME", raising=False)
        monkeypatch.delenv("ZWIFT_PASSWORD", raising=False)
        monkeypatch.setattr(poller, "read_password", lambda u: self.store.get(u, ""))
        monkeypatch.setattr(poller, "write_password", write)
        monkeypatch.setattr(poller, "ZwiftAuth", Auth)
        monkeypatch.setattr(poller, "ZwiftAPIClient", Client)
        monkeypatch.setattr(poller.log, "error", lambda msg, *a: self.errors.append(msg))
        # main() a közös loggereket is átállítaná
        monkeypatch.setattr(poller.logsetup, "forward_shared_loggers", lambda: None)
        # A teszt ne álljon meg a jelszóbekérésnél
        monkeypatch.setattr(sys, "stdin", None)

    def _run(self, username="u", password="", extra=(), code=exitcodes.EXIT_ERROR):
        self.path.write_text(json.dumps({
            "global_settings": {"logging": False},
            "power_zones": {"ftp": 321},
            "zwift_api": {"username": username, "password": password},
        }), encoding="utf-8")
        assert poller.main(["--settings", str(self.path), *extra]) == code
        data = json.loads(self.path.read_text(encoding="utf-8"))
        assert data["power_zones"]["ftp"] == 321
        return data["zwift_api"]["username"], data["zwift_api"]["password"]

    def test_password_moves_to_the_store_after_login(self):
        assert self._run(password="good") == ("u", "")
        assert self.store == {"u": "good"}

    def test_stored_password_is_used(self):
        self.store["u"] = "good"
        assert self._run() == ("u", "")
        assert self.tried == [("u", "good")]

    def test_new_password_in_settings_replaces_the_stored_one(self):
        self.store["u"] = "old"
        assert self._run(password="good") == ("u", "")
        assert self.store == {"u": "good"}

    def test_rejected_password_stays_in_settings(self):
        self.store["u"] = "old"
        assert self._run(password="typo") == ("u", "typo")
        assert self.store == {"u": "old"}

    def test_rejected_stored_password_tells_what_to_do(self):
        self.store["u"] = "old"
        self._run()
        assert any("SmartFanController/Zwift/u" in e for e in self.errors)

    def test_without_a_store_the_password_stays(self):
        self.store_works = False
        assert self._run(password="good") == ("u", "good")

    def test_environment_password_is_not_stored(self, monkeypatch):
        monkeypatch.setenv("ZWIFT_PASSWORD", "good")
        assert self._run(password="other") == ("u", "other")
        assert self.store == {}

    def test_cli_username_does_not_replace_the_configured_one(self):
        assert self._run(password="good", extra=["--username", "x"]) == ("u", "")
        assert self.store == {"x": "good"}

    @pytest.mark.parametrize("profile", [[], {"id": None}, {"id": "x"}])
    def test_unexpected_profile_exits_cleanly(self, profile):
        self.profile = profile
        self._run(password="good")
        assert any("Rider ID" in e for e in self.errors)

    @pytest.mark.parametrize("error", [
        requests.exceptions.ConnectionError("nincs internet"),
        requests.exceptions.ReadTimeout(),
        requests.exceptions.ChunkedEncodingError(),
    ])
    def test_network_error_asks_for_a_restart(self, monkeypatch, error):
        """A főprogram a kilépési kódból tudja, hogy érdemes újraindítania."""
        monkeypatch.setattr(poller, "STARTUP_ATTEMPTS", 1)
        self.login_error = error
        assert self._run(password="good", code=exitcodes.EXIT_NETWORK) == ("u", "good")
        assert self.store == {}   # sikertelen belépésnél nem mentünk jelszót

        self.login_error, self.profile = None, error
        self._run(password="good", code=exitcodes.EXIT_NETWORK)

    def test_server_error_asks_for_a_restart(self, monkeypatch):
        monkeypatch.setattr(poller, "STARTUP_ATTEMPTS", 1)
        resp = requests.Response()
        resp.status_code = 503
        self.login_error = requests.exceptions.HTTPError(response=resp)
        self.store["u"] = "good"
        self._run(code=exitcodes.EXIT_NETWORK)
        assert not any("Hitelesítőadat-kezelő" in e for e in self.errors)

    def test_ctrl_c_during_login_is_a_clean_stop(self):
        self.login_error = KeyboardInterrupt()
        self._run(password="good", code=exitcodes.EXIT_INTERRUPTED)

    def test_missing_password_exits_cleanly(self):
        self._run()
        assert self.tried == []


@windows_only
def test_credential_manager_round_trip():
    import ctypes

    user = f"Test-{uuid.uuid4()}"
    try:
        assert credstore.read_password(user) == ""
        assert credstore.write_password(user, "árvíztűrő 🔒 p")
        assert credstore.write_password(user, "új jelszó")
        assert credstore.read_password(user.upper()) == "új jelszó"
    finally:
        ctypes.windll.advapi32.CredDeleteW(
            ctypes.c_wchar_p(credstore.target_name(user)), 1, 0
        )
    assert credstore.read_password(user) == ""


def test_credential_store_is_inert_elsewhere(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert credstore.write_password("u", "p") is False
    assert credstore.read_password("u") == ""
    assert procjob.kill_with_parent(None) is False


@windows_only
@pytest.mark.parametrize("protect", [True, False])
def test_helper_dies_with_a_killed_main_program(tmp_path, protect):
    """Kilőtt főprogram: az alfolyamat is leáll (Job Object nélkül futna)."""
    beat = tmp_path / "beat"
    child = textwrap.dedent(f"""
        import time
        end = time.monotonic() + 15
        while time.monotonic() < end:
            with open({str(beat)!r}, "a") as f:
                f.write("x")
            time.sleep(0.05)
    """)
    parent = textwrap.dedent(f"""
        import subprocess, sys, time
        from smart_fan_controller.procjob import kill_with_parent
        p = subprocess.Popen([sys.executable, "-c", {child!r}],
                             stdin=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        if {protect}:
            assert kill_with_parent(p)
        time.sleep(30)
    """)

    def size():
        return beat.stat().st_size if beat.exists() else 0

    # A venv python.exe-je csak továbbindít, és maga is Job Objectet használ –
    # az eredeti értelmezővel a teszt a saját kódunkat méri
    exe = getattr(sys, "_base_executable", sys.executable)
    proc = subprocess.Popen([exe, "-c", parent], cwd=REPO)
    try:
        deadline = time.monotonic() + 20
        while not size() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert size()
        time.sleep(0.3)
    finally:
        proc.kill()  # TerminateProcess, mint a Feladatkezelő
        proc.wait()
    time.sleep(0.5)
    before = size()
    time.sleep(0.5)
    assert (size() == before) is protect
