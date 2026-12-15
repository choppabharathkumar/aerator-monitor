"""
Non-blocking SIMCom A7670C 4G LTE modem driver (UART2 AT commands + SMS queue).

Supports Jio 4G SMS without blocking the main loop or tripping the watchdog:
- Power-on (optional PWRKEY) & init sequence: AT -> ATE0 -> CPIN? -> CEREG?/CREG? -> CSQ -> CIREG? -> CMGF=1
- Logs CEREG registration, CSQ signal, and IMS/VoLTE status (AT+CIREG? for SIMCom A7670/A7672; unverified on physical hardware)
- Queues SMS to all configured phone numbers in secrets.py
- 3 retries per SMS with per-step timeouts and detailed failing-step logs
- Automatic modem reset (AT+CRESET / PWRKEY pulse) if modem hangs or stops responding
- Optional experimental voice ring call behind ENABLE_CALL=False (requires VoLTE)
"""

from core.interfaces import IClock, INotifier

try:
    from machine import Pin, UART
except ImportError:
    Pin = None
    UART = None


def parse_csq_rssi(response: str):
    """Parse `+CSQ: <rssi>,<ber>` and return RSSI string (e.g. '18') or None."""
    idx = response.find("+CSQ:")
    if idx < 0:
        return None
    tail = response[idx + 5:].strip()
    comma = tail.find(",")
    val_str = tail[:comma].strip() if comma >= 0 else tail.split()[0]
    try:
        rssi = int(val_str)
    except ValueError:
        return None
    if 0 <= rssi <= 31 or rssi == 99:
        return str(rssi)
    return None


def is_network_registered(response: str) -> bool:
    """Return True if +CREG or +CEREG status is 1 (home) or 5 (roaming)."""
    for prefix in ("+CEREG:", "+CREG:"):
        idx = response.find(prefix)
        if idx >= 0:
            line = response[idx + len(prefix):].splitlines()[0]
            parts = line.split(",")
            if len(parts) >= 2:
                stat = parts[1].strip()
                if stat in ("1", "5"):
                    return True
    return False


def parse_cereg_status(response: str) -> str:
    """Extract human-readable registration status from +CEREG or +CREG response."""
    labels = {
        "0": "0 (not searching)",
        "1": "1 (registered home)",
        "2": "2 (searching)",
        "3": "3 (denied)",
        "5": "5 (registered roaming)",
    }
    for prefix in ("+CEREG:", "+CREG:"):
        idx = response.find(prefix)
        if idx >= 0:
            line = response[idx + len(prefix):].splitlines()[0]
            parts = line.split(",")
            if len(parts) >= 2:
                stat = parts[1].strip()
                return "{} {}".format(prefix[:-1], labels.get(stat, stat))
    return "unknown"


def parse_cireg_status(response: str):
    """
    Parse `+CIREG: <n>,<stat>` IMS/VoLTE status (SIMCom A7670/A7672 series).

    Note: Command exists on SIMCom A7670/A7672 AT manuals, but is unverified
    against your specific module firmware until Day 4-5 bench testing.
    """
    labels = {
        "0": "0 (IMS not registered)",
        "1": "1 (IMS/VoLTE registered)",
        "2": "2 (IMS searching)",
        "3": "3 (IMS denied)",
    }
    idx = response.find("+CIREG:")
    if idx < 0:
        return None
    line = response[idx + 7:].splitlines()[0]
    parts = line.split(",")
    if len(parts) >= 2:
        stat = parts[1].strip()
        return labels.get(stat, stat)
    return line.strip()


class ModemNotifier(INotifier):
    """Non-blocking A7670C AT-command SMS & experimental VoLTE ring notifier."""

    MAX_QUEUE = 16
    MAX_RETRIES = 3

    _ST_PWRKEY_LOW = "PWRKEY_LOW"
    _ST_BOOT_SETTLE = "BOOT_SETTLE"
    _ST_INIT_AT = "INIT_AT"
    _ST_INIT_ATE0 = "INIT_ATE0"
    _ST_INIT_CPIN = "INIT_CPIN"
    _ST_INIT_REG = "INIT_REG"
    _ST_INIT_CSQ = "INIT_CSQ"
    _ST_INIT_CIREG = "INIT_CIREG"
    _ST_INIT_CMGF = "INIT_CMGF"
    _ST_READY = "READY"
    _ST_SMS_PROMPT = "SMS_PROMPT"
    _ST_SMS_BODY = "SMS_BODY"
    _ST_CALL_DIAL = "CALL_DIAL"
    _ST_CALL_RINGING = "CALL_RINGING"
    _ST_CALL_HANGUP = "CALL_HANGUP"
    _ST_WAIT_RETRY = "WAIT_RETRY"
    _ST_RESETTING = "RESETTING"

    def __init__(
        self,
        clock: IClock,
        numbers=None,
        uart_id: int = 2,
        rx_pin: int = 16,
        tx_pin: int = 17,
        baud: int = 115200,
        pwrkey_pin: int = -1,
        enable_call: bool = False,
        call_ring_seconds: int = 15,
        uart=None,
    ) -> None:
        self._clock = clock
        self._numbers = list(numbers) if numbers else []
        self._enable_call = bool(enable_call)
        self._call_ring_ms = int(call_ring_seconds) * 1000
        self._pwrkey_pin_num = int(pwrkey_pin)

        if uart is not None:
            self._uart = uart
        else:
            try:
                self._uart = UART(uart_id, baudrate=baud, tx=tx_pin, rx=rx_pin, rxbuf=512)
            except TypeError:
                self._uart = UART(uart_id, baudrate=baud, tx=tx_pin, rx=rx_pin)

        self._pwrkey = None
        if self._pwrkey_pin_num >= 0 and Pin is not None:
            self._pwrkey = Pin(self._pwrkey_pin_num, Pin.OUT)
            self._pwrkey.value(1)

        self._rx_buf = ""
        self._signal = "N/A"
        self._reg_status = "unknown"
        self._ims_status = "unqueried"
        self._ready = False
        self._queue = []  # Items: {"kind": "sms"|"call", "number": str, "msg": str, "retries": int}
        self._active = None
        self._consecutive_failures = 0
        self._failed_count = 0

        self._state = self._ST_PWRKEY_LOW if self._pwrkey is not None else self._ST_INIT_AT
        self._state_since_ms = self._clock.now_ms()
        self._cmd_sent = False
        self._init_attempts = 0

        if self._pwrkey is not None:
            print("[MODEM] Pulsing PWRKEY LOW...")
            self._pwrkey.value(0)

    def is_ready(self) -> bool:
        """Return True once SIM + network registration + CMGF=1 succeeded."""
        return self._ready

    def signal_strength(self) -> str:
        """Return last parsed CSQ RSSI value or 'N/A'."""
        return self._signal

    def is_busy(self) -> bool:
        """Return True while actively transferring an SMS or call."""
        return (self._active is not None) or (len(self._queue) > 0)

    def failed_count(self) -> int:
        """Return total number of queued messages permanently abandoned after retries."""
        return self._failed_count

    def send_alert(self, message: str) -> bool:
        """Enqueue an SMS (and optional experimental ring call) for all configured numbers."""
        if not self._numbers:
            print("[MODEM] WARN: No ALERT_NUMBERS configured; skipping message.")
            return False

        accepted = False
        for num in self._numbers:
            if len(self._queue) >= self.MAX_QUEUE:
                print("[MODEM] WARN: Send queue full; dropping oldest item.")
                self._queue.pop(0)
            self._queue.append({"kind": "sms", "number": num, "msg": message, "retries": 0})
            accepted = True

        # Experimental VoLTE ring alert only on active stop alerts
        if self._enable_call and message.startswith("ALERT:"):
            for num in self._numbers:
                if len(self._queue) < self.MAX_QUEUE:
                    self._queue.append({"kind": "call", "number": num, "msg": "", "retries": 0})

        return accepted

    def _enter(self, new_state: str) -> None:
        self._state = new_state
        self._state_since_ms = self._clock.now_ms()
        self._cmd_sent = False

    def _send_at(self, cmd: str, append_crlf: bool = True) -> None:
        self._rx_buf = ""
        printable = cmd.replace("\x1a", "<Ctrl-Z>").strip()
        print("[MODEM TX] {}".format(printable))
        payload = (cmd + "\r\n") if append_crlf else cmd
        self._uart.write(payload.encode("ascii"))

    def _read_uart(self) -> None:
        avail = self._uart.any()
        if avail and avail > 0:
            raw = self._uart.read(avail)
            if raw:
                try:
                    text = raw.decode("ascii", "ignore")
                except TypeError:
                    text = raw.decode("utf-8")
                if text:
                    self._rx_buf += text
                    cleaned = text.strip()
                    if cleaned:
                        print("[MODEM RX] {}".format(cleaned))

    def _trigger_reset(self) -> None:
        print("[MODEM] Hang/failures detected -> resetting modem...")
        self._ready = False
        self._init_attempts = 0
        self._consecutive_failures = 0
        if self._active is not None:
            # Re-queue active item if it still has retries, else drop
            if self._active["retries"] < self.MAX_RETRIES:
                self._queue.insert(0, self._active)
            self._active = None
        if self._pwrkey is not None:
            self._pwrkey.value(0)
            self._enter(self._ST_PWRKEY_LOW)
        else:
            self._send_at("AT+CRESET")
            self._enter(self._ST_RESETTING)

    def _handle_cmd_failure(self, retry_state: str) -> None:
        self._init_attempts += 1
        if self._init_attempts >= 5:
            self._trigger_reset()
        else:
            self._enter(retry_state)

    def tick(self) -> None:
        """Advance non-blocking modem init, registration, and SMS/call queue."""
        now = self._clock.now_ms()
        elapsed = self._clock.diff_ms(now, self._state_since_ms)
        self._read_uart()

        if self._state == self._ST_PWRKEY_LOW:
            if elapsed >= 1200:
                if self._pwrkey is not None:
                    self._pwrkey.value(1)
                self._enter(self._ST_BOOT_SETTLE)

        elif self._state == self._ST_BOOT_SETTLE:
            if elapsed >= 3000:
                self._enter(self._ST_INIT_AT)

        elif self._state == self._ST_RESETTING:
            if elapsed >= 5000:
                self._enter(self._ST_INIT_AT)

        elif self._state == self._ST_INIT_AT:
            if not self._cmd_sent:
                self._send_at("AT")
                self._cmd_sent = True
            elif "OK" in self._rx_buf:
                self._init_attempts = 0
                self._enter(self._ST_INIT_ATE0)
            elif elapsed >= 2000:
                self._handle_cmd_failure(self._ST_INIT_AT)

        elif self._state == self._ST_INIT_ATE0:
            if not self._cmd_sent:
                self._send_at("ATE0")
                self._cmd_sent = True
            elif "OK" in self._rx_buf:
                self._init_attempts = 0
                self._enter(self._ST_INIT_CPIN)
            elif elapsed >= 2000:
                self._handle_cmd_failure(self._ST_INIT_ATE0)

        elif self._state == self._ST_INIT_CPIN:
            if not self._cmd_sent:
                self._send_at("AT+CPIN?")
                self._cmd_sent = True
            elif "+CPIN: READY" in self._rx_buf:
                self._init_attempts = 0
                self._enter(self._ST_INIT_REG)
            elif "ERROR" in self._rx_buf or "+CPIN: NOT" in self._rx_buf or elapsed >= 3000:
                print("[MODEM] ERROR: SIM check failed (no SIM or locked).")
                self._handle_cmd_failure(self._ST_INIT_CPIN)

        elif self._state == self._ST_INIT_REG:
            if not self._cmd_sent:
                # Query LTE EPS registration (Jio 4G) and CS registration
                self._send_at("AT+CEREG?;+CREG?")
                self._cmd_sent = True
            elif is_network_registered(self._rx_buf):
                self._reg_status = parse_cereg_status(self._rx_buf)
                print("[MODEM] Network registration: {}".format(self._reg_status))
                self._init_attempts = 0
                self._enter(self._ST_INIT_CSQ)
            elif elapsed >= 2500:
                # Registration can take 10-30 s after boot; retry up to 12 times before reset
                self._init_attempts += 1
                if self._init_attempts >= 12:
                    self._trigger_reset()
                else:
                    self._enter(self._ST_INIT_REG)

        elif self._state == self._ST_INIT_CSQ:
            if not self._cmd_sent:
                self._send_at("AT+CSQ")
                self._cmd_sent = True
            elif "+CSQ:" in self._rx_buf and "OK" in self._rx_buf:
                rssi = parse_csq_rssi(self._rx_buf)
                if rssi is not None:
                    self._signal = rssi
                print("[MODEM] Signal CSQ: {}".format(self._signal))
                self._init_attempts = 0
                self._enter(self._ST_INIT_CIREG)
            elif elapsed >= 2000:
                self._handle_cmd_failure(self._ST_INIT_CSQ)

        elif self._state == self._ST_INIT_CIREG:
            # Query IMS/VoLTE status (AT+CIREG? on SIMCom A7670/A7672; non-fatal for SMS)
            if not self._cmd_sent:
                self._send_at("AT+CIREG?")
                self._cmd_sent = True
            elif "+CIREG:" in self._rx_buf and "OK" in self._rx_buf:
                parsed = parse_cireg_status(self._rx_buf)
                self._ims_status = parsed if parsed is not None else "unknown"
                print("[MODEM] IMS/VoLTE (AT+CIREG?): {}".format(self._ims_status))
                self._init_attempts = 0
                self._enter(self._ST_INIT_CMGF)
            elif "ERROR" in self._rx_buf or elapsed >= 1500:
                self._ims_status = "unsupported or unavailable"
                print("[MODEM] IMS/VoLTE (AT+CIREG?): {}".format(self._ims_status))
                self._init_attempts = 0
                self._enter(self._ST_INIT_CMGF)

        elif self._state == self._ST_INIT_CMGF:
            if not self._cmd_sent:
                self._send_at("AT+CMGF=1")
                self._cmd_sent = True
            elif "OK" in self._rx_buf:
                self._ready = True
                self._init_attempts = 0
                print(
                    "[MODEM] Ready for SMS (Reg: {}, CSQ: {}, IMS: {})".format(
                        self._reg_status, self._signal, self._ims_status
                    )
                )
                self._enter(self._ST_READY)
            elif "ERROR" in self._rx_buf or elapsed >= 2000:
                self._handle_cmd_failure(self._ST_INIT_CMGF)

        elif self._state == self._ST_READY:
            if self._active is None and self._queue:
                self._active = self._queue.pop(0)
                if self._active["kind"] == "sms":
                    self._enter(self._ST_SMS_PROMPT)
                else:
                    self._enter(self._ST_CALL_DIAL)

        elif self._state == self._ST_SMS_PROMPT:
            if not self._cmd_sent:
                self._send_at('AT+CMGS="{}"'.format(self._active["number"]))
                self._cmd_sent = True
            elif ">" in self._rx_buf:
                self._enter(self._ST_SMS_BODY)
            elif "ERROR" in self._rx_buf:
                self._fail_active_item("SMS_PROMPT (AT+CMGS)", self._rx_buf.strip())
            elif elapsed >= 5000:
                self._fail_active_item("SMS_PROMPT (AT+CMGS)", "timeout waiting for '>' prompt")

        elif self._state == self._ST_SMS_BODY:
            if not self._cmd_sent:
                # Send SMS text followed by Ctrl+Z (0x1A)
                self._send_at(self._active["msg"] + "\x1a", append_crlf=False)
                self._cmd_sent = True
            elif "+CMGS:" in self._rx_buf or "OK" in self._rx_buf:
                print("[MODEM] SMS sent to {}".format(self._active["number"]))
                self._active = None
                self._consecutive_failures = 0
                self._enter(self._ST_READY)
            elif "ERROR" in self._rx_buf:
                self._fail_active_item("SMS_BODY (Ctrl-Z submit)", self._rx_buf.strip())
            elif elapsed >= 20000:
                self._fail_active_item("SMS_BODY (Ctrl-Z submit)", "timeout waiting for +CMGS/OK")

        elif self._state == self._ST_CALL_DIAL:
            if not self._cmd_sent:
                print("[MODEM] Experimental VoLTE ring -> {}".format(self._active["number"]))
                self._send_at("ATD{};".format(self._active["number"]))
                self._cmd_sent = True
            elif "OK" in self._rx_buf:
                self._enter(self._ST_CALL_RINGING)
            elif "ERROR" in self._rx_buf or "NO CARRIER" in self._rx_buf or elapsed >= 5000:
                print("[MODEM] Experimental call failed/unsupported; skipping.")
                self._active = None
                self._enter(self._ST_READY)

        elif self._state == self._ST_CALL_RINGING:
            if elapsed >= self._call_ring_ms or "NO CARRIER" in self._rx_buf:
                self._enter(self._ST_CALL_HANGUP)

        elif self._state == self._ST_CALL_HANGUP:
            if not self._cmd_sent:
                self._send_at("ATH")
                self._cmd_sent = True
            elif "OK" in self._rx_buf or elapsed >= 3000:
                self._active = None
                self._enter(self._ST_READY)

        elif self._state == self._ST_WAIT_RETRY:
            if elapsed >= 2000:
                if self._active is not None:
                    self._enter(self._ST_SMS_PROMPT)
                else:
                    self._enter(self._ST_READY)

    def _fail_active_item(self, step_name: str = "SMS", reason: str = "unknown") -> None:
        self._active["retries"] += 1
        self._consecutive_failures += 1
        clean_reason = " ".join(reason.split()) if reason else "unknown"
        print(
            "[MODEM] SMS step failed -> step={}, reason={}, number={}, attempt={}/{}".format(
                step_name,
                clean_reason,
                self._active["number"],
                self._active["retries"],
                self.MAX_RETRIES,
            )
        )
        if self._active["retries"] < self.MAX_RETRIES:
            self._enter(self._ST_WAIT_RETRY)
        else:
            self._failed_count += 1
            print(
                "[MODEM] FAILURE: Giving up SMS to {} after {} retries (last step: {}, reason: {}).".format(
                    self._active["number"],
                    self.MAX_RETRIES,
                    step_name,
                    clean_reason,
                )
            )
            self._active = None
            if self._consecutive_failures >= self.MAX_RETRIES:
                self._trigger_reset()
            else:
                self._enter(self._ST_READY)
