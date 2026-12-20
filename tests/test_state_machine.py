"""
Comprehensive pytest suite for Aerator Monitor pure-Python core logic.
"""

import config
from core.median_filter import MedianFilter
from core.monitor_config import MonitorConfig, build_monitor_config
from core.state_machine import (
    AeratorStateMachine,
    STATE_BOOT,
    STATE_DISARMED,
    STATE_RECOVERY_PENDING,
    STATE_RUNNING,
    STATE_STOPPED_ALERTED,
    STATE_STOP_PENDING,
)
from tests.fakes import FakeClock, FakeNotifier, FakeSensor, TICKS_PERIOD


def _make_system(start_ms: int = 0, **cfg_overrides):
    cfg = MonitorConfig(**cfg_overrides)
    clock = FakeClock(start_ms=start_ms)
    sensor = FakeSensor(amps=0.0)
    notifier = FakeNotifier(signal="18")
    sm = AeratorStateMachine(clock=clock, sensor=sensor, notifier=notifier, cfg=cfg)
    return sm, clock, sensor, notifier, cfg


def _step_seconds(sm, clock, seconds: int) -> None:
    """Simulate cooperative 1-second sampling ticks."""
    for _ in range(seconds):
        clock.advance_s(1)
        sm.update()


def _enter_running(sm, clock, sensor, amps: float = 5.5) -> None:
    """Drive the state machine from BOOT into steady RUNNING."""
    sensor.amps = amps
    _step_seconds(sm, clock, 5)
    assert sm.state() == STATE_RUNNING


def test_boot_online_message_format():
    sm, _, _, notifier, _ = _make_system()
    assert sm.emit_boot_online() is True
    assert notifier.messages == ["Aerator Monitor online. Signal: 18. Armed."]


def test_median_filter_rejects_single_spike_and_resets():
    mf = MedianFilter(5)
    for val in [5.5, 5.4, 0.0, 5.6, 5.5]:
        med = mf.push(val)
    assert med == 5.5
    assert mf.count() == 5
    mf.reset()
    assert mf.count() == 0
    assert mf.value() == 0.0


def test_normal_start_requires_three_consecutive_readings():
    sm, clock, sensor, notifier, _ = _make_system()
    assert sm.state() == STATE_BOOT

    sensor.amps = 5.5
    _step_seconds(sm, clock, 1)
    assert sm.state() == STATE_BOOT
    _step_seconds(sm, clock, 1)
    assert sm.state() == STATE_BOOT
    _step_seconds(sm, clock, 1)
    assert sm.state() == STATE_RUNNING
    assert notifier.messages == []


def test_stop_shorter_than_30s_recovers_silently():
    sm, clock, sensor, notifier, _ = _make_system()
    _enter_running(sm, clock, sensor, 5.5)

    # Drop to 0 A for 20 s total (less than 30 s alert delay)
    sensor.amps = 0.0
    _step_seconds(sm, clock, 20)
    assert sm.state() == STATE_STOP_PENDING
    assert notifier.messages == []

    # Resume running before 30 s expires
    sensor.amps = 5.5
    _step_seconds(sm, clock, 6)
    assert sm.state() == STATE_RUNNING
    assert notifier.messages == []


def test_stop_longer_than_30s_sends_single_alert_with_normal_hint():
    sm, clock, sensor, notifier, _ = _make_system(
        pond_name="Pond1",
        normal_amps_hint="5-6A",
    )
    _enter_running(sm, clock, sensor, 5.5)

    sensor.amps = 0.4
    # Median filter needs 3 low samples (~3s) to drop below 2.0 A, plus 30s delay
    _step_seconds(sm, clock, 35)

    assert sm.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1
    msg = notifier.messages[0]
    assert "ALERT: Aerator STOPPED." in msg
    assert "(normal 5-6A)" in msg
    assert "Off for 30s." in msg
    assert "Pond1" in msg
    assert len(msg) < 160
    assert msg.isascii()


def test_reminders_every_10_min_capped_at_max_6():
    sm, clock, sensor, notifier, _ = _make_system()
    _enter_running(sm, clock, sensor, 5.5)

    sensor.amps = 0.0
    # Trigger initial STOPPED alert
    _step_seconds(sm, clock, 35)
    assert len(notifier.messages) == 1
    assert sm.reminder_count() == 0

    # Advance 85 minutes in 1-minute steps (1s ticks) -> max 6 reminders (at 10..60 min)
    for minute in range(1, 86):
        _step_seconds(sm, clock, 60)

    # 1 initial STOPPED alert + 6 reminders = 7 total messages
    assert len(notifier.messages) == 7
    assert sm.reminder_count() == 6
    assert "REMINDER 1/6:" in notifier.messages[1]
    assert "REMINDER 6/6:" in notifier.messages[6]
    for msg in notifier.messages:
        assert len(msg) < 160
        assert msg.isascii()


def test_recovery_requires_10s_continuous_run():
    sm, clock, sensor, notifier, _ = _make_system()
    _enter_running(sm, clock, sensor, 5.5)

    sensor.amps = 0.0
    _step_seconds(sm, clock, 35)
    assert sm.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1

    # Turn motor on briefly (enters RECOVERY_PENDING after median+3 samples)
    sensor.amps = 5.2
    _step_seconds(sm, clock, 8)
    assert sm.state() == STATE_RECOVERY_PENDING
    assert len(notifier.messages) == 1  # Not yet 10 s

    # Drop out before 10 s recovery completes -> must reset back to STOPPED_ALERTED
    sensor.amps = 0.0
    _step_seconds(sm, clock, 4)
    assert sm.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1

    # Run continuously long enough to pass median + 3 consecutive + 10 s recovery
    sensor.amps = 5.2
    _step_seconds(sm, clock, 18)
    assert sm.state() == STATE_RUNNING
    assert len(notifier.messages) == 2
    ok_msg = notifier.messages[1]
    assert "OK: Aerator RUNNING again." in ok_msg
    assert "5.2A" in ok_msg
    assert "Pond1" in ok_msg
    assert len(ok_msg) < 160


def test_flapping_around_thresholds_holds_hysteresis_no_alert_storm():
    sm, clock, sensor, notifier, _ = _make_system(run_on_amps=3.0, run_off_amps=2.0)
    _enter_running(sm, clock, sensor, 5.5)

    # Flap around RUN_ON_AMPS (3.0 A) while RUNNING: median stays ~3.0, never < 2.0 A
    for _ in range(40):
        sensor.amps = 2.6
        _step_seconds(sm, clock, 1)
        sensor.amps = 3.4
        _step_seconds(sm, clock, 1)

    assert sm.state() == STATE_RUNNING
    assert notifier.messages == []

    # Now stop completely and trigger alert
    sensor.amps = 0.0
    _step_seconds(sm, clock, 35)
    assert sm.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1

    # Flap around RUN_OFF_AMPS (2.0 A) while STOPPED_ALERTED: never > 3.0 A, no storm
    for _ in range(40):
        sensor.amps = 1.6
        _step_seconds(sm, clock, 1)
        sensor.amps = 2.4
        _step_seconds(sm, clock, 1)

    assert sm.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1


def test_first_run_arming_suppresses_alerts_until_boot_grace():
    sm, clock, sensor, notifier, _ = _make_system(
        arm_on_first_run=True,
        boot_grace_minutes=10,
    )
    sensor.amps = 0.0

    # Stay off for 9 minutes: still in BOOT, zero alerts
    _step_seconds(sm, clock, 9 * 60)
    assert sm.state() == STATE_BOOT
    assert notifier.messages == []


def test_boot_grace_alert_when_off_since_boot():
    sm, clock, sensor, notifier, _ = _make_system(
        arm_on_first_run=True,
        boot_grace_minutes=10,
        normal_amps_hint="5-6A",
    )
    sensor.amps = 0.0

    # At 10 minutes (600 s), BOOT grace expires -> sends OFF since boot alert
    _step_seconds(sm, clock, 10 * 60)
    assert sm.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1
    msg = notifier.messages[0]
    assert "ALERT: Aerator OFF since boot." in msg
    assert "(normal 5-6A)" in msg
    assert "Off 10 min." in msg
    assert len(msg) < 160


def test_disarm_clears_timers_and_reminder_counters_and_suppresses_alerts():
    sm, clock, sensor, notifier, _ = _make_system()
    _enter_running(sm, clock, sensor, 5.5)

    # Cause outage + 1 reminder so timers and reminder_count are non-zero
    sensor.amps = 0.0
    _step_seconds(sm, clock, 35)
    _step_seconds(sm, clock, 10 * 60)
    assert sm.state() == STATE_STOPPED_ALERTED
    assert sm.reminder_count() == 1
    assert len(notifier.messages) == 2

    # Disarm via button
    new_state = sm.toggle_arm()
    assert new_state == STATE_DISARMED
    assert sm.reminder_count() == 0
    assert sm._stop_since_ms is None
    assert sm._recovery_since_ms is None
    assert sm._last_reminder_ms is None
    assert sm._outage_since_ms is None
    assert sm._consecutive_run_count == 0

    # Stay at 0 A for 30 minutes while disarmed -> zero additional alerts
    _step_seconds(sm, clock, 30 * 60)
    assert sm.state() == STATE_DISARMED
    assert len(notifier.messages) == 2


def test_rearm_when_current_already_low_enters_boot_no_instant_alert():
    sm, clock, sensor, notifier, _ = _make_system(
        arm_on_first_run=True,
        boot_grace_minutes=10,
    )
    # Disarm and verify current is 0 A
    sm.toggle_arm()
    assert sm.state() == STATE_DISARMED
    sensor.amps = 0.0
    _step_seconds(sm, clock, 10)

    # Re-arm while current is already low -> enters BOOT, no instant false alert
    new_state = sm.toggle_arm()
    assert new_state == STATE_BOOT
    _step_seconds(sm, clock, 60)
    assert sm.state() == STATE_BOOT
    assert notifier.messages == []

    # If left off for full boot grace (remaining 9 min), alert fires
    _step_seconds(sm, clock, 9 * 60)
    assert sm.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1
    assert "OFF since boot" in notifier.messages[0]


def test_threshold_edges_exact_equality_holds_state():
    sm, clock, sensor, notifier, _ = _make_system(
        run_on_amps=3.0,
        run_off_amps=2.0,
    )

    # Exactly RUN_ON_AMPS (3.0) must NOT transition BOOT -> RUNNING (requires > 3.0)
    sensor.amps = 3.0
    _step_seconds(sm, clock, 10)
    assert sm.state() == STATE_BOOT

    # Transition to RUNNING with 3.1 A
    sensor.amps = 3.1
    _step_seconds(sm, clock, 6)
    assert sm.state() == STATE_RUNNING

    # Drop to exactly RUN_OFF_AMPS (2.0) -> must NOT stop (requires < 2.0)
    sensor.amps = 2.0
    _step_seconds(sm, clock, 40)
    assert sm.state() == STATE_RUNNING
    assert notifier.messages == []

    # Drop slightly below RUN_OFF_AMPS (1.9) -> triggers STOP_PENDING and alert
    sensor.amps = 1.9
    _step_seconds(sm, clock, 35)
    assert sm.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1


def test_30bit_tick_wraparound_stop_and_recovery():
    # Start 15 seconds before 30-bit MicroPython ticks_ms() rollover (2^30)
    start = TICKS_PERIOD - 15_000
    sm, clock, sensor, notifier, _ = _make_system(start_ms=start)
    _enter_running(sm, clock, sensor, 5.5)  # Advances +5 s (10 s before wrap)

    # Stop motor -> 30 s delay crosses 2^30 -> 0 boundary cleanly
    sensor.amps = 0.0
    _step_seconds(sm, clock, 35)
    assert clock.now_ms() < start  # Wrapped past 0
    assert sm.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1

    # Also test wraparound directly right across the boundary during recovery
    clock._now = TICKS_PERIOD - 4_000
    sensor.amps = 5.5
    _step_seconds(sm, clock, 18)
    assert sm.state() == STATE_RUNNING
    assert len(notifier.messages) == 2
    assert "OK: Aerator RUNNING again." in notifier.messages[1]


def test_worst_case_alert_delay_bound_about_35s():
    """
    With 1s sampling + median-of-5 smoothing + 30s ALERT_DELAY_SECONDS,
    worst-case total delay after a sudden motor stop is ~33-35s (never > 35s).
    """
    sm, clock, sensor, notifier, _ = _make_system(
        median_window=5,
        alert_delay_seconds=30,
    )
    _enter_running(sm, clock, sensor, 5.5)

    # Motor stops immediately after the last running sample
    sensor.amps = 0.0

    alert_time_s = None
    for sec in range(1, 45):
        _step_seconds(sm, clock, 1)
        if len(notifier.messages) == 1:
            alert_time_s = sec
            break

    assert alert_time_s is not None
    # Median-of-5 takes 3 samples (3s) to drop + 30s alert delay = 33s (<= 35s bound)
    assert 30 <= alert_time_s <= 35


def test_alert_delay_fires_at_exact_boundary_not_one_second_late():
    """Verify alert fires when elapsed == ALERT_DELAY_SECONDS * 1000 (>=, not >)."""
    sm, clock, sensor, notifier, _ = _make_system(alert_delay_seconds=30)
    _enter_running(sm, clock, sensor, 5.5)

    # Drop to 0 A until STOP_PENDING is entered
    sensor.amps = 0.0
    while sm.state() != STATE_STOP_PENDING:
        _step_seconds(sm, clock, 1)

    # At 29s elapsed in STOP_PENDING, no alert yet
    _step_seconds(sm, clock, 29)
    assert sm.state() == STATE_STOP_PENDING
    assert notifier.messages == []

    # At exact 30s (30,000 ms) elapsed, alert must fire immediately
    _step_seconds(sm, clock, 1)
    assert sm.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1


def test_daily_alive_sms_flag():
    # Default OFF: 25 hours produces 0 alive messages
    sm_off, clock_off, sensor_off, notif_off, _ = _make_system(daily_alive_enabled=False)
    _enter_running(sm_off, clock_off, sensor_off, 5.5)
    for _ in range(25 * 60):
        _step_seconds(sm_off, clock_off, 60)
    assert notif_off.messages == []

    # Enabled: 24 hours produces 1 alive message
    sm_on, clock_on, sensor_on, notif_on, _ = _make_system(
        daily_alive_enabled=True,
        daily_alive_minutes=1440,
    )
    _enter_running(sm_on, clock_on, sensor_on, 5.5)
    for _ in range(24 * 60):
        _step_seconds(sm_on, clock_on, 60)
    assert len(notif_on.messages) == 1
    assert "ALIVE: Aerator Monitor OK." in notif_on.messages[0]


def test_config_module_matches_state_machine_settings():
    """Verify config.py constants map 1-to-1 into AeratorStateMachine via build_monitor_config."""
    mc = build_monitor_config(config)
    clock = FakeClock()
    sensor = FakeSensor()
    notifier = FakeNotifier()
    sm = AeratorStateMachine(clock=clock, sensor=sensor, notifier=notifier, cfg=mc)

    assert sm._cfg.alert_delay_seconds == config.ALERT_DELAY_SECONDS
    assert sm._cfg.recovery_seconds == config.RECOVERY_SECONDS
    assert sm._cfg.remind_every_minutes == config.REMIND_EVERY_MINUTES
    assert sm._cfg.max_reminders == config.MAX_REMINDERS
    assert sm._cfg.run_on_amps == config.RUN_ON_AMPS
    assert sm._cfg.run_off_amps == config.RUN_OFF_AMPS
    assert sm._cfg.normal_amps_hint == config.NORMAL_AMPS_HINT
    assert sm._cfg.pond_name == config.POND_NAME


def test_full_alert_scenario_using_config_module_values():
    """
    Drive a full stop -> alert -> recover scenario using config.py directly.

    Asserts the 30-35s alert timing SLA so changing ALERT_DELAY_SECONDS in config.py
    (e.g. to 60) fails this test unless the test expectation is deliberately updated.
    """
    mc = build_monitor_config(config)
    clock = FakeClock()
    sensor = FakeSensor(amps=config.RUN_ON_AMPS + 2.0)
    notifier = FakeNotifier(signal="18")
    sm = AeratorStateMachine(clock=clock, sensor=sensor, notifier=notifier, cfg=mc)

    # Confirm running using config.RUN_ON_CONSECUTIVE + median settle
    _step_seconds(sm, clock, config.MEDIAN_WINDOW + config.RUN_ON_CONSECUTIVE)
    assert sm.state() == STATE_RUNNING

    # Drop below config.RUN_OFF_AMPS and verify alert fires at config.ALERT_DELAY_SECONDS
    # (and within <= 35s total wall time from stop, catching accidental config changes like 60s)
    sensor.amps = max(0.0, config.RUN_OFF_AMPS - 1.5)
    alert_elapsed_s = None
    for sec in range(1, 45):
        _step_seconds(sm, clock, 1)
        if len(notifier.messages) == 1:
            alert_elapsed_s = sec
            break

    assert alert_elapsed_s is not None
    assert 30 <= alert_elapsed_s <= 35
    assert sm.state() == STATE_STOPPED_ALERTED
    assert "Off for {}s.".format(config.ALERT_DELAY_SECONDS) in notifier.messages[0]
    assert "(normal {})".format(config.NORMAL_AMPS_HINT) in notifier.messages[0]
    assert config.POND_NAME in notifier.messages[0]

    # Recover above config.RUN_ON_AMPS and hold for config.RECOVERY_SECONDS
    sensor.amps = config.RUN_ON_AMPS + 2.2
    _step_seconds(sm, clock, config.MEDIAN_WINDOW + config.RUN_ON_CONSECUTIVE + config.RECOVERY_SECONDS)
    assert sm.state() == STATE_RUNNING
    assert len(notifier.messages) == 2
    assert "OK: Aerator RUNNING again." in notifier.messages[1]

