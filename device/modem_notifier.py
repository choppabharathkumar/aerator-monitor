"""
Non-blocking SIMCom A7670C 4G LTE modem driver (UART2 AT commands + SMS queue).

Supports Jio 4G SMS without blocking the main loop or tripping the watchdog:
- Power-on (optional PWRKEY) & init sequence: AT -> ATE0 -> CPIN? -> CEREG?/CREG? -> CSQ -> CIREG? -> CMGF=1
- Logs CEREG registration, CSQ signal, and IMS/VoLTE status (AT+CIREG? for SIMCom A7670/A7672; unverified on physical hardware)
- Queues SMS to all configured phone numbers in secrets.py with:
  * Coalescing per (kind, channel, number) keeping only the newest payload
  * Priority protection (never evicts STOPPED/DANGER/total-loss for REMINDER or info)
  * Exponential backoff (5 s, 15 s, 60 s, 5 min, 10 min cap) for critical kinds while offline
  * Consolidated offline-recovery callback SMS when network returns after an outage
- Bounded software RX buffer (`MAX_RX_BUF = 1024`) + hardware `rxbuf=512`
- Automatic modem reset (AT+CRESET / PWRKEY pulse) if modem hangs or stops responding
- Optional experimental voice ring call behind ENABLE_CALL=False (requires VoLTE)
"""

from core.interfaces import (
    IAlertQueueStore,
    IClock,
    INotifier,
    OBSERVE_ONLY_ALLOWED_KINDS,
    classify_notification_text,
)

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
    MAX_RX_BUF = 1024
    CRITICAL_BACKOFF_SECONDS = (5, 15, 60, 300, 600)

    PRIORITY_STOP_DANGER = 3
    PRIORITY_CRITICAL = 2
    PRIORITY_INFO = 1

    _CALL_ELIGIBLE_KINDS = ("STOPPED", "BOOT_OFF", "MAX_AMPS")
    _HIGH_PRIO_KINDS = ("STOPPED", "BOOT_OFF", "MAX_AMPS")
    _CRIT_PRIO_KINDS = ("REMINDER", "HIGH_WARN", "OVERLOAD", "SENSOR_FAULT")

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
    _ST_IDLE_LINK_CHECK = "IDLE_LINK_CHECK"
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
        call_ring_seconds=None,
        uart=None,
        on_recovery=None,
        notify_mode: str = "sms",
        ring_seconds: int = 15,
        call_retry_limit: int = 1,
        call_max_repeats: int = 2,
        call_cooldown_minutes: int = 10,
        link_check_seconds: int = 60,
        observe_only: bool = False,
        queue_store: IAlertQueueStore = None,
    ) -> None:
        self._clock = clock
        self._numbers = list(numbers) if numbers else []
        self._observe_only = bool(observe_only)
        mode = str(notify_mode or "sms").strip().lower()
        if enable_call and mode == "sms":
            mode = "both"
        if mode not in ("sms", "call", "both"):
            raise ValueError("Invalid notify_mode '{}': expected sms, call, or both".format(notify_mode))
        self._notify_mode = "sms" if self._observe_only else mode
        self._enable_call = (not self._observe_only) and (mode in ("call", "both"))
        eff_ring = ring_seconds if call_ring_seconds is None else call_ring_seconds
        self._call_ring_ms = max(1, int(eff_ring)) * 1000
        self._call_retry_limit = max(0, int(call_retry_limit))
        self._call_max_repeats = max(1, int(call_max_repeats))
        self._call_cooldown_ms = max(0, int(call_cooldown_minutes)) * 60000
        self._link_check_ms = max(0, int(link_check_seconds)) * 1000
        self._pwrkey_pin_num = int(pwrkey_pin)
        self._on_recovery = on_recovery
        self._queue_store = queue_store
        self._last_persisted_sig = None
        self._restored_count = 0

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
        self._has_been_ready = False
        self._lost_registration = False
        self._offline_since_ms = None
        self._outage_pending_recovery_sms = False
        self._last_link_check_ms = self._clock.now_ms()
        self._queue = []
        self._active = None
        self._consecutive_failures = 0
        self._failed_count = 0
        self._call_episode_counts = {}
        self._last_call_ms = {}

        self._state = self._ST_PWRKEY_LOW if self._pwrkey is not None else self._ST_INIT_AT
        self._state_since_ms = self._clock.now_ms()
        self._cmd_sent = False
        self._init_attempts = 0

        if self._queue_store is not None:
            self._restore_persistent_queue()

        if self._pwrkey is not None:
            print("[MODEM] Pulsing PWRKEY LOW...")
            self._pwrkey.value(0)

    def _is_persistable(self, item: dict) -> bool:
        return bool(item.get("critical")) or item.get("kind") == "call"

    def _serialize_persistable_items(self):
        combined = []
        if self._active is not None and self._is_persistable(self._active):
            combined.append(self._active)
        for it in self._queue:
            if self._is_persistable(it):
                combined.append(it)
        out = []
        for it in combined[: self.MAX_QUEUE]:
            out.append(
                {
                    "kind": str(it.get("kind", "sms")),
                    "msg_kind": str(it.get("msg_kind", "INFO")),
                    "orig_kind": str(it.get("orig_kind", "")),
                    "channel": str(it.get("channel", "0")),
                    "priority": int(it.get("priority", 1)),
                    "critical": bool(it.get("critical", False)),
                    "number": str(it.get("number", "")),
                    "msg": str(it.get("msg", "")),
                    "in_flight": bool(it.get("in_flight", False)),
                }
            )
        return out

    def _persist_if_dirty(self) -> None:
        if self._queue_store is None:
            return
        items = self._serialize_persistable_items()
        sig = tuple(
            (
                it["kind"],
                it["msg_kind"],
                it["orig_kind"],
                it["channel"],
                it["priority"],
                it["critical"],
                it["number"],
                it["msg"],
                it["in_flight"],
            )
            for it in items
        )
        if sig == self._last_persisted_sig:
            return
        try:
            ok = self._queue_store.save({"version": 1, "items": items}, create_backup=True)
            if ok:
                self._last_persisted_sig = sig
        except Exception as exc:
            print("[WARN] Failed to persist critical queue (monitoring unaffected): {}".format(exc))

    def _restore_persistent_queue(self) -> None:
        try:
            payload = self._queue_store.load()
        except Exception as exc:
            print("[WARN] Could not load persisted alert queue: {}".format(exc))
            return
        if not payload or not isinstance(payload, dict):
            return
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            return

        restored = 0
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            kind = raw.get("kind")
            msg_kind = raw.get("msg_kind", "")
            orig_kind = raw.get("orig_kind", "")
            if self._observe_only and msg_kind not in OBSERVE_ONLY_ALLOWED_KINDS:
                continue
            if kind == "call" and self._notify_mode not in ("call", "both"):
                continue
            if kind == "sms" and self._notify_mode not in ("sms", "both"):
                continue
            item = {
                "kind": str(kind),
                "msg_kind": str(msg_kind),
                "orig_kind": str(orig_kind),
                "channel": str(raw.get("channel", "0")),
                "priority": int(raw.get("priority", 1)),
                "critical": bool(raw.get("critical", False)),
                "number": str(raw.get("number", "")),
                "msg": str(raw.get("msg", "")),
                "retries": 0,
                "wait_anchor_ms": None,
                "wait_delay_ms": 0,
                "restored": True,
                "in_flight": bool(raw.get("in_flight", False)),
            }
            if self._coalesce_or_insert(item):
                restored += 1
        self._restored_count = restored
        if restored > 0:
            self._persist_if_dirty()
            print(
                "[MODEM] Restored {} pending critical notification(s) from flash (prior unconfirmed delivery uncertain).".format(
                    restored
                )
            )

    def clear_stale_restored(self, channel: str = "") -> int:
        """Remove un-transmitted pre-reboot alerts once channel confirms steady RUNNING."""
        ch = str(channel) if channel else ""
        removed = 0
        kept = []
        for it in self._queue:
            if it.get("restored") and (not ch or it.get("channel") in (ch, "MIXED", "0")):
                if it.get("msg_kind") not in OBSERVE_ONLY_ALLOWED_KINDS:
                    removed += 1
                    continue
            kept.append(it)
        if removed:
            self._queue = kept
            print("[MODEM] Cleared {} stale pre-reboot alert(s) after current recovery.".format(removed))
            self._persist_if_dirty()
        return removed

    def _clear_stale_on_recovery(self, rec_kind: str, channel: str) -> None:
        ch = str(channel) if channel else ""
        stale_sms = ()
        stale_calls = ()
        if rec_kind == "RECOVERED":
            stale_sms = ("STOPPED", "BOOT_OFF", "REMINDER")
            stale_calls = ("STOPPED", "BOOT_OFF")
        elif rec_kind == "MAX_AMPS_OK":
            stale_sms = ("MAX_AMPS",)
            stale_calls = ("MAX_AMPS",)
        elif rec_kind == "SENSOR_RECOVERED":
            stale_sms = ("SENSOR_FAULT",)

        if not stale_sms and not stale_calls:
            return
        kept = []
        removed = 0
        for it in self._queue:
            same_ch = (not ch) or (it.get("channel") in (ch, "0"))
            if same_ch:
                if it.get("kind") == "sms" and it.get("msg_kind") in stale_sms:
                    removed += 1
                    continue
                if it.get("kind") == "call" and it.get("orig_kind") in stale_calls:
                    removed += 1
                    continue
            kept.append(it)
        if removed:
            self._queue = kept
            print("[MODEM] Cancelled {} stale unsent alert(s) after {}.".format(removed, rec_kind))
            self._persist_if_dirty()

    def reset_call_episode(self, channel: str = "") -> None:
        """Reset per-episode call repeat counters when recovered or re-armed."""
        ch = str(channel) if channel else ""
        if not ch or ch in ("0", "MIXED"):
            self._call_episode_counts.clear()
            return
        for key in list(self._call_episode_counts.keys()):
            if key[0] == ch or key[0] == "MIXED":
                self._call_episode_counts.pop(key, None)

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
        """Return total number of informational messages abandoned after retries/eviction."""
        return self._failed_count

    def queue_snapshot(self):
        """Return shallow copy of pending queue metadata for diagnostics and tests."""
        return [
            {
                "kind": item.get("msg_kind", ""),
                "channel": item.get("channel", ""),
                "priority": item.get("priority", 1),
                "number": item.get("number", ""),
                "msg": item.get("msg", ""),
                "retries": item.get("retries", 0),
            }
            for item in self._queue
        ]

    def _classify_message(self, message: str, kind: str = "", channel: str = ""):
        k = str(kind) if kind else ""
        ch = str(channel) if channel else "0"

        if not k:
            k = classify_notification_text(message)
            if k == "INFO":
                ch = message[:24]

        if k in self._HIGH_PRIO_KINDS:
            return k, ch, self.PRIORITY_STOP_DANGER
        if k in self._CRIT_PRIO_KINDS:
            return k, ch, self.PRIORITY_CRITICAL
        return k, ch, self.PRIORITY_INFO

    def _coalesce_or_insert(self, new_item: dict) -> bool:
        """Keep newest message per (kind, channel, number) and respect priority eviction."""
        for idx, existing in enumerate(self._queue):
            if (
                existing["kind"] == new_item["kind"]
                and existing.get("msg_kind") == new_item.get("msg_kind")
                and existing.get("channel") == new_item.get("channel")
                and existing["number"] == new_item["number"]
            ):
                new_item["priority"] = max(existing["priority"], new_item["priority"])
                self._queue[idx] = new_item
                return True

        if len(self._queue) >= self.MAX_QUEUE:
            # Find the lowest-priority oldest entry in the queue
            min_p = min(it["priority"] for it in self._queue)
            if new_item["priority"] <= self.PRIORITY_INFO and min_p > self.PRIORITY_INFO:
                self._failed_count += 1
                print("[MODEM] Queue full of critical alerts; dropping info SMS.")
                return False
            if new_item["priority"] < self.PRIORITY_STOP_DANGER and min_p >= self.PRIORITY_STOP_DANGER:
                print("[MODEM] Queue full of STOPPED/DANGER alerts; keeping them intact.")
                return False

            evict_idx = None
            for idx, it in enumerate(self._queue):
                if it["priority"] == min_p:
                    evict_idx = idx
                    break
            if evict_idx is None:
                return False
            self._queue.pop(evict_idx)

        self._queue.append(new_item)
        return True

    def _has_pending_call(self, msg_kind: str, channel: str, number: str) -> bool:
        if (
            self._active is not None
            and self._active.get("kind") == "call"
            and self._active.get("channel") == channel
            and self._active.get("number") == number
            and self._active.get("orig_kind") == msg_kind
        ):
            return True
        for existing in self._queue:
            if (
                existing.get("kind") == "call"
                and existing.get("channel") == channel
                and existing.get("number") == number
                and existing.get("orig_kind") == msg_kind
            ):
                return True
        return False

    def send_alert_with_meta(
        self,
        message: str,
        kind: str = "",
        channel: str = "",
        call_eligible=None,
    ) -> bool:
        """Enqueue SMS and/or critical experimental call according to `NOTIFY_MODE`."""
        if not self._numbers:
            print("[MODEM] WARN: No ALERT_NUMBERS configured; skipping message.")
            return False

        msg_kind, ch_key, priority = self._classify_message(message, kind=kind, channel=channel)
        if self._observe_only and msg_kind not in OBSERVE_ONLY_ALLOWED_KINDS:
            return False

        if msg_kind in ("RECOVERED", "MAX_AMPS_OK", "SENSOR_RECOVERED"):
            self._clear_stale_on_recovery(msg_kind, ch_key)
        if msg_kind in ("RECOVERED", "MAX_AMPS_OK"):
            self.reset_call_episode(ch_key)

        eff_call_eligible = (
            bool(call_eligible)
            if call_eligible is not None
            else (msg_kind in self._CALL_ELIGIBLE_KINDS)
        )
        sms_wanted = self._notify_mode in ("sms", "both")
        call_wanted = (not self._observe_only) and (self._notify_mode in ("call", "both")) and eff_call_eligible

        critical = priority >= self.PRIORITY_CRITICAL
        accepted = False
        now = self._clock.now_ms()

        if (sms_wanted or call_wanted) and critical and (not self._ready) and self._offline_since_ms is None:
            self._offline_since_ms = now
            if self._has_been_ready:
                self._outage_pending_recovery_sms = True

        if sms_wanted:
            for num in self._numbers:
                item = {
                    "kind": "sms",
                    "msg_kind": msg_kind,
                    "channel": ch_key,
                    "priority": priority,
                    "critical": critical,
                    "number": num,
                    "msg": message,
                    "retries": 0,
                    "wait_anchor_ms": None,
                    "wait_delay_ms": 0,
                    "in_flight": False,
                }
                if self._coalesce_or_insert(item):
                    accepted = True

        # Experimental VoLTE ring alert ONLY for critical call-eligible event kinds
        if call_wanted:
            for num in self._numbers:
                if self._has_pending_call(msg_kind, ch_key, num):
                    continue
                cd_key = (msg_kind, ch_key, num)
                last_ms = self._last_call_ms.get(cd_key)
                if (
                    last_ms is not None
                    and self._call_cooldown_ms > 0
                    and self._clock.diff_ms(now, last_ms) < self._call_cooldown_ms
                ):
                    continue
                ep_key = (ch_key, num)
                ep_count = self._call_episode_counts.get(ep_key, 0)
                if ep_count >= self._call_max_repeats:
                    continue

                if self._coalesce_or_insert(
                    {
                        "kind": "call",
                        "msg_kind": "CALL_{}".format(msg_kind),
                        "orig_kind": msg_kind,
                        "channel": ch_key,
                        "priority": self.PRIORITY_INFO,
                        "critical": False,
                        "number": num,
                        "msg": "",
                        "retries": 0,
                        "wait_anchor_ms": None,
                        "wait_delay_ms": 0,
                        "in_flight": False,
                    }
                ):
                    self._call_episode_counts[ep_key] = ep_count + 1
                    self._last_call_ms[cd_key] = now
                    accepted = True

        if accepted:
            self._persist_if_dirty()
        return accepted

    def send_alert(self, message: str) -> bool:
        """Enqueue an SMS (and optional experimental ring call) for all configured numbers."""
        return self.send_alert_with_meta(message)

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
                    if len(self._rx_buf) > self.MAX_RX_BUF:
                        self._rx_buf = self._rx_buf[-self.MAX_RX_BUF:]
                    cleaned = text.strip()
                    if cleaned:
                        print("[MODEM RX] {}".format(cleaned))

    def _mark_outage_started(self, now: int) -> None:
        if self._offline_since_ms is None:
            self._offline_since_ms = now
        self._outage_pending_recovery_sms = True

    def _emit_outage_recovery_if_due(self, now: int) -> None:
        if self._outage_pending_recovery_sms and self._offline_since_ms is not None:
            off_ms = max(0, self._clock.diff_ms(now, self._offline_since_ms))
            self._outage_pending_recovery_sms = False
            self._offline_since_ms = None
            if self._on_recovery is not None:
                rec_msg = self._on_recovery(off_ms)
                if rec_msg:
                    self.send_alert_with_meta(
                        rec_msg,
                        kind="MODEM_RECOVERY",
                        channel="0",
                        call_eligible=False,
                    )
        else:
            self._outage_pending_recovery_sms = False
            self._offline_since_ms = None

    def _trigger_reset(self) -> None:
        now = self._clock.now_ms()
        print("[MODEM] Hang/failures detected -> resetting modem...")
        if self._lost_registration and (self._has_been_ready or any(it.get("critical") for it in self._queue)):
            self._mark_outage_started(now)
        self._ready = False
        self._init_attempts = 0
        self._consecutive_failures = 0
        if self._active is not None:
            if self._active.get("critical") or (self._active["retries"] < self.MAX_RETRIES):
                if not self._active.get("critical") or self._active.get("wait_delay_ms", 0) <= 0:
                    self._active["wait_anchor_ms"] = None
                    self._active["wait_delay_ms"] = 0
                self._coalesce_or_insert(self._active)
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

    def _pop_next_ready_item(self, now: int):
        if self._observe_only and self._queue:
            kept = [it for it in self._queue if it.get("msg_kind") in OBSERVE_ONLY_ALLOWED_KINDS]
            if len(kept) != len(self._queue):
                self._queue = kept
                self._persist_if_dirty()

        best_idx = None
        best_prio = -1
        for idx, it in enumerate(self._queue):
            anchor = it.get("wait_anchor_ms")
            delay = it.get("wait_delay_ms", 0)
            if anchor is not None and self._clock.diff_ms(now, anchor) < delay:
                continue
            if it["priority"] > best_prio:
                best_prio = it["priority"]
                best_idx = idx
        if best_idx is None:
            return None
        return self._queue.pop(best_idx)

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
                # Track offline start once registration stalls during outage
                self._lost_registration = True
                if self._has_been_ready or any(it.get("critical") for it in self._queue):
                    self._mark_outage_started(now)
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
                self._has_been_ready = True
                self._init_attempts = 0
                self._last_link_check_ms = now
                was_offline_reg = self._lost_registration
                # Clear backoff timers & send outage summary ONLY when recovering from an actual registration loss
                if was_offline_reg:
                    for it in self._queue:
                        it["wait_anchor_ms"] = None
                        it["wait_delay_ms"] = 0
                    self._lost_registration = False
                print(
                    "[MODEM] Ready for SMS (Reg: {}, CSQ: {}, IMS: {})".format(
                        self._reg_status, self._signal, self._ims_status
                    )
                )
                if was_offline_reg:
                    self._emit_outage_recovery_if_due(now)
                self._enter(self._ST_READY)
            elif "ERROR" in self._rx_buf or elapsed >= 2000:
                self._handle_cmd_failure(self._ST_INIT_CMGF)

        elif self._state == self._ST_READY:
            if self._active is None and self._queue:
                nxt = self._pop_next_ready_item(now)
                if nxt is not None:
                    self._active = nxt
                    if self._active["kind"] == "sms":
                        self._enter(self._ST_SMS_PROMPT)
                    else:
                        self._enter(self._ST_CALL_DIAL)
            elif (
                self._active is None
                and (not self._queue)
                and self._link_check_ms > 0
                and self._clock.diff_ms(now, self._last_link_check_ms) >= self._link_check_ms
            ):
                self._enter(self._ST_IDLE_LINK_CHECK)

        elif self._state == self._ST_IDLE_LINK_CHECK:
            if not self._cmd_sent:
                self._send_at("AT+CEREG?;+CREG?")
                self._cmd_sent = True
            elif is_network_registered(self._rx_buf):
                self._last_link_check_ms = now
                self._enter(self._ST_READY)
            elif (
                ("+CEREG:" in self._rx_buf and "OK" in self._rx_buf)
                or ("+CREG:" in self._rx_buf and "OK" in self._rx_buf)
                or ("ERROR" in self._rx_buf)
                or elapsed >= 2500
            ):
                print("[MODEM] Cellular registration lost while idle; re-registering...")
                self._lost_registration = True
                self._ready = False
                self._init_attempts = 0
                self._mark_outage_started(now)
                self._enter(self._ST_INIT_REG)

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
                self._active["in_flight"] = True
                self._send_at(self._active["msg"] + "\x1a", append_crlf=False)
                self._cmd_sent = True
            elif "+CMGS:" in self._rx_buf or "OK" in self._rx_buf:
                print("[MODEM] SMS sent to {}".format(self._active["number"]))
                sent_kind = self._active.get("msg_kind", "")
                self._active = None
                self._consecutive_failures = 0
                self._persist_if_dirty()
                if self._outage_pending_recovery_sms and sent_kind != "MODEM_RECOVERY":
                    self._emit_outage_recovery_if_due(now)
                self._enter(self._ST_READY)
            elif "ERROR" in self._rx_buf:
                self._fail_active_item("SMS_BODY (Ctrl-Z submit)", self._rx_buf.strip())
            elif elapsed >= 20000:
                self._fail_active_item("SMS_BODY (Ctrl-Z submit)", "timeout waiting for +CMGS/OK")

        elif self._state == self._ST_CALL_DIAL:
            if not self._cmd_sent:
                self._active["in_flight"] = True
                print(
                    "[MODEM] Experimental call attempted -> {} (VoLTE required; delivery unverified)".format(
                        self._active["number"]
                    )
                )
                self._send_at("ATD{};".format(self._active["number"]))
                self._cmd_sent = True
            elif "OK" in self._rx_buf:
                self._enter(self._ST_CALL_RINGING)
            elif (
                "ERROR" in self._rx_buf
                or "NO CARRIER" in self._rx_buf
                or "BUSY" in self._rx_buf
                or "NO ANSWER" in self._rx_buf
                or elapsed >= 5000
            ):
                if self._active["retries"] < self._call_retry_limit:
                    self._active["retries"] += 1
                    print(
                        "[MODEM] Experimental call failed; retrying ({}/{}) -> {}".format(
                            self._active["retries"], self._call_retry_limit, self._active["number"]
                        )
                    )
                    self._enter(self._ST_WAIT_RETRY)
                else:
                    print(
                        "[MODEM] Experimental call failed after retries -> {} (VoLTE required; delivery unverified).".format(
                            self._active["number"]
                        )
                    )
                    self._active = None
                    self._persist_if_dirty()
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
                self._persist_if_dirty()
                self._enter(self._ST_READY)

        elif self._state == self._ST_WAIT_RETRY:
            if elapsed >= 2000:
                if self._active is not None:
                    if self._active.get("kind") == "call":
                        self._enter(self._ST_CALL_DIAL)
                    else:
                        self._enter(self._ST_SMS_PROMPT)
                else:
                    self._enter(self._ST_READY)

    def _fail_active_item(self, step_name: str = "SMS", reason: str = "unknown") -> None:
        now = self._clock.now_ms()
        self._active["retries"] += 1
        self._consecutive_failures += 1
        clean_reason = " ".join(reason.split()) if reason else "unknown"
        is_crit = bool(self._active.get("critical", False))

        print(
            "[MODEM] SMS step failed -> step={}, reason={}, number={}, attempt={}{}".format(
                step_name,
                clean_reason,
                self._active["number"],
                self._active["retries"],
                " (critical, backoff retry)" if is_crit else "/{}".format(self.MAX_RETRIES),
            )
        )

        if is_crit:
            self._mark_outage_started(now)
            b_idx = min(self._active["retries"] - 1, len(self.CRITICAL_BACKOFF_SECONDS) - 1)
            delay_ms = self.CRITICAL_BACKOFF_SECONDS[b_idx] * 1000
            self._active["wait_anchor_ms"] = now
            self._active["wait_delay_ms"] = delay_ms
            # Put back into queue (coalesces if a newer message arrived) so we don't drop it
            item = self._active
            self._active = None
            self._coalesce_or_insert(item)
            if self._consecutive_failures >= self.MAX_RETRIES:
                self._trigger_reset()
            else:
                self._enter(self._ST_READY)
            return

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
