"""
Pure-Python multi-channel coordinator for up to 4 independent aerators/shared wires.
"""

from core.alert_batcher import AlertBatcher
from core.baseline_store import validate_loaded_baselines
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
    ) -> None:
        self._clock = clock
        self._notifier = notifier
        self._pond_name = pond_name
        self._store = baseline_store
        self._min_learn_amps = float(min_learn_amps)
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
        """Load & validate baselines from `IBaselineStore` and apply to matching channels."""
        if self._store is None:
            return {}

        expected_units = {}
        expected_modes = {}
        for idx in self._enabled_indices:
            slot = self._slots[idx]
            expected_units[slot.name] = slot.machine._cfg.units
            expected_modes[slot.name] = slot.machine._cfg.mode

        raw = self._store.load()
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

    def emit_boot_online(self) -> bool:
        """Emit startup online banner once."""
        any_armed = any(
            self._slots[i].machine.state() != STATE_DISARMED
            for i in self._enabled_indices
        )
        msg = "Aerator Monitor online. Signal: {}. {}.".format(
            self._notifier.signal_strength(),
            "Armed" if any_armed else "Disarmed",
        )
        return self._notifier.send_alert(msg)

    def _report_sensor_fault(self, slot: ChannelSlot, reason: str) -> None:
        title = "Aerator {} ({})".format(slot.name, slot.label) if slot.label else "Aerator {}".format(slot.name)
        serial_title = self._slot_display_name(slot)
        print("[WARN] Sensor problem on {}: {}".format(serial_title, reason))
        slot.fault_active = True
        if not slot.fault_reported:
            slot.fault_reported = True
            msg = "ALERT: Sensor problem on {}. {}".format(title, slot.pond_name)
            self._batcher.enqueue("SENSOR_FAULT", slot.name, slot.label, msg)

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
                if learning:
                    self._learn.record_sample(slot.name, 0.0, valid=False)
                else:
                    if confirming:
                        self._learn.record_confirm_sample(slot.name, 0.0, valid=False)
                    self._report_sensor_fault(slot, "invalid sample")
                return
        except Exception as exc:
            if learning:
                self._learn.record_sample(slot.name, 0.0, valid=False)
            else:
                if confirming:
                    self._learn.record_confirm_sample(slot.name, 0.0, valid=False)
                self._report_sensor_fault(slot, str(exc))
            return

        slot.fault_active = False
        slot.fault_reported = False
        slot.last_raw_amps = raw_amps

        if learning:
            self._learn.record_sample(slot.name, raw_amps, valid=True)
        else:
            if confirming:
                self._learn.record_confirm_sample(slot.name, raw_amps, valid=True)
            slot.machine.update_with_reading(raw_amps)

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
            return STATE_DISARMED

        for idx in self._enabled_indices:
            self._slots[idx].machine.force_rearm()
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
                amps_shown = slot.last_raw_amps if self._learn.is_learning() else slot.machine.filtered_amps()
                parts.append("{}: {:.1f}A ({}{})".format(disp, amps_shown, st, no_base))
        if self._learn.is_learning():
            parts.append("LEARNING")
        parts.append("Pond: {}".format(self._pond_name))
        return " | ".join(parts)
