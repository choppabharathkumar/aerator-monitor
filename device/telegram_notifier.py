"""
Optional Phase 3 Wi-Fi hotspot Telegram notifier (for phone-hotspot setups).

Activated only when USE_TELEGRAM=True in config.py (default False).
"""

from core.interfaces import (
    IClock,
    INotifier,
    OBSERVE_ONLY_ALLOWED_KINDS,
    classify_notification_text,
)

try:
    import network
except ImportError:
    network = None

try:
    import urequests as requests
except ImportError:
    requests = None


class TelegramNotifier(INotifier):
    """Sends alert text to a Telegram chat over Wi-Fi without blocking boot."""

    MAX_QUEUE = 16

    def __init__(
        self,
        clock: IClock,
        ssid: str,
        password: str,
        bot_token: str,
        chat_id: str,
        observe_only: bool = False,
    ) -> None:
        self._clock = clock
        self._ssid = ssid
        self._password = password
        self._bot_token = bot_token
        self._chat_id = chat_id
        self._observe_only = bool(observe_only)
        self._queue = []
        self._last_attempt_ms = self._clock.now_ms()
        self._wlan = None

        if network is not None:
            self._wlan = network.WLAN(network.STA_IF)
            self._wlan.active(True)
            self._wlan.connect(self._ssid, self._password)
            print("[TELEGRAM] Connecting Wi-Fi to '{}'...".format(self._ssid))
        else:
            print("[TELEGRAM] WARN: network module unavailable.")

    def send_alert_with_meta(
        self,
        message: str,
        kind: str = "",
        channel: str = "",
        call_eligible=None,
    ) -> bool:
        eff_kind = str(kind) if kind else classify_notification_text(message)
        if self._observe_only and eff_kind not in OBSERVE_ONLY_ALLOWED_KINDS:
            return False
        if len(self._queue) >= self.MAX_QUEUE:
            self._queue.pop(0)
        self._queue.append((eff_kind, message))
        return True

    def send_alert(self, message: str) -> bool:
        return self.send_alert_with_meta(message)

    def is_busy(self) -> bool:
        return len(self._queue) > 0

    def signal_strength(self) -> str:
        if self._wlan is not None and self._wlan.isconnected():
            try:
                return "{}dBm".format(self._wlan.status("rssi"))
            except Exception:
                return "WiFi"
        return "N/A"

    def tick(self) -> None:
        if not self._queue or self._wlan is None or requests is None:
            return
        now = self._clock.now_ms()
        if not self._wlan.isconnected():
            if self._clock.diff_ms(now, self._last_attempt_ms) >= 15000:
                self._last_attempt_ms = now
                self._wlan.connect(self._ssid, self._password)
            return

        eff_kind, msg = self._queue.pop(0)
        if self._observe_only and eff_kind not in OBSERVE_ONLY_ALLOWED_KINDS:
            return
        url = "https://api.telegram.org/bot{}/sendMessage".format(self._bot_token)
        try:
            resp = requests.post(url, json={"chat_id": self._chat_id, "text": msg})
            print("[TELEGRAM] HTTP {} -> {}".format(resp.status_code, msg))
            resp.close()
        except Exception as exc:
            print("[TELEGRAM] Send failed: {}".format(exc))
