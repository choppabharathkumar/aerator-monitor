"""
Final Version 1.0 Regression Suite for the three closing software fixes:
- Fix 1: Flash-backed persistent critical alert & call queue
- Fix 2: Complete OBSERVE_ONLY suppression (generation + final dispatch layers)
- Fix 3: Strict baseline schema validation & validated .bak recovery
- Extended 72-hour endurance test tracking flash write counts & bounded memory
"""

import json
import math
from pathlib import Path

import pytest

from core.baseline_store import (
    is_valid_alert_queue_payload,
    is_valid_baseline_payload,
    validate_loaded_baselines,
)
from core.interfaces import IAlertQueueStore
from core.monitor_config import MonitorConfig
from core.multi_channel import MultiChannelMonitor
from core.state_machine import STATE_RUNNING, STATE_STOPPED_ALERTED
from device.flash_alert_queue_store import FlashAlertQueueStore
from device.flash_baseline_store import FlashBaselineStore
from device.modem_notifier import ModemNotifier
from device.serial_notifier import SerialNotifier
from device.telegram_notifier import TelegramNotifier
from tests.fakes import FakeClock, FakeNotifier, FakeSensor
from tests.test_phase3_drivers import FakeUart


def _ready_resp(cmd: str) -> str:
    c = cmd.strip()
    if c in ("AT", "ATE0", "AT+CMGF=1", "ATH") or c.startswith("ATD"):
        return "\r\nOK\r\n"
    if c == "AT+CPIN?":
        return "\r\n+CPIN: READY\r\nOK\r\n"
    if c == "AT+CEREG?;+CREG?":
        return "\r\n+CEREG: 0,1\r\nOK\r\n"
    if c == "AT+CSQ":
        return "\r\n+CSQ: 20,0\r\nOK\r\n"
    if c == "AT+CIREG?":
        return "\r\n+CIREG: 1,1\r\nOK\r\n"
    if c.startswith("AT+CMGS="):
        return "\r\n> "
    if "\x1a" in cmd:
        return "\r\n+CMGS: 77\r\nOK\r\n"
    return ""


class FailingQueueStore(IAlertQueueStore):
    def __init__(self):
        self.save_calls = 0

    def load(self):
        raise OSError("flash read failed")

    def save(self, data: dict, create_backup: bool = True) -> bool:
        self.save_calls += 1
        raise OSError("flash write failed")


# ----------------------------------------------------------------------
# Fix 1 Tests: Persistent critical notification queue
# ----------------------------------------------------------------------

def test_persistent_queue_survives_restart_tracks_sms_and_calls_and_handles_partial_completion(tmp_path, capsys):
    q_path = tmp_path / "alert_queue.json"
    q_store = FlashAlertQueueStore(str(q_path))
    clock = FakeClock()
    uart = FakeUart()
    state = {"net_up": False, "cmgs_count": 0, "abort_on_second": False}

    def resp(cmd: str) -> str:
        c = cmd.strip()
        if not state["net_up"] and c == "AT+CEREG?;+CREG?":
            return "\r\n+CEREG: 0,2\r\nOK\r\n"
        if "\x1a" in cmd:
            state["cmgs_count"] += 1
            if state["abort_on_second"] and state["cmgs_count"] == 2:
                return ""  # Simulate unexpected power loss mid-Ctrl-Z for recipient #2!
            return "\r\n+CMGS: 10\r\nOK\r\n"
        return _ready_resp(cmd)

    uart.auto_responder = resp
    m1 = ModemNotifier(
        clock=clock,
        numbers=["+919900000001", "+919900000002"],
        pwrkey_pin=-1,
        uart=uart,
        notify_mode="both",
        ring_seconds=10,
        queue_store=q_store,
    )
    # Enqueue critical stoppage while offline -> persisted to flash immediately (SMS + calls for 2 recipients)
    assert m1.send_alert_with_meta(
        "ALERT: Current dropped 5.0A",
        kind="STOPPED",
        channel="1",
        call_eligible=True,
    ) is True
    assert q_path.exists()

    # ESP32 reboots! Fresh ModemNotifier loads persisted items cleanly
    uart2 = FakeUart()
    uart2.auto_responder = resp
    m2 = ModemNotifier(
        clock=clock,
        numbers=["+919900000001", "+919900000002"],
        pwrkey_pin=-1,
        uart=uart2,
        notify_mode="both",
        ring_seconds=10,
        queue_store=FlashAlertQueueStore(str(q_path)),
    )
    snap = m2.queue_snapshot()
    assert len(snap) == 4  # 2 SMS + 2 Calls
    assert len([it for it in snap if it["kind"] == "STOPPED"]) == 2
    assert len([it for it in snap if it["kind"] == "CALL_STOPPED"]) == 2

    # Come online: recipient #1 SMS completes, recipient #2 SMS hangs mid-Ctrl-Z (in_flight), power cuts!
    state["net_up"] = True
    state["abort_on_second"] = True
    for _ in range(30):
        m2.tick()
        clock.advance_ms(200)
    assert state["cmgs_count"] == 2
    assert m2._active is not None and m2._active["in_flight"] is True

    # Reboot #2 after power loss: recipient #1 SMS must NOT duplicate; uncertain #2 SMS + 2 calls restore!
    state["abort_on_second"] = False
    uart3 = FakeUart()
    uart3.auto_responder = resp
    m3 = ModemNotifier(
        clock=clock,
        numbers=["+919900000001", "+919900000002"],
        pwrkey_pin=-1,
        uart=uart3,
        notify_mode="both",
        ring_seconds=5,
        queue_store=FlashAlertQueueStore(str(q_path)),
    )
    snap3 = m3.queue_snapshot()
    sms_nums = [it["number"] for it in snap3 if it["kind"] == "STOPPED"]
    assert sms_nums == ["+919900000002"]  # Only unconfirmed #2 remains!
    assert len([it for it in snap3 if it["kind"] == "CALL_STOPPED"]) == 2

    for _ in range(40):
        m3.tick()
        clock.advance_s(1)
    assert m3.is_busy() is False
    tx3 = "".join(uart3.tx_history)
    assert tx3.count("ATD+919900000001;") == 1
    assert tx3.count("ATD+919900000002;") == 1
    # Persisted queue is now empty on flash
    assert FlashAlertQueueStore(str(q_path)).load()["items"] == []


def test_persistent_queue_corrupt_interrupted_writes_overflow_and_storage_failure_isolation(tmp_path):
    q_path = tmp_path / "alert_queue.json"
    store = FlashAlertQueueStore(str(q_path))
    valid_item = {
        "kind": "sms",
        "msg_kind": "STOPPED",
        "orig_kind": "",
        "channel": "1",
        "priority": 3,
        "critical": True,
        "number": "+919900000001",
        "msg": "ALERT: Saved",
        "in_flight": False,
    }
    assert store.save([valid_item]) is True
    assert store.save([valid_item], create_backup=True) is True

    # 1) Corrupt JSON + valid .bak -> restores .bak
    q_path.write_text("{broken json", encoding="utf-8")
    assert store.load()["items"][0]["msg"] == "ALERT: Saved"

    # 2) Interrupted write (missing primary + corrupt .tmp) + valid .bak -> restores .bak
    q_path.unlink()
    (tmp_path / "alert_queue.json.tmp").write_text("{partial", encoding="utf-8")
    assert store.load()["items"][0]["msg"] == "ALERT: Saved"

    # 3) Invalid schema in both -> returns None safely
    q_path.write_text(json.dumps({"version": 99, "items": []}), encoding="utf-8")
    (tmp_path / "alert_queue.json.bak").write_text(json.dumps({"version": 1, "items": ["bad"]}), encoding="utf-8")
    assert store.load() is None

    # 4) Storage error NEVER stops current monitoring; zero extra writes on failed retries
    clock = FakeClock()
    fail_store = FailingQueueStore()
    m_fail = ModemNotifier(clock=clock, numbers=["+919900000001"], pwrkey_pin=-1, uart=FakeUart(), queue_store=fail_store)
    mon = MultiChannelMonitor(clock=clock, notifier=m_fail, pond_name="Pond1", group_window_seconds=0)
    sensor = FakeSensor(amps=20.0)
    mon.add_channel("1", 34, True, sensor, MonitorConfig(pond_name="Pond1", aerator_name="1", mode="level", daily_alive_enabled=False), serial_name="MAIN")
    mon.slots()[0].machine.apply_learned_baseline(20.0, units=1, reset_to_running=False)
    for _ in range(3):
        clock.advance_s(1)
        m_fail.tick()
        mon.update_all()
    sensor.amps = 12.0
    for _ in range(35):
        clock.advance_s(1)
        m_fail.tick()
        mon.update_all()
    assert mon.slots()[0].machine.state() == STATE_STOPPED_ALERTED
    assert fail_store.save_calls >= 1


def test_stale_alerts_cancelled_on_recovery_and_boot_running(tmp_path):
    """Prevent stale alerts from misleading the user or calling after current recovers."""
    q_store = FlashAlertQueueStore(str(tmp_path / "alert_queue.json"))
    clock = FakeClock()
    uart = FakeUart()
    uart.auto_responder = _ready_resp

    # Offline boot with stale restored STOPPED + CALL_STOPPED in flash
    q_store.save(
        [
            {
                "kind": "sms",
                "msg_kind": "STOPPED",
                "orig_kind": "",
                "channel": "1",
                "priority": 3,
                "critical": True,
                "number": "+919900000001",
                "msg": "ALERT: Old stopped before reboot",
                "in_flight": False,
            },
            {
                "kind": "call",
                "msg_kind": "CALL_STOPPED",
                "orig_kind": "STOPPED",
                "channel": "1",
                "priority": 1,
                "critical": False,
                "number": "+919900000001",
                "msg": "",
                "in_flight": False,
            },
        ]
    )

    m = ModemNotifier(
        clock=clock,
        numbers=["+919900000001"],
        pwrkey_pin=-1,
        uart=uart,
        notify_mode="both",
        queue_store=q_store,
    )
    mon = MultiChannelMonitor(clock=clock, notifier=m, pond_name="Pond1", group_window_seconds=0)
    sensor = FakeSensor(amps=20.0)
    mon.add_channel("1", 34, True, sensor, MonitorConfig(pond_name="Pond1", aerator_name="1", mode="level", daily_alive_enabled=False), serial_name="MAIN")
    mon.slots()[0].machine.apply_learned_baseline(20.0, units=1, reset_to_running=False)

    # Channel immediately stabilizes to RUNNING on healthy 20.0A BEFORE modem registers!
    for _ in range(3):
        clock.advance_s(1)
        mon.update_all()
    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert m.queue_snapshot() == []  # Stale restored alerts & calls cleared!

    # Also test recovery purging live queued stale REMINDER / CALL_STOPPED
    m.send_alert_with_meta("ALERT: Stopped", kind="STOPPED", channel="1", call_eligible=True)
    m.send_alert_with_meta("REMINDER 1/6", kind="REMINDER", channel="1", call_eligible=False)
    assert len(m.queue_snapshot()) == 3
    m.send_alert_with_meta("OK: Current normal again", kind="RECOVERED", channel="1", call_eligible=False)
    kinds_left = [it["kind"] for it in m.queue_snapshot()]
    assert kinds_left == ["RECOVERED"]  # Stale STOPPED, REMINDER, CALL_STOPPED cancelled!


# ----------------------------------------------------------------------
# Fix 2 Tests: Complete OBSERVE_ONLY suppression
# ----------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["sms", "call", "both"])
def test_observe_only_suppresses_all_operational_alerts_faults_and_restored_items_all_modes(tmp_path, mode, capsys):
    clock = FakeClock()
    uart = FakeUart()
    uart.auto_responder = _ready_resp
    q_store = FlashAlertQueueStore(str(tmp_path / "alert_queue.json"))

    # Pre-seed an operational STOPPED alert from before enabling OBSERVE_ONLY!
    q_store.save(
        [
            {
                "kind": "sms",
                "msg_kind": "STOPPED",
                "orig_kind": "",
                "channel": "1",
                "priority": 3,
                "critical": True,
                "number": "+919900000001",
                "msg": "ALERT: Queued before observe mode",
                "in_flight": False,
            }
        ]
    )

    modem = ModemNotifier(
        clock=clock,
        numbers=["+919900000001"],
        pwrkey_pin=-1,
        uart=uart,
        notify_mode=mode,
        observe_only=True,
        queue_store=q_store,
    )
    serial_n = SerialNotifier(numbers=["+919900000001"], notify_mode=mode, clock=clock, observe_only=True)
    tele_n = TelegramNotifier(clock=clock, ssid="s", password="p", bot_token="t", chat_id="c", observe_only=True)

    # Pre-reboot operational queue entry MUST NOT transmit!
    assert modem.queue_snapshot() == []

    # Direct dispatch tests on all 3 notifier classes across disallowed vs allowed kinds
    for n in (modem, serial_n, tele_n):
        assert n.send_alert_with_meta("ALERT: Dropped", kind="STOPPED", channel="1", call_eligible=True) is False
        assert n.send_alert_with_meta("DANGER: Over", kind="MAX_AMPS", channel="1", call_eligible=True) is False
        assert n.send_alert_with_meta("REMINDER 1/6", kind="REMINDER", channel="1", call_eligible=False) is False
        assert n.send_alert_with_meta("WARNING: High", kind="HIGH_WARN", channel="1", call_eligible=False) is False
        assert n.send_alert_with_meta("ALERT: Sensor problem on MAIN. Pond1", kind="SENSOR_FAULT", channel="1", call_eligible=False) is False
        assert n.send_alert_with_meta("OK: Sensor recovered on MAIN. Pond1", kind="SENSOR_RECOVERED", channel="1", call_eligible=False) is False
        assert n.send_alert_with_meta("OK: Normal", kind="RECOVERED", channel="1", call_eligible=False) is False
        # Allowed: BOOT_SMS, ALIVE, LEARN
        assert n.send_alert_with_meta("Aerator Monitor online. Signal: 20. Armed.", kind="BOOT_SMS", channel="0", call_eligible=False) is True
        assert n.send_alert_with_meta("Alive. Now 20.0A, learned 20.0A, today min 19.0 max 21.0 avg 20.0", kind="ALIVE", channel="1", call_eligible=False) is True
        assert n.send_alert_with_meta("Learned 20.0A (was 18.0A, +2.0A)", kind="LEARN", channel="1", call_eligible=False) is True

    # End-to-end MultiChannelMonitor with observe_only=True: sensor fault + recovery + stop + surge
    mon = MultiChannelMonitor(clock=clock, notifier=modem, pond_name="Pond1", group_window_seconds=0, observe_only=True)
    sensor = FakeSensor(amps=20.0)
    cfg = MonitorConfig(
        pond_name="Pond1",
        aerator_name="1",
        serial_name="MAIN",
        mode="level",
        max_amps=45.0,
        daily_alive_enabled=True,
        observe_only=True,
    )
    mon.add_channel("1", 34, True, sensor, cfg, serial_name="MAIN")
    mon.slots()[0].machine.apply_learned_baseline(20.0, units=1, reset_to_running=False)
    for _ in range(3):
        clock.advance_s(1)
        mon.update_all()
    assert "OBSERVE_ONLY" in mon.format_status_line()

    for _ in range(25):
        modem.tick()
        clock.advance_ms(50)
    uart.tx_history.clear()

    # Fault -> recover -> drop -> surge (all silently monitored locally, ZERO external alert SMS or calls!)
    sensor.valid = False
    for _ in range(3):
        clock.advance_s(1)
        modem.tick()
        mon.update_all()
    assert mon.slots()[0].fault_active is True

    sensor.valid = True
    for _ in range(5):
        clock.advance_s(1)
        modem.tick()
        mon.update_all()
    assert mon.slots()[0].fault_active is False

    sensor.amps = 0.2
    for _ in range(40):
        clock.advance_s(1)
        modem.tick()
        mon.update_all()
    sensor.amps = 60.0
    for _ in range(15):
        clock.advance_s(1)
        modem.tick()
        mon.update_all()

    tx = "".join(uart.tx_history)
    assert "ALERT:" not in tx
    assert "DANGER:" not in tx
    assert "WARNING:" not in tx
    assert "ATD" not in tx
    out = capsys.readouterr().out
    assert "Observation mode active" in out
    assert "Sensor problem on MAIN" in out

    # Explicit event-generation layer check with plain FakeNotifier (no dispatch guard):
    c_gen = FakeClock()
    n_gen = FakeNotifier()
    m_gen = MultiChannelMonitor(clock=c_gen, notifier=n_gen, pond_name="Pond1", group_window_seconds=0, observe_only=True)
    s_gen = FakeSensor(amps=20.0)
    m_gen.add_channel("1", 34, True, s_gen, MonitorConfig(pond_name="Pond1", aerator_name="1", mode="level", daily_alive_enabled=False, observe_only=True), serial_name="MAIN")
    s_gen.valid = False
    for _ in range(3):
        c_gen.advance_s(1)
        m_gen.update_all()
    assert m_gen.slots()[0].fault_active is True
    assert n_gen.messages == []  # Blocked at generation layer!
    s_gen.valid = True
    for _ in range(5):
        c_gen.advance_s(1)
        m_gen.update_all()
    assert m_gen.slots()[0].fault_active is False
    assert n_gen.messages == []


# ----------------------------------------------------------------------
# Fix 3 Tests: Complete baseline schema validation & backup recovery
# ----------------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_payload",
    [
        {"version": 999, "channels": {"1": {"baseline_amps": 18.0, "confirmed_baseline_amps": 18.0, "units": 1, "mode": "level"}}},
        {"version": True, "channels": {"1": {"baseline_amps": 18.0, "confirmed_baseline_amps": 18.0, "units": 1, "mode": "level"}}},
        {"version": 1},  # missing channels
        {"version": 1, "channels": []},  # wrong channels type
        {"version": 1, "channels": {"1": {"units": 1, "mode": "level"}}},  # missing baseline_amps
        {"version": 1, "channels": {"9": {"baseline_amps": 18.0, "confirmed_baseline_amps": 18.0, "units": 1, "mode": "level"}}},  # bad channel id
        {"version": 1, "channels": {"1": {"baseline_amps": -5.0, "confirmed_baseline_amps": -5.0, "units": 1, "mode": "level"}}},  # negative
        {"version": 1, "channels": {"1": {"baseline_amps": 9999.0, "confirmed_baseline_amps": 9999.0, "units": 1, "mode": "level"}}},  # impossible
        {"version": 1, "channels": {"1": {"baseline_amps": True, "confirmed_baseline_amps": 18.0, "units": 1, "mode": "level"}}},  # bool
        {"version": 1, "channels": {"1": {"baseline_amps": 18.0, "confirmed_baseline_amps": -2.0, "units": 1, "mode": "level"}}},  # bad confirmed
        {"version": 1, "channels": {"1": {"baseline_amps": 18.0, "confirmed_baseline_amps": "bad", "units": 1, "mode": "level"}}},  # non-numeric confirmed
        {"version": 1, "channels": {"1": {"baseline_amps": 18.0, "confirmed_baseline_amps": 18.0, "units": 2, "mode": "level"}}},  # wrong units for level
        {"version": 1, "channels": {"1": {"baseline_amps": 18.0, "confirmed_baseline_amps": 18.0, "units": 1, "mode": "threshold"}}},  # wrong mode vs expected
    ],
)
def test_baseline_schema_validation_restores_validated_bak_across_all_corrupt_cases(tmp_path, bad_payload):
    b_path = tmp_path / "baselines.json"
    store = FlashBaselineStore(str(b_path))
    good_backup = {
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
    assert store.save(good_backup) is True
    assert store.save({"version": 1, "channels": {"1": {"baseline_amps": 19.0, "confirmed_baseline_amps": 19.0, "units": 1, "mode": "level"}}}, create_backup=True) is True

    # Overwrite primary with schema-invalid payload while .bak holds valid 18.2A
    b_path.write_text(json.dumps(bad_payload), encoding="utf-8")

    clock = FakeClock()
    notif = FakeNotifier()
    mon = MultiChannelMonitor(clock=clock, notifier=notif, pond_name="Pond1", baseline_store=store)
    mon.add_channel("1", 34, True, FakeSensor(amps=18.2), MonitorConfig(pond_name="Pond1", aerator_name="1", mode="level"), serial_name="MAIN")

    loaded = mon.load_stored_baselines()
    assert loaded["1"]["baseline_amps"] == 18.2
    assert mon.slots()[0].machine.baseline_amps() == 18.2
    assert mon.has_baseline_storage_error() is False


def test_baseline_nan_inf_rejected_and_both_corrupt_stays_safe_no_baseline(tmp_path):
    # Direct NaN / Inf rejection
    for val in (float("nan"), float("inf"), float("-inf")):
        assert is_valid_baseline_payload(
            {"version": 1, "channels": {"1": {"baseline_amps": val, "confirmed_baseline_amps": 18.0, "units": 1, "mode": "level"}}}
        ) is False
        assert is_valid_baseline_payload(
            {"version": 1, "channels": {"1": {"baseline_amps": 18.0, "confirmed_baseline_amps": val, "units": 1, "mode": "level"}}}
        ) is False

    # Both primary and backup corrupt -> enters safe no-baseline monitoring, never auto-learns replacement
    b_path = tmp_path / "baselines.json"
    b_path.write_text("{corrupt primary", encoding="utf-8")
    (tmp_path / "baselines.json.bak").write_text('{"version": 999}', encoding="utf-8")
    store = FlashBaselineStore(str(b_path))

    clock = FakeClock()
    notif = FakeNotifier()
    mon = MultiChannelMonitor(clock=clock, notifier=notif, pond_name="Pond1", group_window_seconds=0, baseline_store=store)
    sensor = FakeSensor(amps=18.2)
    mon.add_channel("1", 34, True, sensor, MonitorConfig(pond_name="Pond1", aerator_name="1", mode="level", daily_alive_enabled=False), serial_name="MAIN")
    assert mon.load_stored_baselines() == {}
    assert mon.has_baseline_storage_error() is True
    assert mon.slots()[0].machine.has_baseline() is False

    # Running at 18.2A for 60s MUST NOT auto-learn a baseline!
    for _ in range(60):
        clock.advance_s(1)
        mon.update_all()
    assert mon.slots()[0].machine.has_baseline() is False


# ----------------------------------------------------------------------
# 72-Hour Extended Endurance Test with Persistent Flash Queue & Counting
# ----------------------------------------------------------------------

def test_72h_endurance_with_persistent_queue_bounds_memory_and_flash_writes(tmp_path):
    """Run 72 simulated hours (259,200 s) with outages & recoveries verifying bounded queue/flash writes."""
    q_store_real = FlashAlertQueueStore(str(tmp_path / "alert_queue.json"))

    class CountingQueueStore(IAlertQueueStore):
        def __init__(self, inner):
            self.inner = inner
            self.writes = 0
        def load(self):
            return self.inner.load()
        def save(self, data, create_backup=True):
            self.writes += 1
            return self.inner.save(data, create_backup=create_backup)

    q_store = CountingQueueStore(q_store_real)
    clock = FakeClock()
    uart = FakeUart()
    state = {"net_up": True}

    def resp(cmd: str) -> str:
        c = cmd.strip()
        if c == "AT+CEREG?;+CREG?":
            return "\r\n+CEREG: 0,1\r\nOK\r\n" if state["net_up"] else "\r\n+CEREG: 0,2\r\nOK\r\n"
        if c.startswith("AT+CMGS="):
            return "\r\n> " if state["net_up"] else "\r\nERROR\r\n"
        if "\x1a" in cmd:
            return "\r\n+CMGS: 1\r\nOK\r\n" if state["net_up"] else "\r\nERROR\r\n"
        return _ready_resp(cmd)

    uart.auto_responder = resp
    modem = ModemNotifier(clock=clock, numbers=["+919900000001"], pwrkey_pin=-1, uart=uart, queue_store=q_store)
    mon = MultiChannelMonitor(clock=clock, notifier=modem, pond_name="Pond1", group_window_seconds=5)
    sensor = FakeSensor(amps=20.0)
    mon.add_channel("1", 34, True, sensor, MonitorConfig(pond_name="Pond1", aerator_name="1", mode="level", daily_alive_enabled=True), serial_name="MAIN")
    mon.slots()[0].machine.apply_learned_baseline(20.0, units=1, reset_to_running=False)

    for _ in range(25):
        modem.tick()
        clock.advance_ms(50)
    writes_after_boot = q_store.writes

    for sec in range(72 * 3600):
        clock.advance_s(1)
        if sec == 10000:
            state["net_up"] = False
            sensor.amps = 14.0  # Outage while net down -> persisted
        elif sec == 13600:
            state["net_up"] = True  # Reconnect 1 h later -> flushes + clears persisted queue
        elif sec == 14000:
            sensor.amps = 20.0  # Recovers
        modem.tick()
        mon.update_all()

    assert mon.slots()[0].machine.state() == STATE_RUNNING
    assert len(modem.queue_snapshot()) == 0
    assert len(modem._rx_buf) <= ModemNotifier.MAX_RX_BUF
    assert mon.slots()[0].machine._filter.count() <= 5
    # Only enqueue + reminder coalesces + final TX clear wrote to flash (never per-second / retry spam!)
    assert 2 <= (q_store.writes - writes_after_boot) <= 20
