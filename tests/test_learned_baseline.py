"""
Comprehensive pytest suite for Learned Baseline mode (shared wires, persistence,
re-learn >25% confirmation, 0.5*unit & 25% boundary/mutation checks, 10%/12% sag,
units 1..4, boot warning, and learning safety guards).
"""

import config
from core.interfaces import IBaselineStore
from core.learn_manager import LearnManager
from core.monitor_config import MonitorConfig
from core.multi_channel import MultiChannelMonitor
from core.state_machine import (
    STATE_BOOT,
    STATE_DISARMED,
    STATE_RUNNING,
    STATE_STOPPED_ALERTED,
    STATE_STOP_PENDING,
)
from device.flash_baseline_store import FlashBaselineStore
from tests.fakes import FakeClock, FakeNotifier, FakeSensor


class FakeBaselineStore(IBaselineStore):
    """In-memory baseline store simulating flash load/save, corrupt data, and .bak."""

    def __init__(self, initial=None) -> None:
        self.data = initial
        self.backup = None
        self.save_calls = []

    def load(self):
        return self.data

    def save(self, data: dict, create_backup: bool = False) -> bool:
        if create_backup and self.data is not None:
            self.backup = dict(self.data)
        self.data = data
        self.save_calls.append({"data": data, "create_backup": create_backup})
        return True


def _make_shared_monitor(
    channel_specs,
    store=None,
    group_window_seconds: int = 5,
    learn_seconds: int = 20,
):
    clock = FakeClock()
    notifier = FakeNotifier(signal="22")
    mon = MultiChannelMonitor(
        clock=clock,
        notifier=notifier,
        pond_name="Pond1",
        group_window_seconds=group_window_seconds,
        baseline_store=store,
        learn_seconds=learn_seconds,
        learn_stability_pct=10.0,
        min_learn_amps=0.5,
        learn_sanity_pct=40.0,
        relearn_diff_pct=25.0,
        relearn_confirm_seconds=30,
    )
    sensors = {}
    for spec in channel_specs:
        name = spec["name"]
        sensor = FakeSensor(amps=spec.get("amps", 0.0), valid=spec.get("valid", True))
        cfg = MonitorConfig(
            pond_name="Pond1",
            aerator_name=name,
            aerator_label=spec.get("label", ""),
            units=spec.get("units", 1),
            degraded_fraction=spec.get("degraded_fraction", 0.5),
            expected_unit_amps=spec.get("expected_unit_amps", None),
            run_on_amps=spec.get("run_on_amps", 3.0),
            run_off_amps=spec.get("run_off_amps", 2.0),
            alert_if_off_at_boot=spec.get("alert_if_off_at_boot", True),
        )
        mon.add_channel(
            name=name,
            pin=spec.get("pin", 34),
            enabled=spec.get("enabled", True),
            sensor=sensor,
            cfg=cfg,
            label=spec.get("label", ""),
        )
        sensors[name] = sensor
    return mon, clock, sensors, notifier


def _step(mon: MultiChannelMonitor, clock: FakeClock, seconds: int) -> None:
    for _ in range(seconds):
        clock.advance_s(1)
        mon.update_all()


def test_learn_accepted_and_reported_via_sms():
    store = FakeBaselineStore()
    mon, clock, sensors, notifier = _make_shared_monitor(
        [{"name": "1", "units": 3, "amps": 15.6}],
        store=store,
    )
    assert mon.trigger_learn() == LearnManager.STATE_LEARNING
    _step(mon, clock, 20)

    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.has_baseline() is True
    assert mon.slots()[0].machine.baseline_amps() == 15.6
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "Learned Wire 1: 15.6A for 3 aerators (5.2A each)"
    assert store.data["channels"]["1"] == {
        "baseline_amps": 15.6,
        "confirmed_baseline_amps": 15.6,
        "units": 3,
        "mode": "threshold",
    }


def test_learn_sanity_check_warns_above_40_pct_from_expected():
    store = FakeBaselineStore()
    mon, clock, _, notifier = _make_shared_monitor(
        [{"name": "1", "units": 3, "amps": 7.5, "expected_unit_amps": 5.2}],
        store=store,
    )
    mon.trigger_learn()
    _step(mon, clock, 20)

    # unit = 2.5A vs expected 5.2A (~52% off -> triggers sanity warning)
    assert len(notifier.messages) == 1
    assert "WARN: differs >40%" in notifier.messages[0]
    assert len(notifier.messages[0]) <= 160


def test_learn_rejected_when_unstable_or_too_low():
    store = FakeBaselineStore()
    mon, clock, sensors, notifier = _make_shared_monitor(
        [
            {"name": "1", "units": 2, "amps": 10.0},
            {"name": "2", "units": 1, "amps": 0.3},
        ],
        store=store,
    )
    mon.trigger_learn()
    # Channel 1 swings 8.0 <-> 12.0 (40% spread > 10%); Channel 2 stays at 0.3A (< 0.5A)
    for s in range(20):
        sensors["1"].amps = 8.0 if (s % 2 == 0) else 12.0
        _step(mon, clock, 1)

    rejs = mon.learn_manager().last_rejections()
    assert "unstable" in rejs["1"]
    assert "too low" in rejs["2"]
    assert mon.slots()[0].machine.has_baseline() is False
    assert mon.slots()[1].machine.has_baseline() is False
    assert store.data is None
    assert notifier.messages == []


def test_persistence_reload_and_corrupt_or_mismatched_units_fallback(tmp_path, capsys):
    # 1) Corrupt/missing data in FakeBaselineStore falls back safely
    corrupt_store = FakeBaselineStore(initial={"version": 999, "bad": True})
    mon_bad, _, _, _ = _make_shared_monitor(
        [{"name": "1", "units": 3, "amps": 15.6}],
        store=corrupt_store,
    )
    assert mon_bad.load_stored_baselines() == {}
    assert mon_bad.slots()[0].machine.has_baseline() is False

    # 2) Mismatched units in store vs config.py rejects stale baseline
    mismatch_store = FakeBaselineStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 10.4, "units": 2}}}
    )
    mon_mis, _, _, _ = _make_shared_monitor(
        [{"name": "1", "units": 3, "amps": 15.6}],
        store=mismatch_store,
    )
    assert mon_mis.load_stored_baselines() == {}
    assert mon_mis.slots()[0].machine.has_baseline() is False
    assert "please re-learn" in capsys.readouterr().out

    # 3) Real FlashBaselineStore atomic save, .bak creation, and corrupt file handling
    fpath = tmp_path / "baselines.json"
    flash = FlashBaselineStore(str(fpath))
    assert flash.save({"version": 1, "channels": {"1": {"baseline_amps": 15.6, "units": 3}}}) is True
    assert flash.load()["channels"]["1"]["baseline_amps"] == 15.6
    assert flash.save({"version": 1, "channels": {"1": {"baseline_amps": 16.0, "units": 3}}}, create_backup=True) is True
    assert (tmp_path / "baselines.json.bak").exists()
    assert not (tmp_path / "baselines.json.tmp").exists()

    # Corrupt primary file on disk -> restores cleanly from .bak backup!
    fpath.write_text("{corrupt json", encoding="utf-8")
    restored = flash.load()
    assert restored is not None
    assert restored["channels"]["1"]["baseline_amps"] == 15.6

    # Corrupt BOTH primary and .bak -> load returns None safely without raising
    (tmp_path / "baselines.json.bak").write_text("{also corrupt", encoding="utf-8")
    assert flash.load() is None


def test_relearn_over_25pct_confirm_timeout_and_rejection():
    store = FakeBaselineStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 15.6, "units": 3}}}
    )
    mon, clock, sensors, notifier = _make_shared_monitor(
        [{"name": "1", "units": 3, "amps": 10.4}],  # 33.3% drop from 15.6A (> 25%)
        store=store,
    )
    mon.load_stored_baselines()
    sensors["1"].amps = 15.6
    _step(mon, clock, 5)
    assert mon.slots()[0].machine.state() == STATE_RUNNING

    # Case A: Re-learn to 10.4A (> 25% diff) -> asks confirmation, keeps old 15.6A!
    sensors["1"].amps = 10.4
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING
    assert mon.slots()[0].machine.baseline_amps() == 15.6  # Old kept!
    assert "New baseline 10.4A, old 15.6A (Wire 1). Press LEARN again within 30 s to confirm" in notifier.messages[-1]

    # Timeout (> 30 s) -> discards candidate, keeps 15.6A
    _step(mon, clock, 31)
    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 15.6
    assert store.backup is None

    # Case B: Re-learn again and confirm within 30 s -> creates .bak and updates to 10.4A
    notifier.messages.clear()
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING
    _step(mon, clock, 10)  # Within 30 s
    assert mon.trigger_learn() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 10.4
    assert store.backup["channels"]["1"]["baseline_amps"] == 15.6
    assert "Learned Wire 1: 10.4A for 3 aerators" in notifier.messages[-1]


def test_relearn_exact_25pct_boundary_for_mutation_check():
    """Exactly 25.0% change overwrites directly (>25% triggers confirm)."""
    store = FakeBaselineStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 10.0, "units": 2}}}
    )
    mon, clock, sensors, notifier = _make_shared_monitor(
        [{"name": "1", "units": 2, "amps": 10.0}],
        store=store,
    )
    mon.load_stored_baselines()
    _step(mon, clock, 5)

    # Exactly +25.0% (10.0 -> 12.5): <= 25% so no confirmation needed
    sensors["1"].amps = 12.5
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_IDLE
    assert mon.slots()[0].machine.baseline_amps() == 12.5

    # Slightly above +25% (12.5 -> 15.7 is +25.6%): requires confirmation
    sensors["1"].amps = 15.7
    mon.trigger_learn()
    _step(mon, clock, 20)
    assert mon.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING
    assert mon.slots()[0].machine.baseline_amps() == 12.5


def test_units_1_2_3_4_and_10pct_sag_immunity():
    for units in (1, 2, 3, 4):
        b_amps = 5.0 * units
        store = FakeBaselineStore(
            initial={"version": 1, "channels": {"1": {"baseline_amps": b_amps, "units": units}}}
        )
        mon, clock, sensors, notifier = _make_shared_monitor(
            [{"name": "1", "units": units, "amps": b_amps}],
            store=store,
        )
        mon.load_stored_baselines()
        _step(mon, clock, 5)
        assert mon.slots()[0].machine.state() == STATE_RUNNING

        # 10% voltage sag must NEVER alert on 1..4 units
        sensors["1"].amps = b_amps * 0.90
        _step(mon, clock, 60)
        assert mon.slots()[0].machine.state() == STATE_RUNNING
        assert notifier.messages == []

        # Stop 1 unit -> alerts "1 of N aerators stopped"
        sensors["1"].amps = b_amps - 5.0
        _step(mon, clock, 40)
        assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
        assert "1 of {} aerators stopped".format(units) in notifier.messages[0]


def test_12pct_voltage_sag_borderline_on_4_units():
    """4 units is practical max: 0.5*unit = 12.5% drop, so 12% sag stays just safe unless fraction tightened."""
    store = FakeBaselineStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 20.0, "units": 4}}}
    )
    mon, clock, sensors, notifier = _make_shared_monitor(
        [{"name": "1", "units": 4, "amps": 20.0, "degraded_fraction": 0.5}],
        store=store,
    )
    mon.load_stored_baselines()
    _step(mon, clock, 5)

    # 12% sag = 17.6A (> 17.5A threshold = 20 - 0.5*5) -> stays RUNNING
    sensors["1"].amps = 17.6
    _step(mon, clock, 50)
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert notifier.messages == []

    # Tighter degraded_fraction = 0.45 (threshold = 17.75A): 12% sag (17.6A) alerts!
    store2 = FakeBaselineStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 20.0, "units": 4}}}
    )
    mon2, clock2, sensors2, notifier2 = _make_shared_monitor(
        [{"name": "1", "units": 4, "amps": 20.0, "degraded_fraction": 0.45}],
        store=store2,
    )
    mon2.load_stored_baselines()
    _step(mon2, clock2, 5)
    sensors2["1"].amps = 17.6
    _step(mon2, clock2, 40)
    assert mon2.slots()[0].machine.state() == STATE_STOPPED_ALERTED


def test_units_1_keeps_fixed_run_off_amps_extra_check():
    """For units=1, unloaded motor above 0.5*B (2.75A) but below RUN_OFF_AMPS (3.2A) still alerts."""
    store = FakeBaselineStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 5.5, "units": 1}}}
    )
    mon, clock, sensors, notifier = _make_shared_monitor(
        [{"name": "1", "units": 1, "amps": 5.5, "run_on_amps": 3.8, "run_off_amps": 3.2}],
        store=store,
    )
    mon.load_stored_baselines()
    _step(mon, clock, 5)
    assert mon.slots()[0].machine.state() == STATE_RUNNING

    # 3.0A > 0.5*unit (2.75A) but < RUN_OFF_AMPS (3.2A) -> must alert!
    sensors["1"].amps = 3.0
    _step(mon, clock, 40)
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 1


def test_one_of_three_stops_then_second_stops_then_partial_and_full_recovery():
    store = FakeBaselineStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 15.6, "units": 3}}}
    )
    mon, clock, sensors, notifier = _make_shared_monitor(
        [{"name": "1", "units": 3, "amps": 15.6}],
        store=store,
    )
    mon.load_stored_baselines()
    _step(mon, clock, 5)

    # 1 of 3 stops (11.8A)
    sensors["1"].amps = 11.8
    _step(mon, clock, 40)
    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "ALERT: Wire 1: 1 of 3 aerators stopped (11.8A, normal 15.6A). Pond1"

    # 2nd aerator stops (5.2A) -> escalates after 30s + 5s batch window
    sensors["1"].amps = 5.2
    _step(mon, clock, 40)
    assert len(notifier.messages) == 2
    assert notifier.messages[1] == "ALERT: Wire 1: 2 of 3 aerators stopped (5.2A, normal 15.6A). Pond1"

    # 1 restarts -> 1 of 3 still stopped (10.4A) -> partial recovery after 10s + 5s batch
    sensors["1"].amps = 10.4
    _step(mon, clock, 20)
    assert len(notifier.messages) == 3
    assert "partial recovery, 1 of 3 still stopped" in notifier.messages[2]

    # All 3 running again (15.5A) -> full recovery after 10s + 5s batch
    sensors["1"].amps = 15.5
    _step(mon, clock, 20)
    assert len(notifier.messages) == 4
    assert "OK: Wire 1: all 3 aerators RUNNING again" in notifier.messages[3]
    assert mon.slots()[0].machine.state() == STATE_RUNNING


def test_half_unit_boundary_for_mutation_check():
    """Exact B - 0.5*unit does NOT degrade (<, not <=); 0.1A lower triggers STOP_PENDING."""
    store = FakeBaselineStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 15.0, "units": 3}}}
    )
    mon, clock, sensors, notifier = _make_shared_monitor(
        [{"name": "1", "units": 3, "amps": 15.0}],
        store=store,
    )
    mon.load_stored_baselines()
    _step(mon, clock, 5)
    assert mon.slots()[0].machine.state() == STATE_RUNNING

    # unit = 5.0A -> B - 0.5*unit = 12.5A exactly -> holds RUNNING
    sensors["1"].amps = 12.5
    _step(mon, clock, 10)
    assert mon.slots()[0].machine.state() == STATE_RUNNING

    # Just below 12.5A (12.4A) -> enters STOP_PENDING after median settles
    sensors["1"].amps = 12.4
    _step(mon, clock, 5)
    assert mon.slots()[0].machine.state() == STATE_STOP_PENDING


def test_boot_sms_and_status_when_units_gt_1_has_no_baseline():
    store = FakeBaselineStore(initial=None)
    mon, clock, sensors, notifier = _make_shared_monitor(
        [
            {"name": "1", "units": 3, "amps": 15.0},
            {"name": "2", "units": 1, "amps": 5.0},
        ],
        store=store,
    )
    mon.load_stored_baselines()
    warned = mon.notify_missing_multiunit_baselines()

    assert warned == ["1"]  # Only units > 1 sends warning SMS
    assert notifier.messages == ["Wire 1: no baseline learned. Press LEARN."]
    assert "NO_BASE" in mon.format_status_line()


def test_learning_suspends_alerts_resets_machines_and_refuses_when_disarmed_or_alerted():
    store = FakeBaselineStore()
    mon, clock, sensors, notifier = _make_shared_monitor(
        [
            {"name": "1", "units": 3, "amps": 15.6},
            {"name": "2", "units": 2, "amps": 10.4},
        ],
        store=store,
    )
    _step(mon, clock, 5)

    # Disarmed -> refuses to learn
    mon.toggle_arm_all()
    assert mon.slots()[0].machine.state() == STATE_DISARMED
    assert mon.trigger_learn() == LearnManager.STATE_IDLE

    # Re-arm, run, then put channel 1 in STOP_PENDING -> refuses to learn while in alert/pending
    mon.toggle_arm_all()
    _step(mon, clock, 5)
    sensors["1"].amps = 0.0
    _step(mon, clock, 5)
    assert mon.slots()[0].machine.state() == STATE_STOP_PENDING
    assert mon.trigger_learn() == LearnManager.STATE_IDLE

    # Bring channel 1 back to running, then start learn and confirm alerts are suspended during 20s
    sensors["1"].amps = 15.6
    _step(mon, clock, 5)
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    notifier.messages.clear()

    assert mon.trigger_learn() == LearnManager.STATE_LEARNING
    # Even if readings stay below fallback or fluctuate slightly at start, zero stop alerts during 20s
    _step(mon, clock, 20)
    assert all("STOPPED" not in m for m in notifier.messages)
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert mon.slots()[1].machine.state() == STATE_RUNNING

    # Also test refusal when a channel has a debounced sensor fault (3 consecutive invalid reads)
    sensors["2"].valid = False
    _step(mon, clock, 3)
    assert mon.slots()[1].fault_active is True
    assert mon.trigger_learn() == LearnManager.STATE_IDLE


def test_grouping_still_works_with_learned_baselines():
    store = FakeBaselineStore(
        initial={
            "version": 1,
            "channels": {
                "1": {"baseline_amps": 15.6, "units": 3},
                "2": {"baseline_amps": 10.4, "units": 2},
            },
        }
    )
    mon, clock, sensors, notifier = _make_shared_monitor(
        [
            {"name": "1", "units": 3, "amps": 15.6},
            {"name": "2", "units": 2, "amps": 10.4},
        ],
        store=store,
        group_window_seconds=5,
    )
    mon.load_stored_baselines()
    _step(mon, clock, 5)

    # Both wires degrade simultaneously -> ONE grouped SMS
    sensors["1"].amps = 10.4
    sensors["2"].amps = 5.2
    _step(mon, clock, 40)

    assert len(notifier.messages) == 1
    assert notifier.messages[0] == "ALERT: Aerators 1,2 STOPPED. Pond1"
