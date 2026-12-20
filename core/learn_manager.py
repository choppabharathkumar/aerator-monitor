"""
Pure-Python learned baseline manager for shared-wire aerator monitoring.

Handles:
- Safety refusal if DISARMED or any channel is in alert/fault state
- Non-blocking LEARN_SECONDS (20 s) sampling across all enabled channels
- Stability (<= 10% spread) and minimum current (>= 0.5 A) validation
- Optional expected_unit_amps (> 40%) sanity warning
- Re-learn safety (> 25% diff from existing baseline requires confirmation within 30 s + .bak backup)
- Atomic persistence via IBaselineStore
"""

from core.baseline_store import build_baseline_payload
from core.interfaces import IBaselineStore, IClock, INotifier
from core.state_machine import (
    STATE_DISARMED,
    STATE_RECOVERY_PENDING,
    STATE_STOPPED_ALERTED,
    STATE_STOP_PENDING,
)


def _median(values) -> float:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


class LearnManager:
    """Coordinates non-blocking baseline learning and safe re-learn confirmation."""

    STATE_IDLE = "IDLE"
    STATE_LEARNING = "LEARNING"
    STATE_CONFIRM_PENDING = "CONFIRM_PENDING"

    def __init__(
        self,
        clock: IClock,
        notifier: INotifier,
        baseline_store: IBaselineStore = None,
        learn_seconds: int = 20,
        stability_pct: float = 10.0,
        min_learn_amps: float = 0.5,
        sanity_pct: float = 40.0,
        relearn_diff_pct: float = 25.0,
        confirm_seconds: int = 30,
    ) -> None:
        self._clock = clock
        self._notifier = notifier
        self._store = baseline_store
        self._learn_ms = int(learn_seconds) * 1000
        self._stability_pct = float(stability_pct)
        self._min_learn_amps = float(min_learn_amps)
        self._sanity_pct = float(sanity_pct)
        self._relearn_diff_ratio = float(relearn_diff_pct) / 100.0
        self._confirm_ms = int(confirm_seconds) * 1000

        self._state = self.STATE_IDLE
        self._learn_start_ms = 0
        self._confirm_start_ms = 0
        self._samples = {}
        self._faults = {}
        self._pending_confirm = {}
        self._stored_baselines = {}
        self._last_rejections = {}

    def state(self) -> str:
        """Return IDLE, LEARNING, or CONFIRM_PENDING."""
        return self._state

    def is_learning(self) -> bool:
        """Return True while actively collecting 20 s baseline samples."""
        return self._state == self.STATE_LEARNING

    def last_rejections(self) -> dict:
        """Return `{channel_name: reason}` from the latest learn cycle."""
        return dict(self._last_rejections)

    def seed_stored_baselines(self, valid_baselines: dict) -> None:
        """Seed validated baselines loaded at boot."""
        self._stored_baselines = {
            str(k): {"baseline_amps": float(v["baseline_amps"]), "units": int(v["units"])}
            for k, v in valid_baselines.items()
        }

    def _can_start_learn(self, slots, enabled_indices) -> tuple:
        if not enabled_indices:
            return False, "no enabled channels"

        if all(slots[i].machine.state() == STATE_DISARMED for i in enabled_indices):
            return False, "device is DISARMED"

        blocked_states = (STATE_STOP_PENDING, STATE_STOPPED_ALERTED, STATE_RECOVERY_PENDING)
        for i in enabled_indices:
            slot = slots[i]
            if slot.fault_active:
                return False, "Wire {} has an active sensor fault".format(slot.name)
            if slot.machine.state() in blocked_states:
                return False, "Wire {} is in alert/recovery state ({})".format(
                    slot.name, slot.machine.state()
                )
        return True, ""

    def trigger_learn(self, slots, enabled_indices, batcher) -> str:
        """
        Handle LEARN button press (or test trigger).

        - If CONFIRM_PENDING (within 30 s): confirms and writes the >25% changed baselines.
        - Otherwise validates safety guards and starts a 20 s LEARNING window.
        """
        now = self._clock.now_ms()

        if self._state == self.STATE_CONFIRM_PENDING:
            if self._clock.diff_ms(now, self._confirm_start_ms) <= self._confirm_ms:
                self._commit_confirmed_baselines(slots, enabled_indices)
                return self._state
            # Expired before press -> drop pending and fall through to fresh learn
            self._pending_confirm = {}
            self._state = self.STATE_IDLE

        if self._state == self.STATE_LEARNING:
            return self._state

        ok, reason = self._can_start_learn(slots, enabled_indices)
        if not ok:
            print("[LEARN] Refused: {}".format(reason))
            return self._state

        # Suspend alerts during learning window
        batcher.clear()
        self._samples = {slots[i].name: [] for i in enabled_indices}
        self._faults = {slots[i].name: False for i in enabled_indices}
        self._last_rejections = {}
        self._learn_start_ms = now
        self._state = self.STATE_LEARNING
        print("[LEARN] Started {}s baseline measurement for {} channels...".format(
            self._learn_ms // 1000, len(enabled_indices)
        ))
        return self._state

    def record_sample(self, slot_name: str, amps: float, valid: bool = True) -> None:
        """Record one sample during an active LEARNING window."""
        if self._state != self.STATE_LEARNING:
            return
        if slot_name not in self._samples:
            return
        if not valid:
            self._faults[slot_name] = True
            return
        self._samples[slot_name].append(float(amps))

    def _report_accepted(self, slot, b_amps: float, units: int) -> None:
        unit_amps = b_amps / float(units)
        aerator_word = "aerator" if units == 1 else "aerators"
        msg = "Learned Wire {}: {:.1f}A for {} {} ({:.1f}A each)".format(
            slot.name, b_amps, units, aerator_word, unit_amps
        )
        exp = slot.machine._cfg.expected_unit_amps
        if exp is not None and float(exp) > 0.0:
            diff_ratio = abs(unit_amps - float(exp)) / float(exp)
            if diff_ratio > (self._sanity_pct / 100.0):
                print(
                    "[WARN] Wire {} unit {:.1f}A differs >{}% from expected {:.1f}A!".format(
                        slot.name, unit_amps, int(self._sanity_pct), float(exp)
                    )
                )
                warn_suffix = " WARN: differs >{}% from expected {:.1f}A!".format(
                    int(self._sanity_pct), float(exp)
                )
                if len(msg + warn_suffix) <= 160:
                    msg += warn_suffix

        print("[LEARN] {}".format(msg))
        self._notifier.send_alert(msg)

    def _save_store(self, create_backup: bool) -> None:
        if self._store is None:
            return
        payload = build_baseline_payload(self._stored_baselines)
        self._store.save(payload, create_backup=create_backup)

    def _commit_confirmed_baselines(self, slots, enabled_indices) -> None:
        by_name = {slots[i].name: slots[i] for i in enabled_indices}
        for name, item in self._pending_confirm.items():
            slot = by_name.get(name)
            if slot is None:
                continue
            b_amps = item["baseline_amps"]
            units = item["units"]
            self._stored_baselines[name] = {"baseline_amps": b_amps, "units": units}
            slot.machine.apply_learned_baseline(b_amps, units=units, reset_to_running=True)
            self._report_accepted(slot, b_amps, units)

        self._save_store(create_backup=True)
        self._pending_confirm = {}
        self._state = self.STATE_IDLE

    def _finish_learning(self, slots, enabled_indices) -> None:
        accepted_any = False
        had_existing_store = len(self._stored_baselines) > 0
        self._pending_confirm = {}

        for i in enabled_indices:
            slot = slots[i]
            name = slot.name
            units = max(1, int(slot.machine._cfg.units))
            samples = self._samples.get(name, [])

            if self._faults.get(name, False):
                reason = "sensor fault during learn"
                self._last_rejections[name] = reason
                print("[LEARN] Wire {} rejected: {}".format(name, reason))
                slot.machine.reset_after_learn()
                continue

            if len(samples) < 3:
                reason = "too few samples ({})".format(len(samples))
                self._last_rejections[name] = reason
                print("[LEARN] Wire {} rejected: {}".format(name, reason))
                slot.machine.reset_after_learn()
                continue

            med = _median(samples)
            if med < self._min_learn_amps:
                reason = "current too low ({:.2f}A < {:.2f}A)".format(med, self._min_learn_amps)
                self._last_rejections[name] = reason
                print("[LEARN] Wire {} rejected: {}".format(name, reason))
                slot.machine.reset_after_learn()
                continue

            spread_pct = ((max(samples) - min(samples)) / med) * 100.0
            if spread_pct > self._stability_pct:
                reason = "unstable readings (spread {:.1f}% > {:.1f}%)".format(
                    spread_pct, self._stability_pct
                )
                self._last_rejections[name] = reason
                print("[LEARN] Wire {} rejected: {}".format(name, reason))
                slot.machine.reset_after_learn()
                continue

            new_b = round(med, 2)
            old_entry = self._stored_baselines.get(name)
            if old_entry is not None:
                old_b = float(old_entry["baseline_amps"])
                # Condition 1: strict > 25% difference requires confirmation + .bak backup
                if old_b > 0.0 and (abs(new_b - old_b) / old_b) > self._relearn_diff_ratio:
                    self._pending_confirm[name] = {"baseline_amps": new_b, "units": units}
                    msg = "New baseline {:.1f}A, old {:.1f}A (Wire {}). Press LEARN again within 30 s to confirm".format(
                        new_b, old_b, name
                    )
                    print("[LEARN] {}".format(msg))
                    self._notifier.send_alert(msg)
                    slot.machine.reset_after_learn()
                    continue

            self._stored_baselines[name] = {"baseline_amps": new_b, "units": units}
            slot.machine.apply_learned_baseline(new_b, units=units, reset_to_running=True)
            self._report_accepted(slot, new_b, units)
            accepted_any = True

        if accepted_any:
            self._save_store(create_backup=had_existing_store)

        if self._pending_confirm:
            self._confirm_start_ms = self._clock.now_ms()
            self._state = self.STATE_CONFIRM_PENDING
        else:
            self._state = self.STATE_IDLE

    def tick(self, slots, enabled_indices) -> str:
        """Advance learning completion or confirmation timeout checks."""
        now = self._clock.now_ms()

        if self._state == self.STATE_LEARNING:
            if self._clock.diff_ms(now, self._learn_start_ms) >= self._learn_ms:
                self._finish_learning(slots, enabled_indices)

        elif self._state == self.STATE_CONFIRM_PENDING:
            if self._clock.diff_ms(now, self._confirm_start_ms) > self._confirm_ms:
                print("[LEARN] Re-learn confirmation timed out; keeping old baseline.")
                self._pending_confirm = {}
                self._state = self.STATE_IDLE

        return self._state
