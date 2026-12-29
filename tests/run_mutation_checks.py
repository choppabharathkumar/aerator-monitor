"""
Reproducible 15-case mutation verification suite for Aerator Monitor v1.0.0-bench.1.

Copies the repository into an isolated temporary directory, applies one targeted
defect at a time, and confirms `pytest` kills every mutation without leaving
any edits in the workspace.

Usage:
    python tests/run_mutation_checks.py
"""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parent.parent

MUTATIONS = [
    (
        "1_level_drop_boundary",
        "core/state_machine.py",
        "is_degraded = (amps < drop_thresh) or (amps < self._cfg.min_run_amps)",
        "is_degraded = (amps <= drop_thresh) or (amps < self._cfg.min_run_amps)",
    ),
    (
        "2_level_30s_delay_boundary",
        "core/state_machine.py",
        "elif self._stop_since_ms is not None:\n                if self._clock.diff_ms(now, self._stop_since_ms) >= delay_ms:\n                    self._send_stopped_alert(amps, now, 1)\n\n        elif self._state == STATE_STOPPED_ALERTED:\n            if confirmed_run:\n                self._recovery_since_ms = now\n                self._level_escalation_since_ms = None",
        "elif self._stop_since_ms is not None:\n                if self._clock.diff_ms(now, self._stop_since_ms) > delay_ms:\n                    self._send_stopped_alert(amps, now, 1)\n\n        elif self._state == STATE_STOPPED_ALERTED:\n            if confirmed_run:\n                self._recovery_since_ms = now\n                self._level_escalation_since_ms = None",
    ),
    (
        "3_ratchet_guard_boundary",
        "core/learn_manager.py",
        "if (conf_b - new_b) > slot.machine._cfg.alert_drop_amps:",
        "if (conf_b - new_b) >= slot.machine._cfg.alert_drop_amps:",
    ),
    (
        "4_high_warn_1_6x_boundary",
        "core/state_machine.py",
        "if amps > high_warn_thresh:",
        "if amps >= high_warn_thresh:",
    ),
    (
        "5_high_warn_10s_delay",
        "core/state_machine.py",
        "elif self._clock.diff_ms(now, self._high_warn_since_ms) >= warn_hold_ms:",
        "elif self._clock.diff_ms(now, self._high_warn_since_ms) > warn_hold_ms:",
    ),
    (
        "6_max_amps_ceiling",
        "core/state_machine.py",
        "if amps > limit:\n            self._max_amps_recover_since_ms = None",
        "if amps >= limit:\n            self._max_amps_recover_since_ms = None",
    ),
    (
        "7_max_amps_0_95_hysteresis",
        "core/state_machine.py",
        "if amps < recover_thresh:",
        "if amps <= recover_thresh:",
    ),
    (
        "8_sensor_fault_debounce",
        "core/multi_channel.py",
        "self._fault_debounce = max(1, int(fault_debounce_samples))",
        "self._fault_debounce = 1",
    ),
    (
        "9_call_policy_sensor_fault_guard",
        "device/modem_notifier.py",
        "eff_call_eligible = (\n            bool(call_eligible)\n            if call_eligible is not None\n            else (msg_kind in self._CALL_ELIGIBLE_KINDS)\n        )",
        "eff_call_eligible = (message.startswith('ALERT:') or message.startswith('DANGER:'))",
    ),
    (
        "10_threshold_val_large_drop_eq",
        "core/monitor_config.py",
        "if large_drop < alert_drop:",
        "if large_drop <= alert_drop:",
    ),
    (
        "11_flash_bak_restore_disabled",
        "device/flash_baseline_store.py",
        "restored = _load_validated_json_file(bak_path, validator=validator)",
        "return None  # mutated disabled .bak",
    ),
    (
        "12_dual_high_warn_suppression",
        "core/state_machine.py",
        "if self._max_amps_active or (self._cfg.max_amps > 0.0 and amps > self._cfg.max_amps):",
        "if False:",
    ),
    (
        "13_persistent_queue_restore_guard",
        "device/modem_notifier.py",
        "if self._queue_store is not None:\n            self._restore_persistent_queue()",
        "if False:\n            self._restore_persistent_queue()",
    ),
    (
        "14_observe_only_sensor_fault_suppression",
        "core/multi_channel.py",
        "if self._slot_is_observe_only(slot):\n                return\n            if serial_title and not serial_title.startswith(\"A\"):\n                title = \"{} ({})\".format(serial_title, slot.label) if slot.label else serial_title\n            else:\n                title = \"Aerator {} ({})\".format(slot.name, slot.label) if slot.label else \"Aerator {}\".format(slot.name)\n            msg = \"ALERT: Sensor problem on {}. {}\"",
        "if False:\n                return\n            if serial_title and not serial_title.startswith(\"A\"):\n                title = \"{} ({})\".format(serial_title, slot.label) if slot.label else serial_title\n            else:\n                title = \"Aerator {} ({})\".format(slot.name, slot.label) if slot.label else \"Aerator {}\".format(slot.name)\n            msg = \"ALERT: Sensor problem on {}. {}\"",
    ),
    (
        "15_baseline_strict_version_bool_check",
        "core/baseline_store.py",
        "if isinstance(ver, bool) or ver != SCHEMA_VERSION:",
        "if ver != SCHEMA_VERSION:",
    ),
]


def main() -> int:
    results = []
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_repo = Path(tmpdir) / "repo"
        shutil.copytree(
            REPO_ROOT,
            tmp_repo,
            ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", "wokwi_flat"),
        )
        for name, rel_path, old, new in MUTATIONS:
            fpath = tmp_repo / rel_path
            orig = fpath.read_text(encoding="utf-8")
            if old not in orig:
                raise RuntimeError("Pattern missing in {}: {}".format(rel_path, old))
            if orig.count(old) != 1:
                raise RuntimeError("Non-unique pattern in {}: {}".format(rel_path, old))
            fpath.write_text(orig.replace(old, new, 1), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-x"],
                cwd=str(tmp_repo),
                capture_output=True,
                text=True,
            )
            fpath.write_text(orig, encoding="utf-8")
            killed = proc.returncode != 0
            first_fail = ""
            for line in proc.stdout.splitlines():
                if line.startswith("FAILED "):
                    first_fail = line.replace("FAILED ", "").strip()
                    break
            results.append((name, "KILLED" if killed else "SURVIVED", first_fail))
            print("{}: {} -> {}".format(name, "KILLED" if killed else "SURVIVED", first_fail))

    survived = [r for r in results if r[1] != "KILLED"]
    print("TOTAL: {}/{} KILLED".format(len(results) - len(survived), len(results)))
    return 1 if survived else 0


if __name__ == "__main__":
    raise SystemExit(main())
