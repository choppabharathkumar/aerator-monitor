"""
Pure-Python multi-channel coordinator for up to 4 independent aerators.
"""

from core.alert_batcher import AlertBatcher
from core.interfaces import IClock, INotifier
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
    """Holds one aerator channel's sensor, state machine, and fault state."""

    def __init__(
        self,
        name: str,
        label: str,
        pin: int,
        enabled: bool,
        sensor,
        machine: AeratorStateMachine,
        pond_name: str,
    ) -> None:
        self.name = name
        self.label = label
        self.pin = pin
        self.enabled = enabled
        self.sensor = sensor
        self.machine = machine
        self.pond_name = pond_name
        self.fault_active = False
        self.fault_reported = False
        self.last_raw_amps = 0.0


class MultiChannelMonitor:
    """Manages independent per-channel state machines, fault isolation, and alert grouping."""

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
    ) -> None:
        self._clock = clock
        self._notifier = notifier
        self._pond_name = pond_name
        self._batcher = AlertBatcher(
            clock=clock,
            notifier=notifier,
            pond_name=pond_name,
            group_window_seconds=group_window_seconds,
        )
        self._slots = []
        self._enabled_indices = []

    def add_channel(
        self,
        name: str,
        pin: int,
        enabled: bool,
        sensor,
        cfg: MonitorConfig,
        label: str = "",
    ) -> ChannelSlot:
        """Register one channel (disabled channels are stored for status display only)."""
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

        slot = ChannelSlot(
            name=name,
            label=label,
            pin=pin,
            enabled=enabled,
            sensor=sensor,
            machine=machine,
            pond_name=cfg.pond_name,
        )
        self._slots.append(slot)
        return slot

    def enabled_indices(self):
        """Return list of indices for enabled channels."""
        return list(self._enabled_indices)

    def slots(self):
        """Return all channel slots (enabled and disabled)."""
        return self._slots

    def batcher(self) -> AlertBatcher:
        """Return the underlying AlertBatcher."""
        return self._batcher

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
        print("[WARN] Sensor problem on {}: {}".format(title, reason))
        slot.fault_active = True
        if not slot.fault_reported:
            slot.fault_reported = True
            msg = "ALERT: Sensor problem on {}. {}".format(title, slot.pond_name)
            self._batcher.enqueue("SENSOR_FAULT", slot.name, slot.label, msg)

    def step_channel(self, slot_index: int) -> None:
        """
        Read and update a single enabled channel cleanly.

        Any exception or invalid reading on one channel is isolated, logged,
        and reported once without disturbing the other channels.
        """
        slot = self._slots[slot_index]
        if not slot.enabled or slot.machine is None:
            return

        try:
            raw_amps = slot.sensor.read_amps()
            if not slot.sensor.is_valid():
                self._report_sensor_fault(slot, "invalid sample")
                return
        except Exception as exc:
            self._report_sensor_fault(slot, str(exc))
            return

        slot.fault_active = False
        slot.fault_reported = False
        slot.last_raw_amps = raw_amps
        slot.machine.update_with_reading(raw_amps)

    def update_all(self) -> None:
        """Step all enabled channels and flush any due grouped alerts."""
        for idx in self._enabled_indices:
            self.step_channel(idx)
        self._batcher.flush_due()

    def toggle_arm_all(self) -> str:
        """
        Shared button action: if any channel is armed, disarm all; else re-arm all.
        """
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
        """Choose the highest-priority LED state across all enabled channels."""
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
        """Format a single-line summary covering all 4 channels for Serial."""
        parts = []
        for slot in self._slots:
            if not slot.enabled:
                parts.append("A{}: OFF".format(slot.name))
            elif slot.fault_active:
                parts.append("A{}: FAULT".format(slot.name))
            else:
                st = self._SHORT_STATES.get(slot.machine.state(), slot.machine.state())
                parts.append("A{}: {:.1f}A ({})".format(slot.name, slot.machine.filtered_amps(), st))
        parts.append("Pond: {}".format(self._pond_name))
        return " | ".join(parts)
