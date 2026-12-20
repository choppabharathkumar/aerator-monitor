"""
Pure-Python core state machine for Aerator Monitor.

Supports both:
- Fallback threshold mode (`run_on_amps` / `run_off_amps`) when no baseline is learned
- Learned-baseline shared-wire mode (`baseline_amps` + `units` 1..4) with baseline-derived
  start/stop levels, per-unit degraded/recovery hysteresis, escalation, partial recovery,
  and guard-railed overload warning.

Read-only monitoring only: never controls motors or actuators.
Contains NO `machine`, `uos`, `utime`, `abc`, or `typing` imports.
"""

from core.interfaces import IClock, ICurrentSensor, INotifier
from core.median_filter import MedianFilter
from core.monitor_config import MonitorConfig

STATE_BOOT = "BOOT"
STATE_DISARMED = "DISARMED"
STATE_RUNNING = "RUNNING"
STATE_STOP_PENDING = "STOP_PENDING"
STATE_STOPPED_ALERTED = "STOPPED_ALERTED"
STATE_RECOVERY_PENDING = "RECOVERY_PENDING"


class AeratorStateMachine:
    """
    Monitors one motor or shared feeder wire and emits non-blocking alerts.

    All time comparisons use `clock.diff_ms(now, start)` so 30-bit MicroPython
    `ticks_ms()` wraparound (~12.4 days) never breaks timers (all intervals < ~6 days).
    """

    def __init__(
        self,
        clock: IClock,
        sensor: ICurrentSensor,
        notifier: INotifier,
        cfg: MonitorConfig,
        alert_sink=None,
    ) -> None:
        self._clock = clock
        self._sensor = sensor
        self._notifier = notifier
        self._cfg = cfg
        self._alert_sink = alert_sink

        self._filter = MedianFilter(cfg.median_window)
        self._state = STATE_BOOT

        now = self._clock.now_ms()
        self._boot_since_ms = now
        self._last_alive_ms = now

        self._stop_since_ms = None
        self._recovery_since_ms = None
        self._last_reminder_ms = None
        self._outage_since_ms = None
        self._escalation_since_ms = None
        self._partial_since_ms = None
        self._reminder_count = 0
        self._consecutive_run_count = 0
        self._last_filtered_amps = 0.0

        self._baseline_amps = cfg.baseline_amps
        self._alerted_stopped_count = 0

        # BOOT diagnostic tracking (>30 s in BOOT with current > 0.3 A)
        self._last_boot_diag_ms = None
        self._boot_diag_active = False

        # Overload warning tracking (warning only, learned baseline mode only)
        self._overload_since_ms = None
        self._overload_active = False
        self._overload_last_sent_ms = None
        self._overload_repeats = 0

    def state(self) -> str:
        """Return the current state string."""
        return self._state

    def filtered_amps(self) -> float:
        """Return the latest median-filtered current reading in amps."""
        return self._last_filtered_amps

    def reminder_count(self) -> int:
        """Return the number of outage reminders sent in the current outage."""
        return self._reminder_count

    def has_baseline(self) -> bool:
        """Return True if a learned baseline is active for this channel."""
        return self._baseline_amps is not None

    def baseline_amps(self):
        """Return active learned baseline in amps, or None in fallback mode."""
        return self._baseline_amps

    def alerted_stopped_count(self) -> int:
        """Return how many stopped units were last alerted on this wire."""
        return self._alerted_stopped_count

    def boot_diag_active(self) -> bool:
        """Return True when channel is stuck in BOOT (>30 s) with current > 0.3 A."""
        return self._boot_diag_active

    def overload_active(self) -> bool:
        """Return True while an overload warning episode is currently active."""
        return self._overload_active

    def derived_run_on_amps(self) -> float:
        """
        Return the active start threshold (RUN_ON) for this channel.

        With a learned baseline:
        - units == 1: 50% of unit current (B * 0.50)
        - units > 1:  B - 0.3 * unit (all units running), or 50% of unit if single-unit style
        Without a baseline: fixed `cfg.run_on_amps`.
        """
        if self._baseline_amps is None:
            return float(self._cfg.run_on_amps)
        units = max(1, int(self._cfg.units))
        unit = self._baseline_amps / float(units)
        if units == 1:
            return 0.50 * unit
        rec_frac = 0.3 if self._cfg.degraded_fraction >= 0.5 else (self._cfg.degraded_fraction * 0.6)
        return self._baseline_amps - (rec_frac * unit)

    def derived_run_off_amps(self) -> float:
        """
        Return the baseline-derived stop threshold (35% of one unit) or config RUN_OFF.
        """
        if self._baseline_amps is None:
            return float(self._cfg.run_off_amps)
        units = max(1, int(self._cfg.units))
        unit = self._baseline_amps / float(units)
        return 0.35 * unit

    def start_threshold(self) -> float:
        """Alias for the active start level displayed in BOOT diagnostics."""
        return self.derived_run_on_amps()

    def _aerator_title(self) -> str:
        name = self._cfg.aerator_name
        label = self._cfg.aerator_label
        if name and label:
            return "Aerator {} ({})".format(name, label)
        if name:
            return "Aerator {}".format(name)
        return "Aerator"

    def _wire_title(self) -> str:
        name = self._cfg.aerator_name or "1"
        label = self._cfg.aerator_label
        if label:
            return "Wire {} ({})".format(name, label)
        return "Wire {}".format(name)

    def _emit_alert(self, kind: str, msg: str) -> bool:
        if self._alert_sink is not None:
            self._alert_sink(kind, self._cfg.aerator_name, self._cfg.aerator_label, msg)
            return True
        return self._notifier.send_alert(msg)

    def emit_boot_online(self) -> bool:
        """Send the startup status message using the notifier's signal level."""
        msg = "Aerator Monitor online. Signal: {}. {}.".format(
            self._notifier.signal_strength(),
            "Disarmed" if self._state == STATE_DISARMED else "Armed",
        )
        return self._notifier.send_alert(msg)

    def _clear_timers_and_counters(self) -> None:
        self._stop_since_ms = None
        self._recovery_since_ms = None
        self._last_reminder_ms = None
        self._outage_since_ms = None
        self._escalation_since_ms = None
        self._partial_since_ms = None
        self._reminder_count = 0
        self._consecutive_run_count = 0
        self._alerted_stopped_count = 0
        self._last_boot_diag_ms = None
        self._boot_diag_active = False

    def _clear_overload_state(self, clear_rate_limit: bool = False) -> None:
        self._overload_since_ms = None
        self._overload_active = False
        self._overload_repeats = 0
        if clear_rate_limit:
            self._overload_last_sent_ms = None

    def apply_learned_baseline(
        self,
        baseline_amps: float,
        units: int = None,
        reset_to_running: bool = True,
    ) -> None:
        """Install a learned baseline and cleanly reset this state machine."""
        self._baseline_amps = float(baseline_amps)
        if units is not None:
            self._cfg.units = int(units)
        self._clear_timers_and_counters()
        self._clear_overload_state(clear_rate_limit=True)
        self._filter.reset()
        self._last_filtered_amps = self._baseline_amps
        if reset_to_running:
            self._boot_since_ms = None
            self._state = STATE_RUNNING
        else:
            self._boot_since_ms = self._clock.now_ms()
            self._state = STATE_BOOT

    def reset_after_learn(self) -> None:
        """Reset pending timers and filter after a learn pause without changing baseline."""
        self._clear_timers_and_counters()
        self._clear_overload_state(clear_rate_limit=False)
        self._filter.reset()
        if self._state != STATE_DISARMED:
            self._boot_since_ms = self._clock.now_ms()
            self._state = STATE_BOOT

    def toggle_arm(self) -> str:
        """Toggle between armed monitoring and DISARMED maintenance mode."""
        if self._state == STATE_DISARMED:
            self.force_rearm()
        else:
            self.force_disarm()
        return self._state

    def force_disarm(self) -> None:
        """Put this channel into DISARMED maintenance mode."""
        self._clear_timers_and_counters()
        self._clear_overload_state(clear_rate_limit=False)
        self._boot_since_ms = None
        self._state = STATE_DISARMED

    def force_rearm(self) -> None:
        """Re-arm this channel cleanly into BOOT (preserving any learned baseline)."""
        self._clear_timers_and_counters()
        self._clear_overload_state(clear_rate_limit=False)
        self._filter.reset()
        self._boot_since_ms = self._clock.now_ms()
        self._state = STATE_BOOT

    def _elapsed_outage_minutes(self, now: int) -> int:
        if self._outage_since_ms is None:
            return 0
        diff = self._clock.diff_ms(now, self._outage_since_ms)
        if diff <= 0:
            return 0
        return int(round(diff / 60000.0))

    def _send_stopped_alert(self, amps: float, now: int, stopped_count: int = 1) -> None:
        if self._baseline_amps is not None:
            units = max(1, int(self._cfg.units))
            self._alerted_stopped_count = max(1, min(units, int(stopped_count)))
            msg = "ALERT: {}: {} of {} aerators stopped ({:.1f}A, normal {:.1f}A). {}".format(
                self._wire_title(),
                self._alerted_stopped_count,
                units,
                amps,
                self._baseline_amps,
                self._cfg.pond_name,
            )
        else:
            msg = "ALERT: {} STOPPED. Current {:.1f}A (normal {}). Off for {}s. {}".format(
                self._aerator_title(),
                amps,
                self._cfg.normal_amps_hint,
                int(self._cfg.alert_delay_seconds),
                self._cfg.pond_name,
            )
        self._emit_alert("STOPPED", msg)
        self._outage_since_ms = self._stop_since_ms
        self._last_reminder_ms = now
        self._reminder_count = 0
        self._state = STATE_STOPPED_ALERTED

    def _send_escalation_alert(self, amps: float, now: int, new_count: int) -> None:
        units = max(1, int(self._cfg.units))
        self._alerted_stopped_count = max(1, min(units, int(new_count)))
        self._last_reminder_ms = now
        self._escalation_since_ms = None
        msg = "ALERT: {}: {} of {} aerators stopped ({:.1f}A, normal {:.1f}A). {}".format(
            self._wire_title(),
            self._alerted_stopped_count,
            units,
            amps,
            self._baseline_amps,
            self._cfg.pond_name,
        )
        self._emit_alert("STOPPED", msg)

    def _send_partial_recovery(self, amps: float, now: int, new_count: int) -> None:
        units = max(1, int(self._cfg.units))
        self._alerted_stopped_count = max(1, min(units, int(new_count)))
        self._last_reminder_ms = now
        self._partial_since_ms = None
        msg = "OK: {}: partial recovery, {} of {} still stopped ({:.1f}A, normal {:.1f}A). {}".format(
            self._wire_title(),
            self._alerted_stopped_count,
            units,
            amps,
            self._baseline_amps,
            self._cfg.pond_name,
        )
        self._emit_alert("PARTIAL_RECOVERY", msg)

    def _send_boot_grace_alert(self, amps: float, now: int, stopped_count: int = 1) -> None:
        if self._baseline_amps is not None:
            units = max(1, int(self._cfg.units))
            self._alerted_stopped_count = max(1, min(units, int(stopped_count)))
            msg = "ALERT: {}: {} of {} OFF since boot ({:.1f}A, normal {:.1f}A). {}".format(
                self._wire_title(),
                self._alerted_stopped_count,
                units,
                amps,
                self._baseline_amps,
                self._cfg.pond_name,
            )
        else:
            msg = "ALERT: {} OFF since boot. Current {:.1f}A (normal {}). Off {} min. {}".format(
                self._aerator_title(),
                amps,
                self._cfg.normal_amps_hint,
                int(self._cfg.boot_grace_minutes),
                self._cfg.pond_name,
            )
        self._emit_alert("BOOT_OFF", msg)
        self._outage_since_ms = self._boot_since_ms
        self._last_reminder_ms = now
        self._reminder_count = 0
        self._state = STATE_STOPPED_ALERTED

    def _send_reminder(self, amps: float, now: int) -> None:
        self._reminder_count += 1
        self._last_reminder_ms = now
        off_min = self._elapsed_outage_minutes(now)
        if self._baseline_amps is not None:
            units = max(1, int(self._cfg.units))
            msg = "REMINDER {}/{}: {}: {} of {} aerators stopped ({:.1f}A, normal {:.1f}A). {}".format(
                self._reminder_count,
                int(self._cfg.max_reminders),
                self._wire_title(),
                self._alerted_stopped_count,
                units,
                amps,
                self._baseline_amps,
                self._cfg.pond_name,
            )
        else:
            msg = "REMINDER {}/{}: {} still STOPPED. Current {:.1f}A (normal {}). Off {} min. {}".format(
                self._reminder_count,
                int(self._cfg.max_reminders),
                self._aerator_title(),
                amps,
                self._cfg.normal_amps_hint,
                off_min,
                self._cfg.pond_name,
            )
        self._emit_alert("REMINDER", msg)

    def _send_recovered(self, amps: float, now: int) -> None:
        off_min = self._elapsed_outage_minutes(now)
        if self._baseline_amps is not None:
            units = max(1, int(self._cfg.units))
            if units > 1:
                msg = "OK: {}: all {} aerators RUNNING again ({:.1f}A, normal {:.1f}A). Was off {} min. {}".format(
                    self._wire_title(),
                    units,
                    amps,
                    self._baseline_amps,
                    off_min,
                    self._cfg.pond_name,
                )
            else:
                msg = "OK: {} RUNNING again ({:.1f}A, normal {:.1f}A). Was off {} min. {}".format(
                    self._wire_title(),
                    amps,
                    self._baseline_amps,
                    off_min,
                    self._cfg.pond_name,
                )
        else:
            msg = "OK: {} RUNNING again. Current {:.1f}A. Was off {} min. {}".format(
                self._aerator_title(),
                amps,
                off_min,
                self._cfg.pond_name,
            )
        self._emit_alert("RECOVERED", msg)
        self._clear_timers_and_counters()
        self._boot_since_ms = None
        self._state = STATE_RUNNING

    def _maybe_send_daily_alive(self, amps: float, now: int) -> None:
        if not self._cfg.daily_alive_enabled:
            return
        alive_ms = int(self._cfg.daily_alive_minutes) * 60000
        if self._clock.diff_ms(now, self._last_alive_ms) >= alive_ms:
            self._last_alive_ms = now
            alive_title = self._aerator_title() if self._cfg.aerator_name else "Aerator Monitor"
            msg = "ALIVE: {} OK. Current {:.1f}A. State: {}. {}".format(
                alive_title,
                amps,
                self._state,
                self._cfg.pond_name,
            )
            self._emit_alert("ALIVE", msg)

    def _update_boot_diagnostic(self, amps: float, now: int, start_level: float) -> None:
        if (
            self._state == STATE_BOOT
            and self._boot_since_ms is not None
            and amps > 0.3
            and amps <= start_level
            and self._clock.diff_ms(now, self._boot_since_ms) > 30000
        ):
            self._boot_diag_active = True
            if (
                self._last_boot_diag_ms is None
                or self._clock.diff_ms(now, self._last_boot_diag_ms) >= 60000
            ):
                self._last_boot_diag_ms = now
                ch_label = self._cfg.aerator_name or "1"
                print(
                    "Channel {}: BOOT, current {:.1f}A is below start level {:.1f}A".format(
                        ch_label, amps, start_level
                    )
                )
        else:
            self._boot_diag_active = False

    def _check_overload(self, amps: float, now: int) -> None:
        """
        Guard-railed overload warning (only with valid learned baseline, never DISARMED/LEARNING).

        Sends at most 1 overload SMS per wire per hour, up to `overload_max_repeats` repeats.
        Warning only — takes zero automatic action on state.
        """
        if self._baseline_amps is None or self._state == STATE_DISARMED:
            return

        b_amps = self._baseline_amps
        over_thresh = b_amps * self._cfg.overload_fraction
        rec_thresh = b_amps * self._cfg.overload_recover_fraction
        over_ms = int(self._cfg.overload_seconds) * 1000
        repeat_ms = int(self._cfg.overload_repeat_minutes) * 60000

        if amps > over_thresh:
            if not self._overload_active:
                if self._overload_since_ms is None:
                    self._overload_since_ms = now
                elif self._clock.diff_ms(now, self._overload_since_ms) >= over_ms:
                    rate_ok = (
                        self._overload_last_sent_ms is None
                        or self._clock.diff_ms(now, self._overload_last_sent_ms) >= repeat_ms
                    )
                    self._overload_active = True
                    self._overload_repeats = 0
                    if rate_ok:
                        self._overload_last_sent_ms = now
                        msg = "WARNING: {} current {:.1f}A, normal {:.1f}A (overload?)".format(
                            self._wire_title(), amps, b_amps
                        )
                        self._emit_alert("OVERLOAD", msg)
            else:
                if (
                    self._overload_repeats < self._cfg.overload_max_repeats
                    and self._overload_last_sent_ms is not None
                    and self._clock.diff_ms(now, self._overload_last_sent_ms) >= repeat_ms
                ):
                    self._overload_repeats += 1
                    self._overload_last_sent_ms = now
                    msg = "WARNING: {} current {:.1f}A, normal {:.1f}A (overload?)".format(
                        self._wire_title(), amps, b_amps
                    )
                    self._emit_alert("OVERLOAD", msg)
        else:
            self._overload_since_ms = None
            if self._overload_active and amps < rec_thresh:
                self._overload_active = False
                self._overload_repeats = 0
                msg = "OK: {} current normal again ({:.1f}A, normal {:.1f}A). {}".format(
                    self._wire_title(), amps, b_amps, self._cfg.pond_name
                )
                self._emit_alert("OVERLOAD_OK", msg)

    def update(self) -> str:
        """
        Take one measurement from `self._sensor` and step the state machine.

        Intended to be called once per `SAMPLE_INTERVAL_MS` (default 1000 ms).
        """
        if not self._sensor.is_valid():
            return self._state
        raw_amps = self._sensor.read_amps()
        return self.update_with_reading(raw_amps)

    def update_with_reading(self, raw_amps: float) -> str:
        """Step the state machine using an already-acquired current sample."""
        if self._state == STATE_DISARMED:
            self._last_filtered_amps = float(raw_amps)
            self._boot_diag_active = False
            return self._state

        # Fast start: seed empty filter in BOOT with the first valid reading (~3s start)
        if self._state == STATE_BOOT and self._filter.count() == 0:
            amps = self._filter.seed(raw_amps)
        else:
            amps = self._filter.push(raw_amps)

        self._last_filtered_amps = amps
        now = self._clock.now_ms()

        if self._baseline_amps is not None:
            self._step_learned_mode(amps, now)
            self._check_overload(amps, now)
        else:
            self._step_fallback_mode(amps, now)

        self._update_boot_diagnostic(amps, now, self.start_threshold())
        self._maybe_send_daily_alive(amps, now)
        return self._state

    def _step_fallback_mode(self, amps: float, now: int) -> None:
        is_above_on = amps > self._cfg.run_on_amps
        is_below_off = amps < self._cfg.run_off_amps

        if is_above_on:
            self._consecutive_run_count += 1
        else:
            self._consecutive_run_count = 0

        confirmed_run = self._consecutive_run_count >= self._cfg.run_on_consecutive

        if self._state == STATE_BOOT:
            if confirmed_run:
                self._boot_since_ms = None
                self._stop_since_ms = None
                self._boot_diag_active = False
                self._state = STATE_RUNNING
            elif (not self._cfg.arm_on_first_run) and is_below_off:
                self._stop_since_ms = now
                self._state = STATE_STOP_PENDING
            elif (
                self._cfg.arm_on_first_run
                and self._cfg.alert_if_off_at_boot
                and self._boot_since_ms is not None
            ):
                grace_ms = int(self._cfg.boot_grace_minutes) * 60000
                if self._clock.diff_ms(now, self._boot_since_ms) >= grace_ms:
                    self._send_boot_grace_alert(amps, now, 1)

        elif self._state == STATE_RUNNING:
            if is_below_off:
                self._stop_since_ms = now
                self._state = STATE_STOP_PENDING

        elif self._state == STATE_STOP_PENDING:
            if confirmed_run:
                self._stop_since_ms = None
                self._state = STATE_RUNNING
            elif self._stop_since_ms is not None:
                delay_ms = int(self._cfg.alert_delay_seconds) * 1000
                if self._clock.diff_ms(now, self._stop_since_ms) >= delay_ms:
                    self._send_stopped_alert(amps, now, 1)

        elif self._state == STATE_STOPPED_ALERTED:
            if confirmed_run:
                self._recovery_since_ms = now
                self._state = STATE_RECOVERY_PENDING
            elif (
                self._reminder_count < self._cfg.max_reminders
                and self._last_reminder_ms is not None
            ):
                remind_ms = int(self._cfg.remind_every_minutes) * 60000
                if self._clock.diff_ms(now, self._last_reminder_ms) >= remind_ms:
                    self._send_reminder(amps, now)

        elif self._state == STATE_RECOVERY_PENDING:
            if is_below_off:
                self._recovery_since_ms = None
                self._consecutive_run_count = 0
                self._state = STATE_STOPPED_ALERTED
            elif self._recovery_since_ms is not None:
                recovery_ms = int(self._cfg.recovery_seconds) * 1000
                if self._clock.diff_ms(now, self._recovery_since_ms) >= recovery_ms:
                    self._send_recovered(amps, now)

    def _step_learned_mode(self, amps: float, now: int) -> None:
        b_amps = self._baseline_amps
        units = max(1, int(self._cfg.units))
        unit = b_amps / float(units)
        deg_frac = float(self._cfg.degraded_fraction)

        if units == 1:
            # Derived thresholds (50% / 35% of unit) + fixed RUN_OFF_AMPS extra check
            derived_run_on = 0.50 * unit
            derived_run_off = 0.35 * unit
            degraded_thresh = min(b_amps - (deg_frac * unit), derived_run_off) if deg_frac > 0.65 else (b_amps - deg_frac * unit)
            # Keep RUN_ON = 0.50*unit for start, RUN_OFF = 0.35*unit (+ degraded_fraction if tightened)
            if deg_frac < 0.5:
                degraded_thresh = b_amps - (deg_frac * unit)
            else:
                degraded_thresh = derived_run_off
            is_degraded = (amps < degraded_thresh) or (amps < self._cfg.run_off_amps)
            is_above_start = (amps > derived_run_on) and (amps >= self._cfg.run_off_amps)
        else:
            rec_frac = 0.3 if deg_frac >= 0.5 else (deg_frac * 0.6)
            degraded_thresh = b_amps - (deg_frac * unit)
            recover_thresh = b_amps - (rec_frac * unit)
            is_degraded = amps < degraded_thresh
            is_above_start = amps >= recover_thresh

        if not is_degraded:
            cur_stopped = 0
        else:
            raw_stopped = int(round((b_amps - amps) / unit))
            cur_stopped = max(1, min(units, raw_stopped))

        if is_above_start:
            self._consecutive_run_count += 1
        else:
            self._consecutive_run_count = 0

        confirmed_run = self._consecutive_run_count >= self._cfg.run_on_consecutive
        delay_ms = int(self._cfg.alert_delay_seconds) * 1000
        recovery_ms = int(self._cfg.recovery_seconds) * 1000

        if self._state == STATE_BOOT:
            if confirmed_run:
                self._boot_since_ms = None
                self._stop_since_ms = None
                self._boot_diag_active = False
                self._state = STATE_RUNNING
            elif (not self._cfg.arm_on_first_run) and is_degraded:
                self._stop_since_ms = now
                self._state = STATE_STOP_PENDING
            elif (
                self._cfg.arm_on_first_run
                and self._cfg.alert_if_off_at_boot
                and self._boot_since_ms is not None
            ):
                grace_ms = int(self._cfg.boot_grace_minutes) * 60000
                if self._clock.diff_ms(now, self._boot_since_ms) >= grace_ms:
                    self._send_boot_grace_alert(amps, now, max(1, cur_stopped))

        elif self._state == STATE_RUNNING:
            if is_degraded:
                self._stop_since_ms = now
                self._escalation_since_ms = None
                self._partial_since_ms = None
                self._state = STATE_STOP_PENDING

        elif self._state == STATE_STOP_PENDING:
            if confirmed_run:
                self._stop_since_ms = None
                self._state = STATE_RUNNING
            elif self._stop_since_ms is not None:
                if self._clock.diff_ms(now, self._stop_since_ms) >= delay_ms:
                    self._send_stopped_alert(amps, now, max(1, cur_stopped))

        elif self._state == STATE_STOPPED_ALERTED:
            if confirmed_run:
                self._recovery_since_ms = now
                self._escalation_since_ms = None
                self._partial_since_ms = None
                self._state = STATE_RECOVERY_PENDING
            else:
                if cur_stopped > self._alerted_stopped_count:
                    self._partial_since_ms = None
                    if self._escalation_since_ms is None:
                        self._escalation_since_ms = now
                    elif self._clock.diff_ms(now, self._escalation_since_ms) >= delay_ms:
                        self._send_escalation_alert(amps, now, cur_stopped)
                else:
                    self._escalation_since_ms = None

                partial_thresh = b_amps - ((self._alerted_stopped_count - 0.3) * unit)
                if 0 < cur_stopped < self._alerted_stopped_count and amps >= partial_thresh:
                    if self._partial_since_ms is None:
                        self._partial_since_ms = now
                    elif self._clock.diff_ms(now, self._partial_since_ms) >= recovery_ms:
                        self._send_partial_recovery(amps, now, cur_stopped)
                else:
                    self._partial_since_ms = None

                if (
                    self._reminder_count < self._cfg.max_reminders
                    and self._last_reminder_ms is not None
                ):
                    remind_ms = int(self._cfg.remind_every_minutes) * 60000
                    if self._clock.diff_ms(now, self._last_reminder_ms) >= remind_ms:
                        self._send_reminder(amps, now)

        elif self._state == STATE_RECOVERY_PENDING:
            if is_degraded:
                self._recovery_since_ms = None
                self._consecutive_run_count = 0
                self._state = STATE_STOPPED_ALERTED
            elif self._recovery_since_ms is not None:
                if self._clock.diff_ms(now, self._recovery_since_ms) >= recovery_ms:
                    self._send_recovered(amps, now)
