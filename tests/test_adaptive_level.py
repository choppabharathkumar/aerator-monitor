"""
Comprehensive pytest suite for Adaptive Level Mode ("level"), ratchet guard,
OBSERVE_ONLY mode, incremental daily min/max/avg, message hints, and mutation checks.
"""

import config
from core.interfaces import IBaselineStore
from core.learn_manager import LearnManager
from core.monitor_config import MonitorConfig, build_monitor_config
from core.multi_channel import MultiChannelMonitor
from core.state_machine import (
    STATE_BOOT,
    STATE_DISARMED,
    STATE_RECOVERY_PENDING,
    STATE_RUNNING,
    STATE_STOPPED_ALERTED,
    STATE_STOP_PENDING,
)
from device.flash_baseline_store import FlashBaselineStore
from device.modem_notifier import ModemNotifier
from tests.fakes import FakeClock, FakeNotifier, FakeSensor
from tests.test_phase3_drivers import FakeUart


class MemLevelStore(IBaselineStore):
    """In-memory store recording backups and atomic payloads."""

    def __init__(self, initial=None) -> None:
        self.data = initial
        self.backup = None

    def load(self):
        return self.data

    def save(self, data: dict, create_backup: bool = False) -> bool:
        if create_backup and self.data is not None:
            self.backup = dict(self.data)
        self.data = data
        return True


def _make_level_monitor(
    store=None,
    initial_amps: float = 18.2,
    alert_drop_amps: float = 2.0,
    large_drop_amps: float = 8.0,
    min_run_amps: float = 1.0,
    daily_alive_enabled: bool = True,
    observe_only: bool = False,
    max_amps: float = 0.0,
    group_window_seconds: int = 0,
):
    clock = FakeClock()
    notifier = FakeNotifier(signal="21")
    mon = MultiChannelMonitor(
        clock=clock,
        notifier=notifier,
        pond_name="Pond1",
        group_window_seconds=group_window_seconds,
        baseline_store=store,
        learn_seconds=20,
        learn_stability_pct=10.0,
        min_learn_amps=0.5,
        relearn_confirm_seconds=30,
    )
    sensor = FakeSensor(amps=initial_amps)
    cfg = MonitorConfig(
        pond_name="Pond1",
        aerator_name="1",
        mode="level",
        alert_drop_amps=alert_drop_amps,
        large_drop_amps=large_drop_amps,
        min_run_amps=min_run_amps,
        level_recover_fraction=0.6,
        level_high_fraction=1.3,
        overload_seconds=60,
        overload_repeat_minutes=60,
        max_amps=max_amps,
        daily_alive_enabled=daily_alive_enabled,
        daily_alive_minutes=1440,
        observe_only=observe_only,
    )
    mon.add_channel("1", 34, True, sensor, cfg)
    return mon, clock, sensor, notifier


def _step(mon: MultiChannelMonitor, clock: FakeClock, seconds: int) -> None:
    for _ in range(seconds):
        clock.advance_s(1)
        mon.update_all()


def test_level_learn_up_accepted_immediately_with_bak():
    store = MemLevelStore(
        initial={
            "version": 1,
            "channels": {
                "1": {
                    "baseline_amps": 15.0,
                    "confirmed_baseline_amps": 15.0,
                    "units": 1,
                    "mode": "level",
                }
            },
        }
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=15.0)
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    # Higher baseline 18.2A -> accepted immediately without confirmation, .bak saved
    sensor.amps = 18.2
    mon.trigger_learn()
    _step(mon, clock, 20)

    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 18.2
    assert mon.slots()[0].machine.confirmed_baseline_amps() == 18.2
    assert store.backup["channels"]["1"]["baseline_amps"] == 15.0
    assert notifier.messages == ["Learned 18.2A (was 15.0A, +3.2A)"]


def test_level_learn_down_confirm_timeout_and_rejection():
    store = MemLevelStore(
        initial={
            "version": 1,
            "channels": {
                "1": {
                    "baseline_amps": 21.5,
                    "confirmed_baseline_amps": 21.5,
                    "units": 1,
                    "mode": "level",
                }
            },
        }
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=21.5)
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    # Case 1: Unstable readings -> rejected cleanly, old baseline untouched
    mon.trigger_learn()
    for s in range(20):
        sensor.amps = 15.0 if (s % 2 == 0) else 22.0
        _step(mon, clock, 1)
    assert "unstable" in mon.learn_manager().last_rejections()["1"]
    assert mon.slots()[0].machine.baseline_amps() == 21.5

    # Case 2: Lower by 3.3A (> ALERT_DROP_AMPS=2.0) -> needs confirmation, timeout keeps 21.5A
    sensor.amps = 18.2
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING
    assert mon.slots()[0].machine.baseline_amps() == 21.5
    assert notifier.messages == [
        "Learn would LOWER normal from 21.5 to 18.2. Press LEARN again within 30 s to confirm"
    ]

    _step(mon, clock, 31)
    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 21.5

    # Case 3: Confirm within 30 s -> saves .bak, applies 18.2A, sends exact diff message
    notifier.messages.clear()
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING
    _step(mon, clock, 10)
    assert mon.trigger_learn() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 18.2
    assert store.backup["channels"]["1"]["baseline_amps"] == 21.5
    assert notifier.messages[-1] == "Learned 18.2A (was 21.5A, -3.3A)"


def test_level_ratchet_guard_several_small_learns_confirm_and_timeout():
    """
    Condition 1: Cumulative lowering from the last CONFIRMED baseline (> ALERT_DROP_AMPS)
    must require confirmation even if each single step is <= ALERT_DROP_AMPS.
    """
    store = MemLevelStore(
        initial={
            "version": 1,
            "channels": {
                "1": {
                    "baseline_amps": 20.0,
                    "confirmed_baseline_amps": 20.0,
                    "units": 1,
                    "mode": "level",
                }
            },
        }
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=20.0, alert_drop_amps=2.0)
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    # Step 1: small drop 20.0 -> 18.8 (-1.2A <= 2.0A): accepted immediately, confirmed stays 20.0!
    sensor.amps = 18.8
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 18.8
    assert mon.slots()[0].machine.confirmed_baseline_amps() == 20.0
    assert notifier.messages[-1] == "Learned 18.8A (was 20.0A, -1.2A)"

    # Step 2: another small drop 18.8 -> 17.6 (-1.2A single step, but -2.4A from confirmed 20.0!)
    sensor.amps = 17.6
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING
    assert mon.slots()[0].machine.baseline_amps() == 18.8  # Kept until confirmed
    assert "from 20.0 to 17.6" in notifier.messages[-1]

    # Timeout -> stays at 18.8 active / 20.0 confirmed
    _step(mon, clock, 31)
    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 18.8
    assert mon.slots()[0].machine.confirmed_baseline_amps() == 20.0

    # Try again and confirm within 30 s -> updates BOTH active & confirmed to 17.6!
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING
    _step(mon, clock, 5)
    assert mon.trigger_learn() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 17.6
    assert mon.slots()[0].machine.confirmed_baseline_amps() == 17.6


def test_level_ratchet_guard_exact_boundary_for_mutation_check():
    """Cumulative drop == ALERT_DROP_AMPS (2.0A) accepts directly (> 2.0 triggers confirm)."""
    store = MemLevelStore(
        initial={
            "version": 1,
            "channels": {
                "1": {
                    "baseline_amps": 20.0,
                    "confirmed_baseline_amps": 20.0,
                    "units": 1,
                    "mode": "level",
                }
            },
        }
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=20.0, alert_drop_amps=2.0)
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    # Exact 2.0A drop (20.0 -> 18.0) -> accepted immediately without confirm
    sensor.amps = 18.0
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 18.0

    # Further 0.1A drop (cumulative 2.1A from 20.0) -> triggers confirm
    sensor.amps = 17.9
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING


def test_level_drop_boundary_and_8pct_drop_immunity():
    store = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.2, "units": 1, "mode": "level"}}}
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=18.2, alert_drop_amps=2.0)
    mon.load_stored_baselines()
    _step(mon, clock, 3)
    assert mon.slots()[0].machine.state() == STATE_RUNNING

    # 8% drop (18.2 * 0.92 = 16.74A) -> stays RUNNING, zero alerts
    sensor.amps = 16.74
    _step(mon, clock, 60)
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert notifier.messages == []

    # Exact boundary B - ALERT_DROP_AMPS = 16.2A -> stays RUNNING (< required, not <=)
    sensor.amps = 16.2
    _step(mon, clock, 60)
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert notifier.messages == []

    # Just below boundary (16.1A) -> enters STOP_PENDING
    sensor.amps = 16.1
    _step(mon, clock, 5)
    assert mon.slots()[0].machine.state() == STATE_STOP_PENDING


def test_level_30s_delay_exact_boundary_for_mutation_check():
    """Fires at exact 30,000 ms (>=), not 1s later (>)."""
    store = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.2, "units": 1, "mode": "level"}}}
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=18.2)
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    sensor.amps = 14.8
    while mon.slots()[0].machine.state() != STATE_STOP_PENDING:
        _step(mon, clock, 1)

    _step(mon, clock, 29)
    assert mon.slots()[0].machine.state() == STATE_STOP_PENDING
    assert notifier.messages == []

    _step(mon, clock, 1)
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1


def test_level_partial_drop_large_drop_hint_and_recovery():
    store = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.2, "units": 1, "mode": "level"}}}
    )
    mon, clock, sensor, notifier = _make_level_monitor(
        store=store, initial_amps=18.2, alert_drop_amps=2.0, large_drop_amps=8.0
    )
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    # Normal partial drop: 14.8A (drop 3.4A)
    sensor.amps = 14.8
    _step(mon, clock, 35)
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "ALERT: Current dropped 3.4A (now 14.8A, normal 18.2A). An aerator or another motor may have stopped. Check the pond. Pond1"
    assert len(notifier.messages[0]) <= 160

    # Recovery: >= 18.2 - 0.6*2.0 = 17.0A for 10s
    sensor.amps = 17.2
    _step(mon, clock, 16)
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert len(notifier.messages) == 2
    assert "OK: Current normal again (17.2A, normal 18.2A)." in notifier.messages[1]

    # Large drop (>= 8.0A, yet >= 0.2*18.2 = 3.64A): 8.2A (drop 10.0A) -> adds large-drop hint
    notifier.messages.clear()
    sensor.amps = 8.2
    _step(mon, clock, 35)
    assert len(notifier.messages) == 1
    msg = notifier.messages[0]
    assert "Multiple motors or large load off? Press LEARN twice if intended." in msg
    assert len(msg) <= 160


def test_level_total_loss_alert():
    store = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.2, "units": 1, "mode": "level"}}}
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=18.2)
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    sensor.amps = 0.3
    _step(mon, clock, 35)
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "ALERT: Current 0.3A, normal 18.2A. Power cut, all stopped or sensor unplugged? Pond1"
    assert len(notifier.messages[0]) <= 160


def test_level_higher_than_learned_notice_and_hourly_limit():
    store = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.2, "units": 1, "mode": "level"}}}
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=18.2)
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    # > 1.3 * 18.2 = 23.66A -> 29.0A for 60s sends notice
    sensor.amps = 29.0
    _step(mon, clock, 65)
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "Current higher than learned: 29.0A vs 18.2A. Press LEARN if this is normal"

    # Drop back and spike again within same hour -> max 1/hour!
    sensor.amps = 18.2
    _step(mon, clock, 10)
    sensor.amps = 29.0
    _step(mon, clock, 120)
    assert len(notifier.messages) == 1

    # After 1 full hour -> permitted again
    _step(mon, clock, 60 * 60)
    assert len(notifier.messages) == 2


def test_level_persistence_and_corrupt_file_fallback(tmp_path):
    fpath = tmp_path / "baselines.json"
    flash = FlashBaselineStore(str(fpath))
    mon1, clock1, sensor1, _ = _make_level_monitor(store=flash, initial_amps=18.2)
    mon1.trigger_learn()
    _step(mon1, clock1, 20)
    assert mon1.slots()[0].machine.baseline_amps() == 18.2

    # Reload into fresh monitor
    mon2, _, _, _ = _make_level_monitor(store=flash, initial_amps=18.2)
    mon2.load_stored_baselines()
    assert mon2.slots()[0].machine.baseline_amps() == 18.2

    # Corrupt file -> safe fallback to no baseline
    fpath.write_text("{corrupt", encoding="utf-8")
    mon3, _, _, _ = _make_level_monitor(store=flash, initial_amps=18.2)
    assert mon3.load_stored_baselines() == {}
    assert mon3.slots()[0].machine.has_baseline() is False


def test_level_daily_summary_incremental_min_max_avg():
    store = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.2, "units": 1, "mode": "level"}}}
    )
    mon, clock, sensor, notifier = _make_level_monitor(
        store=store, initial_amps=18.2, daily_alive_enabled=True
    )
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    # Feed min 17.4, max 18.9, and settle at 18.1 over 24h (in 60s chunks for speed)
    sensor.amps = 17.4
    _step(mon, clock, 10)
    sensor.amps = 18.9
    _step(mon, clock, 10)
    sensor.amps = 18.1
    for _ in range(24 * 60 - 20):
        clock.advance_s(60)
        mon.update_all()

    # Exact 24h elapsed -> 1 daily summary SMS
    clock.advance_s(20 * 60)  # Ensure 24h since boot
    mon.update_all()
    alive_msgs = [m for m in notifier.messages if m.startswith("Alive.")]
    assert len(alive_msgs) == 1
    msg = alive_msgs[0]
    assert "Now 18.1A, learned 18.2A, today min 17.4 max 18.9 avg " in msg
    assert len(msg) <= 160


def test_level_no_baseline_at_boot_monitors_total_loss_only():
    mon, clock, sensor, notifier = _make_level_monitor(
        store=MemLevelStore(None), initial_amps=18.0, min_run_amps=1.0, daily_alive_enabled=False
    )
    mon.load_stored_baselines()
    mon.notify_missing_baselines()
    assert notifier.messages == ["No baseline learned. Press LEARN."]

    # Start running at 18.0A, then drop to 5.0A (partial drop, > MIN_RUN_AMPS=1.0) -> NO alert!
    _step(mon, clock, 3)
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    sensor.amps = 5.0
    _step(mon, clock, 60)
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert len(notifier.messages) == 1

    # Total loss (0.3A < MIN_RUN_AMPS=1.0) -> alerts after 30s!
    sensor.amps = 0.3
    _step(mon, clock, 35)
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 2
    assert "Power cut, all stopped or sensor unplugged?" in notifier.messages[1]


def test_observe_only_suppresses_alerts_keeps_daily_boot_learn_and_hourly_serial(capsys):
    store = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.2, "units": 1, "mode": "level"}}}
    )
    mon, clock, sensor, notifier = _make_level_monitor(
        store=store, initial_amps=18.2, daily_alive_enabled=True, observe_only=True
    )
    mon.load_stored_baselines()
    mon.emit_boot_online()
    assert len(notifier.messages) == 1  # Boot message allowed

    # Learn up -> allowed
    sensor.amps = 20.0
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert any(m.startswith("Learned ") for m in notifier.messages)
    pre_count = len(notifier.messages)

    # Trigger total loss & high current -> ALL alerts suppressed in OBSERVE_ONLY!
    sensor.amps = 0.2
    _step(mon, clock, 40)
    sensor.amps = 30.0
    _step(mon, clock, 70)
    assert len(notifier.messages) == pre_count  # Zero alerts sent!

    # Hourly min/max printed on Serial
    sensor.amps = 20.0
    for _ in range(60):
        clock.advance_s(60)
        mon.update_all()
    out = capsys.readouterr().out
    assert "[OBSERVE] Wire 1: hourly min" in out

    # Daily summary SMS still sent at 24h!
    for _ in range(24 * 60):
        clock.advance_s(60)
        mon.update_all()
    assert any(m.startswith("Alive.") for m in notifier.messages)


def _step_with_modem(mon: MultiChannelMonitor, clock: FakeClock, modem: ModemNotifier, seconds: int) -> None:
    for _ in range(seconds):
        for _ in range(20):
            modem.tick()
            clock.advance_ms(50)
        mon.update_all()


def test_level_learn_during_stop_pending_and_recovery_pending_clears_alert():
    store = MemLevelStore(
        initial={
            "version": 1,
            "channels": {
                "1": {
                    "baseline_amps": 25.0,
                    "confirmed_baseline_amps": 25.0,
                    "units": 1,
                    "mode": "level",
                }
            },
        }
    )
    mon, clock, sensor, notifier = _make_level_monitor(
        store=store, initial_amps=25.0, alert_drop_amps=2.0, large_drop_amps=8.0, daily_alive_enabled=False
    )
    mon.load_stored_baselines()
    _step(mon, clock, 3)
    assert mon.slots()[0].machine.state() == STATE_RUNNING

    # Enter STOP_PENDING (drop 4.0A) -> press LEARN during STOP_PENDING
    sensor.amps = 21.0
    _step(mon, clock, 10)
    assert mon.slots()[0].machine.state() == STATE_STOP_PENDING
    assert mon.trigger_learn() == LearnManager.STATE_LEARNING
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING
    assert "& clear alert" in notifier.messages[-1]
    assert len(notifier.messages[-1]) <= 160

    # Confirm within 30 s -> returns to RUNNING with alert cleared!
    _step(mon, clock, 5)
    assert mon.trigger_learn() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert mon.slots()[0].machine.baseline_amps() == 21.0
    assert notifier.messages[-1] == "Learned 21.0A (was 25.0A, -4.0A). Alert cleared. Pond1"
    assert len(notifier.messages[-1]) <= 160

    # Enter STOPPED_ALERTED -> then RECOVERY_PENDING (at 25.5A) -> immediate learn up during RECOVERY_PENDING
    notifier.messages.clear()
    sensor.amps = 15.0
    _step(mon, clock, 35)
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    sensor.amps = 25.5
    _step(mon, clock, 5)
    assert mon.slots()[0].machine.state() == STATE_RECOVERY_PENDING

    assert mon.trigger_learn() == LearnManager.STATE_LEARNING
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert mon.slots()[0].machine.baseline_amps() == 25.5
    assert notifier.messages[-1] == "Learned 25.5A (was 21.0A, +4.5A). Alert cleared. Pond1"
    assert len(notifier.messages[-1]) <= 160


def test_level_learn_during_stopped_alerted_confirm_cancels_reminders_and_sends_to_all_numbers():
    """Condition 3 + Req 2 & 3: ModemNotifier delivers alert-cleared SMS to ALL configured numbers."""
    clock = FakeClock()
    uart = FakeUart()

    def responder(cmd: str) -> str:
        c = cmd.strip()
        if c in ("AT", "ATE0", "AT+CMGF=1"):
            return "\r\nOK\r\n"
        if c == "AT+CPIN?":
            return "\r\n+CPIN: READY\r\n\r\nOK\r\n"
        if c == "AT+CEREG?;+CREG?":
            return "\r\n+CEREG: 0,1\r\n+CREG: 0,1\r\nOK\r\n"
        if c == "AT+CSQ":
            return "\r\n+CSQ: 22,0\r\n\r\nOK\r\n"
        if c == "AT+CIREG?":
            return "\r\n+CIREG: 1,1\r\n\r\nOK\r\n"
        if c.startswith("AT+CMGS="):
            return "\r\n> "
        if "\x1a" in cmd:
            return "\r\n+CMGS: 51\r\n\r\nOK\r\n"
        return ""

    uart.auto_responder = responder
    modem = ModemNotifier(
        clock=clock,
        numbers=["+919800000001", "+919800000002"],
        pwrkey_pin=-1,
        uart=uart,
    )
    for _ in range(25):
        modem.tick()
        clock.advance_ms(50)
    assert modem.is_ready() is True

    store = MemLevelStore(
        initial={
            "version": 1,
            "channels": {
                "1": {
                    "baseline_amps": 25.0,
                    "confirmed_baseline_amps": 25.0,
                    "units": 1,
                    "mode": "level",
                }
            },
        }
    )
    mon = MultiChannelMonitor(
        clock=clock,
        notifier=modem,
        pond_name="Pond1",
        group_window_seconds=0,
        baseline_store=store,
        learn_seconds=20,
        learn_stability_pct=10.0,
        min_learn_amps=0.5,
        relearn_confirm_seconds=30,
    )
    sensor = FakeSensor(amps=25.0)
    cfg = MonitorConfig(
        pond_name="Pond1",
        aerator_name="1",
        mode="level",
        alert_drop_amps=2.0,
        large_drop_amps=8.0,
        min_run_amps=1.0,
        remind_every_minutes=10,
        max_reminders=6,
        daily_alive_enabled=False,
    )
    mon.add_channel("1", 34, True, sensor, cfg)
    mon.load_stored_baselines()
    _step_with_modem(mon, clock, modem, 3)

    # Drop to 11.3A -> after 30s sends large-drop alert mentioning LEARN twice
    sensor.amps = 11.3
    _step_with_modem(mon, clock, modem, 35)
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert "Press LEARN twice if intended" in "".join(uart.tx_history)

    # Wait 590 s (nearly 10 min, 10s before reminder 1/6 is due), then press LEARN once
    _step_with_modem(mon, clock, modem, 590)
    assert mon.trigger_learn() == LearnManager.STATE_LEARNING
    _step_with_modem(mon, clock, modem, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING

    # Confirm prompt explains what will happen; channel stays STOPPED_ALERTED and reminder 1/6 STILL fires!
    _step_with_modem(mon, clock, modem, 5)
    tx_now = "".join(uart.tx_history)
    assert "Learn would LOWER normal from 25.0 to 11.3 & clear alert. Press LEARN again within 30 s to confirm" in tx_now
    assert "REMINDER 1/6" in tx_now
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED

    # Press LEARN a 2nd time within 30s while steady at 11.3A -> clears alert & texts BOTH numbers!
    uart.tx_history.clear()
    assert mon.trigger_learn() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert mon.slots()[0].machine.baseline_amps() == 11.3
    assert store.backup["channels"]["1"]["baseline_amps"] == 25.0

    # Drain modem queue for both configured numbers
    _step_with_modem(mon, clock, modem, 15)
    tx_cleared = "".join(uart.tx_history)
    expected_sms = "Learned 11.3A (was 25.0A, -13.7A). Alert cleared. Pond1"
    assert len(expected_sms) <= 160
    assert 'AT+CMGS="+919800000001"' in tx_cleared
    assert 'AT+CMGS="+919800000002"' in tx_cleared
    assert tx_cleared.count(expected_sms) == 2

    # Advance 25 minutes -> zero reminders sent after confirmation!
    uart.tx_history.clear()
    _step_with_modem(mon, clock, modem, 25 * 60)
    assert "REMINDER" not in "".join(uart.tx_history)


def test_level_learn_confirm_timeout_and_rejected_confirm_preserve_alert_and_reminders():
    """Condition 2: Timed-out or rejected confirmation leaves alert & reminders unchanged."""
    store = MemLevelStore(
        initial={
            "version": 1,
            "channels": {
                "1": {
                    "baseline_amps": 25.0,
                    "confirmed_baseline_amps": 25.0,
                    "units": 1,
                    "mode": "level",
                }
            },
        }
    )
    mon, clock, sensor, notifier = _make_level_monitor(
        store=store, initial_amps=25.0, alert_drop_amps=2.0, large_drop_amps=8.0, daily_alive_enabled=False
    )
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    # Trigger STOPPED_ALERTED at 11.3A
    sensor.amps = 11.3
    _step(mon, clock, 35)
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1

    # Case A: Timeout after 1st press -> alert stays STOPPED_ALERTED and REMINDER 1/6 still fires on schedule!
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING
    _step(mon, clock, 31)
    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 25.0
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED

    _step(mon, clock, 600)
    reminders = [m for m in notifier.messages if "REMINDER" in m]
    assert len(reminders) == 1
    assert "REMINDER 1/6" in reminders[0]

    # Case B: Unstable current during CONFIRM_PENDING -> 2nd press rejected, REMINDER 2/6 still fires!
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING
    for s in range(6):
        sensor.amps = 6.0 if (s % 2 == 0) else 17.0
        _step(mon, clock, 1)
    assert mon.trigger_learn() == LearnManager.STATE_IDLE
    assert "unstable" in mon.learn_manager().last_rejections()["1"]
    assert mon.slots()[0].machine.baseline_amps() == 25.0
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED

    # Stabilize at 11.3A (still degraded) -> REMINDER 2/6 still arrives on schedule
    sensor.amps = 11.3
    _step(mon, clock, 600)
    reminders = [m for m in notifier.messages if "REMINDER" in m]
    assert len(reminders) == 2
    assert "REMINDER 2/6" in reminders[1]

    # Case C: Unstable 1st press during STOPPED_ALERTED -> rejected, state & reminders stay intact
    mon.trigger_learn()
    for s in range(20):
        sensor.amps = 6.0 if (s % 2 == 0) else 17.0
        _step(mon, clock, 1)
    assert "unstable" in mon.learn_manager().last_rejections()["1"]
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED


def test_level_refuses_min_learn_amps_in_total_loss_and_other_states_and_keeps_refusing_disarmed_fault():
    """Condition 1 + Req 4: Reject < MIN_LEARN_AMPS (0.5A) in total loss/all states; refuse DISARMED & fault."""
    store = MemLevelStore(
        initial={
            "version": 1,
            "channels": {
                "1": {
                    "baseline_amps": 25.0,
                    "confirmed_baseline_amps": 25.0,
                    "units": 1,
                    "mode": "level",
                }
            },
        }
    )
    mon, clock, sensor, notifier = _make_level_monitor(
        store=store, initial_amps=25.0, min_run_amps=1.0, daily_alive_enabled=False
    )
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    # Trigger total-loss alert at 0.3A (< MIN_LEARN_AMPS=0.5A)
    sensor.amps = 0.3
    _step(mon, clock, 35)
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert "Power cut, all stopped or sensor unplugged?" in notifier.messages[-1]

    # Attempt LEARN during total-loss alert -> MUST reject (< 0.5A) and alert + reminders must continue!
    assert mon.trigger_learn() == LearnManager.STATE_LEARNING
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert "too low" in mon.learn_manager().last_rejections()["1"]
    assert mon.slots()[0].machine.baseline_amps() == 25.0
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED

    _step(mon, clock, 600)
    assert any("REMINDER 1/6" in m for m in notifier.messages)

    # Active sensor fault (debounced over 3 readings) -> refused immediately before learning
    sensor.valid = False
    _step(mon, clock, 3)
    assert mon.slots()[0].fault_active is True
    assert mon.trigger_learn() == LearnManager.STATE_IDLE

    # Clear fault (debounced over 5 valid readings), then DISARMED -> refused; BOOT at 0.2A -> rejected (< 0.5A)
    sensor.valid = True
    sensor.amps = 0.2
    _step(mon, clock, 5)
    assert mon.slots()[0].fault_active is False
    mon.toggle_arm_all()
    assert mon.slots()[0].machine.state() == STATE_DISARMED
    assert mon.trigger_learn() == LearnManager.STATE_IDLE

    mon.toggle_arm_all()
    assert mon.slots()[0].machine.state() == STATE_BOOT
    assert mon.trigger_learn() == LearnManager.STATE_LEARNING
    _step(mon, clock, 20)
    assert "too low" in mon.learn_manager().last_rejections()["1"]


def test_level_state_guard_allows_alert_while_threshold_still_refuses_for_mutation_check():
    """Req 5 & 6: Level mode allows LEARN in alert states; threshold mode still refuses."""
    # Level mode in STOPPED_ALERTED -> allowed
    store_lvl = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 20.0, "units": 1, "mode": "level"}}}
    )
    mon_lvl, clock_lvl, sensor_lvl, _ = _make_level_monitor(store=store_lvl, initial_amps=20.0)
    mon_lvl.load_stored_baselines()
    _step(mon_lvl, clock_lvl, 3)
    sensor_lvl.amps = 12.0
    _step(mon_lvl, clock_lvl, 35)
    assert mon_lvl.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert mon_lvl.trigger_learn() == LearnManager.STATE_LEARNING

    # Threshold mode in STOPPED_ALERTED -> still refused
    clock_thr = FakeClock()
    mon_thr = MultiChannelMonitor(clock=clock_thr, notifier=FakeNotifier(), pond_name="Pond1", group_window_seconds=0)
    sensor_thr = FakeSensor(amps=6.0)
    cfg_thr = MonitorConfig(pond_name="Pond1", aerator_name="1", mode="threshold", daily_alive_enabled=False)
    mon_thr.add_channel("1", 34, True, sensor_thr, cfg_thr)
    _step(mon_thr, clock_thr, 3)
    sensor_thr.amps = 0.0
    _step(mon_thr, clock_thr, 35)
    assert mon_thr.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert mon_thr.trigger_learn() == LearnManager.STATE_IDLE


def test_high_warn_threshold_1_6_and_10s_delay_for_mutation_check():
    """Exact 1.6*B boundary (>, not >=) & exact 10s delay (>=, not >), plus length check with large numbers."""
    store = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 20.0, "units": 1, "mode": "level"}}}
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=20.0, daily_alive_enabled=False)
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    # Exact 1.6 * 20.0 = 32.0A -> must NOT trigger HIGH_WARN (even after 20 s)
    sensor.amps = 32.0
    _step(mon, clock, 20)
    assert [m for m in notifier.messages if "WARNING: Current high" in m] == []

    # Drop back to normal to clear mild timer, then step to 32.1A -> wait until median crosses > 32.0
    sensor.amps = 20.0
    _step(mon, clock, 10)
    notifier.messages.clear()

    sensor.amps = 32.1
    # Push 3 samples so median is 32.1A (1st sample of >32.0 starts 10s timer)
    while mon.slots()[0].machine.filtered_amps() <= 32.0:
        _step(mon, clock, 1)

    # At 9 s elapsed above 1.6*B -> NOT sent yet; at exact 10 s -> sent!
    _step(mon, clock, 9)
    assert notifier.messages == []
    _step(mon, clock, 1)
    assert len(notifier.messages) == 1
    assert "Press LEARN so aerators stay watched" in notifier.messages[0]
    assert len(notifier.messages[0]) <= 160

    # Length test with large 3-digit numbers
    store_big = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 150.0, "units": 1, "mode": "level"}}}
    )
    mon_b, clock_b, sensor_b, notif_b = _make_level_monitor(store=store_big, initial_amps=150.0, daily_alive_enabled=False)
    mon_b.load_stored_baselines()
    _step(mon_b, clock_b, 3)
    sensor_b.amps = 250.5
    _step(mon_b, clock_b, 15)
    assert len(notif_b.messages) == 1
    assert len(notif_b.messages[0]) <= 160
    assert all(ord(ch) < 128 for ch in notif_b.messages[0])


def test_high_warn_3s_6x_startup_surge_does_not_trigger():
    """6x motor start-up surge lasting 3s must not trigger HIGH_WARN."""
    store = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 10.0, "units": 1, "mode": "level"}}}
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=10.0, daily_alive_enabled=False)
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    sensor.amps = 60.0
    _step(mon, clock, 3)
    sensor.amps = 10.0
    _step(mon, clock, 15)
    assert notifier.messages == []


def test_high_warn_ground_motor_scenario_repeats_recovery_supersedes_mild_and_learn_stops_warnings():
    """
    Ground motor (+~11A above 18.0A = 29.5A > 1.6*18.0=28.8A):
    - Sends ONE WARNING at 10s (supersedes 60s mild notice for the same event).
    - Repeats every 10 min, max 3 repeats while persisting.
    - Recovers when < 1.3 * B for 30s.
    - Second ground-motor run -> press LEARN -> sets 29.5A and stops further warnings.
    """
    store = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.0, "units": 1, "mode": "level"}}}
    )
    mon, clock, sensor, notifier = _make_level_monitor(store=store, initial_amps=18.0, daily_alive_enabled=False)
    mon.load_stored_baselines()
    _step(mon, clock, 3)

    sensor.amps = 29.5
    _step(mon, clock, 15)
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == (
        "WARNING: Current high 29.5A vs normal 18.0A. Ground motor on? Press LEARN so aerators stay watched, else check overload. Pond1"
    )
    assert len(notifier.messages[0]) <= 160

    # At 70s, mild "Current higher than learned" must NOT also fire (superseded!)
    _step(mon, clock, 60)
    assert len(notifier.messages) == 1
    assert not any("Current higher than learned" in m for m in notifier.messages)

    # Hold persistent for 50 minutes -> 1 initial + max 3 repeats = 4 total WARNINGs
    _step(mon, clock, 50 * 60)
    warnings = [m for m in notifier.messages if m.startswith("WARNING: Current high")]
    assert len(warnings) == 4
    assert not any("Current higher than learned" in m for m in notifier.messages)

    # Drop to 1.4*B (25.2A >= 1.3*18.0=23.4A) -> stays active, no mild notice & no recovery yet
    sensor.amps = 25.2
    _step(mon, clock, 70)
    assert len(notifier.messages) == 4

    # Drop below 1.3*18.0 = 23.4A (to 18.0A): 29s no recovery, 30s sends OK recovery
    notifier.messages.clear()
    sensor.amps = 18.0
    while mon.slots()[0].machine.filtered_amps() >= 23.4:
        _step(mon, clock, 1)
    _step(mon, clock, 29)
    assert notifier.messages == []
    _step(mon, clock, 1)
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "OK: High current cleared (18.0A, normal 18.0A). Pond1"

    # Ground motor switches ON again -> 1 warning -> farmer presses LEARN -> no further warnings
    notifier.messages.clear()
    sensor.amps = 29.5
    _step(mon, clock, 15)
    assert len(notifier.messages) == 1
    assert mon.trigger_learn() == LearnManager.STATE_LEARNING
    _step(mon, clock, 20)
    assert mon.slots()[0].machine.baseline_amps() == 29.5
    assert notifier.messages[-1] == "Learned 29.5A (was 18.0A, +11.5A)"

    notifier.messages.clear()
    _step(mon, clock, 20 * 60)
    assert notifier.messages == []


def test_max_amps_ceiling_with_and_without_baseline_repeats_hysteresis_and_mutation_check():
    """
    Req 2 & Cond 2:
    - MAX_AMPS works WITHOUT baseline and WITH baseline, in level mode only.
    - Exact MAX_AMPS does not trigger (>, not >=); > MAX_AMPS for 5s sends DANGER, repeats @ 10m max 6.
    - Hysteresis: stays latched while >= 0.95*MAX_AMPS (hovering around limit causes zero flapping);
      recovers only after < 0.95*MAX_AMPS for 30s, at most once per 10 min.
    """
    # Part A: WITHOUT any learned baseline, max_amps=45.0
    mon, clock, sensor, notifier = _make_level_monitor(
        store=MemLevelStore(None), initial_amps=20.0, max_amps=45.0, daily_alive_enabled=False
    )
    mon.load_stored_baselines()
    assert mon.slots()[0].machine.has_baseline() is False
    _step(mon, clock, 3)

    # Exact ceiling 45.0A -> does NOT trigger (> required -> mutation check)
    sensor.amps = 45.0
    _step(mon, clock, 15)
    assert notifier.messages == []

    # 47.0A for 5s -> triggers DANGER
    sensor.amps = 47.0
    _step(mon, clock, 10)
    dangers = [m for m in notifier.messages if m.startswith("DANGER:")]
    assert len(dangers) == 1
    assert dangers[0] == "DANGER: Current 47.0A above limit 45.0A. Check for overload or short circuit. Pond1"
    assert len(dangers[0]) <= 160

    # Hold 80 min -> 1 initial + max 6 repeats = 7 total DANGER SMS
    _step(mon, clock, 80 * 60)
    dangers = [m for m in notifier.messages if m.startswith("DANGER:")]
    assert len(dangers) == 7

    # Hover around limit (44.8A <-> 45.2A, above 0.95*45.0 = 42.75A) -> NO recovery flapping!
    notifier.messages.clear()
    for s in range(40):
        sensor.amps = 44.8 if (s % 2 == 0) else 45.2
        _step(mon, clock, 1)
    assert notifier.messages == []

    # Sit at exact 0.95 * 45.0 = 42.75A -> must NOT recover (< 0.95*MAX_AMPS required -> mutation check)
    sensor.amps = 42.75
    _step(mon, clock, 40)
    assert notifier.messages == []

    # Drop to 42.5A (< 42.75A): 29s no recovery, 30s sends 1 recovery SMS
    sensor.amps = 42.5
    while mon.slots()[0].machine.filtered_amps() >= 42.75:
        _step(mon, clock, 1)
    _step(mon, clock, 29)
    assert notifier.messages == []
    _step(mon, clock, 1)
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "OK: Current 42.5A back below limit 45.0A. Pond1"

    # Re-trigger & recover within same 10 minutes -> max 1 recovery note per 10 min
    notifier.messages.clear()
    sensor.amps = 47.0
    _step(mon, clock, 10)
    assert any(m.startswith("DANGER:") for m in notifier.messages)
    notifier.messages.clear()
    sensor.amps = 42.5
    _step(mon, clock, 40)
    assert notifier.messages == []  # Rate-limited inside 10-min cooldown

    # Part B: WITH baseline in level mode
    store_b = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 35.0, "units": 1, "mode": "level"}}}
    )
    mon_b, clock_b, sensor_b, notif_b = _make_level_monitor(
        store=store_b, initial_amps=35.0, max_amps=45.0, daily_alive_enabled=False
    )
    mon_b.load_stored_baselines()
    _step(mon_b, clock_b, 3)
    sensor_b.amps = 47.0
    _step(mon_b, clock_b, 8)
    assert any(m.startswith("DANGER: Current 47.0A above limit 45.0A") for m in notif_b.messages)

    # Part C: Disabled when MAX_AMPS=0.0, and ignored in non-level mode
    mon_off, clock_off, sensor_off, notif_off = _make_level_monitor(
        store=MemLevelStore(None), initial_amps=20.0, max_amps=0.0, daily_alive_enabled=False
    )
    sensor_off.amps = 90.0
    _step(mon_off, clock_off, 20)
    assert not any(m.startswith("DANGER:") for m in notif_off.messages)

    clock_thr = FakeClock()
    notif_thr = FakeNotifier()
    mon_thr = MultiChannelMonitor(clock=clock_thr, notifier=notif_thr, pond_name="Pond1", group_window_seconds=0)
    sensor_thr = FakeSensor(amps=50.0)
    mon_thr.add_channel(
        "1",
        34,
        True,
        sensor_thr,
        MonitorConfig(pond_name="Pond1", aerator_name="1", mode="threshold", max_amps=45.0),
    )
    _step(mon_thr, clock_thr, 20)
    assert not any(m.startswith("DANGER:") for m in notif_thr.messages)


def test_max_amps_unset_boot_serial_warning_and_daily_sms_and_observe_only_and_flush_before_learn(capsys):
    """
    Cond 3, Req 3 & 4:
    - MAX_AMPS == 0.0 in level mode prints 1 boot warning on Serial & appends "MAX_AMPS: not set" to daily SMS.
    - MAX_AMPS > 0.0 omits both.
    - OBSERVE_ONLY suppresses HIGH_WARN & MAX_AMPS (ENABLE_CALL remains False).
    - Pre-LEARN flush sends confirmed STOPPED_ALERTED SMS immediately, NEVER STOP_PENDING (< 30s).
    """
    assert config.MAX_AMPS == 0.0
    assert config.ENABLE_CALL is False

    # 1) Unset MAX_AMPS boot warning + daily SMS text
    store0 = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.2, "units": 1, "mode": "level"}}}
    )
    mon0, clock0, _, notif0 = _make_level_monitor(
        store=store0, initial_amps=18.2, max_amps=0.0, daily_alive_enabled=True
    )
    out0 = capsys.readouterr().out
    assert "MAX_AMPS is not set" in out0
    mon0.load_stored_baselines()
    _step(mon0, clock0, 3)
    for _ in range(24 * 60):
        clock0.advance_s(60)
        mon0.update_all()
    alive0 = [m for m in notif0.messages if m.startswith("Alive.")][0]
    assert ", MAX_AMPS: not set" in alive0
    assert len(alive0) <= 160

    # 2) Configured MAX_AMPS=45.0 -> no boot warning & no "MAX_AMPS: not set" in daily SMS
    store_set = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.2, "units": 1, "mode": "level"}}}
    )
    mon_set, clock_set, _, notif_set = _make_level_monitor(
        store=store_set, initial_amps=18.2, max_amps=45.0, daily_alive_enabled=True
    )
    assert "MAX_AMPS is not set" not in capsys.readouterr().out
    mon_set.load_stored_baselines()
    for _ in range(24 * 60):
        clock_set.advance_s(60)
        mon_set.update_all()
    alive_set = [m for m in notif_set.messages if m.startswith("Alive.")][0]
    assert "MAX_AMPS: not set" not in alive_set

    # 3) OBSERVE_ONLY suppresses HIGH_WARN & MAX_AMPS
    store_obs = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 18.0, "units": 1, "mode": "level"}}}
    )
    mon_obs, clock_obs, sensor_obs, notif_obs = _make_level_monitor(
        store=store_obs, initial_amps=18.0, max_amps=45.0, observe_only=True, daily_alive_enabled=False
    )
    mon_obs.load_stored_baselines()
    _step(mon_obs, clock_obs, 3)
    sensor_obs.amps = 50.0
    _step(mon_obs, clock_obs, 20)
    assert notif_obs.messages == []

    # 4) Pre-LEARN flush with group_window_seconds=5:
    #    - STOP_PENDING (< 30s): never emits/flushes a STOP alert when LEARN starts
    store_f = MemLevelStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 25.0, "units": 1, "mode": "level"}}}
    )
    mon_f, clock_f, sensor_f, notif_f = _make_level_monitor(
        store=store_f, initial_amps=25.0, group_window_seconds=5, daily_alive_enabled=False
    )
    mon_f.load_stored_baselines()
    _step(mon_f, clock_f, 3)
    sensor_f.amps = 11.3
    _step(mon_f, clock_f, 10)
    assert mon_f.slots()[0].machine.state() == STATE_STOP_PENDING
    mon_f.trigger_learn()
    assert notif_f.messages == []  # No STOP alert flushed from STOP_PENDING!

    # Confirm out of STOP_PENDING back to RUNNING, then reach STOPPED_ALERTED (buffered in 5s window)
    _step(mon_f, clock_f, 20)
    _step(mon_f, clock_f, 5)
    mon_f.trigger_learn()  # Confirm back to 11.3? Reset by testing fresh drop!
    notif_f.messages.clear()

    # Drop from 11.3 to 5.0A until exact moment STOPPED_ALERTED enqueues into 5s batch window
    sensor_f.amps = 5.0
    while mon_f.slots()[0].machine.state() != STATE_STOPPED_ALERTED:
        _step(mon_f, clock_f, 1)
    # Alert is currently sitting inside the 5s batch window (0 SMS sent yet!)
    assert mon_f.batcher().has_pending() is True
    assert notif_f.messages == []

    # Press LEARN right now -> confirmed STOPPED_ALERTED SMS MUST flush immediately BEFORE learn window!
    assert mon_f.trigger_learn() == LearnManager.STATE_LEARNING
    assert mon_f.batcher().has_pending() is False
    assert len(notif_f.messages) == 1
    assert notif_f.messages[0].startswith("ALERT: Current dropped")


def test_cosmetic_main_status_line_suffixes_and_hidden_disabled_boot_lines(capsys):
    """Cosmetic Req 1-3 & Cond 2: MAIN status line, suffixes, hidden disabled boot summary, SMS unchanged."""
    clock = FakeClock()
    notifier = FakeNotifier(signal="21")
    store = MemLevelStore(None)
    mon = MultiChannelMonitor(
        clock=clock,
        notifier=notifier,
        pond_name="Pond1",
        group_window_seconds=0,
        baseline_store=store,
        learn_seconds=20,
    )
    sensors = {}
    for ch in config.CHANNELS:
        enabled = bool(ch["enabled"])
        sensor = FakeSensor(amps=20.5) if enabled else None
        cfg = build_monitor_config(config, channel_cfg=ch)
        mon.add_channel(
            name=cfg.aerator_name,
            pin=ch["pin"],
            enabled=enabled,
            sensor=sensor,
            cfg=cfg,
            label=ch.get("label", ""),
            serial_name=cfg.serial_name,
        )
        if sensor is not None:
            sensors[cfg.aerator_name] = sensor

    assert mon.log_disabled_channels() == 3
    boot_out = capsys.readouterr().out
    assert "[Channel] MAIN (GPIO34, mode=level" in boot_out
    assert "Disabled channels hidden: 3" in boot_out
    assert "DISABLED" not in boot_out
    assert "GPIO35" not in boot_out

    # Missing baseline -> SMS text unchanged; status shows MAIN + NO_BASE suffix (no A2/A3/A4 OFF)
    mon.notify_missing_baselines()
    assert notifier.messages == ["No baseline learned. Press LEARN."]
    _step(mon, clock, 1)
    status_boot = mon.format_status_line()
    assert status_boot == "MAIN: 20.5A (BOOT|NO_BASE) | Pond: Pond1"

    # After 3s -> RUNNING with NO_BASE
    _step(mon, clock, 2)
    assert mon.format_status_line() == "MAIN: 20.5A (RUN|NO_BASE) | Pond: Pond1"

    # LEARNING suffix kept on MAIN line
    assert mon.trigger_learn() == LearnManager.STATE_LEARNING
    _step(mon, clock, 1)
    assert mon.format_status_line() == "MAIN: 20.5A (RUN|NO_BASE) | LEARNING | Pond: Pond1"

    # Finish 20s learn -> baseline learned ("1" key), status becomes clean MAIN: 20.5A (RUN)
    _step(mon, clock, 19)
    assert mon.format_status_line() == "MAIN: 20.5A (RUN) | Pond: Pond1"
    assert "1" in store.data["channels"]

    # Sensor fault suffix on MAIN (debounced over 3 bad reads)
    notifier.messages.clear()
    sensors["1"].valid = False
    _step(mon, clock, 3)
    assert mon.format_status_line() == "MAIN: FAULT | Pond: Pond1"
    assert notifier.messages[-1] == "ALERT: Sensor problem on MAIN. Pond1"

    # BOOT<X.XA suffix kept on MAIN line (stuck in BOOT > 30s with current > 0.3A)
    sensors["1"].valid = True
    sensors["1"].amps = 1.1
    mon.slots()[0].machine.force_rearm()
    _step(mon, clock, 32)
    assert mon.format_status_line() == "MAIN: 1.1A (BOOT<19.3A) | Pond: Pond1"


def test_baseline_legacy_numeric_keys_load_unchanged_and_custom_channel_name(tmp_path, capsys):
    """Condition 1: Existing baselines.json with keys '1'..'4' loads & saves unchanged; multi-channel uses 'A1/A2' or custom 'name'."""
    fpath = tmp_path / "baselines.json"
    legacy_payload = {
        "version": 1,
        "channels": {
            "1": {
                "baseline_amps": 18.2,
                "confirmed_baseline_amps": 18.2,
                "units": 1,
                "mode": "level",
            }
        },
    }
    flash = FlashBaselineStore(str(fpath))
    assert flash.save(legacy_payload) is True

    clock = FakeClock()
    notifier = FakeNotifier(signal="21")
    mon = MultiChannelMonitor(clock=clock, notifier=notifier, pond_name="Pond1", baseline_store=flash)
    ch1 = dict(config.CHANNELS[0])
    cfg1 = build_monitor_config(config, channel_cfg=ch1)
    s1 = FakeSensor(amps=18.2)
    mon.add_channel(cfg1.aerator_name, 34, True, s1, cfg1, serial_name=cfg1.serial_name)

    loaded = mon.load_stored_baselines()
    assert "1" in loaded
    assert loaded["1"]["baseline_amps"] == 18.2
    assert mon.slots()[0].machine.baseline_amps() == 18.2
    out = capsys.readouterr().out
    assert "[BOOT] MAIN loaded baseline 18.2A" in out

    # Learning saves back under key "1" (never "MAIN")
    s1.amps = 19.5
    mon.trigger_learn()
    _step(mon, clock, 20)
    reloaded = flash.load()
    assert "1" in reloaded["channels"]
    assert reloaded["channels"]["1"]["baseline_amps"] == 19.5

    # Multi-channel: Ch1 named "MAIN" + Ch2 unnamed ("A2") -> status shows "MAIN: ... | A2: ... | Pond: Pond1"
    clock2 = FakeClock()
    mon2 = MultiChannelMonitor(clock=clock2, notifier=FakeNotifier(), pond_name="Pond1")
    ch2 = dict(config.CHANNELS[1])
    ch2["enabled"] = True
    cfg2 = build_monitor_config(config, channel_cfg=ch2)
    mon2.add_channel(cfg1.aerator_name, 34, True, FakeSensor(20.0), cfg1, serial_name=cfg1.serial_name)
    mon2.add_channel(cfg2.aerator_name, 35, True, FakeSensor(5.0), cfg2, serial_name=cfg2.serial_name)
    _step(mon2, clock2, 3)
    st2 = mon2.format_status_line()
    assert st2 == "MAIN: 20.0A (RUN|NO_BASE) | A2: 5.0A (RUN) | Pond: Pond1"

    # Multi-channel unnamed threshold channels -> keep A1/A2 labels
    clock3 = FakeClock()
    mon3 = MultiChannelMonitor(clock=clock3, notifier=FakeNotifier(), pond_name="Pond1")
    ch1_thr = {"id": "1", "pin": 34, "enabled": True, "mode": "threshold"}
    ch2_thr = {"id": "2", "pin": 35, "enabled": True, "mode": "threshold"}
    mon3.add_channel("1", 34, True, FakeSensor(5.0), build_monitor_config(config, ch1_thr))
    mon3.add_channel("2", 35, True, FakeSensor(5.0), build_monitor_config(config, ch2_thr))
    _step(mon3, clock3, 3)
    assert mon3.format_status_line() == "A1: 5.0A (RUN) | A2: 5.0A (RUN) | Pond: Pond1"
