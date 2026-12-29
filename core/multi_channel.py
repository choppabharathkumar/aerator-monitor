"""
Pure-Python multi-channel coordinator for up to 4 independent aerators/shared wires.
"""

from core.alert_batcher import AlertBatcher
from core.baseline_store import is_valid_baseline_payload, validate_loaded_baselines
from core.interfaces import IBaselineStore, IClock, INotifier
from core.learn_manager import LearnManager
from core.monitor_config import MonitorConfig
from core.state_machine import (
    AeratorStateMachine,
    STATE_BOOT,
    STATE_DISARMED,
    STATE_RECOVERY_PENDING,
    STATE_RUNNING,
    STATE_STOPPED_ALERTED,
    STATE_STOP_PENDING,
)


class ChannelSlot:
    """Holds one aerator/wire channel's sensor, state machine, and fault state."""

    def __init__(
        self,
        name: str,
        label: str,
        pin: int,
        enabled: bool,
        sensor,
        machine: AeratorStateMachine,
        pond_name: str,
        serial_name: str = "",
    ) -> None:
        self.name = name
        self.label = label
        self.serial_name = str(serial_name) if serial_name else ""
        self.pin = pin
        self.enabled = enabled
        self.sensor = sensor
        self.machine = machine
        self.pond_name = pond_name
        self.fault_active = False
        self.fault_reported = False
        self.fault_streak = 0
        self.valid_streak = 0
        self.fault_last_sms_ms = None
        self.fault_reason_text = ""
        self.last_raw_amps = 0.0


class MultiChannelMonitor:
    """Manages independent per-channel state machines, learning, fault isolation, and grouping."""

    _SHORT_STATES = {
        STATE_BOOT: "BOOT",
        STATE_DISARMED: "DISARMED",
        STATE_RUNNING: "RUN",
        STATE_STOP_PENDING: "STOP_P",
        STATE_STOPPED_ALERTED: "ALERT",
        STATE_RECOVERY_PENDING: "REC_P",
    }

    def __init__(
        self,
        clock: IClock,
        notifier: INotifier,
        pond_name: str = "Pond1",
        group_window_seconds: int = 5,
        baseline_store: IBaselineStore = None,
        learn_seconds: int = 20,
        learn_stability_pct: float = 10.0,
        min_learn_amps: float = 0.5,
        learn_sanity_pct: float = 40.0,
        relearn_diff_pct: float = 25.0,
        relearn_confirm_seconds: int = 30,
        fault_debounce_samples: int = 3,
        fault_recover_samples: int = 5,
        fault_cooldown_minutes: int = 60,
        observe_only: bool = False,
    ) -> None:
        self._clock = clock
        self._notifier = notifier
        self._pond_name = pond_name
        self._store = baseline_store
        self._observe_only = bool(observe_only)
        self._baseline_storage_error = False
        self._min_learn_amps = float(min_learn_amps)
        self._fault_debounce = max(1, int(fault_debounce_samples))
        self._fault_recover = max(1, int(fault_recover_samples))
        self._fault_cooldown_ms = max(0, int(fault_cooldown_minutes)) * 60000
        if self._observe_only:
            print("[OBS] Observation mode active (OBSERVE_ONLY=True): operational alerts and calls suppressed.")
        self._batcher = AlertBatcher(
            clock=clock,
            notifier=notifier,
            pond_name=pond_name,
            group_window_seconds=group_window_seconds,
        )
        self._learn = LearnManager(
            clock=clock,
            notifier=notifier,
            baseline_store=baseline_store,
            learn_seconds=learn_seconds,
            stability_pct=learn_stability_pct,
            min_learn_amps=min_learn_amps,
            sanity_pct=learn_sanity_pct,
            relearn_diff_pct=relearn_diff_pct,
            confirm_seconds=relearn_confirm_seconds,
        )
        self._slots = []
        self._enabled_indices = []
        self._disabled_count = 0
        self._boot_warned_no_baseline = False

    def _slot_display_name(self, slot: ChannelSlot, single_enabled=None) -> str:
        eff_serial = slot.serial_name or (
            slot.machine._cfg.serial_name if slot.machine is not None else ""
        )
        if eff_serial:
            return eff_serial
        if single_enabled is None:
            single_enabled = len(self._enabled_indices) == 1
        if single_enabled and slot.machine is not None and slot.machine._cfg.mode == "level":
            return "MAIN"
        return "A{}".format(slot.name)

    def add_channel(
        self,
        name: str,
        pin: int,
        enabled: bool,
        sensor,
        cfg: MonitorConfig,
        label: str = "",
        serial_name: str = "",
    ) -> ChannelSlot:
        """Register one channel (disabled channels are hidden from status & boot lines)."""
        machine = None
        if enabled:
            machine = AeratorStateMachine(
                clock=self._clock,
                sensor=sensor,
                notifier=self._notifier,
                cfg=cfg,
                alert_sink=self._batcher.enqueue,
            )
            self._enabled_indices.append(len(self._slots))
        else:
            self._disabled_count += 1

        eff_serial = str(serial_name) if serial_name else cfg.serial_name
        slot = ChannelSlot(
            name=name,
            label=label,
            pin=pin,
            enabled=enabled,
            sensor=sensor,
            machine=machine,
            pond_name=cfg.pond_name,
            serial_name=eff_serial,
        )
        self._slots.append(slot)
        if enabled:
            disp = eff_serial or ("MAIN" if cfg.mode == "level" else "A{}".format(name))
            print(
                "[Channel] {} (GPIO{}, mode={}, {} units) -> ENABLED | run_on={:.1f}A, run_off={:.1f}A, hint={} ({})".format(
                    disp,
                    pin,
                    cfg.mode,
                    cfg.units,
                    cfg.run_on_amps,
                    cfg.run_off_amps,
                    cfg.normal_amps_hint,
                    cfg.threshold_source,
                )
            )
            if cfg.mode == "level" and cfg.max_amps <= 0.0:
                print(
                    "[WARN] {}: MAX_AMPS is not set (0.0A). Set MAX_AMPS in config.py from main breaker/cable rating.".format(
                        disp
                    )
                )
        return slot

    def log_disabled_channels(self) -> int:
        """Print a single boot line summarizing hidden disabled channels."""
        if self._disabled_count > 0:
            print("Disabled channels hidden: {}".format(self._disabled_count))
        return self._disabled_count

    def load_stored_baselines(self) -> dict:
        """Load & strictly validate baselines from `IBaselineStore`, with `.bak` recovery."""
        if self._store is None:
            return {}

        expected_units = {}
        expected_modes = {}
        for idx in self._enabled_indices:
            slot = self._slots[idx]
            expected_units[slot.name] = slot.machine._cfg.units
            expected_modes[slot.name] = slot.machine._cfg.mode

        def _strict_validator(payload) -> bool:
            return is_valid_baseline_payload(
                payload,
                expected_units_by_channel=expected_units,
                min_learn_amps=self._min_learn_amps,
                expected_modes_by_channel=expected_modes,
            )

        try:
            raw = self._store.load(validator=_strict_validator)
        except TypeError:
            raw = self._store.load()

        load_err_fn = getattr(self._store, "last_load_error", None)
        load_err = load_err_fn() if load_err_fn is not None else None
        self._baseline_storage_error = bool(load_err)
        if self._baseline_storage_error:
            print(
                "[ERROR] Baseline storage invalid ({}) on both primary and backup; "
                "entering safe no-baseline monitoring (will NOT auto-learn replacement).".format(load_err)
            )

        valid = validate_loaded_baselines(
            raw,
            expected_units,
            min_learn_amps=self._min_learn_amps,
            expected_modes_by_channel=expected_modes,
        )
        self._learn.seed_stored_baselines(valid)

        for idx in self._enabled_indices:
            slot = self._slots[idx]
            entry = valid.get(slot.name)
            if entry is not None:
                slot.machine.apply_learned_baseline(
                    entry["baseline_amps"],
                    units=entry["units"],
                    reset_to_running=False,
                    confirmed_baseline_amps=entry.get("confirmed_baseline_amps", entry["baseline_amps"]),
                )
                print(
                    "[BOOT] {} loaded baseline {:.1f}A (mode={}, {} units)".format(
                        self._slot_display_name(slot), entry["baseline_amps"], entry["mode"], entry["units"]
                    )
                )
        return valid

    def has_baseline_storage_error(self) -> bool:
        """Return True if stored baselines failed validation on both primary and `.bak`."""
        return self._baseline_storage_error

    def _slot_is_observe_only(self, slot: ChannelSlot) -> bool:
        return self._observe_only or bool(slot.machine is not None and slot.machine._cfg.observe_only)

    def notify_missing_baselines(self) -> list:
        """
        At boot:
        - In "level" mode without baseline: send ONE SMS "No baseline learned. Press LEARN."
        - In "threshold" mode with units > 1 and no baseline: send "Wire N: no baseline learned. Press LEARN."
        """
        if self._boot_warned_no_baseline:
            return []
        self._boot_warned_no_baseline = True
        warned = []
        for idx in self._enabled_indices:
            slot = self._slots[idx]
            if not slot.machine.has_baseline():
                if slot.machine._cfg.mode == "level":
                    msg = "No baseline learned. Press LEARN."
                    print("[WARN] {}: {}".format(self._slot_display_name(slot), msg))
                    self._notifier.send_alert(msg)
                    warned.append(slot.name)
                elif slot.machine._cfg.units > 1:
                    msg = "Wire {}: no baseline learned. Press LEARN.".format(slot.name)
                    print("[WARN] {}: no baseline learned. Press LEARN.".format(self._slot_display_name(slot)))
                    self._notifier.send_alert(msg)
                    warned.append(slot.name)
        return warned

    def notify_missing_multiunit_baselines(self) -> list:
        """Backward-compatible alias for `notify_missing_baselines()`."""
        return self.notify_missing_baselines()

    def enabled_indices(self):
        return list(self._enabled_indices)

    def slots(self):
        return self._slots

    def batcher(self) -> AlertBatcher:
        return self._batcher

    def learn_manager(self) -> LearnManager:
        return self._learn

    def trigger_learn(self) -> str:
        """Trigger learning (or confirm a >25% baseline change)."""
        return self._learn.trigger_learn(self._slots, self._enabled_indices, self._batcher)

    def emit_boot_online(self, reset_reason: str = "UNKNOWN") -> bool:
        """Emit startup online banner once with reset reason (<= 160 ASCII chars)."""
        any_armed = any(
            self._slots[i].machine.state() != STATE_DISARMED
            for i in self._enabled_indices
        )
        msg = "Aerator Monitor online. Signal: {}. {}. Reset: {}.".format(
            self._notifier.signal_strength(),
            "Armed" if any_armed else "Disarmed",
            reset_reason,
        )
        return self._notifier.send_alert(msg)

    def format_offline_recovery_sms(self, offline_ms: int) -> str:
        """Build ONE consolidated SMS describing current level, state, and offline minutes."""
        off_min = max(1, int(round(float(offline_ms) / 60000.0)))
        single_enabled = len(self._enabled_indices) == 1
        summaries = []
        for idx in self._enabled_indices:
            slot = self._slots[idx]
            disp = self._slot_display_name(slot, single_enabled=single_enabled)
            if slot.fault_active:
                summaries.append("{}:FAULT".format(disp))
            else:
                st = self._SHORT_STATES.get(slot.machine.state(), slot.machine.state())
                summaries.append("{}:{:.1f}A({})".format(disp, slot.machine.filtered_amps(), st))
        body = ", ".join(summaries) if summaries else "No channels"
        msg = "Modem back online ({} min offline). {}. {}".format(off_min, body, self._pond_name)
        if len(msg) > 160:
            msg = msg[:157] + "..."
        return msg

    def _handle_fault_sample(self, slot: ChannelSlot, reason: str) -> None:
        slot.valid_streak = 0
        slot.fault_streak += 1
        slot.fault_reason_text = reason
        if slot.fault_streak < self._fault_debounce:
            return

        serial_title = self._slot_display_name(slot)
        if not slot.fault_active:
            print("[WARN] Sensor problem on {}: {}".format(serial_title, reason))
        slot.fault_active = True

        now = self._clock.now_ms()
        cooldown_ok = (
            slot.fault_last_sms_ms is None
            or self._clock.diff_ms(now, slot.fault_last_sms_ms) >= self._fault_cooldown_ms
        )
        if (not slot.fault_reported) and cooldown_ok:
            slot.fault_reported = True
            slot.fault_last_sms_ms = now
            if self._slot_is_observe_only(slot):
                return
            if serial_title and not serial_title.startswith("A"):
                title = "{} ({})".format(serial_title, slot.label) if slot.label else serial_title
            else:
                title = "Aerator {} ({})".format(slot.name, slot.label) if slot.label else "Aerator {}".format(slot.name)
            msg = "ALERT: Sensor problem on {}. {}".format(title, slot.pond_name)
            self._batcher.enqueue("SENSOR_FAULT", slot.name, slot.label, msg)

    def _handle_valid_sample(self, slot: ChannelSlot) -> None:
        slot.fault_streak = 0
        if not slot.fault_active:
            slot.valid_streak = 0
            return

        slot.valid_streak += 1
        if slot.valid_streak < self._fault_recover:
            return

        serial_title = self._slot_display_name(slot)
        print("[WARN] Sensor recovered on {}".format(serial_title))
        was_reported = slot.fault_reported
        slot.fault_active = False
        slot.fault_reported = False
        slot.valid_streak = 0
        slot.fault_reason_text = ""

        if was_reported:
            if self._slot_is_observe_only(slot):
                return
            if serial_title and not serial_title.startswith("A"):
                title = "{} ({})".format(serial_title, slot.label) if slot.label else serial_title
            else:
                title = "Aerator {} ({})".format(slot.name, slot.label) if slot.label else "Aerator {}".format(slot.name)
            msg = "OK: Sensor recovered on {}. {}".format(title, slot.pond_name)
            self._batcher.enqueue("SENSOR_RECOVERED", slot.name, slot.label, msg)

    def step_channel(self, slot_index: int) -> None:
        """Read and update a single enabled channel (collecting learn samples if LEARNING)."""
        slot = self._slots[slot_index]
        if not slot.enabled or slot.machine is None:
            return

        learning = self._learn.is_learning()
        confirming = self._learn.state() == LearnManager.STATE_CONFIRM_PENDING
        try:
            raw_amps = slot.sensor.read_amps()
            if not slot.sensor.is_valid():
                reason_fn = getattr(slot.sensor, "fault_reason", None)
                reason = reason_fn() if reason_fn is not None else ""
                reason = reason or "invalid sample"
                if learning:
                    self._learn.record_sample(slot.name, 0.0, valid=False)
                else:
                    if confirming:
                        self._learn.record_confirm_sample(slot.name, 0.0, valid=False)
                    self._handle_fault_sample(slot, reason)
                return
        except Exception as exc:
            if learning:
                self._learn.record_sample(slot.name, 0.0, valid=False)
            else:
                if confirming:
                    self._learn.record_confirm_sample(slot.name, 0.0, valid=False)
                self._handle_fault_sample(slot, str(exc))
            return

        self._handle_valid_sample(slot)
        slot.last_raw_amps = raw_amps

        if learning:
            self._learn.record_sample(slot.name, raw_amps, valid=True)
        else:
            if confirming:
                self._learn.record_confirm_sample(slot.name, raw_amps, valid=True)
            prev_st = slot.machine.state()
            new_st = slot.machine.update_with_reading(raw_amps)
            if prev_st == STATE_BOOT and new_st == STATE_RUNNING:
                clear_fn = getattr(self._notifier, "clear_stale_restored", None)
                if clear_fn is not None:
                    clear_fn(slot.name)

    def tick_background(self) -> None:
        """Advance learn timers and alert batch flush."""
        self._learn.tick(self._slots, self._enabled_indices)
        if not self._learn.is_learning():
            self._batcher.flush_due()

    def update_all(self) -> None:
        """Step all enabled channels, learn manager, and flush any due grouped alerts."""
        for idx in self._enabled_indices:
            self.step_channel(idx)
        self.tick_background()

    def toggle_arm_all(self) -> str:
        """Shared button action: if any channel is armed, disarm all; else re-arm all."""
        if not self._enabled_indices:
            return STATE_DISARMED

        any_armed = any(
            self._slots[i].machine.state() != STATE_DISARMED
            for i in self._enabled_indices
        )
        if any_armed:
            self._batcher.clear()
            for idx in self._enabled_indices:
                self._slots[idx].machine.force_disarm()
            reset_fn = getattr(self._notifier, "reset_call_episode", None)
            if reset_fn is not None:
                reset_fn()
            return STATE_DISARMED

        for idx in self._enabled_indices:
            self._slots[idx].machine.force_rearm()
        reset_fn = getattr(self._notifier, "reset_call_episode", None)
        if reset_fn is not None:
            reset_fn()
        return STATE_BOOT

    def aggregate_led_state(self) -> str:
        """Choose the highest-priority LED state across learning & enabled channels."""
        if self._learn.is_learning():
            return "LEARNING"
        if not self._enabled_indices:
            return STATE_DISARMED

        states = [self._slots[i].machine.state() for i in self._enabled_indices]
        any_fault = any(self._slots[i].fault_active for i in self._enabled_indices)

        if STATE_STOPPED_ALERTED in states or any_fault:
            return STATE_STOPPED_ALERTED
        if STATE_STOP_PENDING in states:
            return STATE_STOP_PENDING
        if STATE_RECOVERY_PENDING in states:
            return STATE_RECOVERY_PENDING
        if all(st == STATE_DISARMED for st in states):
            return STATE_DISARMED
        if STATE_BOOT in states:
            return STATE_BOOT
        return STATE_RUNNING

    def format_status_line(self) -> str:
        """Format a single-line Serial summary covering only ENABLED channels."""
        parts = []
        single_enabled = len(self._enabled_indices) == 1
        for idx in self._enabled_indices:
            slot = self._slots[idx]
            disp = self._slot_display_name(slot, single_enabled=single_enabled)
            if slot.fault_active:
                parts.append("{}: FAULT".format(disp))
            else:
                st = self._SHORT_STATES.get(slot.machine.state(), slot.machine.state())
                if slot.machine.boot_diag_active():
                    st = "BOOT<{:.1f}A".format(slot.machine.start_threshold())
                no_base = "|NO_BASE" if (
                    (slot.machine._cfg.mode == "level" or slot.machine._cfg.units > 1)
                    and not slot.machine.has_baseline()
                ) else ""
                unsaved = "|UNSAVED" if self._learn.has_unsaved_baseline() else ""
                amps_shown = slot.last_raw_amps if self._learn.is_learning() else slot.machine.filtered_amps()
                parts.append("{}: {:.1f}A ({}{}{})".format(disp, amps_shown, st, no_base, unsaved))
        if self._learn.is_learning():
            parts.append("LEARNING")
        if self._observe_only or any(
            self._slots[i].machine is not None and self._slots[i].machine._cfg.observe_only
            for i in self._enabled_indices
        ):
            parts.append("OBSERVE_ONLY")
        parts.append("Pond: {}".format(self._pond_name))
        return " | ".join(parts)
