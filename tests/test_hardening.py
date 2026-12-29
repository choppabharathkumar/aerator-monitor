"""
Reliability hardening tests (Items 1-9):
- 3-hour cellular outage & consolidated offline recovery SMS
- Queue overflow coalescing per (kind, channel), priority eviction & exponential backoff
- Bounded modem software RX buffer (1024 chars with noise)
- Baseline save failure handling, single warning SMS, 60s retry & |UNSAVED status
- Sensor fault debounce (3 reads), recovery SMS (5 reads) & 1/hr flapping cap
- CT_TYPE ("voltage_output" / "current_output") validation, clip warning, 2% saturation & min samples
- Boot SMS with reset reason, BOOT_SMS flag, and level-mode 60s boot grace restart mid-alert
"""

import math
import sys
import time
import types

import config
from core.interfaces import IBaselineStore
from core.learn_manager import LearnManager
from core.monitor_config import MonitorConfig, build_monitor_config, format_reset_reason
from core.multi_channel import MultiChannelMonitor
from core.rms_math import (
    analyze_clipping,
    compute_min_window_samples,
    mv_rms_to_amps,
    validate_ct_config,
)
from core.state_machine import STATE_BOOT, STATE_RUNNING, STATE_STOPPED_ALERTED
from device.modem_notifier import ModemNotifier
from tests.fakes import FakeClock, FakeNotifier, FakeSensor
from tests.test_phase3_drivers import FakeUart


class ToggleStore(IBaselineStore):
    """Test store whose `save()` can be toggled to fail or succeed."""

    def __init__(self, initial=None, fail_save: bool = False) -> None:
        self.data = initial
        self.fail_save = fail_save
        self.save_attempts = 0

    def load(self):
        return self.data

    def save(self, data: dict, create_backup: bool = False) -> bool:
        self.save_attempts += 1
        if self.fail_save:
            return False
        self.data = data
        return True


def _step(mon: MultiChannelMonitor, clock: FakeClock, seconds: int) -> None:
    for _ in range(seconds):
        clock.advance_s(1)
        mon.update_all()


def test_modem_3_hour_outage_retains_critical_alerts_and_sends_consolidated_recovery_sms():
    """
    Network down for 3 simulated hours:
    - Critical alerts retry with backoff without dropping (failed_count == 0).
    - Once network returns, queued alerts send + ONE consolidated status SMS arrives
      reporting current level, state, and offline duration.
    """
    clock = FakeClock()
    uart = FakeUart()
    state = {"net_up": True}

    def responder(cmd: str) -> str:
        c = cmd.strip()
        if c in ("AT", "ATE0", "AT+CMGF=1"):
            return "\r\nOK\r\n"
        if c == "AT+CPIN?":
            return "\r\n+CPIN: READY\r\nOK\r\n"
        if c == "AT+CEREG?;+CREG?":
            if state["net_up"]:
                return "\r\n+CEREG: 0,1\r\nOK\r\n"
            return "\r\n+CEREG: 0,2\r\nOK\r\n"
        if c == "AT+CSQ":
            return "\r\n+CSQ: 20,0\r\nOK\r\n"
        if c == "AT+CIREG?":
            return "\r\n+CIREG: 1,1\r\nOK\r\n"
        if c.startswith("AT+CMGS="):
            return "\r\n> " if state["net_up"] else "\r\nERROR\r\n"
        if "\x1a" in cmd:
            return "\r\n+CMGS: 99\r\nOK\r\n" if state["net_up"] else "\r\nERROR\r\n"
        return ""

    uart.auto_responder = responder
    holder = {"mon": None}
    modem = ModemNotifier(
        clock=clock,
        numbers=["+919800000001"],
        pwrkey_pin=-1,
        uart=uart,
        on_recovery=lambda off_ms: holder["mon"].format_offline_recovery_sms(off_ms),
    )
    mon = MultiChannelMonitor(
        clock=clock,
        notifier=modem,
        pond_name="Pond1",
        group_window_seconds=0,
        baseline_store=ToggleStore(
            initial={"version": 1, "channels": {"1": {"baseline_amps": 20.0, "units": 1, "mode": "level"}}}
        ),
    )
    holder["mon"] = mon
    sensor = FakeSensor(amps=20.0)
    cfg = MonitorConfig(
        pond_name="Pond1",
        aerator_name="1",
        serial_name="MAIN",
        mode="level",
        alert_drop_amps=2.0,
        max_amps=45.0,
        daily_alive_enabled=False,
    )
    mon.add_channel("1", 34, True, sensor, cfg, serial_name="MAIN")
    mon.load_stored_baselines()

    # Boot clean with modem ready
    for _ in range(25):
        modem.tick()
        clock.advance_ms(50)
    assert modem.is_ready() is True

    for _ in range(3):
        clock.advance_s(1)
        modem.tick()
        mon.update_all()
    assert mon.slots()[0].machine.state() == STATE_RUNNING

    # Take cellular network DOWN for 3 simulated hours (10,800 s)
    state["net_up"] = False
    uart.tx_history.clear()

    # Aerator stops to 14.2A -> enters STOPPED_ALERTED after 30s; later sends REMINDERs
    sensor.amps = 14.2
    for _ in range(3 * 3600):
        clock.advance_s(1)
        modem.tick()
        mon.update_all()

    assert modem.is_ready() is False
    assert modem.failed_count() == 0  # Critical alert + reminder NOT dropped during 3h outage
    assert len(modem.queue_snapshot()) >= 1

    # Restore cellular network -> modem registers, drains queued alerts & sends ONE recovery SMS
    state["net_up"] = True
    uart.tx_history.clear()
    for _ in range(120):
        modem.tick()
        clock.advance_ms(500)

    assert modem.is_ready() is True
    assert modem.is_busy() is False
    tx_all = "".join(uart.tx_history)
    assert "ALERT: Current dropped 5.8A" in tx_all
    assert "Modem back online (" in tx_all
    assert "min offline)" in tx_all
    assert "MAIN:14.2A(ALERT)" in tx_all
    assert tx_all.count("Modem back online (") == 1


def test_modem_queue_coalescing_priority_eviction_backoff_and_rx_buffer_cap():
    """
    Condition 2 & 3:
    - Keeps newest message per (kind, channel)
    - Never evicts STOPPED / DANGER / total-loss for REMINDER or info
    - Critical retries follow backoff (5s, 15s, 60s, 5m, 10m); info drops at 3
    - Software _rx_buf caps at MAX_RX_BUF=1024 keeping newest bytes
    """
    clock = FakeClock()
    uart = FakeUart()
    modem = ModemNotifier(clock=clock, numbers=["+919800000001"], pwrkey_pin=-1, uart=uart)

    # Bring modem ready quickly
    def ready_resp(cmd: str) -> str:
        c = cmd.strip()
        if c in ("AT", "ATE0", "AT+CMGF=1"):
            return "\r\nOK\r\n"
        if c == "AT+CPIN?":
            return "\r\n+CPIN: READY\r\nOK\r\n"
        if c == "AT+CEREG?;+CREG?":
            return "\r\n+CEREG: 0,1\r\nOK\r\n"
        if c == "AT+CSQ":
            return "\r\n+CSQ: 18,0\r\nOK\r\n"
        if c == "AT+CIREG?":
            return "\r\n+CIREG: 0,0\r\nOK\r\n"
        return ""

    uart.auto_responder = ready_resp
    for _ in range(25):
        modem.tick()
        clock.advance_ms(50)
    assert modem.is_ready() is True

    # 1) RX buffer flood (> 2500 bytes of noise) -> capped at 1024 keeping newest tail
    uart.push_rx(("X" * 2400) + "TAIL_MARKER_END")
    modem.tick()
    assert len(modem._rx_buf) <= ModemNotifier.MAX_RX_BUF
    assert modem._rx_buf.endswith("TAIL_MARKER_END")

    # 2) Coalescing same (kind, channel) keeps only the newest message
    assert modem.send_alert_with_meta("ALERT: Old stopped 10A", kind="STOPPED", channel="1") is True
    assert modem.send_alert_with_meta("ALERT: New stopped 5A", kind="STOPPED", channel="1") is True
    snap = modem.queue_snapshot()
    assert len([it for it in snap if it["kind"] == "STOPPED" and it["channel"] == "1"]) == 1
    assert snap[0]["msg"] == "ALERT: New stopped 5A"

    # 3) Fill remaining 15 slots with STOPPED / DANGER (P3) so queue reaches MAX_QUEUE=16
    for idx in range(2, 17):
        ok = modem.send_alert_with_meta(
            "DANGER: Over limit ch{}".format(idx),
            kind="MAX_AMPS",
            channel=str(idx),
        )
        assert ok is True
    assert len(modem.queue_snapshot()) == ModemNotifier.MAX_QUEUE

    # Attempting to push REMINDER (P2) or INFO (P1) MUST NOT evict any STOPPED/DANGER message!
    pre_msgs = [it["msg"] for it in modem.queue_snapshot()]
    assert modem.send_alert_with_meta("REMINDER 1/6", kind="REMINDER", channel="99") is False
    assert modem.send_alert_with_meta("OK: Recovered", kind="RECOVERED", channel="99") is False
    post_msgs = [it["msg"] for it in modem.queue_snapshot()]
    assert pre_msgs == post_msgs  # All 16 STOPPED/DANGER items preserved intact!

    # 4) Verify exponential backoff (5 s, 15 s, 60 s, 5 min, 10 min) on critical failures
    clock2 = FakeClock()
    uart2 = FakeUart()
    uart2.auto_responder = lambda cmd: (
        "\r\nERROR\r\n" if cmd.strip().startswith("AT+CMGS=") else ready_resp(cmd)
    )
    modem2 = ModemNotifier(clock=clock2, numbers=["+919800000001"], pwrkey_pin=-1, uart=uart2)
    for _ in range(25):
        modem2.tick()
        clock2.advance_ms(50)

    modem2.send_alert_with_meta("DANGER: Test backoff", kind="MAX_AMPS", channel="1")
    uart2.tx_history.clear()
    # Trigger attempt 1 -> errors immediately -> enters 5s backoff
    modem2.tick()  # READY -> SMS_PROMPT
    modem2.tick()  # SMS_PROMPT sends AT+CMGS -> ERROR arrives in RX
    modem2.tick()  # Reads ERROR -> schedules 5s backoff & enters READY
    assert len([t for t in uart2.tx_history if t.startswith("AT+CMGS=")]) == 1
    assert modem2.failed_count() == 0

    # At +4 s (inside 5s backoff) -> must NOT retry yet
    clock2.advance_s(4)
    modem2.tick()
    assert len([t for t in uart2.tx_history if t.startswith("AT+CMGS=")]) == 1

    # At +5 s -> retry attempt 2 runs -> enters 15 s backoff
    clock2.advance_s(1)
    modem2.tick()
    modem2.tick()
    modem2.tick()
    assert len([t for t in uart2.tx_history if t.startswith("AT+CMGS=")]) == 2
    assert modem2.failed_count() == 0

    # At +14 s -> still waiting in 15s backoff; at +15 s -> attempt 3 runs -> resets modem, still queued!
    clock2.advance_s(14)
    modem2.tick()
    assert len([t for t in uart2.tx_history if t.startswith("AT+CMGS=")]) == 2
    clock2.advance_s(1)
    modem2.tick()
    modem2.tick()
    modem2.tick()
    assert len([t for t in uart2.tx_history if t.startswith("AT+CMGS=")]) == 3
    assert modem2.failed_count() == 0  # Critical alert NEVER abandoned!


def test_baseline_save_failure_retains_in_memory_alerts_once_retries_and_shows_unsaved():
    """Item 2: Check save() bool; warn once, keep in memory, show |UNSAVED, retry until saved."""
    store = ToggleStore(fail_save=True)
    clock = FakeClock()
    notifier = FakeNotifier()
    mon = MultiChannelMonitor(
        clock=clock,
        notifier=notifier,
        pond_name="Pond1",
        group_window_seconds=0,
        baseline_store=store,
        learn_seconds=20,
    )
    sensor = FakeSensor(amps=19.5)
    cfg = MonitorConfig(pond_name="Pond1", aerator_name="1", serial_name="MAIN", mode="level", max_amps=45.0)
    mon.add_channel("1", 34, True, sensor, cfg, serial_name="MAIN")
    _step(mon, clock, 3)

    # Learn 19.5A while flash save fails
    mon.trigger_learn()
    _step(mon, clock, 20)

    assert mon.slots()[0].machine.baseline_amps() == 19.5  # Kept in memory!
    assert mon.learn_manager().has_unsaved_baseline() is True
    assert "|UNSAVED" in mon.format_status_line()
    unsaved_msgs = [m for m in notifier.messages if m == "Baseline NOT saved to flash"]
    assert len(unsaved_msgs) == 1

    # Retries at 60s & 120s while failing -> does NOT spam duplicate "Baseline NOT saved" SMS
    _step(mon, clock, 130)
    assert store.save_attempts >= 3
    assert len([m for m in notifier.messages if m == "Baseline NOT saved to flash"]) == 1
    assert "|UNSAVED" in mon.format_status_line()

    # Flash recovers -> next retry saves cleanly and clears |UNSAVED
    store.fail_save = False
    _step(mon, clock, 65)
    assert mon.learn_manager().has_unsaved_baseline() is False
    assert "|UNSAVED" not in mon.format_status_line()
    assert store.data["channels"]["1"]["baseline_amps"] == 19.5


def test_sensor_fault_debounce_recovery_and_one_per_hour_cap():
    """Item 3: Debounce (3 bad), SENSOR_RECOVERED (5 good), and max 1 fault SMS/hr per channel."""
    clock = FakeClock()
    notifier = FakeNotifier()
    mon = MultiChannelMonitor(
        clock=clock,
        notifier=notifier,
        pond_name="Pond1",
        group_window_seconds=0,
        fault_debounce_samples=3,
        fault_recover_samples=5,
        fault_cooldown_minutes=60,
    )
    sensor = FakeSensor(amps=20.0)
    cfg = MonitorConfig(pond_name="Pond1", aerator_name="1", serial_name="MAIN", mode="level", daily_alive_enabled=False)
    mon.add_channel("1", 34, True, sensor, cfg, serial_name="MAIN")
    _step(mon, clock, 3)

    # 1 or 2 transient glitches -> ignored (no fault SMS, not fault_active)
    sensor.valid = False
    _step(mon, clock, 2)
    assert mon.slots()[0].fault_active is False
    assert notifier.messages == []

    # Glitch clears before 3 -> streak resets
    sensor.valid = True
    _step(mon, clock, 1)
    sensor.valid = False
    _step(mon, clock, 2)
    assert mon.slots()[0].fault_active is False
    assert notifier.messages == []

    # 3rd consecutive fault -> enters fault_active and sends 1 fault SMS
    _step(mon, clock, 1)
    assert mon.slots()[0].fault_active is True
    assert notifier.messages == ["ALERT: Sensor problem on MAIN. Pond1"]

    # 4 valid reads -> still faulted; 5th valid read -> recovers and sends 1 recovery SMS
    sensor.valid = True
    _step(mon, clock, 4)
    assert mon.slots()[0].fault_active is True
    _step(mon, clock, 1)
    assert mon.slots()[0].fault_active is False
    assert notifier.messages[-1] == "OK: Sensor recovered on MAIN. Pond1"

    # Flap inside same hour -> ZERO extra fault SMS (rate limited to 1/hr!)
    notifier.messages.clear()
    sensor.valid = False
    _step(mon, clock, 3)
    assert mon.slots()[0].fault_active is True
    assert notifier.messages == []
    sensor.valid = True
    _step(mon, clock, 5)
    assert mon.slots()[0].fault_active is False
    assert notifier.messages == []

    # After 60 minutes -> a new fault DOES send 1 alert again
    clock.advance_s(60 * 60)
    sensor.valid = False
    _step(mon, clock, 3)
    assert notifier.messages == ["ALERT: Sensor problem on MAIN. Pond1"]


def test_ct_config_validation_voltage_output_clipping_and_min_samples(monkeypatch, capsys):
    """Items 6 & Cond 4-5: voltage_output math, unknown CT_TYPE fails, clip warn, 2% saturation, min samples."""
    # 1) voltage_output formula: 30A gives 1V -> 500mV RMS = 15.0A, 1000mV = 30.0A
    assert abs(
        mv_rms_to_amps(500.0, ct_type="voltage_output", ct_fullscale_amps=30.0, ct_fullscale_volts=1.0, cal_factor=1.0)
        - 15.0
    ) < 1e-6
    assert abs(
        mv_rms_to_amps(1000.0, ct_type="voltage_output", ct_fullscale_amps=30.0, ct_fullscale_volts=1.0, cal_factor=1.2)
        - 36.0
    ) < 1e-6

    # 2) Boot validation: unknown CT_TYPE raises & main._validate_ct_settings returns False
    fake_machine = types.ModuleType("machine")
    fake_machine.Pin = object
    fake_machine.ADC = object
    fake_machine.UART = object
    monkeypatch.setitem(sys.modules, "machine", fake_machine)
    sys.modules.pop("main", None)
    import main as main_mod

    monkeypatch.setattr(config, "CT_TYPE", "bad_ct_type")
    assert main_mod._validate_ct_settings() is False
    monkeypatch.setattr(config, "CT_TYPE", "voltage_output")
    monkeypatch.setattr(config, "CT_FULLSCALE_AMPS", 30.0)
    monkeypatch.setattr(config, "CT_FULLSCALE_VOLTS", 1.0)
    monkeypatch.setattr(config, "MAX_AMPS", 45.0)
    assert main_mod._validate_ct_settings() is True
    assert "CT scale may clip at MAX_AMPS=45.0A" in capsys.readouterr().out

    # Below clipping headroom (MAX_AMPS=25A -> Vpeak ~1.18V < 1.58V) -> no warning
    assert validate_ct_config("voltage_output", ct_fullscale_amps=30.0, ct_fullscale_volts=1.0, max_amps=25.0) is None

    # 3) Clipping math (2% of samples within 2% of 0V or 3.3V -> saturated)
    clean_buf = [1650000 + int(300000 * math.sin(i * 0.2)) for i in range(100)]
    sat, cnt, _ = analyze_clipping(clean_buf, 100, tol_pct=2.0, share_pct=2.0)
    assert sat is False and cnt == 0

    clipped_buf = list(clean_buf)
    clipped_buf[0] = 50000    # 50mV <= 66mV (within 2% of 0V)
    clipped_buf[1] = 3250000  # 3250mV >= 3234mV (within 2% of 3.3V) -> 2/100 = 2.0%
    sat2, cnt2, _ = analyze_clipping(clipped_buf, 100, tol_pct=2.0, share_pct=2.0)
    assert sat2 is True and cnt2 == 2

    # 4) Dynamic min window samples: >= 100 always, scales with measured sample rate
    assert compute_min_window_samples(cycles=5, min_per_cycle=20.0, measured_sps=None) == 100
    assert compute_min_window_samples(cycles=5, min_per_cycle=20.0, measured_sps=10000.0, window_us=100000) == 500

    # 5) End-to-end AdcCurrentSensor: applies min samples on VERY FIRST read and detects "saturated"
    class FakeAdc:
        ATTN_11DB = 3
        scripted_uv = []

        def __init__(self, _pin):
            self.idx = 0

        def atten(self, _):
            pass

        def read_uv(self):
            val = FakeAdc.scripted_uv[self.idx % len(FakeAdc.scripted_uv)]
            self.idx += 1
            return val

    fake_machine = types.SimpleNamespace(ADC=FakeAdc, Pin=lambda p: p)
    monkeypatch.setitem(sys.modules, "machine", fake_machine)
    sys.modules.pop("device.adc_current_sensor", None)

    tick_state = {"us": 0, "step_us": 2500}  # 2500us per sample -> only 40 samples in 100ms window (< 100!)
    monkeypatch.setattr(time, "ticks_us", lambda: tick_state["us"], raising=False)
    monkeypatch.setattr(time, "ticks_diff", lambda a, b: a - b, raising=False)

    orig_read_uv = FakeAdc.read_uv

    def timed_read_uv(self):
        tick_state["us"] += tick_state["step_us"]
        return orig_read_uv(self)

    FakeAdc.read_uv = timed_read_uv
    FakeAdc.scripted_uv = [1650000] * 100

    from device.adc_current_sensor import AdcCurrentSensor

    sensor_low = AdcCurrentSensor(pin=34, ct_type="voltage_output", min_samples_per_cycle=20.0)
    sensor_low.read_amps()
    # EVEN ON FIRST READ, 40 samples < 100 minimum -> invalid!
    assert sensor_low.is_valid() is False
    assert "too few samples" in sensor_low.fault_reason()

    # Now run fast enough (>= 200 samples in window) with clipped waveform -> "saturated"
    tick_state["step_us"] = 500  # 200 samples in 100ms -> 2000 sps
    FakeAdc.scripted_uv = [3290000 if (i % 10 == 0) else 1650000 for i in range(100)]
    sensor_clip = AdcCurrentSensor(pin=34, ct_type="voltage_output", clip_tol_pct=2.0, clip_share_pct=2.0)
    sensor_clip.read_amps()
    assert sensor_clip.is_valid() is False
    assert "saturated" in sensor_clip.fault_reason()


def test_boot_sms_reset_reason_and_level_boot_grace_60s_restart_during_alert(monkeypatch):
    """Item 5 & Cond 1: Reset reason banner + BOOT_SMS flag + 60s boot grace on restart mid-alert."""
    fake_m = types.SimpleNamespace(
        WDT_RESET=3,
        PWRON_RESET=1,
        SOFT_RESET=4,
        reset_cause=lambda: 3,
    )
    assert format_reset_reason(fake_m) == "WDT"
    fake_m.reset_cause = lambda: 1
    assert format_reset_reason(fake_m) == "PWRON"
    fake_m.reset_cause = lambda: 4
    assert format_reset_reason(fake_m) == "SOFT"

    # Simulate reboot mid-outage in level mode with valid baseline 20.0A and current 14.0A (< 18.0A)
    store = ToggleStore(
        initial={"version": 1, "channels": {"1": {"baseline_amps": 20.0, "units": 1, "mode": "level"}}}
    )
    clock = FakeClock()
    notifier = FakeNotifier(signal="22")
    mon = MultiChannelMonitor(clock=clock, notifier=notifier, pond_name="Pond1", group_window_seconds=0, baseline_store=store)
    sensor = FakeSensor(amps=14.0)  # Stopped / degraded since reboot!
    cfg = MonitorConfig(
        pond_name="Pond1",
        aerator_name="1",
        serial_name="MAIN",
        mode="level",
        alert_drop_amps=2.0,
        boot_grace_level_seconds=60,
        boot_grace_minutes=10,
        daily_alive_enabled=False,
    )
    mon.add_channel("1", 34, True, sensor, cfg, serial_name="MAIN")
    mon.load_stored_baselines()

    # Boot SMS sent FIRST with Reset: WDT (controlled by BOOT_SMS=True)
    fake_machine = types.ModuleType("machine")
    fake_machine.Pin = object
    fake_machine.ADC = object
    fake_machine.UART = object
    monkeypatch.setitem(sys.modules, "machine", fake_machine)
    sys.modules.pop("main", None)
    import main as main_mod

    monkeypatch.setattr(config, "USE_MODEM", True)
    monkeypatch.setattr(config, "BOOT_SMS", True)
    monkeypatch.setattr(config, "MODEM_TEST_MODE", False)
    assert main_mod.handle_boot_announcement(mon, notifier, config, reset_reason="WDT") is True
    assert notifier.messages == ["Aerator Monitor online. Signal: 22. Armed. Reset: WDT."]

    # Wait 59 s -> still BOOT, no alert yet; at 60 s (BOOT_GRACE_LEVEL_SECONDS) -> re-alerts!
    _step(mon, clock, 59)
    assert mon.slots()[0].machine.state() == STATE_BOOT
    assert len(notifier.messages) == 1

    _step(mon, clock, 1)
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert len(notifier.messages) == 2
    assert "ALERT: Current dropped 6.0A" in notifier.messages[1]

    # BOOT_SMS=False suppresses modem boot SMS
    notifier2 = FakeNotifier(signal="22")
    monkeypatch.setattr(config, "BOOT_SMS", False)
    assert main_mod.handle_boot_announcement(mon, notifier2, config, reset_reason="PWRON") is False
    assert notifier2.messages == []
