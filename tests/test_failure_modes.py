"""Hibahelyzetek: hibás / elgépelt beállítás, nem írható fájl, félbeszakadt mentés."""
from __future__ import annotations

import json
import logging
import os
import stat
import sys
import threading
import time

import pytest

from smart_fan_controller.config import load_settings
from smart_fan_controller.config import loader
from smart_fan_controller.config.loader import save_hud_settings_only
from smart_fan_controller.config.schemas import DEFAULT_SETTINGS, HudConfig
from smart_fan_controller.core import logging_setup
from smart_fan_controller.zwift_api import logsetup
from smart_fan_controller.zwift_api.api import ZwiftAuth

SHARED = ("user", "zwift_fan_controller_new")


@pytest.fixture
def warnings(monkeypatch):
    """A "user" logger üzenetei."""
    seen: list[str] = []
    monkeypatch.setattr(loader.user_logger, "warning", lambda m, *a: seen.append(m % a if a else m))
    return seen


@pytest.fixture
def restore_loggers():
    names = (*SHARED, "zwift_api_polling")
    state = {}
    for n in names:
        lg = logging.getLogger(n)
        state[n] = (lg.handlers[:], lg.level, lg.propagate)
        lg.handlers = []
    enabled = logging_setup._logging_enabled
    yield
    logging_setup._logging_enabled = enabled
    for n, (handlers, level, propagate) in state.items():
        lg = logging.getLogger(n)
        for h in lg.handlers:
            h.close()
        lg.handlers, lg.propagate = handlers, propagate
        lg.setLevel(level)


def _settings(tmp_path, text):
    p = tmp_path / "settings.json"
    p.write_text(text, encoding="utf-8")
    return p


def test_mistyped_key_is_reported(tmp_path, warnings):
    p = _settings(tmp_path, json.dumps({
        "power_zones": {"ftpp": 300, "_megjegyzes": "x"},
        "hud": {"close_at_zwiftapp.exe": True},
    }))
    load_settings(str(p))
    assert len(warnings) == 1
    assert "'ftpp'" in warnings[0] and "'ftp'?" in warnings[0]


def test_shipped_templates_have_no_unknown_keys(tmp_path, warnings):
    load_settings(str(tmp_path / "settings.json"))  # a sablonból jön létre
    assert warnings == []


@pytest.mark.parametrize("text", [
    '{"power_zones": {"ftp": ' + "9" * 5000 + "}}",  # int-korlát: ValueError
    "[" * 200_000,                                    # RecursionError
    "\0" * 100,
    "",
])
def test_unreadable_json_falls_back_with_backup(tmp_path, text):
    p = _settings(tmp_path, text)
    assert load_settings(str(p))["power_zones"] == DEFAULT_SETTINGS["power_zones"]
    assert (tmp_path / "settings.json.incorrect").exists()


def test_unencodable_text_does_not_crash_the_hud_save(tmp_path):
    raw = r'{"megjegyzes": "\ud800"}'
    p = _settings(tmp_path, raw)
    assert save_hud_settings_only(str(p), HudConfig(save_hud_settings=True)) is False
    assert p.read_text(encoding="utf-8") == raw
    assert sorted(os.listdir(tmp_path)) == ["settings.json", "settings.json.lock"]


def test_password_value_is_not_logged(tmp_path, warnings):
    load_settings(str(_settings(tmp_path, '{"zwift_api": {"password": 87654321}}')))
    assert len(warnings) == 1 and "87654321" not in warnings[0]


def test_interrupted_save_leftovers_are_removed(tmp_path):
    p = _settings(tmp_path, "{}")
    old, fresh, other = (
        tmp_path / n for n in
        ("settings.json.12.3.tmp", "settings.json.12.4.tmp", "settings.json.sajat.tmp")
    )
    for f in (old, fresh, other):
        f.write_text("titok", encoding="utf-8")
    for f in (old, other):
        os.utime(f, (time.time() - 120,) * 2)
    load_settings(str(p))
    assert not old.exists()
    assert fresh.exists() and other.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows fájlzárolás")
def test_read_waits_out_a_short_lock(tmp_path):
    """Másik folyamat épp cseréli a fájlt: ne alapértelmezéssel induljon."""
    import msvcrt

    p = _settings(tmp_path, '{"power_zones": {"ftp": 321}}')
    fd = os.open(p, os.O_RDWR)
    msvcrt.locking(fd, msvcrt.LK_NBLCK, 100)

    def unlock():
        os.lseek(fd, 0, 0)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 100)

    timer = threading.Timer(0.15, unlock)
    timer.start()
    try:
        assert load_settings(str(p))["power_zones"].ftp == 321
    finally:
        timer.join()
        os.close(fd)


@pytest.mark.skipif(sys.platform != "win32", reason="rootként minden írható")
@pytest.mark.parametrize("main_app", [True, False])
def test_unwritable_log_file_is_not_fatal(
    tmp_path, monkeypatch, capsys, restore_loggers, main_app
):
    name = "smart_fan_controller.log" if main_app else "zwift_api_polling.log"
    log_file = tmp_path / name
    log_file.write_text("", encoding="utf-8")
    log_file.chmod(stat.S_IREAD)
    try:
        if main_app:
            logging_setup.setup_logging(str(tmp_path))
            logging_setup.user_logger.info("tovább fut")
        else:
            monkeypatch.setattr(logsetup, "_base_dir", str(tmp_path))
            logsetup.setup_logging(None)
            logsetup.log.info("tovább fut")
    finally:
        log_file.chmod(stat.S_IWRITE)
    out = capsys.readouterr().out
    assert "naplófájl nem írható" in out and "tovább fut" in out


def test_shared_module_messages_reach_the_helper_log(
    tmp_path, monkeypatch, restore_loggers
):
    monkeypatch.setattr(logsetup, "_base_dir", str(tmp_path))
    logsetup.setup_early_logging()
    logsetup.forward_shared_loggers()
    logging.getLogger("user").warning("korai")
    logsetup.setup_logging(None)
    logsetup.flush_early_logging()
    logging.getLogger("zwift_fan_controller_new").warning("késői")
    text = (tmp_path / "zwift_api_polling.log").read_text(encoding="utf-8")
    assert "korai" in text and "késői" in text


@pytest.mark.parametrize("payload", [[], "x", None, {}])
def test_unexpected_auth_answer_is_a_clean_error(payload):
    with pytest.raises(ValueError):
        ZwiftAuth("u", "p")._store_tokens(payload)
