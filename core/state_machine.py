"""
Pure-Python core state machine for Aerator Monitor.

Supports three per-channel modes:
- "threshold": fixed `run_on_amps` / `run_off_amps` (with optional `units` > 1 learned baseline)
- "level": adaptive main-wire mode (no `units` count, `ALERT_DROP_AMPS`, `MIN_RUN_AMPS`,
  higher-than-learned hourly notice, incremental daily min/max/avg summary)
- OBSERVE_ONLY: suppresses alerts & calls, keeps daily summary, boot/learn messages,
  and prints an hourly min/max line on Serial.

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
    Monitors one motor, shared feeder, or main-wire channel non-blockingly.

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
        self._last_hourly_log_ms = now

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
        self._confirmed_baseline_amps = cfg.confirmed_baseline_amps
        self._alerted_stopped_count = 0

        # BOOT diagnostic tracking (>30 s in BOOT with current > 0.3 A)
        self._last_boot_diag_ms = None
        self._boot_diag_active = False

        # Overload / high-current tracking
        self._overload_since_ms = None
        self._overload_active = False
        self._overload_last_sent_ms = None
        self._overload_repeats = 0

        # Level-mode high-current warning (> 1.6 * B for 10 s) & MAX_AMPS ceiling tracking
        self._high_warn_since_ms = None
        self._high_warn_active = False
        self._high_warn_last_sent_ms = None
        self._high_warn_repeats = 0
        self._high_warn_recover_since_ms = None

        self._max_amps_since_ms = None
        self._max_amps_active = False
        self._max_amps_last_sent_ms = None
        self._max_amps_repeats = 0
        self._max_amps_recover_since_ms = None
        self._max_amps_last_recover_ms = None

        # Adaptive level mode tracking
        self._level_total_loss_alerted = False
        self._level_escalation_since_ms = None

        # Incremental daily & hourly stats (4 scalars, zero buffers)
        self._day_min = None
        self._day_max = None
        self._day_sum = 0.0
        self._day_count = 0
        self._hr_min = None
        self._hr_max = None

    def state(self) -> str:
        return self._state

    def filtered_amps(self) -> float:
        return self._last_filtered_amps

    def reminder_count(self) -> int:
        return self._reminder_count

    def has_baseline(self) -> bool:
        return self._baseline_amps is not None

    def baseline_amps(self):
        return self._baseline_amps

    def confirmed_baseline_amps(self):
        return self._confirmed_baseline_amps

    def alerted_stopped_count(self) -> int:
        return self._alerted_stopped_count

    def boot_diag_active(self) -> bool:
        return self._boot_diag_active

    def overload_active(self) -> bool:
        return self._overload_active

    def derived_run_on_amps(self) -> float:
        """Return active start threshold (RUN_ON) for this channel."""
        if self._cfg.mode == "level":
            if self._baseline_amps is not None:
                return max(
                    self._cfg.min_run_amps,
                    self._baseline_amps - (self._cfg.level_recover_fraction * self._cfg.alert_drop_amps),
                )
            return float(self._cfg.min_run_amps)

        if self._baseline_amps is None:
            return float(self._cfg.run_on_amps)
        units = max(1, int(self._cfg.units))
        unit = self._baseline_amps / float(units)
        if units == 1:
            return 0.50 * unit
        rec_frac = 0.3 if self._cfg.degraded_fraction >= 0.5 else (self._cfg.degraded_fraction * 0.6)
        return self._baseline_amps - (rec_frac * unit)

    def derived_run_off_amps(self) -> float:
        """Return active stop/degraded threshold."""
        if self._cfg.mode == "level":
            if self._baseline_amps is not None:
                return self._baseline_amps - self._cfg.alert_drop_amps
            return float(self._cfg.min_run_amps)

        if self._baseline_amps is None:
            return float(self._cfg.run_off_amps)
        units = max(1, int(self._cfg.units))
        unit = self._baseline_amps / float(units)
        return 0.35 * unit

    def start_threshold(self) -> float:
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
        # Condition 3: OBSERVE_ONLY permits only daily summary, boot, and learn messages
        if self._cfg.observe_only and kind not in ("ALIVE", "BOOT_ONLINE", "LEARN"):
            return False
        if self._alert_sink is not None:
            self._alert_sink(kind, self._cfg.aerator_name, self._cfg.aerator_label, msg)
            return True
        return self._notifier.send_alert(msg)

    def emit_boot_online(self, reset_reason=None) -> bool:
        armed_word = "Disarmed" if self._state == STATE_DISARMED else "Armed"
        if reset_reason is not None:
            msg = "Aerator Monitor online. Signal: {}. {}. Reset: {}.".format(
                self._notifier.signal_strength(),
                armed_word,
                reset_reason,
            )
        else:
            msg = "Aerator Monitor online. Signal: {}. {}.".format(
                self._notifier.signal_strength(),
                armed_word,
            )
        return self._notifier.send_alert(msg)

    def _clear_timers_and_counters(self) -> None:
        self._stop_since_ms = None
        self._recovery_since_ms = None
        self._last_reminder_ms = None
        self._outage_since_ms = None
        self._escalation_since_ms = None
        self._partial_since_ms = None
        self._level_escalation_since_ms = None
        self._level_total_loss_alerted = False
        self._reminder_count = 0
        self._consecutive_run_count = 0
        self._alerted_stopped_count = 0
        self._last_boot_diag_ms = None
        self._boot_diag_active = False

    def _clear_overload_state(self, clear_rate_limit: bool = False) -> None:
        self._overload_since_ms = None
        self._overload_active = False
        self._overload_repeats = 0
        self._high_warn_since_ms = None
        self._high_warn_active = False
        self._high_warn_repeats = 0
        self._high_warn_recover_since_ms = None
        self._max_amps_since_ms = None
        self._max_amps_active = False
        self._max_amps_repeats = 0
        self._max_amps_recover_since_ms = None
        if clear_rate_limit:
            self._overload_last_sent_ms = None
            self._high_warn_last_sent_ms = None
            self._max_amps_last_sent_ms = None
            self._max_amps_last_recover_ms = None

    def apply_learned_baseline(
        self,
        baseline_amps: float,
        units: int = None,
        reset_to_running: bool = True,
        confirmed_baseline_amps: float = None,
    ) -> None:
        """Install a learned baseline and cleanly reset this state machine."""
        self._baseline_amps = float(baseline_amps)
        self._confirmed_baseline_amps = (
            float(confirmed_baseline_amps) if confirmed_baseline_amps is not None else float(baseline_amps)
        )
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
        if self._state == STATE_DISARMED:
            self.force_rearm()
        else:
            self.force_disarm()
        return self._state

    def force_disarm(self) -> None:
        self._clear_timers_and_counters()
        self._clear_overload_state(clear_rate_limit=False)
        self._boot_since_ms = None
        self._state = STATE_DISARMED

    def force_rearm(self) -> None:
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

    def _format_level_drop_alert(self, amps: float, b_amps: float, is_total_loss: bool) -> str:
        if is_total_loss:
            return "ALERT: Current {:.1f}A, normal {:.1f}A. Power cut, all stopped or sensor unplugged? {}".format(
                amps, b_amps, self._cfg.pond_name
            )
        drop = max(0.0, b_amps - amps)
        if drop >= self._cfg.large_drop_amps:
            return "ALERT: Current dropped {:.1f}A (now {:.1f}A, normal {:.1f}A). Multiple motors or large load off? Press LEARN twice if intended. {}".format(
                drop, amps, b_amps, self._cfg.pond_name
            )
        return "ALERT: Current dropped {:.1f}A (now {:.1f}A, normal {:.1f}A). An aerator or another motor may have stopped. Check the pond. {}".format(
            drop, amps, b_amps, self._cfg.pond_name
        )

    def _send_stopped_alert(self, amps: float, now: int, stopped_count: int = 1) -> None:
        if self._cfg.mode == "level":
            if self._baseline_amps is not None:
                is_total = (amps < 0.2 * self._baseline_amps) or (amps < self._cfg.min_run_amps)
                self._level_total_loss_alerted = is_total
                msg = self._format_level_drop_alert(amps, self._baseline_amps, is_total)
            else:
                self._level_total_loss_alerted = True
                msg = "ALERT: Current {:.1f}A. Power cut, all stopped or sensor unplugged? {}".format(
                    amps, self._cfg.pond_name
                )
        elif self._baseline_amps is not None:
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
        if self._cfg.mode == "level":
            self._send_stopped_alert(amps, now, 1)
            self._outage_since_ms = self._boot_since_ms
            return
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
        if self._cfg.mode == "level":
            if self._baseline_amps is not None:
                msg = "REMINDER {}/{}: Current {:.1f}A, normal {:.1f}A. Off {} min. {}".format(
                    self._reminder_count,
                    int(self._cfg.max_reminders),
                    amps,
                    self._baseline_amps,
                    off_min,
                    self._cfg.pond_name,
                )
            else:
                msg = "REMINDER {}/{}: Current {:.1f}A (no baseline). Off {} min. {}".format(
                    self._reminder_count,
                    int(self._cfg.max_reminders),
                    amps,
                    off_min,
                    self._cfg.pond_name,
                )
        elif self._baseline_amps is not None:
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
        if self._cfg.mode == "level":
            if self._baseline_amps is not None:
                msg = "OK: Current normal again ({:.1f}A, normal {:.1f}A). Was off {} min. {}".format(
                    amps, self._baseline_amps, off_min, self._cfg.pond_name
                )
            else:
                msg = "OK: Current normal again ({:.1f}A). Was off {} min. {}".format(
                    amps, off_min, self._cfg.pond_name
                )
        elif self._baseline_amps is not None:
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

    def _record_stats(self, amps: float, now: int) -> None:
        """Incrementally track daily and hourly min/max/avg with zero buffers."""
        if self._day_min is None or amps < self._day_min:
            self._day_min = amps
        if self._day_max is None or amps > self._day_max:
            self._day_max = amps
        self._day_sum += amps
        self._day_count += 1

        if self._hr_min is None or amps < self._hr_min:
            self._hr_min = amps
        if self._hr_max is None or amps > self._hr_max:
            self._hr_max = amps

        if self._cfg.observe_only and self._clock.diff_ms(now, self._last_hourly_log_ms) >= 60 * 60000:
            self._last_hourly_log_ms = now
            serial_label = self._cfg.serial_name or self._wire_title()
            print(
                "[OBSERVE] {}: hourly min {:.1f}A, max {:.1f}A (now {:.1f}A)".format(
                    serial_label, self._hr_min, self._hr_max, amps
                )
            )
            self._hr_min = None
            self._hr_max = None

    def _maybe_send_daily_alive(self, amps: float, now: int) -> None:
        if not self._cfg.daily_alive_enabled:
            return
        alive_ms = int(self._cfg.daily_alive_minutes) * 60000
        if self._clock.diff_ms(now, self._last_alive_ms) >= alive_ms:
            self._last_alive_ms = now
            d_min = self._day_min if self._day_min is not None else amps
            d_max = self._day_max if self._day_max is not None else amps
            d_avg = (self._day_sum / float(self._day_count)) if self._day_count > 0 else amps

            if self._cfg.mode == "level":
                ceiling_note = ", MAX_AMPS: not set" if self._cfg.max_amps <= 0.0 else ""
                if self._baseline_amps is not None:
                    msg = "Alive. Now {:.1f}A, learned {:.1f}A, today min {:.1f} max {:.1f} avg {:.1f}{}".format(
                        amps, self._baseline_amps, d_min, d_max, d_avg, ceiling_note
                    )
                else:
                    msg = "Alive. Now {:.1f}A, no baseline, today min {:.1f} max {:.1f} avg {:.1f}{}".format(
                        amps, d_min, d_max, d_avg, ceiling_note
                    )
            else:
                alive_title = self._aerator_title() if self._cfg.aerator_name else "Aerator Monitor"
                msg = "ALIVE: {} OK. Current {:.1f}A. State: {}. {}".format(
                    alive_title,
                    amps,
                    self._state,
                    self._cfg.pond_name,
                )

            self._day_min = None
            self._day_max = None
            self._day_sum = 0.0
            self._day_count = 0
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
                ch_label = self._cfg.serial_name or ("Channel {}".format(self._cfg.aerator_name or "1"))
                print(
                    "{}: BOOT, current {:.1f}A is below start level {:.1f}A".format(
                        ch_label, amps, start_level
                    )
                )
        else:
            self._boot_diag_active = False

    def _check_max_amps_level(self, amps: float, now: int) -> None:
        """Level-mode absolute ceiling check (works with or without a baseline)."""
        limit = self._cfg.max_amps
        if limit <= 0.0 or self._state == STATE_DISARMED:
            return

        hold_ms = int(self._cfg.max_amps_seconds) * 1000
        repeat_ms = int(self._cfg.max_amps_repeat_minutes) * 60000
        recover_hold_ms = int(self._cfg.max_amps_recover_seconds) * 1000
        recover_cooldown_ms = int(self._cfg.max_amps_recover_cooldown_minutes) * 60000
        recover_thresh = limit * self._cfg.max_amps_recover_fraction

        if amps > limit:
            self._max_amps_recover_since_ms = None
            if not self._max_amps_active:
                if self._max_amps_since_ms is None:
                    self._max_amps_since_ms = now
                elif self._clock.diff_ms(now, self._max_amps_since_ms) >= hold_ms:
                    self._max_amps_active = True
                    self._max_amps_repeats = 0
                    self._max_amps_last_sent_ms = now
                    msg = "DANGER: Current {:.1f}A above limit {:.1f}A. Check for overload or short circuit. {}".format(
                        amps, limit, self._cfg.pond_name
                    )
                    self._emit_alert("MAX_AMPS", msg)
            else:
                if (
                    self._max_amps_repeats < self._cfg.max_amps_max_repeats
                    and self._max_amps_last_sent_ms is not None
                    and self._clock.diff_ms(now, self._max_amps_last_sent_ms) >= repeat_ms
                ):
                    self._max_amps_repeats += 1
                    self._max_amps_last_sent_ms = now
                    msg = "DANGER: Current {:.1f}A above limit {:.1f}A. Check for overload or short circuit. {}".format(
                        amps, limit, self._cfg.pond_name
                    )
                    self._emit_alert("MAX_AMPS", msg)
        else:
            self._max_amps_since_ms = None
            if self._max_amps_active:
                if amps < recover_thresh:
                    if self._max_amps_recover_since_ms is None:
                        self._max_amps_recover_since_ms = now
                    elif self._clock.diff_ms(now, self._max_amps_recover_since_ms) >= recover_hold_ms:
                        self._max_amps_active = False
                        self._max_amps_recover_since_ms = None
                        self._max_amps_repeats = 0
                        cooldown_ok = (
                            self._max_amps_last_recover_ms is None
                            or self._clock.diff_ms(now, self._max_amps_last_recover_ms) >= recover_cooldown_ms
                        )
                        if cooldown_ok:
                            self._max_amps_last_recover_ms = now
                            msg = "OK: Current {:.1f}A back below limit {:.1f}A. {}".format(
                                amps, limit, self._cfg.pond_name
                            )
                            self._emit_alert("MAX_AMPS_OK", msg)
                else:
                    self._max_amps_recover_since_ms = None

    def _check_high_current_level(self, amps: float, now: int) -> None:
        """
        Level-mode high-current checks:
        - Strong warning when > 1.6 * B for 10 s (repeats every 10 min, max 3; recovers < 1.3 * B for 30 s).
        - Supersedes the mild > 1.3 * B (60 s, once/hr) notice for the same event.
        - Suppressed while absolute MAX_AMPS ceiling DANGER is active/exceeded to avoid duplicate alerts.
        """
        if self._baseline_amps is None or self._state == STATE_DISARMED:
            return
        if self._max_amps_active or (self._cfg.max_amps > 0.0 and amps > self._cfg.max_amps):
            self._high_warn_since_ms = None
            self._overload_since_ms = None
            self._overload_active = False
            return
        b_amps = self._baseline_amps
        high_warn_thresh = b_amps * self._cfg.high_warn_fraction
        warn_hold_ms = int(self._cfg.high_warn_seconds) * 1000
        warn_rec_thresh = b_amps * self._cfg.high_warn_recover_fraction
        warn_rec_ms = int(self._cfg.high_warn_recover_seconds) * 1000
        warn_repeat_ms = int(self._cfg.high_warn_repeat_minutes) * 60000

        if amps > high_warn_thresh:
            self._high_warn_recover_since_ms = None
            self._overload_since_ms = None
            self._overload_active = False
            if not self._high_warn_active:
                if self._high_warn_since_ms is None:
                    self._high_warn_since_ms = now
                elif self._clock.diff_ms(now, self._high_warn_since_ms) >= warn_hold_ms:
                    self._high_warn_active = True
                    self._high_warn_repeats = 0
                    self._high_warn_last_sent_ms = now
                    msg = "WARNING: Current high {:.1f}A vs normal {:.1f}A. Ground motor on? Press LEARN so aerators stay watched, else check overload. {}".format(
                        amps, b_amps, self._cfg.pond_name
                    )
                    self._emit_alert("HIGH_WARN", msg)
            else:
                if (
                    self._high_warn_repeats < self._cfg.high_warn_max_repeats
                    and self._high_warn_last_sent_ms is not None
                    and self._clock.diff_ms(now, self._high_warn_last_sent_ms) >= warn_repeat_ms
                ):
                    self._high_warn_repeats += 1
                    self._high_warn_last_sent_ms = now
                    msg = "WARNING: Current high {:.1f}A vs normal {:.1f}A. Ground motor on? Press LEARN so aerators stay watched, else check overload. {}".format(
                        amps, b_amps, self._cfg.pond_name
                    )
                    self._emit_alert("HIGH_WARN", msg)
            return

        self._high_warn_since_ms = None
        if self._high_warn_active:
            self._overload_since_ms = None
            self._overload_active = False
            if amps < warn_rec_thresh:
                if self._high_warn_recover_since_ms is None:
                    self._high_warn_recover_since_ms = now
                elif self._clock.diff_ms(now, self._high_warn_recover_since_ms) >= warn_rec_ms:
                    self._high_warn_active = False
                    self._high_warn_recover_since_ms = None
                    self._high_warn_repeats = 0
                    msg = "OK: High current cleared ({:.1f}A, normal {:.1f}A). {}".format(
                        amps, b_amps, self._cfg.pond_name
                    )
                    self._emit_alert("HIGH_WARN_OK", msg)
            else:
                self._high_warn_recover_since_ms = None
            return

        high_thresh = b_amps * self._cfg.level_high_fraction
        over_ms = int(self._cfg.overload_seconds) * 1000
        repeat_ms = int(self._cfg.overload_repeat_minutes) * 60000

        if amps > high_thresh:
            if not self._overload_active:
                if self._overload_since_ms is None:
                    self._overload_since_ms = now
                elif self._clock.diff_ms(now, self._overload_since_ms) >= over_ms:
                    self._overload_active = True
                    rate_ok = (
                        self._overload_last_sent_ms is None
                        or self._clock.diff_ms(now, self._overload_last_sent_ms) >= repeat_ms
                    )
                    if rate_ok:
                        self._overload_last_sent_ms = now
                        msg = "Current higher than learned: {:.1f}A vs {:.1f}A. Press LEARN if this is normal".format(
                            amps, b_amps
                        )
                        self._emit_alert("HIGH_CURRENT", msg)
            else:
                if (
                    self._overload_last_sent_ms is not None
                    and self._clock.diff_ms(now, self._overload_last_sent_ms) >= repeat_ms
                ):
                    self._overload_last_sent_ms = now
                    msg = "Current higher than learned: {:.1f}A vs {:.1f}A. Press LEARN if this is normal".format(
                        amps, b_amps
                    )
                    self._emit_alert("HIGH_CURRENT", msg)
        else:
            self._overload_since_ms = None
            self._overload_active = False

    def _check_overload(self, amps: float, now: int) -> None:
        """Guard-railed shared-wire overload warning (warning only)."""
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

        if self._state == STATE_BOOT and self._filter.count() == 0:
            amps = self._filter.seed(raw_amps)
        else:
            amps = self._filter.push(raw_amps)

        self._last_filtered_amps = amps
        now = self._clock.now_ms()
        self._record_stats(amps, now)

        if self._cfg.mode == "level":
            self._step_level_mode(amps, now)
            self._check_max_amps_level(amps, now)
            if self._baseline_amps is not None:
                self._check_high_current_level(amps, now)
        elif self._baseline_amps is not None:
            self._step_learned_mode(amps, now)
            self._check_overload(amps, now)
        else:
            self._step_fallback_mode(amps, now)

        self._update_boot_diagnostic(amps, now, self.start_threshold())
        self._maybe_send_daily_alive(amps, now)
        return self._state

    def _step_level_mode(self, amps: float, now: int) -> None:
        b_amps = self._baseline_amps
        delay_ms = int(self._cfg.alert_delay_seconds) * 1000
        recovery_ms = int(self._cfg.recovery_seconds) * 1000

        if b_amps is None:
            # No baseline yet -> monitor total loss (< MIN_RUN_AMPS) only
            is_degraded = amps < self._cfg.min_run_amps
            is_recovered = amps > self._cfg.min_run_amps
            is_total = is_degraded
        else:
            drop_thresh = b_amps - self._cfg.alert_drop_amps
            rec_thresh = b_amps - (self._cfg.level_recover_fraction * self._cfg.alert_drop_amps)
            is_degraded = (amps < drop_thresh) or (amps < self._cfg.min_run_amps)
            is_recovered = amps >= rec_thresh
            is_total = (amps < 0.2 * b_amps) or (amps < self._cfg.min_run_amps)

        if is_recovered:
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
            elif (not self._cfg.arm_on_first_run) and is_degraded:
                self._stop_since_ms = now
                self._state = STATE_STOP_PENDING
            elif (
                self._cfg.arm_on_first_run
                and self._cfg.alert_if_off_at_boot
                and self._boot_since_ms is not None
                and is_degraded
            ):
                if b_amps is not None:
                    grace_ms = int(self._cfg.boot_grace_level_seconds) * 1000
                else:
                    grace_ms = int(self._cfg.boot_grace_minutes) * 60000
                if self._clock.diff_ms(now, self._boot_since_ms) >= grace_ms:
                    self._send_boot_grace_alert(amps, now, 1)

        elif self._state == STATE_RUNNING:
            if is_degraded:
                self._stop_since_ms = now
                self._level_escalation_since_ms = None
                self._state = STATE_STOP_PENDING

        elif self._state == STATE_STOP_PENDING:
            if confirmed_run:
                self._stop_since_ms = None
                self._state = STATE_RUNNING
            elif self._stop_since_ms is not None:
                if self._clock.diff_ms(now, self._stop_since_ms) >= delay_ms:
                    self._send_stopped_alert(amps, now, 1)

        elif self._state == STATE_STOPPED_ALERTED:
            if confirmed_run:
                self._recovery_since_ms = now
                self._level_escalation_since_ms = None
                self._state = STATE_RECOVERY_PENDING
            else:
                if (b_amps is not None) and (not self._level_total_loss_alerted) and is_total:
                    if self._level_escalation_since_ms is None:
                        self._level_escalation_since_ms = now
                    elif self._clock.diff_ms(now, self._level_escalation_since_ms) >= delay_ms:
                        self._level_total_loss_alerted = True
                        self._level_escalation_since_ms = None
                        self._last_reminder_ms = now
                        self._emit_alert("STOPPED", self._format_level_drop_alert(amps, b_amps, True))
                else:
                    self._level_escalation_since_ms = None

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
            derived_run_on = 0.50 * unit
            derived_run_off = 0.35 * unit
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
