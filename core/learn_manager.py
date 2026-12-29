"""
Pure-Python learned baseline manager for shared-wire and adaptive level modes.

Handles:
- Safety refusal if DISARMED or any channel is in alert/fault state
- Non-blocking LEARN_SECONDS (20 s) sampling across all enabled channels
- Stability (<= 10% spread) and minimum current (>= 0.5 A) validation
- In "level" mode:
  * Higher than active baseline (or small lowering <= ALERT_DROP_AMPS) accepts immediately
  * Ratchet guard: cumulative lowering from the last CONFIRMED baseline > ALERT_DROP_AMPS
    requires pressing LEARN again within 30 s to confirm, keeping old baseline until confirmed
- In "threshold" shared-wire mode: > 25% diff requires 30 s confirmation
- Saves a .bak copy of previous baseline before overwriting; atomic persistence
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
    MAX_SMS_CHARS = 160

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
        self._confirm_samples = {}
        self._confirm_faults = {}
        self._pre_learn_states = {}
        self._pending_confirm = {}
        self._stored_baselines = {}
        self._last_rejections = {}
        self._batcher = None
        self._baseline_unsaved = False
        self._unsaved_notified = False
        self._last_save_attempt_ms = 0
        self._pending_save_backup = False

    def state(self) -> str:
        return self._state

    def is_learning(self) -> bool:
        return self._state == self.STATE_LEARNING

    def has_unsaved_baseline(self) -> bool:
        """Return True if the latest learned baseline has not yet written to flash."""
        return self._baseline_unsaved

    def last_rejections(self) -> dict:
        return dict(self._last_rejections)

    def seed_stored_baselines(self, valid_baselines: dict) -> None:
        self._stored_baselines = {
            str(k): {
                "baseline_amps": float(v["baseline_amps"]),
                "confirmed_baseline_amps": float(v.get("confirmed_baseline_amps", v["baseline_amps"])),
                "units": int(v.get("units", 1)),
                "mode": str(v.get("mode", "threshold")),
            }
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
            if slot.machine.state() == STATE_DISARMED:
                return False, "Wire {} is DISARMED".format(slot.name)
            if slot.machine.state() in blocked_states:
                # Level mode allows LEARN during active alerts/pending states; other modes refuse.
                if slot.machine._cfg.mode != "level":
                    return False, "Wire {} is in alert/recovery state ({})".format(
                        slot.name, slot.machine.state()
                    )
        return True, ""

    def _validate_confirm_press(self, slots, enabled_indices) -> tuple:
        """Condition 2: Verify 2nd press is armed, fault-free, >= MIN_LEARN_AMPS and stable."""
        by_name = {slots[i].name: slots[i] for i in enabled_indices}
        for name in self._pending_confirm:
            slot = by_name.get(name)
            if slot is None:
                continue
            if slot.machine.state() == STATE_DISARMED:
                return False, name, "device is DISARMED"
            if slot.fault_active or self._confirm_faults.get(name, False):
                return False, name, "sensor fault during confirm"

            c_samples = self._confirm_samples.get(name, [])
            if len(c_samples) >= 2:
                med = _median(c_samples)
                if med < self._min_learn_amps:
                    return False, name, "current too low ({:.2f}A < {:.2f}A)".format(
                        med, self._min_learn_amps
                    )
                spread_pct = ((max(c_samples) - min(c_samples)) / med) * 100.0
                if spread_pct > self._stability_pct:
                    return False, name, "unstable readings (spread {:.1f}% > {:.1f}%)".format(
                        spread_pct, self._stability_pct
                    )
            elif len(c_samples) == 1:
                if c_samples[0] < self._min_learn_amps:
                    return False, name, "current too low ({:.2f}A < {:.2f}A)".format(
                        c_samples[0], self._min_learn_amps
                    )
            elif slot.last_raw_amps is not None and slot.last_raw_amps < self._min_learn_amps:
                return False, name, "current too low ({:.2f}A < {:.2f}A)".format(
                    slot.last_raw_amps, self._min_learn_amps
                )
        return True, "", ""

    def trigger_learn(self, slots, enabled_indices, batcher) -> str:
        now = self._clock.now_ms()
        self._batcher = batcher

        if self._state == self.STATE_CONFIRM_PENDING:
            if self._clock.diff_ms(now, self._confirm_start_ms) <= self._confirm_ms:
                ok, fail_name, reason = self._validate_confirm_press(slots, enabled_indices)
                if not ok:
                    self._last_rejections[fail_name] = reason
                    print("[LEARN] Wire {} confirm rejected: {}".format(fail_name, reason))
                    self._pending_confirm = {}
                    self._confirm_samples = {}
                    self._confirm_faults = {}
                    self._state = self.STATE_IDLE
                    return self._state
                self._commit_confirmed_baselines(slots, enabled_indices)
                return self._state
            self._pending_confirm = {}
            self._confirm_samples = {}
            self._confirm_faults = {}
            self._state = self.STATE_IDLE

        if self._state == self.STATE_LEARNING:
            return self._state

        ok, reason = self._can_start_learn(slots, enabled_indices)
        if not ok:
            print("[LEARN] Refused: {}".format(reason))
            return self._state

        alert_states = (STATE_STOP_PENDING, STATE_STOPPED_ALERTED, STATE_RECOVERY_PENDING)
        self._pre_learn_states = {slots[i].name: slots[i].machine.state() for i in enabled_indices}
        any_level_alerted = any(
            slots[i].machine._cfg.mode == "level" and slots[i].machine.state() == STATE_STOPPED_ALERTED
            for i in enabled_indices
        )
        any_level_alert = any(
            slots[i].machine._cfg.mode == "level" and slots[i].machine.state() in alert_states
            for i in enabled_indices
        )
        if any_level_alerted:
            # Flush already-confirmed STOPPED_ALERTED alerts before entering 20s learn; never flush STOP_PENDING
            batcher.flush_now(kinds=("STOPPED", "REMINDER"))
        elif not any_level_alert:
            batcher.clear()

        self._samples = {slots[i].name: [] for i in enabled_indices}
        self._faults = {slots[i].name: False for i in enabled_indices}
        self._confirm_samples = {}
        self._confirm_faults = {}
        self._last_rejections = {}
        self._learn_start_ms = now
        self._state = self.STATE_LEARNING
        print("[LEARN] Started {}s baseline measurement for {} channels...".format(
            self._learn_ms // 1000, len(enabled_indices)
        ))
        return self._state

    def record_sample(self, slot_name: str, amps: float, valid: bool = True) -> None:
        if self._state != self.STATE_LEARNING:
            return
        if slot_name not in self._samples:
            return
        if not valid:
            self._faults[slot_name] = True
            return
        self._samples[slot_name].append(float(amps))

    def record_confirm_sample(self, slot_name: str, amps: float, valid: bool = True) -> None:
        if self._state != self.STATE_CONFIRM_PENDING:
            return
        if slot_name not in self._pending_confirm:
            return
        if not valid:
            self._confirm_faults[slot_name] = True
            return
        if slot_name not in self._confirm_samples:
            self._confirm_samples[slot_name] = []
        self._confirm_samples[slot_name].append(float(amps))

    def _log_accepted_and_format_item(
        self,
        slot,
        b_amps: float,
        units: int,
        old_b=None,
        alert_cleared: bool = False,
    ) -> dict:
        mode = slot.machine._cfg.mode
        if mode == "level":
            if alert_cleared:
                if old_b is not None:
                    diff = b_amps - float(old_b)
                    single_msg = "Learned {:.1f}A (was {:.1f}A, {:+.1f}A). Alert cleared. {}".format(
                        b_amps, float(old_b), diff, slot.pond_name
                    )
                else:
                    single_msg = "Learned {:.1f}A. Alert cleared. {}".format(
                        b_amps, slot.pond_name
                    )
            else:
                if old_b is not None:
                    diff = b_amps - float(old_b)
                    single_msg = "Learned {:.1f}A (was {:.1f}A, {:+.1f}A)".format(
                        b_amps, float(old_b), diff
                    )
                else:
                    single_msg = "Learned {:.1f}A".format(b_amps)
            print("[LEARN] {}".format(single_msg))
            return {
                "single": single_msg,
                "warn_text": "",
                "compact": "W{}:{:.1f}A".format(slot.name, b_amps),
            }

        unit_amps = b_amps / float(units)
        aerator_word = "aerator" if units == 1 else "aerators"
        single_msg = "Learned Wire {}: {:.1f}A for {} {} ({:.1f}A each)".format(
            slot.name, b_amps, units, aerator_word, unit_amps
        )
        warn_flag = False
        warn_text = ""

        exp = slot.machine._cfg.expected_unit_amps
        if exp is not None and float(exp) > 0.0:
            diff_ratio = abs(unit_amps - float(exp)) / float(exp)
            if diff_ratio > (self._sanity_pct / 100.0):
                warn_flag = True
                warn_text = "WARN: differs >{}% from expected {:.1f}A!".format(
                    int(self._sanity_pct), float(exp)
                )
                print(
                    "[WARN] Wire {} unit {:.1f}A differs >{}% from expected {:.1f}A!".format(
                        slot.name, unit_amps, int(self._sanity_pct), float(exp)
                    )
                )

        print("[LEARN] {}{}".format(single_msg, (" " + warn_text) if warn_flag else ""))

        label_tag = "({})".format(slot.label) if slot.label else ""
        compact = "W{}{}:{:.1f}A({}x{:.1f}A{})".format(
            slot.name,
            label_tag,
            b_amps,
            units,
            unit_amps,
            "!WARN" if warn_flag else "",
        )
        return {
            "single": single_msg,
            "warn_text": warn_text,
            "compact": compact,
        }

    def _emit_learned_sms(self, accepted_items) -> None:
        if not accepted_items:
            return

        if len(accepted_items) == 1:
            item = accepted_items[0]
            msg = item["single"]
            if item["warn_text"]:
                combined = "{} {}".format(msg, item["warn_text"])
                if len(combined) <= self.MAX_SMS_CHARS:
                    self._notifier.send_alert(combined)
                else:
                    self._notifier.send_alert(msg)
                    self._notifier.send_alert("Wire {}: {}".format(item["name"], item["warn_text"]))
            else:
                self._notifier.send_alert(msg)
            return

        prefix = "Learned "
        chunks = []
        current = ""
        for item in accepted_items:
            piece = item["compact"]
            candidate = (current + ", " + piece) if current else (prefix + piece)
            if len(candidate) <= self.MAX_SMS_CHARS:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = prefix + piece
        if current:
            chunks.append(current)

        for chunk in chunks:
            self._notifier.send_alert(chunk)

    def _save_store(self, create_backup: bool) -> bool:
        if self._store is None:
            self._baseline_unsaved = False
            return True
        self._last_save_attempt_ms = self._clock.now_ms()
        payload = build_baseline_payload(self._stored_baselines)
        ok = False
        try:
            ok = bool(self._store.save(payload, create_backup=create_backup))
        except Exception as exc:
            print("[LEARN] ERROR saving baseline store: {}".format(exc))
            ok = False

        if ok:
            if self._baseline_unsaved:
                print("[LEARN] Unsaved baseline written to flash on retry.")
            self._baseline_unsaved = False
            self._unsaved_notified = False
            self._pending_save_backup = False
            return True

        self._baseline_unsaved = True
        self._pending_save_backup = bool(self._pending_save_backup or create_backup)
        print("[WARN] Baseline NOT saved to flash; keeping in memory and retrying.")
        if not self._unsaved_notified:
            self._unsaved_notified = True
            self._notifier.send_alert("Baseline NOT saved to flash")
        return False

    def _commit_confirmed_baselines(self, slots, enabled_indices) -> None:
        by_name = {slots[i].name: slots[i] for i in enabled_indices}
        alert_states = (STATE_STOP_PENDING, STATE_STOPPED_ALERTED, STATE_RECOVERY_PENDING)
        accepted_items = []
        cleared_any_alert = False
        for name, item in self._pending_confirm.items():
            slot = by_name.get(name)
            if slot is None:
                continue
            b_amps = item["baseline_amps"]
            conf_b = item["confirmed_baseline_amps"]
            units = item["units"]
            mode = item["mode"]
            old_b = item.get("old_b")
            was_in_alert = bool(
                item.get("was_in_alert", False) or (slot.machine.state() in alert_states)
            )
            if mode == "level" and was_in_alert:
                cleared_any_alert = True

            self._stored_baselines[name] = {
                "baseline_amps": b_amps,
                "confirmed_baseline_amps": conf_b,
                "units": units,
                "mode": mode,
            }
            slot.machine.apply_learned_baseline(
                b_amps,
                units=units,
                reset_to_running=True,
                confirmed_baseline_amps=conf_b,
            )
            info = self._log_accepted_and_format_item(
                slot,
                b_amps,
                units,
                old_b=old_b,
                alert_cleared=(mode == "level" and was_in_alert),
            )
            info["name"] = name
            accepted_items.append(info)

        if cleared_any_alert and self._batcher is not None:
            self._batcher.clear()

        self._save_store(create_backup=True)
        self._emit_learned_sms(accepted_items)
        self._pending_confirm = {}
        self._confirm_samples = {}
        self._confirm_faults = {}
        self._pre_learn_states = {}
        self._state = self.STATE_IDLE

    def _finish_learning(self, slots, enabled_indices) -> None:
        accepted_items = []
        had_existing_store = len(self._stored_baselines) > 0
        self._pending_confirm = {}
        alert_states = (STATE_STOP_PENDING, STATE_STOPPED_ALERTED, STATE_RECOVERY_PENDING)
        cleared_any_alert = False

        for i in enabled_indices:
            slot = slots[i]
            name = slot.name
            mode = slot.machine._cfg.mode
            units = max(1, int(slot.machine._cfg.units))
            samples = self._samples.get(name, [])
            was_in_alert = (
                self._pre_learn_states.get(name) in alert_states
                or slot.machine.state() in alert_states
            )

            def _preserve_or_reset() -> None:
                # Condition 1 & 2: keep active level-mode alert & reminders intact on reject/confirm-pending
                if mode == "level" and was_in_alert:
                    return
                slot.machine.reset_after_learn()

            if self._faults.get(name, False):
                reason = "sensor fault during learn"
                self._last_rejections[name] = reason
                print("[LEARN] Wire {} rejected: {}".format(name, reason))
                _preserve_or_reset()
                continue

            if len(samples) < 3:
                reason = "too few samples ({})".format(len(samples))
                self._last_rejections[name] = reason
                print("[LEARN] Wire {} rejected: {}".format(name, reason))
                _preserve_or_reset()
                continue

            med = _median(samples)
            if med < self._min_learn_amps:
                reason = "current too low ({:.2f}A < {:.2f}A)".format(med, self._min_learn_amps)
                self._last_rejections[name] = reason
                print("[LEARN] Wire {} rejected: {}".format(name, reason))
                _preserve_or_reset()
                continue

            spread_pct = ((max(samples) - min(samples)) / med) * 100.0
            if spread_pct > self._stability_pct:
                reason = "unstable readings (spread {:.1f}% > {:.1f}%)".format(
                    spread_pct, self._stability_pct
                )
                self._last_rejections[name] = reason
                print("[LEARN] Wire {} rejected: {}".format(name, reason))
                _preserve_or_reset()
                continue

            new_b = round(med, 2)
            old_entry = self._stored_baselines.get(name)
            old_b = float(old_entry["baseline_amps"]) if old_entry is not None else None
            conf_b = (
                float(old_entry.get("confirmed_baseline_amps", old_b))
                if old_entry is not None
                else None
            )

            if mode == "level":
                if old_b is not None and conf_b is not None:
                    # Ratchet guard: measure lowering against the last CONFIRMED baseline
                    if (conf_b - new_b) > slot.machine._cfg.alert_drop_amps:
                        self._pending_confirm[name] = {
                            "baseline_amps": new_b,
                            "confirmed_baseline_amps": new_b,
                            "old_b": old_b,
                            "units": 1,
                            "mode": "level",
                            "was_in_alert": was_in_alert,
                        }
                        self._confirm_samples[name] = []
                        self._confirm_faults[name] = False
                        if was_in_alert:
                            msg = "Learn would LOWER normal from {:.1f} to {:.1f} & clear alert. Press LEARN again within 30 s to confirm".format(
                                conf_b, new_b
                            )
                        else:
                            msg = "Learn would LOWER normal from {:.1f} to {:.1f}. Press LEARN again within 30 s to confirm".format(
                                conf_b, new_b
                            )
                        print("[LEARN] {}".format(msg))
                        self._notifier.send_alert(msg)
                        _preserve_or_reset()
                        continue
                    new_conf = new_b if new_b > conf_b else conf_b
                else:
                    new_conf = new_b

                if was_in_alert:
                    cleared_any_alert = True

                self._stored_baselines[name] = {
                    "baseline_amps": new_b,
                    "confirmed_baseline_amps": new_conf,
                    "units": 1,
                    "mode": "level",
                }
                slot.machine.apply_learned_baseline(
                    new_b,
                    units=1,
                    reset_to_running=True,
                    confirmed_baseline_amps=new_conf,
                )
                info = self._log_accepted_and_format_item(
                    slot,
                    new_b,
                    1,
                    old_b=old_b,
                    alert_cleared=was_in_alert,
                )
                info["name"] = name
                accepted_items.append(info)
                continue

            # Standard shared-wire / threshold mode (> 25% diff check)
            if old_b is not None and old_b > 0.0 and (abs(new_b - old_b) / old_b) > self._relearn_diff_ratio:
                self._pending_confirm[name] = {
                    "baseline_amps": new_b,
                    "confirmed_baseline_amps": new_b,
                    "old_b": old_b,
                    "units": units,
                    "mode": mode,
                    "was_in_alert": False,
                }
                self._confirm_samples[name] = []
                self._confirm_faults[name] = False
                msg = "New baseline {:.1f}A, old {:.1f}A (Wire {}). Press LEARN again within 30 s to confirm".format(
                    new_b, old_b, name
                )
                print("[LEARN] {}".format(msg))
                self._notifier.send_alert(msg)
                slot.machine.reset_after_learn()
                continue

            self._stored_baselines[name] = {
                "baseline_amps": new_b,
                "confirmed_baseline_amps": new_b,
                "units": units,
                "mode": mode,
            }
            slot.machine.apply_learned_baseline(
                new_b,
                units=units,
                reset_to_running=True,
                confirmed_baseline_amps=new_b,
            )
            info = self._log_accepted_and_format_item(slot, new_b, units, old_b=old_b)
            info["name"] = name
            accepted_items.append(info)

        if cleared_any_alert and self._batcher is not None:
            self._batcher.clear()

        if accepted_items:
            self._save_store(create_backup=had_existing_store)
            self._emit_learned_sms(accepted_items)

        if self._pending_confirm:
            self._confirm_start_ms = self._clock.now_ms()
            self._state = self.STATE_CONFIRM_PENDING
        else:
            self._pre_learn_states = {}
            self._state = self.STATE_IDLE

    def tick(self, slots, enabled_indices) -> str:
        now = self._clock.now_ms()

        if self._state == self.STATE_LEARNING:
            if self._clock.diff_ms(now, self._learn_start_ms) >= self._learn_ms:
                self._finish_learning(slots, enabled_indices)

        elif self._state == self.STATE_CONFIRM_PENDING:
            if self._clock.diff_ms(now, self._confirm_start_ms) > self._confirm_ms:
                print("[LEARN] Re-learn confirmation timed out; keeping old baseline.")
                self._pending_confirm = {}
                self._confirm_samples = {}
                self._confirm_faults = {}
                self._pre_learn_states = {}
                self._state = self.STATE_IDLE

        if self._baseline_unsaved and self._clock.diff_ms(now, self._last_save_attempt_ms) >= 60000:
            self._save_store(create_backup=self._pending_save_backup)

        return self._state
