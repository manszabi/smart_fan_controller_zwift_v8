"""Async processors – zone calculation, cooldown, dropout detection.

Data flow between the modules:
- raw_power_queue, raw_hr_queue: incoming data
- power_processor_task, hr_processor_task: processing and zone calculation
- zone_event: signals the arrival of new data
- zone_controller_task: zone combination, cooldown, BLE sending
- dropout_checker_task: data source dropout detection
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable, Coroutine
from typing import Any

from smart_fan_controller.config import ZoneMode, get_effective_zone_mode
from smart_fan_controller.config.loader import _resolve_buffer_settings
from smart_fan_controller.core import (
    CooldownController,
    ConsolePrinter,
    ControllerState,
    HRAverager,
    PowerAverager,
    apply_zone_mode,
    is_valid_hr,
    is_valid_power,
    zone_for_hr,
    zone_for_power,
)
from smart_fan_controller.handlers import send_zone

logger = logging.getLogger("zwift_fan_controller_new")
user_logger = logging.getLogger("user")


async def power_processor_task(
    raw_power_queue: asyncio.Queue[float],
    state: ControllerState,
    zone_event: asyncio.Event,
    power_averager: PowerAverager,
    printer: ConsolePrinter,
    settings: dict[str, Any],
    power_zones: dict[int, tuple[int, int]],
) -> None:
    """Process power data – validation, averaging, state updates.

    Reads raw_power_queue, validates the incoming watt values, computes
    a rolling average, determines the zone, updates the shared state,
    then signals via zone_event that a zone recalculation is needed.

    Args:
        raw_power_queue: asyncio.Queue of raw power data.
        state: The shared controller state.
        zone_event: asyncio.Event – set when a new average is available.
        power_averager: PowerAverager instance.
        printer: ConsolePrinter for console output.
        settings: Dict of loaded settings.
        power_zones: Precomputed power zone boundaries.
    """
    min_watt = settings["power_zones"].min_watt
    max_watt = settings["power_zones"].max_watt
    zone_mode = get_effective_zone_mode(settings)
    dropout_timeout = _resolve_buffer_settings(settings, "power")["dropout_timeout"]
    last_sample_at: float | None = None

    logger.info("Power processor korrutin elindítva")

    while True:
        power = await raw_power_queue.get()

        if not is_valid_power(power, min_watt, max_watt):
            printer.emit("invalid_power", "⚠ FIGYELMEZTETÉS: Érvénytelen power adat!")
            continue

        power = int(power)
        now = time.monotonic()

        # The averager keeps ``effective_minimum`` samples even past the
        # time window (so a slower-than-expected source still yields an
        # average). After a real gap those leftovers are ancient, and the
        # first average back would blend minutes-old watts into the fan
        # decision. The dropout checker only clears while a non-zero zone
        # is active, so the standing-still case has to be handled here.
        if last_sample_at is not None and (now - last_sample_at) >= dropout_timeout:
            power_averager.clear()
            logger.info(
                "Power buffer ürítve: %.1fs szünet (dropout timeout: %ss)",
                now - last_sample_at, dropout_timeout,
            )
        last_sample_at = now

        if zone_mode != ZoneMode.HIGHER_WINS:
            printer.emit("power_raw", f"⚡ Teljesítmény: {power} watt")

        avg_power = power_averager.add_sample(power)
        if avg_power is None:
            # Fix #39: refresh the timestamp during buffer fill-up too, so
            # the dropout checker does not report a false dropout
            async with state.lock:
                state.last_power_time = now
            continue

        avg_power = round(avg_power)
        new_power_zone = zone_for_power(avg_power, power_zones)

        if zone_mode == ZoneMode.HIGHER_WINS:
            printer.emit(
                "power_avg_hw",
                f"⚡ Átlag teljesítmény: {avg_power} watt | Power zóna: {new_power_zone} | Higher Wins!",
            )
        else:
            printer.emit(
                "power_avg",
                f"⚡ Átlag teljesítmény: {avg_power} watt | Power zóna: {new_power_zone}",
            )

        async with state.lock:
            state.last_power_time = now
            state.current_power_zone = new_power_zone
            state.current_avg_power = avg_power
            # Fix #1: update the UI snapshot under the lock – consistent view
            state.ui_snapshot.update(
                state.current_zone,
                float(avg_power),
                state.current_avg_hr,
            )

        zone_event.set()  # The zone controller needs a recalculation


async def hr_processor_task(
    raw_hr_queue: asyncio.Queue[float],
    state: ControllerState,
    zone_event: asyncio.Event,
    hr_averager: HRAverager,
    printer: ConsolePrinter,
    settings: dict[str, Any],
    hr_zones: dict[str, int],
) -> None:
    """Process HR data – validation, averaging, state updates.

    Reads raw_hr_queue, validates the bpm values, computes a rolling
    average, determines the HR zone, updates the shared state, then
    signals via zone_event that a zone recalculation is needed.

    Updates state.last_hr_time, which the dropout checker takes into
    account in the hr_only and higher_wins modes.

    Args:
        raw_hr_queue: asyncio.Queue of raw HR data.
        state: The shared controller state.
        zone_event: asyncio.Event – set when a new average is available.
        hr_averager: HRAverager instance.
        printer: ConsolePrinter for console output.
        settings: Dict of loaded settings.
        hr_zones: Precomputed HR zone boundaries.
    """
    hrz = settings["heart_rate_zones"]
    zone_mode = get_effective_zone_mode(settings)
    valid_min_hr: int = hrz.valid_min_hr
    valid_max_hr: int = hrz.valid_max_hr
    hr_enabled: bool = hrz.enabled
    dropout_timeout = _resolve_buffer_settings(settings, "hr")["dropout_timeout"]
    last_sample_at: float | None = None
    logger.info("HR processor korrutin elindítva")

    while True:
        hr = await raw_hr_queue.get()

        # Validate FIRST, convert after – consistent with the power branch.
        # The other way round int() truncated first, so e.g. 220.9 bpm
        # slipped through as 220 while a power of 1000.9 W was rejected.
        if not is_valid_hr(hr, valid_min_hr, valid_max_hr):
            printer.emit("invalid_hr", "⚠ FIGYELMEZTETÉS: Érvénytelen HR adat!")
            continue
        hr = int(hr)

        # A single now at the top of the loop – consistent timestamp per iteration
        now = time.monotonic()

        if not hr_enabled:
            printer.emit("hr_disabled", f"❤ Szívfrekvencia: {hr} bpm")
            async with state.lock:
                state.last_hr_time = now
            continue

        # Drop the leftovers of an earlier session before averaging – see
        # the same guard in power_processor_task for the reasoning.
        if last_sample_at is not None and (now - last_sample_at) >= dropout_timeout:
            hr_averager.clear()
            logger.info(
                "HR buffer ürítve: %.1fs szünet (dropout timeout: %ss)",
                now - last_sample_at, dropout_timeout,
            )
        last_sample_at = now

        if zone_mode in (ZoneMode.HR_ONLY, ZoneMode.POWER_ONLY):
            printer.emit("hr_raw", f"❤ HR: {hr} bpm")

        avg_hr = hr_averager.add_sample(hr)

        if avg_hr is None:
            # Refresh the timestamp during buffer fill-up too (for the dropout checker)
            async with state.lock:
                state.last_hr_time = now
            continue

        avg_hr = round(avg_hr)
        new_hr_zone = zone_for_hr(avg_hr, hr_zones)

        if zone_mode == ZoneMode.HR_ONLY:
            printer.emit(
                "hr_avg",
                f"❤ Átlag HR: {avg_hr} bpm | HR zóna: {new_hr_zone}",
            )
        elif zone_mode == ZoneMode.HIGHER_WINS:
            printer.emit(
                "hr_avg_hw",
                f"❤ Átlag HR: {avg_hr} bpm | HR zóna: {new_hr_zone} | Higher Wins!",
            )

        async with state.lock:
            state.last_hr_time = now
            state.current_hr_zone = new_hr_zone
            state.current_avg_hr = float(avg_hr)
            # Fix #1: update the UI snapshot under the lock – consistent view
            state.ui_snapshot.update(
                state.current_zone,
                state.current_avg_power,
                float(avg_hr),
            )

        zone_event.set()  # The zone controller needs a recalculation


async def zone_controller_task(
    state: ControllerState,
    zone_queue: asyncio.Queue[int],
    cooldown_ctrl: CooldownController,
    settings: dict[str, Any],
    zone_event: asyncio.Event,
) -> None:
    """Zone controller – combines the power and HR zones, applies the cooldown.

    Idle while ``state.manual_mode`` is set (the HUD drives the zone).

    Waits for the zone_event signal (set by the power and HR processors),
    then based on the freshest state:
    1. Determines the final zone (apply_zone_mode / higher_wins)
    2. Applies the cooldown logic (CooldownController)
    3. Sends the zone command to the BLE fan queue when needed

    Note for higher_wins mode: when hr_zone is None (the averager has not
    collected enough samples yet) but hr_fresh is True, apply_zone_mode
    uses only power_zone – this is intentional.

    Args:
        state: The shared controller state.
        zone_queue: asyncio.Queue of the BLE fan output.
        cooldown_ctrl: CooldownController instance.
        settings: Dict of loaded settings.
        zone_event: asyncio.Event – signals that new data arrived.
    """
    zone_mode = get_effective_zone_mode(settings)
    # The immediate-stop flags only apply to the metric that actually
    # decides the zone in the active mode. Ungated, a zero reading from the
    # IGNORED source could still cancel the cooldown: in power_only mode an
    # HR strap reading below resting (or simply taken off) fired
    # zero_hr_immediate and stopped the fan at once, even though the user
    # left zero_power_immediate off precisely to get the cooldown – and
    # symmetrically in hr_only mode with a coasting 0 W. In higher_wins both
    # metrics decide, so both flags stay in effect.
    zero_power_immediate = settings["power_zones"].zero_power_immediate and (
        zone_mode in (ZoneMode.POWER_ONLY, ZoneMode.HIGHER_WINS)
    )
    zero_hr_immediate = settings["heart_rate_zones"].zero_hr_immediate and (
        zone_mode in (ZoneMode.HR_ONLY, ZoneMode.HIGHER_WINS)
    )
    power_buf = _resolve_buffer_settings(settings, "power")
    hr_buf = _resolve_buffer_settings(settings, "hr")
    power_dropout_timeout = power_buf["dropout_timeout"]
    hr_dropout_timeout = hr_buf["dropout_timeout"]

    logger.info("Zóna vezérlő korrutin elindítva")

    while True:
        await zone_event.wait()
        zone_event.clear()

        # Read, decide and write back under ONE lock hold. Everything
        # between the read and the write is synchronous (cooldown_ctrl
        # uses a plain threading.Lock), so nothing is blocked by holding
        # it – but releasing it in between opened a window in which the
        # dropout checker could drop the zone to 0 and have this task
        # immediately write the pre-dropout zone back over it, leaving the
        # fan running on stale data. Only send_zone() stays outside.
        async with state.lock:
            # Manual mode: the zone is chosen by hand in the HUD – no
            # automatic decision and no cooldown. Leaving manual mode sets
            # zone_event again, so the automatic control resumes at once.
            if state.manual_mode:
                continue
            power_zone = state.current_power_zone
            hr_zone = state.current_hr_zone
            current_zone = state.current_zone
            now = time.monotonic()
            last_power = state.last_power_time
            last_hr = state.last_hr_time

            # Freshness check (to account for dropouts)
            # Fix #3: last_power_time is Optional now – None = no data yet
            power_fresh = (
                last_power is not None
                and (now - last_power) < power_dropout_timeout
            )
            hr_fresh = last_hr is not None and (now - last_hr) < hr_dropout_timeout

            # Zone combination based on zone_mode
            if zone_mode == ZoneMode.POWER_ONLY:
                final_zone = power_zone if power_fresh else None
            elif zone_mode == ZoneMode.HR_ONLY:
                final_zone = hr_zone if hr_fresh else None
            else:  # higher_wins
                p = power_zone if power_fresh else None
                h = hr_zone if hr_fresh else None
                final_zone = apply_zone_mode(p, h, zone_mode)

            if final_zone is None:
                continue  # Not enough fresh data for a decision

            # Immediate stop flag (zero_power_immediate / zero_hr_immediate)
            use_zero_immediate = (
                (zero_power_immediate and power_zone == 0 and power_fresh)
                or (zero_hr_immediate and hr_zone == 0 and hr_fresh)
            )

            # Apply the cooldown logic
            zone_to_send = cooldown_ctrl.process(
                current_zone, final_zone, use_zero_immediate
            )

            if zone_to_send is not None:
                state.current_zone = zone_to_send
                # Fix #1: update the UI snapshot under the lock – consistent view
                state.ui_snapshot.update(
                    zone_to_send,
                    state.current_avg_power,
                    state.current_avg_hr,
                )

        if zone_to_send is not None:
            await send_zone(zone_to_send, zone_queue)
            user_logger.info(f"→ Zóna sorba állítva: LEVEL:{zone_to_send}")


def _clear_stale_display(
    state: ControllerState,
    now: float,
    power_dropout_timeout: float,
    hr_dropout_timeout: float,
    poweraverager: PowerAverager,
    hraverager: HRAverager,
) -> None:
    """Clear the displayed averages of every dropped source, keep the zone.

    Runs on every dropout check in both Auto and Manual mode, per source:
    a source silent for its dropout timeout loses its average (and its
    zone) so the HUD shows "– – –" instead of a frozen last value. The fan
    decision is unaffected: the zone controller only uses a fresh source's
    zone, and the power/HR processors drop the averager contents after such
    a gap anyway. Must be called with ``state.lock`` held.
    """
    changed = False
    if state.current_avg_power is not None and (
        state.last_power_time is None
        or (now - state.last_power_time) >= power_dropout_timeout
    ):
        poweraverager.clear()
        state.current_avg_power = None
        state.current_power_zone = None
        changed = True
    if state.current_avg_hr is not None and (
        state.last_hr_time is None
        or (now - state.last_hr_time) >= hr_dropout_timeout
    ):
        hraverager.clear()
        state.current_avg_hr = None
        state.current_hr_zone = None
        changed = True
    if changed:
        state.ui_snapshot.update(
            state.current_zone, state.current_avg_power, state.current_avg_hr,
        )


# A task that ran this long without an error starts its retries from zero
TASK_HEALTHY_S: float = 300.0

# Fan hold on a full data dropout (Auto mode): the fan stays on its last
# level for this long after the last data, then stops (LEVEL:0) as a safety
# net. Closing the program / exiting Zwift stops it earlier, as before.
FAN_HOLD_ON_DROPOUT_S: float = 30 * 60


async def dropout_checker_task(
    state: ControllerState,
    zonequeue: asyncio.Queue[int],
    settings: dict[str, Any],
    poweraverager: PowerAverager,
    hraverager: HRAverager,
    power_dropout_timeout: float,
    hr_dropout_timeout: float,
    zone_mode: ZoneMode,
    cooldown_ctrl: CooldownController,
    hold_timeout: float = FAN_HOLD_ON_DROPOUT_S,
) -> None:
    """Detect data source dropouts, clear the display, stop the fan late.

    The displayed averages of a dropped source are cleared in every mode
    and at every zone (see _clear_stale_display).

    The fan (Auto mode, running fan) is NOT stopped when the deciding data
    drops out – it stays on its last level, and returning data takes over
    the control again right away (the processors wake the zone controller).
    Only when no deciding data arrived for ``hold_timeout`` seconds (30 min)
    is LEVEL:0 sent as a safety net. "Deciding data" follows the zone mode:
    power in power_only, HR in hr_only, either of them in higher_wins (with
    one source left, that source keeps deciding, as before). In Manual mode
    the hand-picked zone is kept unconditionally.

    Args:
        state: The shared controller state.
        zonequeue: asyncio.Queue of the BLE fan output.
        settings: Dict of loaded settings.
        poweraverager: PowerAverager instance (for clearing).
        hraverager: HRAverager instance (for clearing).
        power_dropout_timeout: Power source timeout in seconds.
        hr_dropout_timeout: HR source timeout in seconds.
        zone_mode: Active zone mode (received as a parameter, not recomputed).
        cooldown_ctrl: CooldownController instance (reset when the hold
            starts and on the final stop).
        hold_timeout: Seconds of total silence after which the held fan
            is stopped (default FAN_HOLD_ON_DROPOUT_S = 30 min).
    """
    logger.info("Dropout checker korrutin elindítva")
    holding = False  # the "fan held" message is logged once per dropout

    while True:
        await asyncio.sleep(1)
        now = time.monotonic()
        send_dropout = False

        # Fix #2: a single lock block for the whole check
        async with state.lock:
            # Display: a stale reading must not freeze on the HUD – in
            # either mode, at any zone (also at zone 0 and on a partial
            # higher_wins dropout, where the fan logic below stays idle)
            _clear_stale_display(
                state, now, power_dropout_timeout, hr_dropout_timeout,
                poweraverager, hraverager,
            )
            # Manual mode: the fan stays on the hand-picked zone
            if state.manual_mode or not state.current_zone:
                holding = False
                continue

            # Fix #3: last_power_time is Optional – None = no data received yet
            power_fresh = (
                state.last_power_time is not None
                and (now - state.last_power_time) < power_dropout_timeout
            )
            hr_fresh = (
                state.last_hr_time is not None
                and (now - state.last_hr_time) < hr_dropout_timeout
            )

            # Time since the last data (inf when none ever arrived)
            power_elapsed = (
                now - state.last_power_time
                if state.last_power_time is not None else math.inf
            )
            hr_elapsed = (
                now - state.last_hr_time
                if state.last_hr_time is not None else math.inf
            )

            if zone_mode == ZoneMode.POWER_ONLY:
                stale = not power_fresh
                elapsed = power_elapsed
                label = "power"
            elif zone_mode == ZoneMode.HR_ONLY:
                # Fix #4: hr_only dropout triggers even when HR never arrived
                stale = not hr_fresh
                elapsed = hr_elapsed
                label = "HR"
            else:  # higher_wins
                # Only a dropout of BOTH counts; with one source left that
                # source keeps deciding. The silence is measured from the
                # most recent data of either source.
                stale = not power_fresh and not hr_fresh
                elapsed = min(power_elapsed, hr_elapsed)
                label = "power+HR"

            if not stale:
                holding = False
                continue

            if elapsed < hold_timeout:
                # Hold: the fan stays on its last level until data returns
                if not holding:
                    holding = True
                    # A cooldown running into the dropout would expire
                    # unprocessed (no data → no zone decision) and stick
                    # on the HUD as an active "0s". The hold freezes the
                    # running level; returning data decides afresh (a
                    # lower zone then starts a new cooldown).
                    cooldown_ctrl.reset()
                    user_logger.info(
                        f"Adatforrás kiesett ({label}) → a ventilátor marad "
                        f"LEVEL:{state.current_zone} (adat visszatéréséig, "
                        f"legfeljebb {hold_timeout / 60:.0f} percig)"
                    )
                continue

            # Safety net: no deciding data for hold_timeout → stop the fan
            holding = False
            elapsed_txt = (
                "nem érkezett adat" if math.isinf(elapsed)
                else f"{elapsed / 60:.1f} perce nincs adat"
            )
            user_logger.info(
                f"Adatforrás kiesett ({label}), {elapsed_txt} → LEVEL:0"
            )
            if not power_fresh:
                poweraverager.clear()
                state.current_avg_power = None
                state.current_power_zone = None
            if not hr_fresh:
                hraverager.clear()
                state.current_avg_hr = None
                state.current_hr_zone = None
            state.current_zone = 0
            # Fix #28: reset the cooldown state on dropout
            cooldown_ctrl.reset()
            # Fix #40: update the UI snapshot – the HUD must see the dropout too
            state.ui_snapshot.update(0, state.current_avg_power, state.current_avg_hr)
            send_dropout = True

        if send_dropout:
            await send_zone(0, zonequeue)


async def _guarded_task(
    coro: Coroutine[Any, Any, None],
    name: str,
    *,
    critical: bool = False,
    max_retries: int = 0,
    retry_delay: float = 5.0,
    coro_factory: Callable[[], Coroutine[Any, Any, None]] | None = None,
) -> None:
    """Task wrapper: catches and logs unexpected exceptions.

    CancelledError is re-raised (needed for a normal shutdown). Every
    other exception is logged at error level so nothing dies silently.

    When max_retries > 0 and a coro_factory is given, the task restarts
    automatically with exponential backoff (retry_delay * 2^attempt,
    capped at 60 s). The retries are meant for one persistent fault, so the
    count starts over once the task has run for TASK_HEALTHY_S – unrelated
    errors hours apart used to add up and stop it for good.

    Args:
        coro: The coroutine to run (for the first run).
        name: Name of the task (for logging).
        critical: A permanent processing loop must fail its supervising group.
        max_retries: Maximum retry count (0 = no retry).
        retry_delay: Initial wait in seconds before a restart.
        coro_factory: Zero-argument callable returning a fresh coroutine.
            Required for retries, since a coroutine can only be awaited once.
    """
    attempt = 0
    current_coro = coro
    while True:
        started = time.monotonic()
        try:
            await current_coro
            if critical:
                raise RuntimeError(f"{name} váratlanul befejeződött")
            return  # Normal completion
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if time.monotonic() - started >= TASK_HEALTHY_S:
                attempt = 0
            attempt += 1
            if coro_factory is not None and attempt <= max_retries:
                delay = min(retry_delay * (2 ** (attempt - 1)), 60.0)
                logger.warning(
                    f"Task '{name}' hiba ({attempt}/{max_retries}): {exc} "
                    f"→ újraindítás {delay:.0f}s múlva",
                    exc_info=True,
                )
                await asyncio.sleep(delay)
                current_coro = coro_factory()
            else:
                logger.error(
                    f"Task '{name}' váratlanul leállt: {exc}", exc_info=True
                )
                if critical:
                    raise
                user_logger.warning(
                    f"⚠ Leállt egy részegység ({name}): {exc}. Az újraindításához "
                    f"zárd be, majd indítsd el a programot."
                )
                return
