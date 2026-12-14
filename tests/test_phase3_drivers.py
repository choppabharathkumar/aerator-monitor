"""
Unit tests for Phase 3 RMS math and ModemNotifier non-blocking AT state machine.
"""

import math

from core.rms_math import compute_ac_rms_mv, mv_rms_to_amps
from device.modem_notifier import ModemNotifier, is_network_registered, parse_csq_rssi
from tests.fakes import FakeClock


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


def test_modem_notifier_init_and_send_sms_to_two_numbers():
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

    for _ in range(15):
        modem.tick()
        clock.advance_ms(50)

    assert modem.is_ready() is True
    assert modem.signal_strength() == "21"

    assert modem.send_alert("ALERT: Aerator STOPPED. Pond1") is True
    for _ in range(15):
        modem.tick()
        clock.advance_ms(50)

    assert modem.is_busy() is False
    tx_joined = "".join(uart.tx_history)
    assert 'AT+CMGS="+919800000001"' in tx_joined
    assert 'AT+CMGS="+919800000002"' in tx_joined
    assert tx_joined.count("ALERT: Aerator STOPPED. Pond1\x1a") == 2


def test_modem_notifier_retries_3_times_and_resets_on_hang():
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
        if c.startswith("AT+CMGS="):
            return "\r\nERROR\r\n"  # Force SMS failure
        return ""

    uart.auto_responder = responder
    modem = ModemNotifier(clock=clock, numbers=["+919800000001"], pwrkey_pin=-1, uart=uart)

    for _ in range(15):
        modem.tick()
        clock.advance_ms(50)
    assert modem.is_ready() is True

    modem.send_alert("ALERT: Test retry")
    for _ in range(25):
        modem.tick()
        clock.advance_ms(1000)

    cmgs_attempts = [t for t in uart.tx_history if t.startswith("AT+CMGS=")]
    assert len(cmgs_attempts) == 3
    assert any("AT+CRESET" in t for t in uart.tx_history)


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

    for _ in range(15):
        modem.tick()
        clock.advance_ms(50)

    modem.send_alert("ALERT: Aerator STOPPED. Pond1")
    for _ in range(25):
        modem.tick()
        clock.advance_ms(1000)

    assert any("ATD+919800000001;" in t for t in uart.tx_history)
    assert any(t.strip() == "ATH" for t in uart.tx_history)
