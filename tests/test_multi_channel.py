"""
Comprehensive pytest suite for 4-aerator multi-channel support, alert grouping,
mixed-event rules, intentionally-off boot behavior, and sensor fault isolation.
"""

import config
from core.monitor_config import MonitorConfig, build_monitor_config
from core.multi_channel import MultiChannelMonitor
from core.state_machine import STATE_BOOT, STATE_DISARMED, STATE_RUNNING, STATE_STOPPED_ALERTED
from tests.fakes import FakeClock, FakeNotifier, FakeSensor


class FaultySensor(FakeSensor):
    """Sensor double that can raise exceptions on demand to test fault isolation."""

    def __init__(self, amps: float = 0.0, valid: bool = True, raise_exc=None) -> None:
        super().__init__(amps=amps, valid=valid)
        self.raise_exc = raise_exc

    def read_amps(self) -> float:
        if self.raise_exc is not None:
            raise self.raise_exc
        return super().read_amps()


def _make_4ch(
    group_window_seconds: int = 5,
    overrides=None,
    disabled=None,
):
    overrides = overrides or {}
    disabled = set(disabled or [])
    clock = FakeClock()
    notifier = FakeNotifier(signal="20")
    mon = MultiChannelMonitor(
        clock=clock,
        notifier=notifier,
        pond_name="Pond1",
        group_window_seconds=group_window_seconds,
    )
    _THRESHOLD_CHANNELS = [
        {"name": "1", "pin": 34, "enabled": True, "mode": "threshold"},
        {"name": "2", "pin": 35, "enabled": True, "mode": "threshold"},
        {"name": "3", "pin": 32, "enabled": True, "mode": "threshold"},
        {"name": "4", "pin": 33, "enabled": True, "mode": "threshold"},
    ]
    sensors = {}
    for ch in _THRESHOLD_CHANNELS:
        name = ch["name"]
        merged = dict(ch)
        if name in overrides:
            merged.update(overrides[name])
        enabled = merged.get("enabled", True) and (name not in disabled)
        sensor = FaultySensor(amps=0.0) if enabled else None
        cfg = build_monitor_config(config, channel_cfg=merged)
        mon.add_channel(
            name=name,
            pin=merged["pin"],
            enabled=enabled,
            sensor=sensor,
            cfg=cfg,
            label=merged.get("label", ""),
        )
        if sensor is not None:
            sensors[name] = sensor
    return mon, clock, sensors, notifier


def _step_seconds(mon: MultiChannelMonitor, clock: FakeClock, seconds: int) -> None:
    for _ in range(seconds):
        clock.advance_s(1)
        mon.update_all()


def _start_all_running(mon: MultiChannelMonitor, clock: FakeClock, sensors: dict, amps: float = 5.5) -> None:
    for s in sensors.values():
        s.amps = amps
    _step_seconds(mon, clock, 6)
    for idx in mon.enabled_indices():
        assert mon.slots()[idx].machine.state() == STATE_RUNNING


def test_config_channels_pins_and_defaults():
    assert config.GROUP_WINDOW_SECONDS == 5
    assert config.ALERT_DROP_AMPS == 2.0
    assert config.LARGE_DROP_AMPS == 8.0
    assert config.MIN_RUN_AMPS == 1.0
    assert config.OBSERVE_ONLY is False
    assert config.ENABLE_CALL is False
    assert len(config.CHANNELS) == 4
    assert [c["id"] for c in config.CHANNELS] == ["1", "2", "3", "4"]
    assert config.CHANNELS[0]["name"] == "MAIN"
    assert [c["pin"] for c in config.CHANNELS] == [34, 35, 32, 33]

    # Channel 1 defaults to main-wire adaptive "level" mode (0-40A Wokwi pot); 2-4 disabled
    assert config.CHANNELS[0]["enabled"] is True
    assert config.CHANNELS[0]["mode"] == "level"
    assert config.CHANNELS[0]["sim_max_amps"] == 40.0
    for c in config.CHANNELS[1:]:
        assert c["enabled"] is False
        assert c["mode"] == "threshold"

    for c in config.CHANNELS:
        assert c["alert_if_off_at_boot"] is True
        mc = build_monitor_config(config, channel_cfg=c)
        assert mc.aerator_name == c["id"]
        assert mc.serial_name == c.get("name", "")
        assert mc.run_on_amps == config.RUN_ON_AMPS
        assert mc.run_off_amps == config.RUN_OFF_AMPS
        assert mc.normal_amps_hint == config.NORMAL_AMPS_HINT
        assert mc.threshold_source == "global"


def test_channel_independence_and_label_formatting():
    mon, clock, sensors, notifier = _make_4ch(
        overrides={
            "2": {"label": "North", "normal_amps_hint": "2-3A", "run_on_amps": 1.8, "run_off_amps": 1.2}
        }
    )
    _start_all_running(mon, clock, sensors, 5.5)

    # Only Aerator 2 stops; 1, 3, 4 stay running
    sensors["2"].amps = 0.4
    _step_seconds(mon, clock, 40)

    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert mon.slots()[1].machine.state() == STATE_STOPPED_ALERTED
    assert mon.slots()[2].machine.state() == STATE_RUNNING
    assert mon.slots()[3].machine.state() == STATE_RUNNING

    assert len(notifier.messages) == 1
    msg = notifier.messages[0]
    assert msg == "ALERT: Aerator 2 (North) STOPPED. Current 0.4A (normal 2-3A). Off for 30s. Pond1"
    assert len(msg) < 160


def test_all_four_stop_together_gives_one_grouped_sms():
    mon, clock, sensors, notifier = _make_4ch()
    _start_all_running(mon, clock, sensors, 5.5)

    for s in sensors.values():
        s.amps = 0.0
    _step_seconds(mon, clock, 40)

    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "ALERT: Aerators 1,2,3,4 STOPPED. Pond1"


def test_two_stop_20s_apart_gives_two_separate_alerts():
    mon, clock, sensors, notifier = _make_4ch(group_window_seconds=5)
    _start_all_running(mon, clock, sensors, 5.5)

    # Aerator 1 stops at t=0
    sensors["1"].amps = 0.0
    _step_seconds(mon, clock, 20)

    # Aerator 2 stops at t=20s (outside 5s grouping window from Aerator 1)
    sensors["2"].amps = 0.0
    _step_seconds(mon, clock, 45)

    assert len(notifier.messages) == 2
    assert "ALERT: Aerator 1 STOPPED." in notifier.messages[0]
    assert "ALERT: Aerator 2 STOPPED." in notifier.messages[1]


def test_per_channel_thresholds():
    mon, clock, sensors, notifier = _make_4ch(
        overrides={
            "1": {"run_on_amps": 2.5, "run_off_amps": 2.0},
            "2": {"run_on_amps": 4.8, "run_off_amps": 4.0},
        }
    )
    _start_all_running(mon, clock, sensors, 5.5)

    # Both drop to 3.0 A: fine for A1 (off=2.0), stopped for A2 (off=4.0)
    sensors["1"].amps = 3.0
    sensors["2"].amps = 3.0
    _step_seconds(mon, clock, 40)

    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert mon.slots()[1].machine.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1
    assert "ALERT: Aerator 2 STOPPED." in notifier.messages[0]


def test_disabled_channel_is_ignored(capsys):
    mon, clock, sensors, notifier = _make_4ch(disabled={"3"})
    hidden = mon.log_disabled_channels()
    boot_out = capsys.readouterr().out
    assert hidden == 1
    assert "Disabled channels hidden: 1" in boot_out
    assert "DISABLED" not in boot_out
    assert "3" not in sensors
    assert mon.enabled_indices() == [0, 1, 3]
    _start_all_running(mon, clock, sensors, 5.5)

    for s in sensors.values():
        s.amps = 0.0
    _step_seconds(mon, clock, 40)

    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "ALERT: Aerators 1,2,4 STOPPED. Pond1"
    status = mon.format_status_line()
    assert "A3" not in status
    assert "OFF" not in status
    assert "A1:" in status and "A2:" in status and "A4:" in status


def test_grouped_reminders_and_grouped_recovery():
    mon, clock, sensors, notifier = _make_4ch()
    _start_all_running(mon, clock, sensors, 5.5)

    for s in sensors.values():
        s.amps = 0.0
    _step_seconds(mon, clock, 40)
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "ALERT: Aerators 1,2,3,4 STOPPED. Pond1"

    # Advance 10 min -> grouped reminder
    _step_seconds(mon, clock, 10 * 60)
    assert len(notifier.messages) == 2
    assert notifier.messages[1] == "REMINDER: Aerators 1,2,3,4 still STOPPED. Pond1"

    # All 4 resume together -> grouped OK recovery
    for s in sensors.values():
        s.amps = 5.4
    _step_seconds(mon, clock, 22)
    assert len(notifier.messages) == 3
    assert notifier.messages[2] == "OK: Aerators 1,2,3,4 RUNNING again. Pond1"


def test_mixed_events_combine_within_160_chars_and_split_if_longer():
    # Part A: 1 STOPPED + 1 RECOVERED fits in <= 160 ASCII chars -> ONE combined SMS
    clock = FakeClock()
    notifier = FakeNotifier()
    from core.alert_batcher import AlertBatcher

    batcher = AlertBatcher(clock=clock, notifier=notifier, pond_name="Pond1", group_window_seconds=5)
    m1 = "ALERT: Aerator 1 STOPPED. Current 0.0A (normal 5-6A). Off for 30s. Pond1"
    m2 = "OK: Aerator 2 RUNNING again. Current 5.2A. Was off 2 min. Pond1"
    assert len(m1 + " | " + m2) <= 160

    batcher.enqueue("STOPPED", "1", "", m1)
    clock.advance_s(2)
    batcher.enqueue("RECOVERED", "2", "", m2)
    clock.advance_s(3)  # Total 5s from first event
    sent = batcher.flush_due()

    assert sent == 1
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "{} | {}".format(m1, m2)
    assert len(notifier.messages[0]) <= 160

    # Part B: Long mixed events (> 160 chars combined) -> separate SMS, NEVER truncated!
    notifier.messages.clear()
    long_m1 = "ALERT: Aerator 1 (NorthDeepCorner) STOPPED. Current 0.0A (normal 5-6A). Off for 30s. Pond1"
    long_m2 = "OK: Aerator 2 (SouthEastCorner) RUNNING again. Current 5.2A. Was off 12 min. Pond1"
    assert len(long_m1 + " | " + long_m2) > 160

    batcher.enqueue("STOPPED", "1", "NorthDeepCorner", long_m1)
    batcher.enqueue("RECOVERED", "2", "SouthEastCorner", long_m2)
    clock.advance_s(5)
    sent = batcher.flush_due()

    assert sent == 2
    assert notifier.messages == [long_m1, long_m2]


def test_worst_case_alert_time_with_5s_group_window_about_38s():
    """
    Worst-case delay = 1s cadence + 3s median-of-5 + 30s ALERT_DELAY + 5s GROUP_WINDOW (~38s <= 40s).
    """
    mon, clock, sensors, notifier = _make_4ch(group_window_seconds=config.GROUP_WINDOW_SECONDS)
    _start_all_running(mon, clock, sensors, 5.5)

    sensors["1"].amps = 0.0
    alert_s = None
    for sec in range(1, 50):
        _step_seconds(mon, clock, 1)
        if len(notifier.messages) == 1:
            alert_s = sec
            break

    assert alert_s is not None
    # 3s median + 30s delay + 5s grouping = 38s (bounded <= 40s)
    assert 35 <= alert_s <= 40


def test_alert_if_off_at_boot_false_stays_silent_until_started():
    mon, clock, sensors, notifier = _make_4ch(
        overrides={"4": {"alert_if_off_at_boot": False}}
    )
    # Keep 1,2,3 running; leave 4 intentionally off for 15 minutes
    for k in ("1", "2", "3"):
        sensors[k].amps = 5.5
    sensors["4"].amps = 0.0
    _step_seconds(mon, clock, 15 * 60)

    assert mon.slots()[3].machine.state() == STATE_BOOT
    assert notifier.messages == []

    # Turn Aerator 4 on -> arms into RUNNING, then later stop alerts normally
    sensors["4"].amps = 5.5
    _step_seconds(mon, clock, 6)
    assert mon.slots()[3].machine.state() == STATE_RUNNING

    sensors["4"].amps = 0.0
    _step_seconds(mon, clock, 40)
    assert mon.slots()[3].machine.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1
    assert "ALERT: Aerator 4 STOPPED." in notifier.messages[0]


def test_sensor_fault_isolated_sends_single_alert_and_other_channels_keep_running():
    mon, clock, sensors, notifier = _make_4ch()
    _start_all_running(mon, clock, sensors, 5.5)

    # Channel 2 raises hardware read error; Channel 3 reports invalid sample
    sensors["2"].raise_exc = OSError("ADC timeout")
    sensors["3"].valid = False

    _step_seconds(mon, clock, 10)
    assert len(notifier.messages) == 1  # Grouped fault alert sent ONCE (no spam every second)
    assert notifier.messages[0] == "ALERT: Sensor problem on Aerators 2,3. Pond1"
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert mon.slots()[3].machine.state() == STATE_RUNNING

    # Fix Channel 2, keep Channel 1 running; verify Channel 1 stops & alerts normally
    sensors["2"].raise_exc = None
    sensors["2"].amps = 5.5
    sensors["3"].valid = True
    sensors["3"].amps = 5.5
    sensors["1"].amps = 0.0
    _step_seconds(mon, clock, 40)

    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert mon.slots()[1].fault_active is False
    assert "ALERT: Aerator 1 STOPPED." in notifier.messages[-1]


def test_shared_button_disarms_all_and_clears_pending_batch():
    mon, clock, sensors, notifier = _make_4ch()
    _start_all_running(mon, clock, sensors, 5.5)

    # Trigger STOPPED_ALERTED -> buffered in batcher during 5s window
    sensors["1"].amps = 0.0
    _step_seconds(mon, clock, 33)
    assert mon.batcher().has_pending() is True
    assert notifier.messages == []

    # Shared button press disarms all channels and drops pending batch
    assert mon.toggle_arm_all() == STATE_DISARMED
    assert mon.batcher().has_pending() is False
    for idx in mon.enabled_indices():
        assert mon.slots()[idx].machine.state() == STATE_DISARMED

    _step_seconds(mon, clock, 20)
    assert notifier.messages == []

    # Re-arm all -> all return to BOOT
    assert mon.toggle_arm_all() == STATE_BOOT
    for idx in mon.enabled_indices():
        assert mon.slots()[idx].machine.state() == STATE_BOOT


def test_grouping_window_exact_boundary_for_mutation_check():
    """Flushes at exact `group_window_seconds * 1000` (>=), not 1ms later (>)."""
    clock = FakeClock()
    notifier = FakeNotifier()
    from core.alert_batcher import AlertBatcher

    batcher = AlertBatcher(clock=clock, notifier=notifier, pond_name="Pond1", group_window_seconds=5)
    batcher.enqueue("STOPPED", "1", "", "ALERT: Aerator 1 STOPPED. Pond1")

    clock.advance_ms(4999)
    assert batcher.flush_due() == 0
    assert notifier.messages == []

    clock.advance_ms(1)  # Exact 5,000 ms
    assert batcher.flush_due() == 1
    assert len(notifier.messages) == 1
