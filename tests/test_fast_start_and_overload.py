"""
Tests for Change Plan 3:
- Fast start (~3 s BOOT filter seeding)
- Per-channel threshold inheritance + boot printout
- Baseline-derived RUN_ON / RUN_OFF
- Stuck-in-BOOT diagnostic (> 30 s, once/min + Serial status)
- 2-3 A config defaults
- Grouped learn SMS (and >160-char splitting without truncation)
- Overload warning guard rails, 6x 3s surge immunity, 1/hr limit, max repeats
- Boundary & mutation checks on start threshold, 1.5x, 1.3x, and 1-per-hour limit
"""

import config
from core.interfaces import IBaselineStore
from core.learn_manager import LearnManager
from core.monitor_config import MonitorConfig, build_monitor_config
from core.multi_channel import MultiChannelMonitor
from core.state_machine import AeratorStateMachine, STATE_BOOT, STATE_DISARMED, STATE_RUNNING
from tests.fakes import FakeClock, FakeNotifier, FakeSensor


class MemStore(IBaselineStore):
    def __init__(self, initial=None) -> None:
        self.data = initial

    def load(self):
        return self.data

    def save(self, data: dict, create_backup: bool = False) -> bool:
        self.data = data
        return True


def _step_sm(sm: AeratorStateMachine, clock: FakeClock, seconds: int) -> None:
    for _ in range(seconds):
        clock.advance_s(1)
        sm.update()


def test_config_2_to_3a_motor_defaults():
    assert config.RUN_ON_AMPS == 1.5
    assert config.RUN_OFF_AMPS == 1.0
    assert config.NORMAL_AMPS_HINT == "2-3A"
    assert config.OVERLOAD_FRACTION == 1.5
    assert config.OVERLOAD_RECOVER_FRACTION == 1.3
    assert config.OVERLOAD_SECONDS == 60
    for ch in config.CHANNELS:
        mc = build_monitor_config(config, channel_cfg=ch)
        assert mc.run_on_amps == 1.5
        assert mc.run_off_amps == 1.0
        assert mc.normal_amps_hint == "2-3A"
        assert mc.threshold_source == "global"


def test_threshold_inheritance_and_boot_printout(monkeypatch, capsys):
    # Changing global config values automatically updates every non-overridden channel
    monkeypatch.setattr(config, "RUN_ON_AMPS", 2.4)
    monkeypatch.setattr(config, "RUN_OFF_AMPS", 1.6)
    monkeypatch.setattr(config, "NORMAL_AMPS_HINT", "4-5A")

    clock = FakeClock()
    notifier = FakeNotifier()
    mon = MultiChannelMonitor(clock=clock, notifier=notifier, pond_name="Pond1")

    ch1 = dict(config.CHANNELS[0])  # Inherits global
    ch2 = dict(config.CHANNELS[1])
    ch2["run_on_amps"] = 5.0        # Explicit override

    mon.add_channel("1", 34, True, FakeSensor(0.0), build_monitor_config(config, ch1))
    mon.add_channel("2", 35, True, FakeSensor(0.0), build_monitor_config(config, ch2))

    cfg1 = mon.slots()[0].machine._cfg
    cfg2 = mon.slots()[1].machine._cfg
    assert (cfg1.run_on_amps, cfg1.run_off_amps, cfg1.normal_amps_hint) == (2.4, 1.6, "4-5A")
    assert cfg1.threshold_source == "global"
    assert (cfg2.run_on_amps, cfg2.run_off_amps, cfg2.normal_amps_hint) == (5.0, 1.6, "4-5A")
    assert cfg2.threshold_source == "overridden"

    out = capsys.readouterr().out
    assert "MAIN" in out and "(global)" in out
    assert "A2" in out and "(overridden)" in out


def test_fast_start_detects_running_in_3_seconds_at_boot_and_rearm():
    clock = FakeClock()
    sensor = FakeSensor(amps=2.5)
    notifier = FakeNotifier()
    sm = AeratorStateMachine(clock=clock, sensor=sensor, notifier=notifier, cfg=MonitorConfig())

    # 1s, 2s -> still BOOT; 3s -> RUNNING!
    _step_sm(sm, clock, 2)
    assert sm.state() == STATE_BOOT
    _step_sm(sm, clock, 1)
    assert sm.state() == STATE_RUNNING

    # Disarm and re-arm while motor runs -> also reaches RUNNING in 3s
    sm.toggle_arm()
    assert sm.state() == STATE_DISARMED
    sm.toggle_arm()
    assert sm.state() == STATE_BOOT
    _step_sm(sm, clock, 2)
    assert sm.state() == STATE_BOOT
    _step_sm(sm, clock, 1)
    assert sm.state() == STATE_RUNNING


def test_baseline_derived_thresholds_and_units_gt_1_ignores_fixed_run_off():
    # units=1 with small motor baseline 2.2A (< config 3.0A): derived RUN_ON=1.1A, RUN_OFF=0.77A
    clock = FakeClock()
    sensor = FakeSensor(amps=2.2)
    notifier = FakeNotifier()
    cfg1 = MonitorConfig(units=1, baseline_amps=2.2, run_on_amps=3.0, run_off_amps=0.5)
    sm1 = AeratorStateMachine(clock=clock, sensor=sensor, notifier=notifier, cfg=cfg1)

    assert abs(sm1.derived_run_on_amps() - 1.1) < 1e-6
    assert abs(sm1.derived_run_off_amps() - 0.77) < 1e-6
    _step_sm(sm1, clock, 3)
    assert sm1.state() == STATE_RUNNING

    # units=2 with baseline 2.0A (unit=1.0A) even when config run_off_amps is 1.8A:
    # fixed run_off_amps is NOT applied for units > 1
    sensor2 = FakeSensor(amps=2.0)
    cfg2 = MonitorConfig(units=2, baseline_amps=2.0, run_on_amps=3.0, run_off_amps=1.8)
    sm2 = AeratorStateMachine(clock=clock, sensor=sensor2, notifier=notifier, cfg=cfg2)
    _step_sm(sm2, clock, 10)
    assert sm2.state() == STATE_RUNNING
    assert notifier.messages == []


def test_boot_diagnostic_after_30s_once_per_minute_and_status_line(capsys):
    clock = FakeClock()
    notifier = FakeNotifier()
    mon = MultiChannelMonitor(clock=clock, notifier=notifier, pond_name="Pond1")
    sensor = FakeSensor(amps=1.1)  # > 0.3A but <= 1.5A start level
    mon.add_channel("1", 34, True, sensor, MonitorConfig(aerator_name="1", run_on_amps=1.5, run_off_amps=1.0))
    capsys.readouterr()  # Clear boot channel print

    # Up to 30s -> no diagnostic yet
    for _ in range(30):
        clock.advance_s(1)
        mon.update_all()
    assert "BOOT, current" not in capsys.readouterr().out
    assert mon.slots()[0].machine.boot_diag_active() is False

    # At 31s (> 30s) -> prints diagnostic and flags status line
    clock.advance_s(1)
    mon.update_all()
    out = capsys.readouterr().out
    assert "Channel 1: BOOT, current 1.1A is below start level 1.5A" in out
    assert "BOOT<1.5A" in mon.format_status_line()

    # Next 59s -> silent (once per minute)
    for _ in range(59):
        clock.advance_s(1)
        mon.update_all()
    assert "BOOT, current" not in capsys.readouterr().out

    # At +60s -> prints again
    clock.advance_s(1)
    mon.update_all()
    assert "Channel 1: BOOT, current 1.1A is below start level 1.5A" in capsys.readouterr().out


def test_grouped_learn_sms_one_message_and_splits_over_160_chars(capsys):
    # Part A: 3 channels fit in ONE grouped SMS while Serial gets all 3 lines
    store = MemStore()
    clock = FakeClock()
    notifier = FakeNotifier()
    mon = MultiChannelMonitor(clock=clock, notifier=notifier, baseline_store=store, learn_seconds=20)
    for name, units, amps in (("1", 3, 15.6), ("2", 2, 10.4), ("3", 1, 5.2)):
        mon.add_channel(name, 34, True, FakeSensor(amps), MonitorConfig(aerator_name=name, units=units))

    mon.trigger_learn()
    for _ in range(20):
        clock.advance_s(1)
        mon.update_all()

    out = capsys.readouterr().out
    assert "Learned Wire 1: 15.6A for 3 aerators (5.2A each)" in out
    assert "Learned Wire 2: 10.4A for 2 aerators (5.2A each)" in out
    assert "Learned Wire 3: 5.2A for 1 aerator (5.2A each)" in out
    assert len(notifier.messages) == 1
    assert len(notifier.messages[0]) <= 160
    assert "W1:15.6A" in notifier.messages[0]
    assert "W2:10.4A" in notifier.messages[0]
    assert "W3:5.2A" in notifier.messages[0]

    # Part B: 4 channels with long labels -> splits into multiple <=160 char SMS, no truncation
    store2 = MemStore()
    notifier2 = FakeNotifier()
    mon2 = MultiChannelMonitor(clock=clock, notifier=notifier2, baseline_store=store2, learn_seconds=20)
    long_labels = [
        ("1", "NorthDeepCornerSectorA", 3, 15.6),
        ("2", "SouthDeepCornerSectorB", 2, 10.4),
        ("3", "EastShallowPaddleLineC", 2, 10.2),
        ("4", "WestShallowPaddleLineD", 1, 5.1),
    ]
    for name, label, units, amps in long_labels:
        mon2.add_channel(
            name,
            34,
            True,
            FakeSensor(amps),
            MonitorConfig(aerator_name=name, aerator_label=label, units=units, expected_unit_amps=10.0),
            label=label,
        )

    mon2.trigger_learn()
    for _ in range(20):
        clock.advance_s(1)
        mon2.update_all()

    assert len(notifier2.messages) >= 2
    joined = " ".join(notifier2.messages)
    for msg in notifier2.messages:
        assert len(msg) <= 160
        assert msg.startswith("Learned ")
    for _, label, _, _ in long_labels:
        assert label in joined


def test_overload_6x_startup_surge_3s_does_not_trigger():
    clock = FakeClock()
    sensor = FakeSensor(amps=15.6)
    notifier = FakeNotifier()
    cfg = MonitorConfig(aerator_name="1", units=3, baseline_amps=15.6)
    sm = AeratorStateMachine(clock=clock, sensor=sensor, notifier=notifier, cfg=cfg)
    _step_sm(sm, clock, 3)
    assert sm.state() == STATE_RUNNING

    # 6x start-up surge (93.6A) for 3 seconds, then return to normal
    sensor.amps = 15.6 * 6.0
    _step_sm(sm, clock, 3)
    sensor.amps = 15.6
    _step_sm(sm, clock, 120)

    assert notifier.messages == []
    assert sm.overload_active() is False


def test_overload_warning_recovery_rate_limit_max_repeats_and_guards():
    clock = FakeClock()
    sensor = FakeSensor(amps=15.6)
    notifier = FakeNotifier()
    cfg = MonitorConfig(
        aerator_name="1",
        units=3,
        baseline_amps=15.6,
        overload_fraction=1.5,
        overload_recover_fraction=1.3,
        overload_seconds=60,
        overload_repeat_minutes=60,
        overload_max_repeats=2,
    )
    sm = AeratorStateMachine(clock=clock, sensor=sensor, notifier=notifier, cfg=cfg)
    _step_sm(sm, clock, 3)
    assert sm.state() == STATE_RUNNING

    # Guard: DISARMED suppresses overload
    sm.toggle_arm()
    sensor.amps = 30.0
    _step_sm(sm, clock, 90)
    assert notifier.messages == []
    sm.toggle_arm()
    sensor.amps = 15.6
    _step_sm(sm, clock, 3)

    # Sustained overload > 1.5*15.6 (23.4A) for 60s -> warning SMS, state stays RUNNING
    sensor.amps = 24.0
    _step_sm(sm, clock, 65)
    assert sm.state() == STATE_RUNNING
    assert sm.overload_active() is True
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "WARNING: Wire 1 current 24.0A, normal 15.6A (overload?)"

    # Drop below 1.3*15.6 (20.28A) -> recovery note
    sensor.amps = 19.0
    _step_sm(sm, clock, 5)
    assert sm.overload_active() is False
    assert len(notifier.messages) == 2
    assert "OK: Wire 1 current normal again" in notifier.messages[1]

    # Surge again 10 min later (within 1 hr of first warning) -> rate-limited, NO SMS yet!
    sensor.amps = 24.0
    _step_sm(sm, clock, 10 * 60)
    assert sm.overload_active() is True
    assert len(notifier.messages) == 2

    # Keep overloaded for 4 more hours -> max 2 repeats allowed (total 3 WARNINGs across episode)
    for _ in range(4 * 60):
        _step_sm(sm, clock, 60)
    warnings = [m for m in notifier.messages if m.startswith("WARNING:")]
    assert len(warnings) == 3  # 1 initial + 2 repeats max

    # Guard: without learned baseline, overload never triggers
    sm_nobase = AeratorStateMachine(
        clock=FakeClock(),
        sensor=FakeSensor(amps=50.0),
        notifier=FakeNotifier(),
        cfg=MonitorConfig(aerator_name="2", baseline_amps=None),
    )
    _step_sm(sm_nobase, sm_nobase._clock, 120)
    assert sm_nobase.overload_active() is False


def test_start_threshold_exact_boundary_for_mutation_check():
    """amps == RUN_ON_AMPS (1.5) must NOT enter RUNNING (requires > 1.5)."""
    clock = FakeClock()
    sensor = FakeSensor(amps=1.5)
    notifier = FakeNotifier()
    sm = AeratorStateMachine(
        clock=clock,
        sensor=sensor,
        notifier=notifier,
        cfg=MonitorConfig(run_on_amps=1.5, run_off_amps=1.0),
    )
    _step_sm(sm, clock, 10)
    assert sm.state() == STATE_BOOT

    sensor.amps = 1.6
    _step_sm(sm, clock, 5)
    assert sm.state() == STATE_RUNNING


def test_overload_1_5_and_1_3_boundaries_for_mutation_check():
    """Exact 1.5*B does not trigger (>), exact 1.3*B does not recover (<)."""
    clock = FakeClock()
    sensor = FakeSensor(amps=10.0)
    notifier = FakeNotifier()
    cfg = MonitorConfig(
        aerator_name="1",
        units=2,
        baseline_amps=10.0,
        overload_fraction=1.5,
        overload_recover_fraction=1.3,
        overload_seconds=60,
    )
    sm = AeratorStateMachine(clock=clock, sensor=sensor, notifier=notifier, cfg=cfg)
    _step_sm(sm, clock, 3)

    # Exactly 1.5 * 10.0 = 15.0A -> must NOT trigger overload
    sensor.amps = 15.0
    _step_sm(sm, clock, 80)
    assert sm.overload_active() is False
    assert notifier.messages == []

    # 15.1A for 60s -> triggers overload
    sensor.amps = 15.1
    _step_sm(sm, clock, 65)
    assert sm.overload_active() is True
    assert len(notifier.messages) == 1

    # Exactly 1.3 * 10.0 = 13.0A -> must NOT clear overload
    sensor.amps = 13.0
    _step_sm(sm, clock, 10)
    assert sm.overload_active() is True
    assert len(notifier.messages) == 1

    # 12.9A (< 1.3*B) -> clears overload and sends recovery note
    sensor.amps = 12.9
    _step_sm(sm, clock, 5)
    assert sm.overload_active() is False
    assert len(notifier.messages) == 2


def test_overload_1_per_hour_limit_exact_boundary_for_mutation_check():
    """Repeat warning fires at exact 60 min (3,600,000 ms, >=), not at 59m59s or later."""
    clock = FakeClock()
    sensor = FakeSensor(amps=10.0)
    notifier = FakeNotifier()
    cfg = MonitorConfig(
        aerator_name="1",
        units=2,
        baseline_amps=10.0,
        overload_seconds=60,
        overload_repeat_minutes=60,
        overload_max_repeats=2,
    )
    sm = AeratorStateMachine(clock=clock, sensor=sensor, notifier=notifier, cfg=cfg)
    _step_sm(sm, clock, 3)

    # Initial overload warning fires after median settle + 60s
    sensor.amps = 16.0
    _step_sm(sm, clock, 65)
    assert len(notifier.messages) == 1
    t_first = sm._overload_last_sent_ms

    # Advance to 1ms before 60 minutes since t_first
    remain_ms = (60 * 60 * 1000) - clock.diff_ms(clock.now_ms(), t_first)
    clock.advance_ms(remain_ms - 1)
    sm.update()
    assert len(notifier.messages) == 1

    # Exact 60 minutes (>=) -> repeat fires
    clock.advance_ms(1)
    sm.update()
    assert len(notifier.messages) == 2
