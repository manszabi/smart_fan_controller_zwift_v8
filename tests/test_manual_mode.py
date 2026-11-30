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

                # 7) Auto módban a dropout ismét LEVEL:0-t küld
                assert await next_cmd(p, timeout=5) == 0

        asyncio.run(scenario())
