"""
Pure-Python core state machine for Aerator Monitor.

Contains NO `machine`, `uos`, `utime`, `abc`, or `typing` imports so the exact
same code runs on ESP32 MicroPython and under PC pytest with a FakeClock.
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
    Monitors one motor's RMS current and emits non-blocking alerts across outages.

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
        self._reminder_count = 0
        self._consecutive_run_count = 0
        self._last_filtered_amps = 0.0

    def state(self) -> str:
        """Return the current state string."""
        return self._state

    def filtered_amps(self) -> float:
        """Return the latest median-filtered current reading in amps."""
        return self._last_filtered_amps

    def reminder_count(self) -> int:
        """Return the number of outage reminders sent in the current outage."""
        return self._reminder_count

    def _aerator_title(self) -> str:
        """Format aerator display name (e.g. 'Aerator 2', 'Aerator 2 (North)', or 'Aerator')."""
        name = self._cfg.aerator_name
        label = self._cfg.aerator_label
        if name and label:
            return "Aerator {} ({})".format(name, label)
        if name:
            return "Aerator {}".format(name)
        return "Aerator"

    def _emit_alert(self, kind: str, msg: str) -> bool:
        """Forward alert either to an AlertBatcher sink or directly to INotifier."""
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
        """Reset all outage/recovery timers and counters."""
        self._stop_since_ms = None
        self._recovery_since_ms = None
        self._last_reminder_ms = None
        self._outage_since_ms = None
        self._reminder_count = 0
        self._consecutive_run_count = 0

    def toggle_arm(self) -> str:
        """
        Toggle between armed monitoring and DISARMED maintenance mode.

        Disarming clears all timers and counters and suppresses all alerts.
        Re-arming enters BOOT cleanly (resetting filter & boot grace timer) so
        re-arming while the motor is still off does not fire an instant false alert.
        """
        if self._state == STATE_DISARMED:
            self.force_rearm()
        else:
            self.force_disarm()
        return self._state

    def force_disarm(self) -> None:
        """Put this channel into DISARMED maintenance mode."""
        self._clear_timers_and_counters()
        self._boot_since_ms = None
        self._state = STATE_DISARMED

    def force_rearm(self) -> None:
        """Re-arm this channel cleanly into BOOT."""
        self._clear_timers_and_counters()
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

    def _send_stopped_alert(self, amps: float, now: int) -> None:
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

    def _send_boot_grace_alert(self, amps: float, now: int) -> None:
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
            # Keep raw reading visible via filtered_amps without altering alerts/timers
            self._last_filtered_amps = float(raw_amps)
            return self._state

        amps = self._filter.push(raw_amps)
        self._last_filtered_amps = amps
        now = self._clock.now_ms()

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
                    self._send_boot_grace_alert(amps, now)

        elif self._state == STATE_RUNNING:
            if is_below_off:
                self._stop_since_ms = now
                self._state = STATE_STOP_PENDING

        elif self._state == STATE_STOP_PENDING:
            if confirmed_run:
                # Recovered before ALERT_DELAY_SECONDS -> cancel silently
                self._stop_since_ms = None
                self._state = STATE_RUNNING
            elif self._stop_since_ms is not None:
                delay_ms = int(self._cfg.alert_delay_seconds) * 1000
                if self._clock.diff_ms(now, self._stop_since_ms) >= delay_ms:
                    self._send_stopped_alert(amps, now)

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
                # Dropped back below RUN_OFF_AMPS before RECOVERY_SECONDS elapsed
                self._recovery_since_ms = None
                self._consecutive_run_count = 0
                self._state = STATE_STOPPED_ALERTED
            elif self._recovery_since_ms is not None:
                recovery_ms = int(self._cfg.recovery_seconds) * 1000
                if self._clock.diff_ms(now, self._recovery_since_ms) >= recovery_ms:
                    self._send_recovered(amps, now)

        self._maybe_send_daily_alive(amps, now)
        return self._state
