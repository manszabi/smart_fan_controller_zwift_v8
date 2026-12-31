"""Automated UI tests for the LCARS HUD (offscreen Qt).

Exercises the real :class:`HUDWindow` against the same ``FakeController``
the manual ``hud_test`` harness uses, on the offscreen Qt platform – no
display, sensors or Zwift required. Skipped entirely when PySide6 is not
installed (the conftest Qt stubs cannot run real widget code).
"""
from __future__ import annotations

import math
import os
import time

import pytest

from tests.conftest import REAL_PYSIDE6

if not REAL_PYSIDE6:
    pytest.skip("PySide6 nem elérhető – UI tesztek kihagyva",
                allow_module_level=True)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLayout, QWidget  # noqa: E402

from hud_test.run_hud_test import FakeController  # noqa: E402
from smart_fan_controller.config.schemas import DataSource, ZoneMode  # noqa: E402
from smart_fan_controller.ui import theme  # noqa: E402
from smart_fan_controller.ui.sound import (  # noqa: E402
    _QT_MULTIMEDIA_AVAILABLE, LCARSSoundManager,
)
from smart_fan_controller.ui.window import HUDWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def hud(app):
    ctrl = FakeController()
    win = HUDWindow(ctrl, app)
    win._timer.stop()  # a teszt kézzel hívja az _update()-et
    yield win, ctrl
    win.sound.cleanup()
    win.deleteLater()
    app.processEvents()


def _feed(ctrl, zone, power, hr, *, fresh=True):
    """Snapshot + friss (vagy elavult) forrás-időbélyegek beállítása."""
    ctrl.state.ui_snapshot.update(zone, power, hr)
    now = time.monotonic() if fresh else 0.0
    ctrl._zwift_udp.power_lastdata = now
    ctrl._zwift_udp.hr_lastdata = now


# ─────────────────────────── import kompatibilitás ───────────────────────────


def test_hud_import_paths_are_compatible():
    """A régi (ui.hud) és az új (ui.window / ui) útvonal ugyanazt adja."""
    from smart_fan_controller.ui import HUDWindow as from_pkg
    from smart_fan_controller.ui.hud import HUDWindow as from_hud

    assert from_hud is from_pkg is HUDWindow


# ─────────────────────────────── zóna kijelzés ───────────────────────────────


def test_zone_display_updates(hud):
    win, ctrl = hud
    _feed(ctrl, 2, 150.0, 120.0)
    win._update()

    assert win._lbl_zone.text() == "ZONE 2"
    assert win._lbl_zone._hud_color == theme.ZONE_COLORS[2]
    assert win._zone_bar._zone == 2
    assert win._lbl_power.text() == "150 W"
    assert win._lbl_hr.text() == "120 BPM"


def test_zone_none_shows_placeholders(hud):
    win, ctrl = hud
    ctrl.state.ui_snapshot.update(None, None, None)
    win._update()

    assert win._lbl_zone.text() == "– – –"
    assert win._lbl_power.text() == "– – –"
    assert win._zone_bar._zone is None


# ───────────────────────────── szenzor státusz sorok ─────────────────────────


def test_zwift_row_ok_when_data_fresh(hud):
    win, ctrl = hud
    _feed(ctrl, 1, 100.0, 100.0)
    win._update()

    assert win._lbl_zwift_udp.text() == "P:OK  HR:OK"
    assert win._lbl_zwift_udp._hud_color == theme.LCARS_CYAN


def test_zwift_row_fail_on_stale_hr(hud):
    win, ctrl = hud
    _feed(ctrl, 1, 100.0, 100.0)
    ctrl._zwift_udp.hr_lastdata = 0.0  # sosem jött HR adat
    win._update()

    assert win._lbl_zwift_udp.text() == "P:OK  HR:FAIL"
    # Hibaállapot: piros (a villogás miatt a világosított piros is érvényes)
    assert win._lbl_zwift_udp._hud_color in (
        theme.LCARS_RED, theme.lighten(theme.LCARS_RED),
    )


def test_sensor_rows_follow_source_selection(hud):
    win, ctrl = hud
    ds = ctrl.settings["datasource"]
    ds.power_source = DataSource.ANTPLUS
    ds.hr_source = DataSource.ZWIFTUDP
    now = time.monotonic()
    ctrl._antplus_handler.power_lastdata = now
    ctrl._zwift_udp.hr_lastdata = now
    win._update()

    # ANT+ csak powerre van kiválasztva, Zwift csak pulzusra
    assert win._lbl_ant.text() == "P:OK  HR:--"
    assert win._lbl_zwift_udp.text() == "P:--  HR:OK"
    # BLE nincs kiválasztva → placeholder
    assert win._lbl_ble_sens.text() == "– – –"


# ─────────────────────────────── BLE fan állapotok ───────────────────────────


@pytest.mark.parametrize("src", [DataSource.BLE, DataSource.ANTPLUS])
def test_sensor_dropout_and_return_are_audible(hud, monkeypatch, src):
    """A BLE-szenzor kiesését ugyanúgy hang jelzi, mint az ANT+-ét."""
    win, ctrl = hud
    ctrl.settings["datasource"].power_source = src
    ctrl.settings["datasource"].hr_source = None
    handler = (
        ctrl._ble_sensor_handler if src == DataSource.BLE else ctrl._antplus_handler
    )
    played: list[str] = []
    monkeypatch.setattr(win._sound, "play", played.append)
    for age in (0, 0, 60, 60, 0):
        handler.power_lastdata = time.monotonic() - age
        win._update()
    assert not win._update_error_seen
    assert played == ["sensor_dropout", "sensor_reconnect"]


def test_ble_fan_states(hud):
    win, ctrl = hud

    ctrl.ble_fan = None
    win._update()
    assert win._lbl_ble.text() == "DISABLED"
    assert win._lbl_ble._hud_color == theme.TEXT_DIM  # nem villog

    fan = FakeController().ble_fan
    ctrl.ble_fan = fan

    fan.is_connected = True
    win._update()
    assert win._lbl_ble.text() == "ONLINE"

    fan.is_connected = False
    win._update()
    assert win._lbl_ble.text() == "OFFLINE"

    fan.auth_failed = True
    win._update()
    assert win._lbl_ble.text() == "PIN FAIL"


# ──────────────────────────────── meterek, tile-ok ───────────────────────────


def test_power_meter_fraction_and_zone_color(hud):
    win, ctrl = hud
    pz = ctrl.settings["power_zones"]  # ftp=200, z1=60%, z2=89% (defaultok)
    _feed(ctrl, 1, 100.0, 100.0)
    win._update()

    # 100 W <= z1 küszöb (120 W) → Z1 szín; kitöltés = 100 / (ftp*1.25)
    assert win._power_meter._color == theme.ZONE_COLORS[1]
    assert win._power_meter._fraction == pytest.approx(100 / (pz.ftp * 1.25))

    _feed(ctrl, 3, 300.0, 100.0)
    win._update()
    assert win._power_meter._color == theme.ZONE_COLORS[3]
    assert win._power_meter._fraction == 1.0  # plafonon


def test_higher_wins_tile_follows_zone_mode(hud):
    win, ctrl = hud
    hz = ctrl.settings["heart_rate_zones"]

    hz.zone_mode = ZoneMode.HIGHER_WINS
    win._update()
    assert win._tile_higher_wins.property("hudState") in ("on", "flash")

    hz.zone_mode = ZoneMode.POWER_ONLY
    win._update()
    assert win._tile_higher_wins.property("hudState") == "off"


def test_tiles_follow_the_effective_zone_mode(hud):
    """HR letiltva → a vezérlő power_only, a csempéknek ezt kell mutatniuk.

    A HUD a nyers heart_rate_zones.zone_mode értéket olvasta, így a
    (default) higher_wins beállítás mellett HR nélküli gépen is villogott
    a HI WINS csempe, miközben a zóna kizárólag teljesítmény alapján dőlt
    el. A ZHR IMM csempe ugyanígy aktívnak látszott, holott HR nélkül a
    zero_hr_immediate soha nem léphet életbe.
    """
    win, ctrl = hud
    hz = ctrl.settings["heart_rate_zones"]
    hz.zone_mode = ZoneMode.HIGHER_WINS
    hz.zero_hr_immediate = True

    hz.enabled = False
    win._update()
    assert win._tile_higher_wins.property("hudState") == "off"
    assert win._tile_zero_hr_imm.property("hudState") == "off"

    hz.enabled = True
    win._update()
    assert win._tile_higher_wins.property("hudState") in ("on", "flash")
    assert win._tile_zero_hr_imm.property("hudState") in ("on", "flash")


def test_zero_power_tile_is_off_in_hr_only_mode(hud):
    """hr_only módban a 0W azonnali leállás nem érvényesül – ne is világítson."""
    win, ctrl = hud
    ctrl.settings["power_zones"].zero_power_immediate = True
    hz = ctrl.settings["heart_rate_zones"]
    hz.enabled = True

    hz.zone_mode = ZoneMode.HR_ONLY
    win._update()
    assert win._tile_zero_imm.property("hudState") == "off"

    hz.zone_mode = ZoneMode.POWER_ONLY
    win._update()
    assert win._tile_zero_imm.property("hudState") in ("on", "flash")


# ─────────────────────────── geometria visszaállítás ─────────────────────────


def _primary(app):
    screen = app.primaryScreen()
    return screen.name(), screen.availableGeometry()


def test_restore_clamps_offscreen_position(app):
    """Létező monitor, de kilógó mentett pozíció → teljesen behúzva."""
    pname, sg = _primary(app)
    ctrl = FakeController()
    ctrl.settings["hud"].window_geometry = {
        pname: {"x": sg.x() + sg.width() - 50, "y": sg.y() + sg.height() - 50,
                "w": 300, "h": 420},
    }
    win = HUDWindow(ctrl, app)
    win._timer.stop()
    win._restore_geometry()
    assert sg.contains(win.geometry())
    win.deleteLater()


def test_restore_missing_monitor_uses_primary_entry(app):
    """Hiányzó monitor + primary mentés → a primary bejegyzés érvényesül."""
    pname, sg = _primary(app)
    ctrl = FakeController()
    ctrl.settings["hud"].window_geometry = {
        pname: {"x": sg.x() + 40, "y": sg.y() + 50, "w": 600, "h": 700},
        "\\\\.\\LECSATOLT_MONITOR": {"x": 5000, "y": 300, "w": 400, "h": 500},
    }
    win = HUDWindow(ctrl, app)
    win._timer.stop()
    win._restore_geometry()
    g = win.geometry()
    assert (g.x(), g.y(), g.width(), g.height()) == (sg.x() + 40, sg.y() + 50, 600, 700)
    win.deleteLater()


def test_restore_clamps_size_up_to_readable_minimum(app):
    """A tartalom olvasható minimuma alá mentett méret felfelé kerekítődik.

    Régebbi verzió (vagy másik betűtípus) menthetett olyan kis ablakot,
    amiben a szövegek már ki lennének takarva – a visszaállítás ilyenkor
    a mért minimumra igazít."""
    pname, sg = _primary(app)
    ctrl = FakeController()
    ctrl.settings["hud"].window_geometry = {
        pname: {"x": sg.x() + 10, "y": sg.y() + 10, "w": 120, "h": 150},
    }
    win = HUDWindow(ctrl, app)
    win._timer.stop()
    win._restore_geometry()
    g = win.geometry()
    assert g.width() >= win.minimumWidth()
    assert g.height() >= win.minimumHeight()
    win.deleteLater()


def test_restore_missing_monitor_centers_with_saved_size(app):
    """Hiányzó monitor, primary mentés nélkül → mentett méret, középre."""
    pname, sg = _primary(app)
    ctrl = FakeController()
    ctrl.settings["hud"].window_geometry = {
        "\\\\.\\LECSATOLT_MONITOR": {"x": 5000, "y": 300, "w": 400, "h": 500},
    }
    win = HUDWindow(ctrl, app)
    win._timer.stop()
    win._restore_geometry()
    g = win.geometry()
    assert (g.width(), g.height()) == (400, 500)
    assert g.x() == sg.x() + (sg.width() - 400) // 2
    assert sg.contains(g)
    win.deleteLater()


# ───────────────────────────────── skálázás ──────────────────────────────────


def test_resize_applies_scale(hud, app):
    win, _ctrl = hud
    base_header_h = win._header.height()
    # Rejtett ablaknak a Qt nem kézbesít resize eventet → meg kell jeleníteni
    win.show()
    app.processEvents()
    # ceil: a lefelé kerekítő létra egy fél pixeltől is fokot lépne vissza
    win.resize(math.ceil(win._base_width * 1.5), math.ceil(win._base_height * 1.5))
    app.processEvents()
    assert win._scale == pytest.approx(1.5, abs=0.01)
    assert win._header.height() > base_header_h
    win.hide()


def test_scale_snaps_to_the_calibrated_ladder(hud):
    """A skála a kalibrált létrára kerekítődik – LEFELÉ.

    A létrafokokat a _calibrate_sizing méri be; a köztes méretekre lefelé
    kerekítve garantált, hogy a tartalom befér (a maradék pixel az alsó
    kitöltésbe megy, nem egy levágott sorba)."""
    win, _ctrl = hud
    step = win.SCALE_STEP
    assert win._quantize_scale(1.5) == pytest.approx(1.5, abs=1e-9)
    assert win._quantize_scale(1.5 + step * 0.9) == pytest.approx(1.5, abs=1e-9)
    # a létra alja/teteje: sosem lépünk ki a bemért tartományból
    assert win._quantize_scale(0.01) == pytest.approx(win._min_scale, abs=1e-9)
    assert win._quantize_scale(99.0) == pytest.approx(win.SCALE_MAX, abs=1e-9)


def test_minimum_size_is_the_measured_readable_minimum(hud):
    """Az ablak minimuma a bemért olvasható minimum, nem az abszolút padló."""
    win, _ctrl = hud
    assert win.minimumWidth() == max(
        win.MIN_W, round(win._base_width * win._min_scale))
    assert win.minimumHeight() == max(
        win.MIN_H, round(win._base_height * win._min_scale))
    # A kalibrált alapméret elbírja a tartalmat 1.0 skálán
    assert win._fits(1.0)


def test_no_label_is_clipped_at_any_size(hud, app):
    """Regresszió: átméretezéskor egyetlen felirat/érték sem takaródhat ki.

    A ZONE / POWER / HEART RATE / STARFLEET sorok korábban levágódtak,
    mert a minimum a pillanatnyi ablakméretre volt korlátozva, a rácsok
    állandó (nem skálázódó) paddingje pedig kiszorította a szöveget."""
    win, _ctrl = hud
    win.show()
    app.processEvents()
    # a lehető legszélesebb értékekkel: később sem takarhat ki semmit
    for name, text in HUDWindow.WIDEST_TEXTS.items():
        getattr(win, name).setText(text)

    mw, mh = win.minimumWidth(), win.minimumHeight()
    sizes = [(mw, mh), (mw, mh + 200), (mw + 200, mh), (mw + 40, mh + 15),
             (mw * 2, mh * 2), (mw + 7, mh + 300), (mw + 300, mh + 7)]
    widgets = win.findChildren(QWidget)
    for w, h in sizes:
        win.resize(w, h)
        app.processEvents()
        win.layout().activate()
        for wid in widgets:
            if not wid.isVisible() or not wid.sizeHint().isValid():
                continue
            hint, size = wid.sizeHint(), wid.size()
            label = getattr(wid, "text", lambda: type(wid).__name__)()
            assert size.width() >= hint.width(), f"{label!r} levágva @ {w}x{h}"
            assert size.height() >= hint.height(), f"{label!r} levágva @ {w}x{h}"
    win.hide()


def test_panel_layouts_do_not_pin_their_minimum(hud):
    """A belső panelek minimuma nem ragadhat be a legnagyobb skálán mértre.

    Qt alap SetDefaultConstraint-je a layout minimumát a widget explicit
    minimumSize-ába írja, amit utána már csak emelni lehet – emiatt a
    kicsinyített ablakban a sorok nem tudtak összébb menni, csak a
    szövegük szorult ki."""
    win, _ctrl = hud
    for lay, _margins, _spacing in win._scalable_layouts:
        assert lay.sizeConstraint() == QLayout.SizeConstraint.SetNoConstraint


def test_box_metrics_follow_the_scale(hud, app):
    """A padding/margó/osztóvonal is skálázódik, nem csak a betűméret."""
    win, _ctrl = hud
    win.show()
    app.processEvents()
    win.resize(round(win._base_width * 2), round(win._base_height * 2))
    app.processEvents()
    big_px = win._px(4)
    big_css = win._lbl_zone._hud_css          # padding a stíluslapban
    big_sep = win._scalable_heights[0][0].height()   # osztóvonal vastagsága
    big_row = win._lbl_power.parentWidget().layout().contentsMargins().top()

    win.resize(win.minimumWidth(), win.minimumHeight())
    app.processEvents()
    assert win._px(4) < big_px
    assert win._lbl_zone._hud_css != big_css
    assert win._scalable_heights[0][0].height() < big_sep
    assert win._lbl_power.parentWidget().layout().contentsMargins().top() < big_row
    win.hide()


# ──────────────────────────────── hangrendszer ───────────────────────────────


_needs_multimedia = pytest.mark.skipif(
    not _QT_MULTIMEDIA_AVAILABLE,
    reason="PySide6.QtMultimedia nem tölthető be (pl. hiányzó audio "
           "kliens könyvtár) – a hangeffektek amúgy is némák",
)


@_needs_multimedia
def test_sound_manager_loads_all_stock_sounds(app):
    mgr = LCARSSoundManager()
    try:
        assert set(mgr._effects) == set(LCARSSoundManager.SOUND_NAMES)
        # Az időtartam a WAV fejlécből jön – a shutdown hangnak ~0.83 s
        assert mgr.sound_duration_ms("hud_shutdown") == pytest.approx(830, abs=20)
        # Kikapcsolt hangnál a bezárás ne várjon a meg sem szólaló hangra
        mgr.set_enabled(False)
        assert mgr.sound_duration_ms("hud_shutdown") == 0
    finally:
        mgr.cleanup()


@_needs_multimedia
def test_sound_manager_tolerates_missing_files(app, tmp_path, monkeypatch, caplog):
    """Hiányzó hangfájl: nincs kivétel, a log a pontos útvonalat adja."""
    monkeypatch.setattr(
        LCARSSoundManager, "sounds_dir", staticmethod(lambda: str(tmp_path))
    )
    with caplog.at_level("WARNING", logger="zwift_fan_controller_new"):
        mgr = LCARSSoundManager()
    try:
        assert mgr._effects == {}
        mgr.play("zone_up")  # néma no-op, nem dobhat kivételt
        assert mgr.sound_duration_ms("hud_shutdown") == 0
        expected = os.path.join(str(tmp_path), "zone_up.wav")
        assert any(expected in rec.message for rec in caplog.records)
    finally:
        mgr.cleanup()


def test_opacity_change_updates_config_immediately(hud):
    win, ctrl = hud
    win._on_alpha_change(55)
    assert ctrl.settings["hud"].opacity == 55
    assert win._alpha_value.text() == "55%"


# ──────────────────── ZwiftApp.exe figyelés platformfüggése ────────────────────


def test_zwift_watch_disabled_where_the_process_list_is_unreadable(hud, monkeypatch):
    """Nem-Windows rendszeren a HUD NEM állítja le magát 5 perc után.

    A FanController.is_process_running() csak Windows-on tud választ adni,
    máshol mindig False – ezt szó szerint véve a türelmi idő lejárt, és a
    HUD (vele az egész alkalmazás) magától kilépett Linuxon/macOS-en.
    """
    win, ctrl = hud
    ctrl.settings["hud"].close_at_zwiftapp_exe = True

    started: list[object] = []

    class _RecordingThread:
        def __init__(self, *a, **kw):
            started.append(kw.get("name"))

        def start(self):
            pass

    # Rögzítő (nem dobó) dublőr: az _update() elnyelné a kivételt, így egy
    # assert-tel jelző szál-mock hamis zöldet adna
    monkeypatch.setattr(
        "smart_fan_controller.ui.window.threading.Thread", _RecordingThread)

    win._zwift_watch_supported = False
    # A türelmi idő már rég lejárt volna
    win._zwift_grace_start = time.monotonic() - 10_000
    for _ in range(win._ZWIFT_CHECK_INTERVAL * 2 + 2):
        win._update()          # nem indíthat ellenőrző szálat
    assert started == []
    assert not win._update_error_seen, "az _update hibára futott"


def test_zwift_watch_active_on_windows(hud, monkeypatch):
    """Windows-on a figyelés változatlanul elindítja az ellenőrző szálat."""
    win, ctrl = hud
    ctrl.settings["hud"].close_at_zwiftapp_exe = True
    win._zwift_watch_supported = True

    started: list[object] = []

    class _FakeThread:
        def __init__(self, *a, **kw):
            started.append(kw.get("name"))

        def start(self):
            pass

    monkeypatch.setattr(
        "smart_fan_controller.ui.window.threading.Thread", _FakeThread)
    for _ in range(win._ZWIFT_CHECK_INTERVAL):
        win._update()
    assert "ZwiftProcessCheck" in started


def test_grace_period_close_still_works_when_supported(hud, monkeypatch):
    """Windows-on a lejárt türelmi idő továbbra is bezárja a HUD-ot."""
    win, _ctrl = hud
    win._zwift_watch_supported = True
    win._zwift_seen = False
    win._zwift_grace_start = time.monotonic() - 10_000

    invoked: list[str] = []
    monkeypatch.setattr(
        "smart_fan_controller.ui.window.QMetaObject.invokeMethod",
        lambda obj, name, conn: invoked.append(name),
    )
    win._check_zwift_process()
    assert invoked == ["close"]


def test_zwift_watch_does_not_close_on_a_guess(hud, monkeypatch):
    """Csak a biztosan kilépett Zwift zárja be a programot.

    Az olvashatatlan folyamatlista ("nem tudom") edzés közben bezárta, a
    hosszabb Zwift-frissítés pedig az automatikus indítás alatt.
    """
    win, ctrl = hud
    win._zwift_watch_supported = True
    invoked: list[str] = []
    monkeypatch.setattr(
        "smart_fan_controller.ui.window.QMetaObject.invokeMethod",
        lambda obj, name, conn: invoked.append(name),
    )

    def check(running, launching=False):
        ctrl.is_process_running = lambda _name: running
        ctrl.zwift_launching = launching
        win._check_zwift_process()
        return list(invoked)

    win._zwift_grace_start = time.monotonic() - 10_000
    assert check(None) == []
    assert check(False, launching=True) == []
    assert check(False) == []          # a türelmi idő az indítás végétől számít
    assert check(True) == []
    assert check(None) == []
    assert check(False) == ["close"]   # valódi kilépés


# ─────────────────────────── hang: opcionális modul ───────────────────────────


def test_hud_survives_a_missing_qtmultimedia(monkeypatch, caplog):
    """QtMultimedia nélkül a hang néma, de a HUD nem esik szét.

    A ui csomag importálja a sound modult; a QtMultimedia ImportError-ja
    korábban az EGÉSZ HUD-ot megbuktatta, és az alkalmazás headless módba
    esett egy hiányzó hang-backend miatt.
    """
    import logging
    from smart_fan_controller.ui import sound as _sound

    monkeypatch.setattr(_sound, "_QT_MULTIMEDIA_AVAILABLE", False)
    monkeypatch.setattr(_sound, "_QT_MULTIMEDIA_ERROR", "libpulse.so.0 hiányzik",
                        raising=False)
    with caplog.at_level(logging.WARNING, logger="zwift_fan_controller_new"):
        mgr = LCARSSoundManager()
    assert mgr._effects == {}
    assert mgr.sound_duration_ms("hud_shutdown") == 0
    mgr.play("hud_startup")     # néma no-op, nem dobhat
    mgr.set_volume(0.4)
    mgr.cleanup()
    assert any("QtMultimedia" in r.getMessage() for r in caplog.records)


# ─────────────────────────── manuális mód menü ───────────────────────────

def _mode_actions(win):
    from PySide6.QtWidgets import QMenu
    menu = QMenu(win)
    win._add_fan_mode_actions(menu)
    acts = {a.text(): a for a in menu.actions() if a.text()}
    return menu, acts


class TestManualModeMenu:
    def test_auto_mode_disables_zone_buttons(self, hud):
        win, ctrl = hud
        _feed(ctrl, 2, 200.0, 140.0)
        _, acts = _mode_actions(win)
        assert acts["Auto"].isChecked() and not acts["Manual"].isChecked()
        for z in range(4):
            assert not acts[f"Zona{z}"].isEnabled()
            assert not acts[f"Zona{z}"].isChecked()

    def test_manual_mode_enables_exactly_one_zone(self, hud):
        win, ctrl = hud
        _feed(ctrl, 2, 200.0, 140.0)
        _, acts = _mode_actions(win)
        acts["Manual"].trigger()
        assert ctrl.manual_mode
        _, acts = _mode_actions(win)
        assert acts["Manual"].isChecked()
        assert [acts[f"Zona{z}"].isChecked() for z in range(4)] == [
            False, False, True, False]
        assert all(acts[f"Zona{z}"].isEnabled() for z in range(4))

        acts["Zona3"].trigger()
        assert ctrl.state.ui_snapshot.read()[0] == 3
        _, acts = _mode_actions(win)
        assert [acts[f"Zona{z}"].isChecked() for z in range(4)] == [
            False, False, False, True]

        acts["Auto"].trigger()
        assert not ctrl.manual_mode

    def test_manual_mode_still_shows_power_hr(self, hud):
        win, ctrl = hud
        ctrl.set_manual_mode(True)
        ctrl.set_manual_zone(1)
        _feed(ctrl, 1, 250.0, 150.0)
        win._update()
        assert win._lbl_power.text() == "250 W"
        assert win._lbl_hr.text() == "150 BPM"
        assert win._lbl_cool.text() == "MANUAL"

    def test_real_context_menu_layout(self, hud):
        win, ctrl = hud
        _feed(ctrl, 1, 120.0, 110.0)
        menu = win._build_menu()
        texts = [a.text() for a in menu.actions()]
        i = texts.index("Bezárás")
        # Bezárás | — | Auto Manual Zona0..3 | — | Opacity ...
        assert texts[i + 1] == ""                       # separator
        assert texts[i + 2:i + 8] == [
            "Auto", "Manual", "Zona0", "Zona1", "Zona2", "Zona3"]
        assert texts[i + 8] == ""                       # separator
        assert texts[i + 9].startswith("Opacity")
        acts = {a.text(): a for a in menu.actions()}
        assert all(acts[t].isCheckable() for t in
                   ("Auto", "Manual", "Zona0", "Zona1", "Zona2", "Zona3"))
        assert acts["Auto"].isChecked()
        assert not any(acts[f"Zona{z}"].isEnabled() for z in range(4))

    def test_real_menu_exclusive_zone_selection(self, hud):
        win, ctrl = hud
        _feed(ctrl, 0, 0.0, 90.0)
        acts = {a.text(): a for a in
                win._build_menu().actions()}
        acts["Manual"].trigger()
        for z in (2, 0, 3, 1):
            acts = {a.text(): a for a in
                    win._build_menu().actions()}
            acts[f"Zona{z}"].trigger()
            acts = {a.text(): a for a in
                    win._build_menu().actions()}
            checked = [k for k in range(4) if acts[f"Zona{k}"].isChecked()]
            assert checked == [z]
            win._update()
            assert win._lbl_zone.text() == theme.ZONE_NAMES[z]
            assert win._zone_bar._zone == z

    def test_hud_labels_switch_between_modes(self, hud):
        win, ctrl = hud
        _feed(ctrl, 2, 200.0, 140.0)
        win._update()
        assert win._lbl_cool.text() == "INACTIVE"
        ctrl.set_manual_mode(True)
        win._update()
        assert win._lbl_cool.text() == "MANUAL"
        assert win._lbl_cool._hud_color == theme.LCARS_MAGENTA
        assert win._lbl_zone.text() == theme.ZONE_NAMES[2]
        ctrl.set_manual_mode(False)
        win._update()
        assert win._lbl_cool.text() == "INACTIVE"

    def test_manual_label_fits_at_minimum_size(self, hud):
        """A MANUAL felirat a minimális ablakméretnél sem vágódik le."""
        win, ctrl = hud
        ctrl.set_manual_mode(True)
        _feed(ctrl, 3, 888.0, 188.0)
        win.resize(win.minimumSize())
        win.show()
        QApplication.processEvents()
        win._update()
        QApplication.processEvents()
        lbl = win._lbl_cool
        assert lbl.fontMetrics().horizontalAdvance("MANUAL") <= lbl.contentsRect().width()
        win.hide()

    @staticmethod
    def _text_brightness(menu, text):
        """A menüpont legvilágosabb pixelének fényereje a renderelt menüben."""
        from PySide6.QtCore import QPoint
        menu.popup(QPoint(0, 0))
        QApplication.processEvents()
        img = menu.grab().toImage()
        act = next(a for a in menu.actions() if a.text() == text)
        r = menu.actionGeometry(act)
        best = 0
        for x in range(r.left(), r.right()):
            for y in range(r.top(), r.bottom()):
                c = img.pixelColor(x, y)
                best = max(best, c.red() + c.green() + c.blue())
        menu.close()
        return best

    def test_disabled_zone_items_render_dimmed(self, hud):
        """Auto módban a Zona gombok láthatóan halványabbak (renderelve)."""
        win, ctrl = hud
        _feed(ctrl, 1, 120.0, 110.0)
        auto = self._text_brightness(win._build_menu(), "Zona0")
        ctrl.set_manual_mode(True)
        manual = self._text_brightness(win._build_menu(), "Zona0")
        assert auto < manual * 0.8, (auto, manual)


# ─────────────────────── hud_test szimulátor + manuális mód ───────────────────────

@pytest.fixture()
def harness(app):
    from hud_test.run_hud_test import HudTestPanel
    ctrl = FakeController()
    panel = HudTestPanel(ctrl)
    panel._timer.stop()
    win = HUDWindow(ctrl, app)
    win._timer.stop()
    yield win, ctrl, panel
    win.sound.cleanup()
    win.deleteLater()
    panel.deleteLater()
    app.processEvents()


def _age_harness(panel, ctrl, secs):
    """A szimulátor utolsó jel-időpontjait secs-szel a múltba tolja."""
    panel._held = {k: (v, t - secs) for k, (v, t) in panel._held.items()}
    for h in (ctrl._zwift_udp, ctrl._antplus_handler, ctrl._ble_sensor_handler):
        h.power_lastdata -= secs if h.power_lastdata else 0
        h.hr_lastdata -= secs if h.hr_lastdata else 0


def _menu_acts(win):
    return {a.text(): a for a in win._build_menu().actions() if a.text()}


class TestHudTestHarnessManualMode:
    def _manual_slider_mode(self, panel, watts):
        panel.chk_auto.setChecked(False)
        panel.sld_power.setValue(watts)
        panel._tick()

    def test_auto_simulation_drives_zone(self, harness):
        win, ctrl, panel = harness
        self._manual_slider_mode(panel, 250)
        win._update()
        assert ctrl.state.ui_snapshot.read()[0] == 3
        assert panel.lbl_mode.text() == "AUTO"
        assert panel.chk_cooldown.isEnabled()

    def test_manual_zone_survives_simulation_ticks(self, harness):
        win, ctrl, panel = harness
        self._manual_slider_mode(panel, 250)
        _menu_acts(win)["Manual"].trigger()
        _menu_acts(win)["Zona1"].trigger()
        for watts in (300, 50, 400):
            panel.sld_power.setValue(watts)
            panel._tick()
            win._update()
            z, p, _ = ctrl.state.ui_snapshot.read()
            assert z == 1 and p == watts      # zóna marad, kijelzés frissül
            assert win._lbl_power.text() == f"{watts} W"
        assert panel.lbl_mode.text() == "MANUAL – Zona1"
        assert win._lbl_cool.text() == "MANUAL"
        acts = _menu_acts(win)
        assert [acts[f"Zona{k}"].isChecked() for k in range(4)] == [
            False, True, False, False]

    def test_manual_auto_wave_does_not_override(self, harness):
        _win, ctrl, panel = harness
        panel._tick()
        ctrl.set_manual_mode(True)
        ctrl.set_manual_zone(2)
        panel._t0 -= 37.0                     # a hullám máshol jár
        for _ in range(5):
            panel._t0 -= 5.0
            panel._tick()
            assert ctrl.state.ui_snapshot.read()[0] == 2

    def test_manual_stops_cooldown_and_locks_checkbox(self, harness):
        win, ctrl, panel = harness
        panel.chk_cooldown.setChecked(True)   # 120 s cooldown indul
        panel._tick()
        win._update()
        assert ctrl.cooldown_ctrl.snapshot()[0]
        _menu_acts(win)["Manual"].trigger()
        panel._tick()
        win._update()
        assert not ctrl.cooldown_ctrl.snapshot()[0]
        assert not panel.chk_cooldown.isChecked()
        assert not panel.chk_cooldown.isEnabled()
        assert win._lbl_cool.text() == "MANUAL"
        _menu_acts(win)["Auto"].trigger()
        panel._tick()
        win._update()
        assert panel.chk_cooldown.isEnabled()
        assert win._lbl_cool.text() == "INACTIVE"   # nem éled újra

    def test_manual_signal_loss_keeps_zone(self, harness):
        win, ctrl, panel = harness
        self._manual_slider_mode(panel, 250)
        ctrl.set_manual_mode(True)
        ctrl.set_manual_zone(2)
        panel.chk_power_signal.setChecked(False)
        panel.chk_hr_signal.setChecked(False)
        panel._tick()
        win._update()
        assert ctrl.state.ui_snapshot.read()[0] == 2
        assert win._lbl_power.text() == "250 W"      # még a kiesési időn belül
        _age_harness(panel, ctrl, 20.0)               # > Zwift 15 s
        panel._tick()
        win._update()
        assert ctrl.state.ui_snapshot.read() == (2, None, None)
        assert win._lbl_power.text() == "– – –"
        assert win._lbl_hr.text() == "– – –"

    def test_back_to_auto_resumes_simulation(self, harness):
        win, ctrl, panel = harness
        self._manual_slider_mode(panel, 250)
        ctrl.set_manual_mode(True)
        ctrl.set_manual_zone(0)
        panel._tick()
        assert ctrl.state.ui_snapshot.read()[0] == 0
        _menu_acts(win)["Auto"].trigger()
        panel._tick()
        assert ctrl.state.ui_snapshot.read()[0] == 3
        assert panel.lbl_mode.text() == "AUTO"

    def test_manual_zone_change_counts_as_fan_tx(self, harness):
        _win, ctrl, panel = harness
        self._manual_slider_mode(panel, 250)
        ctrl.set_manual_mode(True)
        before = ctrl.ble_fan.last_sent_time
        time.sleep(0.01)
        ctrl.set_manual_zone(1)
        panel._tick()
        assert ctrl.ble_fan.last_sent_time > before


# ─────────── szenzorsor FAIL = forrásonkénti dropout timeout ───────────

def _row(win, src):
    return {
        DataSource.BLE: win._lbl_ble_sens,
        DataSource.ANTPLUS: win._lbl_ant,
        DataSource.ZWIFTUDP: win._lbl_zwift_udp,
    }[src]


def _handler(ctrl, src):
    return {
        DataSource.BLE: ctrl._ble_sensor_handler,
        DataSource.ANTPLUS: ctrl._antplus_handler,
        DataSource.ZWIFTUDP: ctrl._zwift_udp,
    }[src]


class TestSensorRowUsesDropoutTimeout:
    @pytest.mark.parametrize("src, default_timeout", [
        (DataSource.BLE, 5.0),
        (DataSource.ANTPLUS, 5.0),
        (DataSource.ZWIFTUDP, 15.0),
    ])
    def test_default_boundary_per_source(self, hud, src, default_timeout):
        win, ctrl = hud
        ds = ctrl.settings["datasource"]
        ds.power_source = ds.hr_source = src
        h = _handler(ctrl, src)
        for age, expected in ((default_timeout - 0.5, "P:OK  HR:OK"),
                              (default_timeout + 0.5, "P:FAIL  HR:FAIL")):
            now = time.monotonic()
            h.power_lastdata = h.hr_lastdata = now - age
            win._update()
            assert _row(win, src).text() == expected, (src, age)

    def test_follows_settings_value(self, hud):
        """A settings.json-ban átírt timeout érvényes (pl. Zwift 7 s)."""
        win, ctrl = hud
        ds = ctrl.settings["datasource"]
        ds.zwiftUDP_dropout_timeout = 7
        now = time.monotonic()
        ctrl._zwift_udp.power_lastdata = now - 6.5
        ctrl._zwift_udp.hr_lastdata = now - 7.5
        win._update()
        assert win._lbl_zwift_udp.text() == "P:OK  HR:FAIL"

    def test_mixed_sources_use_their_own_timeout(self, hud):
        """Power ANT+ (5 s), pulzus Zwift (15 s) – 8 s-os csendnél."""
        win, ctrl = hud
        ds = ctrl.settings["datasource"]
        ds.power_source = DataSource.ANTPLUS
        ds.hr_source = DataSource.ZWIFTUDP
        now = time.monotonic()
        ctrl._antplus_handler.power_lastdata = now - 8
        ctrl._zwift_udp.hr_lastdata = now - 8
        win._update()
        assert win._lbl_ant.text() == "P:FAIL  HR:--"
        assert win._lbl_zwift_udp.text() == "P:--  HR:OK"

    def test_hr_disabled_shows_not_selected_instead_of_fail(self, hud):
        """heart_rate_zones.enabled=false → nincs HR vétel → HR:-- (nem FAIL)."""
        win, ctrl = hud
        ctrl.settings["heart_rate_zones"].enabled = False
        now = time.monotonic()
        ctrl._zwift_udp.power_lastdata = now
        ctrl._zwift_udp.hr_lastdata = 0.0
        win._update()
        assert win._lbl_zwift_udp.text() == "P:OK  HR:--"
        assert win._lbl_zwift_udp._hud_color == theme.LCARS_CYAN

    @pytest.mark.parametrize("src", [
        DataSource.BLE, DataSource.ANTPLUS, DataSource.ZWIFTUDP])
    def test_value_and_fail_switch_together(self, hud, src):
        """Valódi dropout checkerrel: a „– – –” és a FAIL egy ütemben vált.

        A checker másodpercenként fut, ezért a határ előtt 1,5 s-mal még
        mindkettő él, utána 0,5 s-mal mindkettő elhalt.
        """
        import asyncio

        from smart_fan_controller.config.loader import _resolve_buffer_settings
        from smart_fan_controller.core import (
            CooldownController,
            HRAverager,
            PowerAverager,
        )
        from smart_fan_controller.processors import dropout_checker_task

        win, ctrl = hud
        s = ctrl.settings
        s["datasource"].power_source = s["datasource"].hr_source = src
        s["heart_rate_zones"].zone_mode = ZoneMode.HIGHER_WINS
        p_to = _resolve_buffer_settings(s, "power")["dropout_timeout"]
        h_to = _resolve_buffer_settings(s, "hr")["dropout_timeout"]
        h = _handler(ctrl, src)

        def run_checker():
            async def go():
                t = asyncio.create_task(dropout_checker_task(
                    ctrl.state, asyncio.Queue(maxsize=1), s,
                    PowerAverager(1, 1, 4), HRAverager(1, 1, 4),
                    p_to, h_to, ZoneMode.HIGHER_WINS, CooldownController(0)))
                await asyncio.sleep(1.1)
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
            asyncio.run(go())

        for age, alive in ((p_to - 1.5 - 1.1, True), (p_to + 0.5, False)):
            st = ctrl.state
            now = time.monotonic()
            st.current_zone = 0
            st.current_avg_power, st.current_avg_hr = 200.0, 150.0
            st.last_power_time = st.last_hr_time = now - age
            h.power_lastdata = h.hr_lastdata = now - age
            st.ui_snapshot.update(0, 200.0, 150.0)
            run_checker()
            win._update()
            row = _row(win, src).text()
            if alive:
                assert row == "P:OK  HR:OK"
                assert win._lbl_power.text() == "200 W"
            else:
                assert row == "P:FAIL  HR:FAIL"
                assert win._lbl_power.text() == "– – –"
                assert win._lbl_hr.text() == "– – –"


class TestHudTestHarnessDropoutTiming:
    """A szimulátorban is egyszerre vált a szám és a FAIL, mint élesben."""

    @pytest.mark.parametrize("src, timeout", [
        (DataSource.ANTPLUS, 5.0), (DataSource.ZWIFTUDP, 15.0)])
    def test_value_and_row_switch_together(self, harness, src, timeout):
        win, ctrl, panel = harness
        idx = next(i for i in range(panel.cmb_power_src.count())
                   if panel.cmb_power_src.itemData(i) == src)
        panel.cmb_power_src.setCurrentIndex(idx)
        panel.cmb_hr_src.setCurrentIndex(idx)
        panel.chk_auto.setChecked(False)
        panel.sld_power.setValue(250)
        panel._tick()
        panel.chk_power_signal.setChecked(False)
        panel.chk_hr_signal.setChecked(False)
        row = _row(win, src)

        _age_harness(panel, ctrl, timeout - 0.5)
        panel._tick()
        win._update()
        assert win._lbl_power.text() == "250 W"
        assert row.text() == "P:OK  HR:OK"

        _age_harness(panel, ctrl, 1.0)
        panel._tick()
        win._update()
        assert win._lbl_power.text() == "– – –"
        assert row.text() == "P:FAIL  HR:FAIL"

    def test_signal_back_shows_value_immediately(self, harness):
        win, ctrl, panel = harness
        panel.chk_auto.setChecked(False)
        panel.sld_power.setValue(250)
        panel._tick()
        panel.chk_power_signal.setChecked(False)
        _age_harness(panel, ctrl, 30.0)
        panel._tick()
        win._update()
        assert win._lbl_power.text() == "– – –"
        panel.chk_power_signal.setChecked(True)
        panel._tick()
        win._update()
        assert win._lbl_power.text() == "250 W"
        assert win._lbl_zwift_udp.text() == "P:OK  HR:OK"


class TestHudTestHarnessFanHold:
    def test_full_dropout_keeps_zone_then_releases(self, harness):
        from smart_fan_controller.processors.processors import (
            FAN_HOLD_ON_DROPOUT_S,
        )
        win, ctrl, panel = harness
        panel.chk_auto.setChecked(False)
        panel.sld_power.setValue(250)
        panel._tick()
        assert ctrl.state.ui_snapshot.read()[0] == 3
        panel.chk_power_signal.setChecked(False)
        panel.chk_hr_signal.setChecked(False)
        _age_harness(panel, ctrl, 20.0)              # > 15 s dropout
        panel._hold_since -= 20.0
        panel._tick()
        win._update()
        assert ctrl.state.ui_snapshot.read() == (3, None, None)
        assert win._lbl_zone.text() == theme.ZONE_NAMES[3]
        panel._hold_since -= FAN_HOLD_ON_DROPOUT_S
        panel._tick()
        assert ctrl.state.ui_snapshot.read()[0] == 0   # biztonsági leállás


# ─────────── Python 3.15 + PySide6: asyncio.to_thread (Zwift auto-launch) ───────────

@pytest.mark.parametrize("order", ["qt-first", "package-first"])
def test_to_thread_works_with_pyside6_loaded(order):
    """Python 3.15-ön a PySide6 betöltése után a lazy ThreadPoolExecutor
    nem oldódott fel → asyncio.to_thread() TypeError-ral elszállt (ezzel
    indul a Zwift auto-launch). Friss interpreterben, mindkét sorrendben."""
    import subprocess
    import sys
    from pathlib import Path

    imports = (
        "import PySide6.QtWidgets; import smart_fan_controller"
        if order == "qt-first" else
        "import smart_fan_controller; import PySide6.QtWidgets"
    )
    code = (
        f"{imports}\n"
        "import asyncio\n"
        "async def m():\n"
        "    return await asyncio.to_thread(lambda: 42)\n"
        "print(asyncio.run(m()))\n"
    )
    root = Path(__file__).resolve().parents[1]
    res = subprocess.run(
        [sys.executable, "-c", code], cwd=root, capture_output=True,
        text=True, timeout=120,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip().endswith("42")


# ─────────────── jobb klikk menü mérete követi a HUD skálát ───────────────

class TestContextMenuScale:
    @staticmethod
    def _menu_metrics(win):
        menu = win._build_menu()
        menu.ensurePolished()
        return menu.font().pointSize(), menu.sizeHint()

    def test_default_scale_keeps_original_10pt(self, hud):
        win, _ = hud
        win._set_scale(1.0)
        pt, _ = self._menu_metrics(win)
        assert pt == 10

    def test_bigger_hud_gives_bigger_menu(self, hud):
        win, _ = hud
        win._set_scale(1.0)
        pt1, size1 = self._menu_metrics(win)
        win._set_scale(2.0)
        pt2, size2 = self._menu_metrics(win)
        assert pt1 == 10
        assert pt2 == 20
        assert size2.width() > size1.width() * 1.5
        assert size2.height() > size1.height() * 1.5

    def test_shrunk_hud_never_below_10pt(self, hud):
        win, _ = hud
        win._set_scale(0.5)
        pt, _ = self._menu_metrics(win)
        assert pt == 10

    def test_resize_drives_menu_size(self, hud, app):
        """Valódi átméretezés (ahogy a felhasználó húzza) → nagyobb menü."""
        win, _ = hud
        win.show()
        app.processEvents()
        pt_small, _ = self._menu_metrics(win)
        win.resize(win.width() * 2, win.height() * 2)
        app.processEvents()
        pt_big, _ = self._menu_metrics(win)
        assert pt_big > pt_small
        win.hide()

    def test_volume_submenu_scales_too(self, hud):
        win, _ = hud
        win._set_scale(2.0)
        menu = win._build_menu()
        sub = next(a.menu() for a in menu.actions() if a.menu() is not None)
        sub.ensurePolished()
        assert sub.font().pointSize() == 20
