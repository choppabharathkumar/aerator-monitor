"""
Regression tests for all audit findings (P0-P3) and Stage 2 single-channel features:
- Structured notification routing & full policy table (sensor faults NEVER dial calls)
- NOTIFY_MODE ("sms", "call", "both"), RING_SECONDS, call retry limit, cooldown, repeat cap
- Idle AT+CEREG? link-loss check & post-reset exponential backoff preservation
- Dual DANGER + HIGH_WARN suppression when surpassing MAX_AMPS
- FlashBaselineStore .bak restoration on corrupt/missing primary JSON
- Per-channel CT validation at boot & MAIN calibration log naming (no ch=AMAIN)
- validate_level_thresholds() boot checks & boundary assertions
- All 10 scripted SIM_SCENARIO timelines + [SIMULATED] Serial tags
"""

import sys
import time
import types

import pytest

import config
from core.alert_batcher import AlertBatcher
from core.monitor_config import (
    MonitorConfig,
    resolve_notify_mode,
    validate_level_thresholds,
)
from core.multi_channel import MultiChannelMonitor
from core.sim_scenarios import (
    ScenarioCurrentSensor,
    SimNetworkLinkNotifier,
    VALID_SCENARIOS,
)
from core.state_machine import STATE_RUNNING, STATE_STOPPED_ALERTED
from device.flash_baseline_store import FlashBaselineStore
from device.modem_notifier import ModemNotifier
from device.serial_notifier import SerialNotifier
from tests.fakes import FakeClock, FakeNotifier, FakeSensor
from tests.test_phase3_drivers import FakeUart


def _ready_responder(cmd: str) -> str:
    c = cmd.strip()
    if c in ("AT", "ATE0", "AT+CMGF=1", "ATH") or c.startswith("ATD"):
        return "\r\nOK\r\n"
    if c == "AT+CPIN?":
        return "\r\n+CPIN: READY\r\nOK\r\n"
    if c == "AT+CEREG?;+CREG?":
        return "\r\n+CEREG: 0,1\r\n+CREG: 0,1\r\nOK\r\n"
    if c == "AT+CSQ":
        return "\r\n+CSQ: 20,0\r\nOK\r\n"
    if c == "AT+CIREG?":
        return "\r\n+CIREG: 1,1\r\nOK\r\n"
    if c.startswith("AT+CMGS="):
        return "\r\n> "
    if "\x1a" in cmd:
        return "\r\n+CMGS: 55\r\nOK\r\n"
    return ""


def _bring_modem_ready(modem: ModemNotifier, clock: FakeClock) -> None:
    for _ in range(25):
        modem.tick()
        clock.advance_ms(50)
    assert modem.is_ready() is True


def test_call_policy_sensor_fault_never_calls_and_notify_modes(capsys):
    """P0 regression + Stage 2 NOTIFY_MODE ('sms', 'call', 'both') + structured policy matrix."""
    # 1) "both" mode: critical stoppage/MAX_AMPS/total-loss DO call; sensor fault/reminder/warn/ok/alive DO NOT call!
    clock = FakeClock()
    uart = FakeUart()
    uart.auto_responder = _ready_responder
    modem = ModemNotifier(
        clock=clock,
        numbers=["+919800000001"],
        pwrkey_pin=-1,
        uart=uart,
        notify_mode="both",
        ring_seconds=15,
        call_max_repeats=5,
        call_cooldown_minutes=0,
    )
    _bring_modem_ready(modem, clock)
    batcher = AlertBatcher(clock=clock, notifier=modem, pond_name="Pond1", group_window_seconds=0)

    non_call_events = [
        ("SENSOR_FAULT", "ALERT: Sensor problem on MAIN. Pond1"),
        ("SENSOR_RECOVERED", "OK: Sensor recovered on MAIN. Pond1"),
        ("REMINDER", "REMINDER 1/6: Aerators stopped. Pond1"),
        ("HIGH_WARN", "WARNING: Current high 34.0A vs normal 20.0A. Pond1"),
        ("HIGH_CURRENT", "Current higher than learned: 27.0A vs 20.0A."),
        ("RECOVERED", "OK: Current normal again (20.0A, normal 20.0A). Pond1"),
        ("ALIVE", "Alive. Now 20.0A, learned 20.0A, today min 19.0 max 21.0 avg 20.0"),
    ]
    uart.tx_history.clear()
    for kind, msg in non_call_events:
        batcher.enqueue(kind, "1", "", msg)
        for _ in range(15):
            modem.tick()
            clock.advance_ms(200)
    # Direct legacy ALERT: Sensor problem string without metadata MUST ALSO never dial!
    modem.send_alert("ALERT: Sensor problem on MAIN. Pond1")
    for _ in range(15):
        modem.tick()
        clock.advance_ms(200)

    dials = [t for t in uart.tx_history if t.startswith("ATD")]
    cmgs = [t for t in uart.tx_history if t.startswith("AT+CMGS=")]
    assert dials == []
    assert len(cmgs) == len(non_call_events) + 1

    # Critical kinds in "both" mode -> BOTH SMS and ATD call!
    for crit_kind, crit_msg in (
        ("STOPPED", "ALERT: Current dropped 3.0A (now 29.0A, normal 32.0A). Pond1"),
        ("BOOT_OFF", "ALERT: Current 0.2A, normal 32.0A. Power cut? Pond1"),
        ("MAX_AMPS", "DANGER: Current 47.0A above limit 45.0A. Pond1"),
    ):
        uart.tx_history.clear()
        batcher.enqueue(crit_kind, "1", "", crit_msg)
        for _ in range(40):
            modem.tick()
            clock.advance_s(1)
        assert len([t for t in uart.tx_history if t.startswith("AT+CMGS=")]) == 1
        assert len([t for t in uart.tx_history if t.startswith("ATD")]) == 1
        assert any(t.strip() == "ATH" for t in uart.tx_history)

    out = capsys.readouterr().out
    assert "Experimental call attempted -> +919800000001 (VoLTE required; delivery unverified)" in out

    # 2) "call" mode: queues ATD call for STOPPED/MAX_AMPS, ZERO SMS (no AT+CMGS)!
    clock_c = FakeClock()
    uart_c = FakeUart()
    uart_c.auto_responder = _ready_responder
    modem_c = ModemNotifier(
        clock=clock_c,
        numbers=["+919800000001"],
        pwrkey_pin=-1,
        uart=uart_c,
        notify_mode="call",
    )
    _bring_modem_ready(modem_c, clock_c)
    uart_c.tx_history.clear()
    assert modem_c.send_alert_with_meta("ALERT: Stopped", kind="STOPPED", channel="1", call_eligible=True) is True
    assert modem_c.send_alert_with_meta("ALERT: Sensor problem", kind="SENSOR_FAULT", channel="1", call_eligible=False) is False
    for _ in range(30):
        modem_c.tick()
        clock_c.advance_s(1)
    assert [t for t in uart_c.tx_history if t.startswith("AT+CMGS=")] == []
    assert len([t for t in uart_c.tx_history if t.startswith("ATD")]) == 1

    # 3) "sms" default mode: never dials ATD even for STOPPED/DANGER
    clock_s = FakeClock()
    uart_s = FakeUart()
    uart_s.auto_responder = _ready_responder
    modem_s = ModemNotifier(clock=clock_s, numbers=["+919800000001"], pwrkey_pin=-1, uart=uart_s, notify_mode="sms")
    _bring_modem_ready(modem_s, clock_s)
    uart_s.tx_history.clear()
    modem_s.send_alert_with_meta("ALERT: Stopped", kind="STOPPED", channel="1", call_eligible=True)
    for _ in range(15):
        modem_s.tick()
        clock_s.advance_s(1)
    assert len([t for t in uart_s.tx_history if t.startswith("AT+CMGS=")]) == 1
    assert [t for t in uart_s.tx_history if t.startswith("ATD")] == []


def test_call_retry_repeat_cap_cooldown_and_recovery_reset():
    """Verify CALL_RETRY_LIMIT=1 (2 dials max), CALL_COOLDOWN_MINUTES, CALL_MAX_REPEATS, and reset on OK."""
    clock = FakeClock()
    uart = FakeUart()
    dial_fail = {"fail": True}

    def responder(cmd: str) -> str:
        c = cmd.strip()
        if c.startswith("ATD"):
            return "\r\nNO CARRIER\r\n" if dial_fail["fail"] else "\r\nOK\r\n"
        return _ready_responder(cmd)

    uart.auto_responder = responder
    modem = ModemNotifier(
        clock=clock,
        numbers=["+919800000001"],
        pwrkey_pin=-1,
        uart=uart,
        notify_mode="call",
        ring_seconds=10,
        call_retry_limit=1,
        call_max_repeats=2,
        call_cooldown_minutes=10,
    )
    _bring_modem_ready(modem, clock)
    uart.tx_history.clear()

    # 1) Failed dial retries once -> exactly 2 ATD attempts max, never resets modem
    modem.send_alert_with_meta("ALERT: Stopped", kind="STOPPED", channel="1", call_eligible=True)
    for _ in range(15):
        modem.tick()
        clock.advance_s(1)
    assert len([t for t in uart.tx_history if t.startswith("ATD")]) == 2
    assert not any("AT+CRESET" in t for t in uart.tx_history)

    # 2) Same (kind, channel) within 10-min cooldown (at 5 min) -> suppressed!
    clock.advance_s(5 * 60)
    uart.tx_history.clear()
    dial_fail["fail"] = False
    assert modem.send_alert_with_meta("ALERT: Stopped again", kind="STOPPED", channel="1", call_eligible=True) is False
    for _ in range(15):
        modem.tick()
        clock.advance_s(1)
    assert [t for t in uart.tx_history if t.startswith("ATD")] == []

    # 3) After cooldown (>= 10 min total elapsed) -> 2nd repeat succeeds!
    clock.advance_s(6 * 60)
    uart.tx_history.clear()
    assert modem.send_alert_with_meta("ALERT: Stopped persist", kind="STOPPED", channel="1", call_eligible=True) is True
    for _ in range(20):
        modem.tick()
        clock.advance_s(1)
    assert len([t for t in uart.tx_history if t.startswith("ATD")]) == 1

    # 4) After cooldown again, 3rd repeat in same episode blocked by CALL_MAX_REPEATS=2
    clock.advance_s(11 * 60)
    uart.tx_history.clear()
    assert modem.send_alert_with_meta("ALERT: Still stopped", kind="STOPPED", channel="1", call_eligible=True) is False

    # 5) Recovery resets episode counter so next stoppage can call again
    modem.send_alert_with_meta("OK: Recovered", kind="RECOVERED", channel="1", call_eligible=False)
    clock.advance_s(11 * 60)
    assert modem.send_alert_with_meta("ALERT: Fresh stop", kind="STOPPED", channel="1", call_eligible=True) is True


def test_idle_link_check_detects_silent_drop_and_reset_preserves_backoff():
    """P1 fixes: idle AT+CEREG? check catches network drop; AT+CMGS reset preserves backoff."""
    clock = FakeClock()
    uart = FakeUart()
    state = {"reg_ok": True, "cmgs_err": False}

    def responder(cmd: str) -> str:
        c = cmd.strip()
        if c == "AT+CEREG?;+CREG?":
            return "\r\n+CEREG: 0,1\r\nOK\r\n" if state["reg_ok"] else "\r\n+CEREG: 0,2\r\nOK\r\n"
        if c.startswith("AT+CMGS="):
            return "\r\nERROR\r\n" if state["cmgs_err"] else "\r\n> "
        return _ready_responder(cmd)

    uart.auto_responder = responder
    modem = ModemNotifier(
        clock=clock,
        numbers=["+919800000001"],
        pwrkey_pin=-1,
        uart=uart,
        link_check_seconds=60,
        on_recovery=lambda off_ms: "Modem back online ({} min offline). OK".format(max(1, off_ms // 60000)),
    )
    _bring_modem_ready(modem, clock)

    # Take network DOWN silently while queue is empty -> caught within 65 s idle check!
    state["reg_ok"] = False
    for _ in range(65):
        clock.advance_s(1)
        modem.tick()
    assert modem.is_ready() is False

    # Restore 2 minutes later -> sends consolidated recovery SMS
    clock.advance_s(120)
    state["reg_ok"] = True
    uart.tx_history.clear()
    for _ in range(30):
        clock.advance_ms(500)
        modem.tick()
    assert modem.is_ready() is True
    assert "Modem back online (2 min offline)" in "".join(uart.tx_history)

    # Now keep registration UP, fail AT+CMGS 3 times -> reset happens, MUST preserve 60 s backoff!
    state["cmgs_err"] = True
    modem.send_alert_with_meta("DANGER: Backoff preserve test", kind="MAX_AMPS", channel="1", call_eligible=False)
    uart.tx_history.clear()

    # Attempt 1 -> 5s backoff
    for _ in range(4):
        modem.tick()
    assert len([t for t in uart.tx_history if t.startswith("AT+CMGS=")]) == 1
    clock.advance_s(5)
    for _ in range(4):
        modem.tick()
    # Attempt 2 -> 15s backoff
    assert len([t for t in uart.tx_history if t.startswith("AT+CMGS=")]) == 2
    clock.advance_s(15)
    for _ in range(4):
        modem.tick()
    # Attempt 3 -> triggers modem reset while still registered; sets 60s backoff
    assert len([t for t in uart.tx_history if t.startswith("AT+CMGS=")]) == 3
    assert any("AT+CRESET" in t for t in uart.tx_history)

    # Wait 10 s for modem reset + init to finish, then verify NO 4th CMGS inside remaining 50 s!
    uart.tx_history.clear()
    for _ in range(50):
        clock.advance_s(1)
        modem.tick()
    assert modem.is_ready() is True
    assert [t for t in uart.tx_history if t.startswith("AT+CMGS=")] == []  # 60s backoff preserved!

    # Wait past 60s -> 4th attempt runs
    for _ in range(15):
        clock.advance_s(1)
        modem.tick()
    assert len([t for t in uart.tx_history if t.startswith("AT+CMGS=")]) == 1


def test_dual_high_current_suppressed_when_max_amps_exceeded():
    """P3 fix: surpassing MAX_AMPS emits DANGER only without redundant 1.6x HIGH_WARN."""
    clock = FakeClock()
    notifier = FakeNotifier()
    mon = MultiChannelMonitor(clock=clock, notifier=notifier, pond_name="Pond1", group_window_seconds=0)
    sensor = FakeSensor(amps=20.0)
    cfg = MonitorConfig(
        pond_name="Pond1",
        aerator_name="1",
        serial_name="MAIN",
        mode="level",
        max_amps=45.0,
        high_warn_fraction=1.6,
        daily_alive_enabled=False,
    )
    mon.add_channel("1", 34, True, sensor, cfg, serial_name="MAIN")
    mon.slots()[0].machine.apply_learned_baseline(20.0, units=1, reset_to_running=False)
    for _ in range(3):
        clock.advance_s(1)
        mon.update_all()
    assert mon.slots()[0].machine.state() == STATE_RUNNING

    # Surge to 47A (> 45A ceiling AND > 32A 1.6x) for 30 s -> ONLY DANGER, ZERO WARNING!
    sensor.amps = 47.0
    for _ in range(30):
        clock.advance_s(1)
        mon.update_all()

    dangers = [m for m in notifier.messages if m.startswith("DANGER:")]
    warnings = [m for m in notifier.messages if m.startswith("WARNING:")]
    assert len(dangers) == 1
    assert warnings == []


def test_main_ct_per_channel_validation_and_adc_cal_main_naming(monkeypatch, capsys):
    """P2 fixes: _validate_ct_settings checks per-channel overrides & AdcCurrentSensor logs ch=MAIN."""
    fake_machine = types.ModuleType("machine")
    fake_machine.Pin = object
    fake_machine.ADC = object
    fake_machine.UART = object
    monkeypatch.setitem(sys.modules, "machine", fake_machine)
    sys.modules.pop("main", None)
    import main as main_mod

    monkeypatch.setattr(config, "USE_SIM_SENSOR", True)
    bad_chs = [{"id": "1", "name": "MAIN", "pin": 34, "enabled": True, "mode": "level", "ct_type": "invalid_override"}]
    monkeypatch.setattr(config, "CHANNELS", bad_chs)
    assert main_mod._validate_ct_settings() is False

    # Restore valid channel & verify boot threshold summary prints
    good_chs = [{"id": "1", "name": "MAIN", "pin": 34, "enabled": True, "mode": "level", "max_amps": 45.0}]
    monkeypatch.setattr(config, "CHANNELS", good_chs)
    assert main_mod._validate_ct_settings() is True
    out = capsys.readouterr().out
    assert "[Thresholds] MAIN:" in out
    assert "max_amps=45.0A (enabled)" in out

    # Verify AdcCurrentSensor prints ch=MAIN (not ch=AMAIN)
    class FastAdc:
        ATTN_11DB = 3
        def __init__(self, _pin): pass
        def atten(self, _): pass
        def read_uv(self): return 1650000

    tick_state = {"us": 0}
    monkeypatch.setattr(time, "ticks_us", lambda: tick_state["us"], raising=False)
    monkeypatch.setattr(time, "ticks_diff", lambda a, b: a - b, raising=False)
    FastAdc.read_uv = lambda self: (tick_state.__setitem__("us", tick_state["us"] + 500) or 1650000)
    monkeypatch.setitem(sys.modules, "machine", types.SimpleNamespace(ADC=FastAdc, Pin=lambda p: p))
    sys.modules.pop("device.adc_current_sensor", None)
    from device.adc_current_sensor import AdcCurrentSensor
    s = AdcCurrentSensor(pin=34, calibration_mode=True, channel_name="MAIN")
    s.read_amps()
    cal_out = capsys.readouterr().out
    assert "[CAL] ch=MAIN | " in cal_out
    assert "ch=AMAIN" not in cal_out


def test_stage2_threshold_validator_and_mutation_boundaries():
    """Stage 2 boot threshold validation & boundary checks."""
    def make_cfg(**overrides):
        base = dict(
            NOTIFY_MODE="sms",
            ENABLE_CALL=False,
            SIM_SCENARIO="pot",
            ALERT_DROP_AMPS=2.0,
            LARGE_DROP_AMPS=8.0,
            MIN_RUN_AMPS=1.0,
            RUN_ON_AMPS=1.5,
            RUN_OFF_AMPS=1.0,
            LEVEL_HIGH_FRACTION=1.3,
            HIGH_WARN_FRACTION=1.6,
            MAX_AMPS=0.0,
            RING_SECONDS=15,
            CALL_MAX_REPEATS=2,
        )
        base.update(overrides)
        return types.SimpleNamespace(**base)

    assert "[Thresholds] MAIN:" in validate_level_thresholds(make_cfg())
    assert resolve_notify_mode(make_cfg(ENABLE_CALL=True, NOTIFY_MODE="sms")) == "both"

    # Boundary valid cases (= on LARGE_DROP >= ALERT_DROP and CALL_MAX_REPEATS == 1)
    validate_level_thresholds(make_cfg(ALERT_DROP_AMPS=3.0, LARGE_DROP_AMPS=3.0))
    validate_level_thresholds(make_cfg(CALL_MAX_REPEATS=1))

    bad_cases = [
        {"NOTIFY_MODE": "pigeon"},
        {"SIM_SCENARIO": "unknown_scenario"},
        {"ALERT_DROP_AMPS": 0.0},
        {"ALERT_DROP_AMPS": 5.0, "LARGE_DROP_AMPS": 4.9},
        {"MIN_RUN_AMPS": 0.0},
        {"RUN_ON_AMPS": 1.0, "RUN_OFF_AMPS": 1.0},
        {"LEVEL_HIGH_FRACTION": 1.0},
        {"LEVEL_HIGH_FRACTION": 1.4, "HIGH_WARN_FRACTION": 1.4},
        {"MAX_AMPS": 1.0, "MIN_RUN_AMPS": 1.0},
        {"MAX_AMPS": 2.0, "ALERT_DROP_AMPS": 2.0},
        {"RING_SECONDS": 0},
        {"CALL_MAX_REPEATS": 0},
    ]
    for kw in bad_cases:
        with pytest.raises(ValueError):
            validate_level_thresholds(make_cfg(**kw))


@pytest.mark.parametrize("scen", VALID_SCENARIOS)
def test_all_10_stage2_sim_scenarios_with_simulated_serial_tag(scen, capsys):
    """Run all 10 scripted scenarios with ScenarioCurrentSensor + SerialNotifier([SIMULATED])."""
    clock = FakeClock()
    serial_n = SerialNotifier(numbers=["+919800000001"], notify_mode="both", ring_seconds=15, clock=clock)
    sensor = ScenarioCurrentSensor(clock=clock, scenario=scen)
    notifier = SimNetworkLinkNotifier(serial_n, clock=clock) if scen == "network_fail" else serial_n

    holder = {"mon": None}
    if scen == "network_fail":
        notifier = SimNetworkLinkNotifier(
            serial_n,
            clock=clock,
            on_recovery=lambda off_ms: holder["mon"].format_offline_recovery_sms(off_ms),
        )

    mon = MultiChannelMonitor(clock=clock, notifier=notifier, pond_name="Pond1", group_window_seconds=0)
    holder["mon"] = mon
    cfg = MonitorConfig(
        pond_name="Pond1",
        aerator_name="1",
        serial_name="MAIN",
        mode="level",
        alert_drop_amps=2.0,
        large_drop_amps=8.0,
        min_run_amps=1.0,
        max_amps=45.0,
        daily_alive_enabled=False,
    )
    mon.add_channel("1", 34, True, sensor, cfg, serial_name="MAIN")
    mon.slots()[0].machine.apply_learned_baseline(sensor.suggested_baseline_amps(), units=1, reset_to_running=False)

    total_s = 120 if scen == "network_fail" else 90
    for _ in range(total_s):
        clock.advance_s(1)
        if hasattr(notifier, "set_network_up"):
            notifier.set_network_up(sensor.is_network_up())
        mon.update_all()

    out = capsys.readouterr().out
    if scen in ("normal", "startup_surge"):
        assert "[SIMULATED SMS" not in out
        assert "[SIMULATED CALL" not in out
    else:
        assert "[SIMULATED SMS -> +919800000001]" in out

    if scen == "one_stops":
        assert "ALERT: Current dropped 3.3A" in out
        assert "[SIMULATED CALL (EXPERIMENTAL, UNVERIFIED)" in out
    elif scen == "several_stop":
        assert "Multiple motors or large load off?" in out
    elif scen == "ground_motor":
        assert "WARNING: Current high 35.0A" in out
        assert "OK: High current cleared" in out
    elif scen == "high_current":
        assert "WARNING: Current high 40.0A" in out
        assert "[SIMULATED CALL" not in out
    elif scen == "total_power_fail":
        assert "Power cut, all stopped or sensor unplugged?" in out
    elif scen == "recovery":
        assert "OK: Current normal again" in out
    elif scen == "sensor_fail":
        assert "ALERT: Sensor problem on MAIN. Pond1" in out
        assert "OK: Sensor recovered on MAIN. Pond1" in out
        assert "[SIMULATED CALL" not in out  # Sensor fault NEVER calls!
    elif scen == "network_fail":
        assert "Modem back online (" in out
        assert "MAIN:14.5A(ALERT)" in out
