"""Manuális mód tesztek – Auto/Manual váltás és kézi zónaválasztás.

A HUD jobb-klikk menüjéből kapcsolható manuális módban a ventilátor a
kézzel kiválasztott zónán marad: nincs automatikus döntés, nincs cooldown,
a dropout nem nullázza a zónát – a power/HR kijelzés viszont él tovább.
"""
from __future__ import annotations

import asyncio
import threading
import time

from smart_fan_controller.config import ZoneMode
from smart_fan_controller.core import (
    ControllerState,
    CooldownController,
    HRAverager,
    PowerAverager,
)
from smart_fan_controller.processors import (
    dropout_checker_task,
    zone_controller_task,
)
from tests.test_pipeline import _pipeline_settings


def _controller(state: ControllerState):
    """Minimális FanController a manuális mód API-hoz (run() nélkül)."""
    from smart_fan_controller.controller import FanController

    ctrl = FanController.__new__(FanController)
    ctrl._state = state
    ctrl._cooldown_ctrl = CooldownController(60)
    ctrl._zone_cmd_queue = asyncio.Queue(maxsize=1)
    ctrl._zone_event = asyncio.Event()
    ctrl._running = True
    ctrl._loop = None
    return ctrl


async def _cancel(*tasks: asyncio.Task) -> None:
    for t in tasks:
        t.cancel()
    for t in tasks:
        try:
            await t
        except asyncio.CancelledError:
            pass


class TestManualModeApi:
    def test_entering_manual_keeps_current_zone(self):
        async def scenario():
            state = ControllerState()
            state.current_zone = 2
            ctrl = _controller(state)
            await ctrl._apply_manual(True, None)
            assert state.manual_mode and ctrl.manual_mode
            assert ctrl._zone_cmd_queue.get_nowait() == 2
            assert state.ui_snapshot.read()[0] == 2

        asyncio.run(scenario())

    def test_entering_manual_without_decision_selects_zone0(self):
        async def scenario():
            state = ControllerState()
            ctrl = _controller(state)
            await ctrl._apply_manual(True, None)
            assert ctrl._zone_cmd_queue.get_nowait() == 0
            assert state.current_zone == 0

        asyncio.run(scenario())

    def test_zone_selection_sends_immediately_and_resets_cooldown(self):
        async def scenario():
            state = ControllerState()
            state.current_zone = 3
            ctrl = _controller(state)
            await ctrl._apply_manual(True, None)
            ctrl._zone_cmd_queue.get_nowait()
            # Egy folyamatban lévő cooldown sem késleltetheti a kézi váltást
            ctrl._cooldown_ctrl.process(3, 1, False)
            await ctrl._apply_manual(True, 1)
            assert ctrl._zone_cmd_queue.get_nowait() == 1
            assert state.current_zone == 1
            assert ctrl._cooldown_ctrl.snapshot()[0] is False

        asyncio.run(scenario())

    def test_zone_request_ignored_in_auto_mode(self):
        async def scenario():
            state = ControllerState()
            ctrl = _controller(state)
            await ctrl._apply_manual(True, 2)  # nincs manuális mód
            assert ctrl._zone_cmd_queue.empty()
            assert state.current_zone is None

        asyncio.run(scenario())
        ctrl = _controller(ControllerState())
        assert ctrl.set_manual_zone(2) is False

    def test_set_manual_zone_rejects_invalid_zone(self):
        state = ControllerState()
        state.manual_mode = True
        ctrl = _controller(state)
        assert ctrl.set_manual_zone(4) is False
        assert ctrl.set_manual_zone(-1) is False

    def test_back_to_auto_triggers_recalculation(self):
        async def scenario():
            state = ControllerState()
            ctrl = _controller(state)
            await ctrl._apply_manual(True, None)
            ctrl._zone_cmd_queue.get_nowait()
            await ctrl._apply_manual(False, None)
            assert not state.manual_mode
            assert ctrl._zone_event.is_set()
            assert ctrl._zone_cmd_queue.empty()

        asyncio.run(scenario())

    def test_thread_safe_scheduling_from_another_thread(self):
        """A HUD (Qt főszál) más szálról hívja – a loop-on kell lefutnia."""
        async def scenario():
            state = ControllerState()
            ctrl = _controller(state)
            ctrl._loop = asyncio.get_running_loop()
            results: list[bool] = []
            th = threading.Thread(
                target=lambda: results.append(ctrl.set_manual_mode(True)))
            th.start()
            await asyncio.to_thread(th.join)
            zone = await asyncio.wait_for(ctrl._zone_cmd_queue.get(), timeout=2)
            assert results == [True] and zone == 0 and state.manual_mode

            th = threading.Thread(
                target=lambda: results.append(ctrl.set_manual_zone(3)))
            th.start()
            await asyncio.to_thread(th.join)
            zone = await asyncio.wait_for(ctrl._zone_cmd_queue.get(), timeout=2)
            assert zone == 3

        asyncio.run(scenario())

    def test_not_running_returns_false(self):
        ctrl = _controller(ControllerState())
        assert ctrl.set_manual_mode(True) is False


class TestProcessorsInManualMode:
    def test_zone_controller_does_not_override_manual_zone(self):
        async def scenario():
            state = ControllerState()
            state.manual_mode = True
            state.current_zone = 1
            queue: asyncio.Queue = asyncio.Queue(maxsize=1)
            event = asyncio.Event()
            task = asyncio.create_task(zone_controller_task(
                state, queue, CooldownController(0), _pipeline_settings(), event))
            try:
                async with state.lock:
                    state.current_power_zone = 3
                    state.current_avg_power = 250
                    state.last_power_time = time.monotonic()
                event.set()
                await asyncio.sleep(0.2)
                assert queue.empty()
                assert state.current_zone == 1
            finally:
                await _cancel(task)

        asyncio.run(scenario())

    def test_dropout_keeps_manual_zone_but_clears_display(self):
        async def scenario():
            state = ControllerState()
            state.manual_mode = True
            state.current_zone = 2
            state.current_avg_power = 180.0
            state.current_power_zone = 2
            state.last_power_time = time.monotonic() - 10
            state.ui_snapshot.update(2, 180.0, None)
            queue: asyncio.Queue = asyncio.Queue(maxsize=1)
            task = asyncio.create_task(dropout_checker_task(
                state, queue, _pipeline_settings(),
                PowerAverager(1, 1, 4), HRAverager(1, 1, 4),
                1.0, 1.0, ZoneMode.POWER_ONLY, CooldownController(0)))
            try:
                await asyncio.sleep(1.3)
                assert queue.empty()
                assert state.current_zone == 2
                assert state.ui_snapshot.read() == (2, None, None)
            finally:
                await _cancel(task)

        asyncio.run(scenario())


class TestManualModeEndToEnd:
    """Valódi power processor + zóna vezérlő + dropout checker láncon."""

    def test_full_cycle_auto_manual_auto(self):
        from tests.test_pipeline import _Pipeline

        async def next_cmd(p, timeout=3.0):
            return await asyncio.wait_for(p.zone_cmd.get(), timeout=timeout)

        async def feed(p, watts, n=6):
            for _ in range(n):
                await p.raw_power.put(watts)
                await asyncio.sleep(0.02)

        async def scenario():
            async with _Pipeline(_pipeline_settings()) as p:
                ctrl = _controller(p.state)
                ctrl._cooldown_ctrl = p.cooldown
                ctrl._zone_cmd_queue = p.zone_cmd
                ctrl._zone_event = p.zone_event
                ctrl._loop = asyncio.get_running_loop()

                # 1) Auto: 215 W → LEVEL:3
                await feed(p, 215.0, 1)
                assert await next_cmd(p) == 3

                # 2) Manual BE – az aktuális zóna (3) marad kijelölve
                assert ctrl.set_manual_mode(True)
                assert await next_cmd(p) == 3
                assert p.state.manual_mode

                # 3) Kézi Zona1 – azonnal kimegy, cooldown nélkül
                assert ctrl.set_manual_zone(1)
                assert await next_cmd(p) == 1

                # 4) Magas watt manuális módban: nincs automatikus váltás,
                #    de a kijelzés frissül
                await feed(p, 300.0)
                await asyncio.sleep(0.2)
                assert p.zone_cmd.empty()
                z, pw, _ = p.state.ui_snapshot.read()
                assert z == 1 and pw == 300

                # 5) Adatkiesés manuális módban: zóna marad, kijelzés törlődik
                await asyncio.sleep(2.2)
                assert p.zone_cmd.empty()
                assert p.state.ui_snapshot.read() == (1, None, None)

                # 6) Friss adat, majd vissza Auto-ra → azonnal az adat dönt
                await feed(p, 215.0, 1)
                await asyncio.sleep(0.1)
                assert ctrl.set_manual_mode(False)
                assert await next_cmd(p) == 3
                assert not p.state.manual_mode

                # 7) Auto módban a kiesés tartja a ventilátort (30 perc)
                await asyncio.sleep(2.2)
                assert p.zone_cmd.empty()
                assert p.state.ui_snapshot.read() == (3, None, None)

        asyncio.run(scenario())


class TestStaleDisplayIsUniform:
    """A kiesett forrás értéke módtól és zónától függetlenül törlődik.

    Korábban Auto módban két esetben a régi érték a HUD-on maradt: 0-s
    zónánál, és higher_wins módban, ha csak az egyik forrás esett ki.
    """

    @staticmethod
    async def _run_checker(state, mode, *, keep_hr_fresh=False, secs=1.3,
                           **kw):
        queue: asyncio.Queue = asyncio.Queue(maxsize=1)
        task = asyncio.create_task(dropout_checker_task(
            state, queue, _pipeline_settings(),
            PowerAverager(1, 1, 4), HRAverager(1, 1, 4),
            1.0, 1.0, mode, CooldownController(0), **kw))
        try:
            for _ in range(int(secs * 10)):
                if keep_hr_fresh:
                    state.last_hr_time = time.monotonic()
                await asyncio.sleep(0.1)
        finally:
            await _cancel(task)
        return None if queue.empty() else queue.get_nowait()

    @staticmethod
    def _state(zone, *, manual=False, p_age=10.0, h_age=10.0):
        s = ControllerState()
        s.manual_mode = manual
        s.current_zone = zone
        now = time.monotonic()
        s.current_avg_power, s.current_power_zone = 180.0, 2
        s.current_avg_hr, s.current_hr_zone = 140.0, 2
        s.last_power_time, s.last_hr_time = now - p_age, now - h_age
        s.ui_snapshot.update(zone, 180.0, 140.0)
        return s

    def test_auto_zone0_clears_display_without_command(self):
        async def scenario():
            s = self._state(0)
            sent = await self._run_checker(s, ZoneMode.HIGHER_WINS)
            assert sent is None                     # a ventilátor érintetlen
            assert s.ui_snapshot.read() == (0, None, None)

        asyncio.run(scenario())

    def test_auto_no_decision_yet_clears_display(self):
        async def scenario():
            s = self._state(None)
            sent = await self._run_checker(s, ZoneMode.POWER_ONLY)
            assert sent is None
            assert s.ui_snapshot.read() == (None, None, None)

        asyncio.run(scenario())

    def test_auto_partial_higher_wins_dropout_clears_only_that_source(self):
        async def scenario():
            s = self._state(2, h_age=0.0)
            sent = await self._run_checker(
                s, ZoneMode.HIGHER_WINS, keep_hr_fresh=True)
            assert sent is None                     # a zóna nem változik
            assert s.current_zone == 2
            assert s.ui_snapshot.read() == (2, None, 140.0)
            assert s.current_power_zone is None
            assert s.current_hr_zone == 2

        asyncio.run(scenario())

    def test_auto_full_dropout_holds_fan(self):
        """Futó ventilátornál teljes kiesés: a zóna marad, a kijelzés törlődik."""
        async def scenario():
            s = self._state(3)
            sent = await self._run_checker(s, ZoneMode.HIGHER_WINS)
            assert sent is None
            assert s.ui_snapshot.read() == (3, None, None)

        asyncio.run(scenario())

    def test_manual_and_auto_give_same_display(self):
        async def scenario():
            results = []
            for manual in (False, True):
                s = self._state(2, manual=manual, h_age=0.0)
                await self._run_checker(
                    s, ZoneMode.HIGHER_WINS, keep_hr_fresh=True)
                results.append(s.ui_snapshot.read())
            assert results[0] == results[1] == (2, None, 140.0)

        asyncio.run(scenario())

    def test_fresh_sources_are_never_cleared(self):
        async def scenario():
            s = self._state(0, p_age=0.0, h_age=0.0)
            await self._run_checker(s, ZoneMode.HIGHER_WINS, secs=0.5)
            assert s.ui_snapshot.read() == (0, 180.0, 140.0)

        asyncio.run(scenario())

    def test_pipeline_stop_pedaling_then_data_stops(self):
        """Valódi lánc: 0 W → zóna 0, majd elhal az adat → „– – –”."""
        from tests.test_pipeline import _Pipeline

        async def scenario():
            async with _Pipeline(_pipeline_settings()) as p:
                await p.raw_power.put(215.0)
                assert await asyncio.wait_for(p.zone_cmd.get(), 3) == 3
                for _ in range(6):
                    await p.raw_power.put(0.0)
                    await asyncio.sleep(0.02)
                assert await asyncio.wait_for(p.zone_cmd.get(), 3) == 0
                assert p.state.ui_snapshot.read() == (0, 0, None)
                await asyncio.sleep(2.2)            # nincs több adat
                assert p.zone_cmd.empty()           # nem megy ki új parancs
                assert p.state.ui_snapshot.read() == (0, None, None)
                # Visszatérő adat → újra látszik és vezérel
                await p.raw_power.put(215.0)
                assert await asyncio.wait_for(p.zone_cmd.get(), 3) == 3
                assert p.state.ui_snapshot.read()[1] == 215

        asyncio.run(scenario())


class TestFanHoldOnDropout:
    """Auto mód: kiesésnél a ventilátor marad, 30 perc csend után leáll."""

    _state = staticmethod(TestStaleDisplayIsUniform._state)
    _run_checker = staticmethod(TestStaleDisplayIsUniform._run_checker)

    def test_production_hold_is_30_minutes(self):
        import inspect

        from smart_fan_controller.processors.processors import (
            FAN_HOLD_ON_DROPOUT_S,
        )
        assert FAN_HOLD_ON_DROPOUT_S == 1800
        sig = inspect.signature(dropout_checker_task)
        assert sig.parameters["hold_timeout"].default == 1800

    def test_power_only_holds(self):
        async def scenario():
            s = self._state(2)
            assert await self._run_checker(s, ZoneMode.POWER_ONLY) is None
            assert s.current_zone == 2

        asyncio.run(scenario())

    def test_hr_only_holds(self):
        async def scenario():
            s = self._state(2)
            assert await self._run_checker(s, ZoneMode.HR_ONLY) is None
            assert s.current_zone == 2

        asyncio.run(scenario())

    def test_stops_after_hold_measured_from_last_data(self):
        """Az utolsó adat óta eltelt idő számít (10 s-os tartás).

        Bő ráhagyások (≥3 s), hogy lassú gépen se legyen időzítés-függő.
        """
        async def scenario():
            s = self._state(2, p_age=3.0, h_age=3.0)          # ~4,3 s < 10
            sent = await self._run_checker(
                s, ZoneMode.POWER_ONLY, secs=1.3, hold_timeout=10.0)
            assert sent is None and s.current_zone == 2
            s = self._state(2, p_age=12.0, h_age=12.0)        # > 10
            sent = await self._run_checker(
                s, ZoneMode.POWER_ONLY, secs=1.3, hold_timeout=10.0)
            assert sent == 0 and s.current_zone == 0
            assert s.ui_snapshot.read() == (0, None, None)

        asyncio.run(scenario())

    def test_higher_wins_uses_most_recent_source(self):
        """Mindkettő kiesett: a frissebb forrás óta számol (power 10 s, HR 3 s)."""
        async def scenario():
            s = self._state(2, p_age=30.0, h_age=3.0)          # HR frissebb
            sent = await self._run_checker(
                s, ZoneMode.HIGHER_WINS, hold_timeout=10.0)
            assert sent is None and s.current_zone == 2
            s = self._state(2, p_age=30.0, h_age=13.0)
            sent = await self._run_checker(
                s, ZoneMode.HIGHER_WINS, hold_timeout=10.0)
            assert sent == 0

        asyncio.run(scenario())

    def test_no_data_ever_stops_immediately(self):
        """Pl. Manual → Auto adat nélkül: nincs mire tartani → LEVEL:0."""
        async def scenario():
            s = ControllerState()
            s.current_zone = 3
            assert await self._run_checker(s, ZoneMode.POWER_ONLY) == 0

        asyncio.run(scenario())

    def test_hold_message_logged_once(self, caplog):
        import logging

        async def scenario():
            s = self._state(2)
            await self._run_checker(s, ZoneMode.POWER_ONLY, secs=3.2)

        with caplog.at_level(logging.INFO, logger="user"):
            asyncio.run(scenario())
        held = [r for r in caplog.records if "ventilátor marad" in r.getMessage()]
        assert len(held) == 1
        assert "LEVEL:2" in held[0].getMessage()
        assert "30 percig" in held[0].getMessage()

    def test_higher_wins_one_source_returns_and_decides(self):
        """Mindkettő kiesett, tartás 3-on; visszajön a pulzus (Z1) → az vezérel."""
        async def scenario():
            s = self._state(3, p_age=10.0, h_age=10.0)
            settings = _pipeline_settings()
            from smart_fan_controller.config.schemas import HeartRateZonesConfig
            settings["heart_rate_zones"] = HeartRateZonesConfig(
                enabled=True, zone_mode=ZoneMode.HIGHER_WINS)
            q: asyncio.Queue = asyncio.Queue(maxsize=1)
            ev = asyncio.Event()
            cd = CooldownController(0)
            tasks = [
                asyncio.create_task(dropout_checker_task(
                    s, q, settings, PowerAverager(1, 1, 4), HRAverager(1, 1, 4),
                    1.0, 1.0, ZoneMode.HIGHER_WINS, cd)),
                asyncio.create_task(zone_controller_task(s, q, cd, settings, ev)),
            ]
            try:
                await asyncio.sleep(1.3)
                assert q.empty() and s.current_zone == 3       # tartás
                async with s.lock:
                    s.current_hr_zone, s.current_avg_hr = 1, 120.0
                    s.last_hr_time = time.monotonic()
                ev.set()
                assert await asyncio.wait_for(q.get(), 2) == 1
                assert s.current_zone == 1
            finally:
                await _cancel(*tasks)

        asyncio.run(scenario())


class TestCooldownDuringHold:
    def test_running_cooldown_is_cleared_when_hold_starts(self):
        """Kiesés futó cooldown közben: a HUD ne ragadjon „0s”-on, a zóna marad."""
        async def scenario():
            s = TestStaleDisplayIsUniform._state(3)
            cd = CooldownController(2)
            cd.process(3, 2, False)                     # 3 → 2 cooldown fut
            assert cd.snapshot()[0]
            q: asyncio.Queue = asyncio.Queue(maxsize=1)
            t = asyncio.create_task(dropout_checker_task(
                s, q, _pipeline_settings(), PowerAverager(1, 1, 4),
                HRAverager(1, 1, 4), 1.0, 1.0, ZoneMode.POWER_ONLY, cd))
            try:
                await asyncio.sleep(1.3)
            finally:
                await _cancel(t)
            assert q.empty() and s.current_zone == 3
            assert cd.snapshot() == (False, 0.0)

        asyncio.run(scenario())

    def test_returning_lower_zone_starts_fresh_cooldown(self):
        """Visszatérő alacsonyabb zóna a tartott fokozatról új cooldownt indít."""
        async def scenario():
            s = TestStaleDisplayIsUniform._state(3)
            cd = CooldownController(60)
            q: asyncio.Queue = asyncio.Queue(maxsize=1)
            ev = asyncio.Event()
            settings = _pipeline_settings()
            tasks = [
                asyncio.create_task(dropout_checker_task(
                    s, q, settings, PowerAverager(1, 1, 4), HRAverager(1, 1, 4),
                    1.0, 1.0, ZoneMode.POWER_ONLY, cd)),
                asyncio.create_task(zone_controller_task(s, q, cd, settings, ev)),
            ]
            try:
                await asyncio.sleep(1.3)                # tartás 3-on
                async with s.lock:
                    s.current_power_zone, s.current_avg_power = 2, 150.0
                    s.last_power_time = time.monotonic()
                ev.set()
                await asyncio.sleep(0.2)
                assert q.empty() and s.current_zone == 3
                active, remaining = cd.snapshot()
                assert active and remaining > 50
            finally:
                await _cancel(*tasks)

        asyncio.run(scenario())
