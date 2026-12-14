"""
Unit tests for Phase 3 RMS math and ModemNotifier non-blocking AT state machine.
"""

import math

from core.monitor_config import MonitorConfig
from core.rms_math import compute_ac_rms_mv, mv_rms_to_amps
from core.state_machine import AeratorStateMachine
from device.modem_notifier import (
    ModemNotifier,
    is_network_registered,
    parse_cereg_status,
    parse_cireg_status,
    parse_csq_rssi,
)
from tests.fakes import FakeClock, FakeSensor


class FakeUart:
    """In-memory mock UART capturing AT TX bytes and feeding scripted RX responses."""

    def __init__(self) -> None:
        self.tx_history = []
        self._rx_queue = bytearray()
        self.auto_responder = None

    def write(self, data: bytes) -> int:
        text = data.decode("ascii", "ignore")
        self.tx_history.append(text)
        if self.auto_responder is not None:
            reply = self.auto_responder(text)
            if reply:
                self.push_rx(reply)
        return len(data)

    def push_rx(self, text: str) -> None:
        self._rx_queue.extend(text.encode("ascii"))

    def any(self) -> int:
        return len(self._rx_queue)

    def read(self, n: int) -> bytes:
        chunk = bytes(self._rx_queue[:n])
        del self._rx_queue[:n]
        return chunk


def test_rms_math_removes_1650mv_dc_offset_on_50hz_sine_wave():
    # 5 A primary on SCT-013-000 (2000:1, 33 ohm burden):
    # Vrms = (5 / 2000) * 33 = 0.0825 V = 82.5 mV -> Vpeak = 82.5 * sqrt(2) mV
    v_peak_uv = 82.5 * math.sqrt(2.0) * 1000.0
    dc_bias_uv = 1_650_000.0
    samples_per_cycle = 200
    cycles = 5
    total = samples_per_cycle * cycles
    samples = [
        int(dc_bias_uv + v_peak_uv * math.sin(2.0 * math.pi * i / samples_per_cycle))
        for i in range(total)
    ]

    dc_mv, vrms_mv = compute_ac_rms_mv(samples, total)
    amps = mv_rms_to_amps(vrms_mv, ct_ratio=2000.0, burden_ohms=33.0, cal_factor=1.0)

    assert abs(dc_mv - 1650.0) < 0.5
    assert abs(vrms_mv - 82.5) < 0.2
    assert abs(amps - 5.0) < 0.02


def test_at_response_parsers():
    assert parse_csq_rssi("\r\n+CSQ: 18,0\r\n\r\nOK\r\n") == "18"
    assert parse_csq_rssi("+CSQ: 99,99\r\nOK") == "99"
    assert parse_csq_rssi("ERROR") is None

    assert is_network_registered("+CEREG: 0,1\r\nOK") is True
    assert is_network_registered("+CREG: 0,5\r\nOK") is True
    assert is_network_registered("+CEREG: 0,2\r\nOK") is False

    assert "1 (registered home)" in parse_cereg_status("+CEREG: 0,1\r\nOK")
    assert "1 (IMS/VoLTE registered)" == parse_cireg_status("+CIREG: 1,1\r\nOK")
    assert "0 (IMS not registered)" == parse_cireg_status("+CIREG: 0,0\r\nOK")


def test_modem_notifier_init_and_send_sms_to_two_numbers(capsys):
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
            return "\r\n+CSQ: 21,0\r\n\r\nOK\r\n"
        if c == "AT+CIREG?":
            return "\r\n+CIREG: 1,1\r\n\r\nOK\r\n"
        if c.startswith("AT+CMGS="):
            return "\r\n> "
        if "\x1a" in cmd:
            return "\r\n+CMGS: 42\r\n\r\nOK\r\n"
        return ""

    uart.auto_responder = responder
    modem = ModemNotifier(
        clock=clock,
        numbers=["+919800000001", "+919800000002"],
        pwrkey_pin=-1,
        uart=uart,
    )

    for _ in range(20):
        modem.tick()
        clock.advance_ms(50)

    assert modem.is_ready() is True
    assert modem.signal_strength() == "21"

    assert modem.send_alert("ALERT: Aerator STOPPED. Pond1") is True
    for _ in range(15):
        modem.tick()
        clock.advance_ms(50)

    assert modem.is_busy() is False
    assert modem.failed_count() == 0
    tx_joined = "".join(uart.tx_history)
    pos1 = tx_joined.find('AT+CMGS="+919800000001"')
    pos2 = tx_joined.find('AT+CMGS="+919800000002"')
    assert 0 <= pos1 < pos2
    assert tx_joined.count("ALERT: Aerator STOPPED. Pond1\x1a") == 2

    out = capsys.readouterr().out
    assert "Network registration: +CEREG 1 (registered home)" in out
    assert "Signal CSQ: 21" in out
    assert "IMS/VoLTE (AT+CIREG?): 1 (IMS/VoLTE registered)" in out


def test_modem_notifier_no_sim_never_ready_and_resets(capsys):
    clock = FakeClock()
    uart = FakeUart()

    def responder(cmd: str) -> str:
        c = cmd.strip()
        if c in ("AT", "ATE0"):
            return "\r\nOK\r\n"
        if c == "AT+CPIN?":
            return "\r\n+CME ERROR: SIM not inserted\r\n"
        return ""

    uart.auto_responder = responder
    modem = ModemNotifier(clock=clock, numbers=["+919800000001"], pwrkey_pin=-1, uart=uart)

    for _ in range(25):
        modem.tick()
        clock.advance_ms(100)

    assert modem.is_ready() is False
    assert any("AT+CRESET" in t for t in uart.tx_history)
    out = capsys.readouterr().out
    assert "SIM check failed" in out


def test_modem_notifier_no_network_registration_resets():
    clock = FakeClock()
    uart = FakeUart()

    def responder(cmd: str) -> str:
        c = cmd.strip()
        if c in ("AT", "ATE0"):
            return "\r\nOK\r\n"
        if c == "AT+CPIN?":
            return "\r\n+CPIN: READY\r\nOK\r\n"
        if c == "AT+CEREG?;+CREG?":
            return "\r\n+CEREG: 0,2\r\n+CREG: 0,0\r\nOK\r\n"
        return ""

    uart.auto_responder = responder
    modem = ModemNotifier(clock=clock, numbers=["+919800000001"], pwrkey_pin=-1, uart=uart)

    # Registration polls every ~3000 ms and resets after 12 failed attempts
    for _ in range(60):
        modem.tick()
        clock.advance_ms(1000)

    assert modem.is_ready() is False
    cereg_polls = [t for t in uart.tx_history if "AT+CEREG?" in t]
    assert len(cereg_polls) >= 12
    assert any("AT+CRESET" in t for t in uart.tx_history)


def test_modem_notifier_no_reply_timeout_retries_and_resets():
    clock = FakeClock()
    uart = FakeUart()  # Silent UART: never replies to anything

    modem = ModemNotifier(clock=clock, numbers=["+919800000001"], pwrkey_pin=-1, uart=uart)

    # AT times out after 2000 ms; 5 failed AT attempts trigger AT+CRESET
    for _ in range(20):
        modem.tick()
        clock.advance_ms(1000)

    reset_idx = next(i for i, t in enumerate(uart.tx_history) if "AT+CRESET" in t)
    at_before_reset = [t for t in uart.tx_history[:reset_idx] if t.strip() == "AT"]
    assert len(at_before_reset) == 5
    assert modem.is_ready() is False


def test_modem_notifier_error_response_3_retries_gives_up_reports_failure_and_resets(capsys):
    clock = FakeClock()
    uart = FakeUart()

    def responder(cmd: str) -> str:
        c = cmd.strip()
        if c in ("AT", "ATE0", "AT+CMGF=1"):
            return "\r\nOK\r\n"
        if c == "AT+CPIN?":
            return "\r\n+CPIN: READY\r\nOK\r\n"
        if c == "AT+CEREG?;+CREG?":
            return "\r\n+CEREG: 0,1\r\nOK\r\n"
        if c == "AT+CSQ":
            return "\r\n+CSQ: 15,0\r\nOK\r\n"
        if c == "AT+CIREG?":
            return "\r\nERROR\r\n"
        if c.startswith("AT+CMGS="):
            return "\r\nERROR\r\n"  # Force SMS failure
        return ""

    uart.auto_responder = responder
    modem = ModemNotifier(clock=clock, numbers=["+919800000001"], pwrkey_pin=-1, uart=uart)

    for _ in range(20):
        modem.tick()
        clock.advance_ms(50)
    assert modem.is_ready() is True

    modem.send_alert("ALERT: Test retry")
    for _ in range(25):
        modem.tick()
        clock.advance_ms(1000)

    cmgs_attempts = [t for t in uart.tx_history if t.startswith("AT+CMGS=")]
    assert len(cmgs_attempts) == 3
    assert modem.failed_count() == 1
    assert any("AT+CRESET" in t for t in uart.tx_history)
    out = capsys.readouterr().out
    assert "step=SMS_PROMPT (AT+CMGS)" in out
    assert "FAILURE: Giving up SMS to +919800000001 after 3 retries" in out


def test_modem_notifier_slow_sms_never_blocks_measurement_loop():
    clock = FakeClock()
    uart = FakeUart()
    sms_sent_at_ms = []

    def responder(cmd: str) -> str:
        c = cmd.strip()
        if c in ("AT", "ATE0", "AT+CMGF=1"):
            return "\r\nOK\r\n"
        if c == "AT+CPIN?":
            return "\r\n+CPIN: READY\r\nOK\r\n"
        if c == "AT+CEREG?;+CREG?":
            return "\r\n+CEREG: 0,1\r\nOK\r\n"
        if c == "AT+CSQ":
            return "\r\n+CSQ: 19,0\r\nOK\r\n"
        if c == "AT+CIREG?":
            return "\r\n+CIREG: 0,0\r\nOK\r\n"
        if c.startswith("AT+CMGS="):
            return "\r\n> "
        if "\x1a" in cmd:
            # Delay +CMGS completion intentionally instead of replying right away
            sms_sent_at_ms.append(clock.now_ms())
            return ""
        return ""

    uart.auto_responder = responder
    modem = ModemNotifier(clock=clock, numbers=["+919800000001"], pwrkey_pin=-1, uart=uart)
    sensor = FakeSensor(amps=5.5)
    sm = AeratorStateMachine(clock=clock, sensor=sensor, notifier=modem, cfg=MonitorConfig())

    for _ in range(20):
        modem.tick()
        clock.advance_ms(50)
    assert modem.is_ready() is True

    # Enter RUNNING, then queue a slow SMS
    for _ in range(5):
        clock.advance_s(1)
        sm.update()
    assert sm.state() == "RUNNING"

    t_before = clock.now_ms()
    assert modem.send_alert("ALERT: Slow carrier test") is True
    assert clock.diff_ms(clock.now_ms(), t_before) == 0  # send_alert returns immediately

    # Run 1 Hz measurement loop for 15 seconds while modem waits for slow +CMGS reply
    samples_taken = 0
    for sec in range(1, 16):
        clock.advance_s(1)
        modem.tick()
        sm.update()
        samples_taken += 1
        if sec < 14:
            assert modem.is_busy() is True
        if sec == 14:
            # Carrier finally confirms SMS at 14s
            uart.push_rx("\r\n+CMGS: 88\r\nOK\r\n")

    assert samples_taken == 15
    assert modem.is_busy() is False
    assert modem.failed_count() == 0


def test_modem_notifier_experimental_call_behind_flag():
    clock = FakeClock()
    uart = FakeUart()

    def responder(cmd: str) -> str:
        c = cmd.strip()
        if c in ("AT", "ATE0", "AT+CMGF=1", "ATH") or c.startswith("ATD"):
            return "\r\nOK\r\n"
        if c == "AT+CPIN?":
            return "\r\n+CPIN: READY\r\nOK\r\n"
        if c == "AT+CEREG?;+CREG?":
            return "\r\n+CEREG: 0,1\r\nOK\r\n"
        if c == "AT+CSQ":
            return "\r\n+CSQ: 19,0\r\nOK\r\n"
        if c == "AT+CIREG?":
            return "\r\n+CIREG: 1,1\r\nOK\r\n"
        if c.startswith("AT+CMGS="):
            return "\r\n> "
        if "\x1a" in cmd:
            return "\r\n+CMGS: 7\r\nOK\r\n"
        return ""

    uart.auto_responder = responder
    modem = ModemNotifier(
        clock=clock,
        numbers=["+919800000001"],
        pwrkey_pin=-1,
        enable_call=True,
        call_ring_seconds=15,
        uart=uart,
    )

    for _ in range(20):
        modem.tick()
        clock.advance_ms(50)

    modem.send_alert("ALERT: Aerator STOPPED. Pond1")
    for _ in range(25):
        modem.tick()
        clock.advance_ms(1000)

    assert any("ATD+919800000001;" in t for t in uart.tx_history)
    assert any(t.strip() == "ATH" for t in uart.tx_history)
