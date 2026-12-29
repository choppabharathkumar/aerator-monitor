"""
Serial/REPL mock notifier for Wokwi & bench simulation.

Prints clearly tagged `[SIMULATED SMS -> ...]` and
`[SIMULATED CALL (EXPERIMENTAL, UNVERIFIED) -> ...]` lines to Serial.
"""

from core.interfaces import (
    IClock,
    INotifier,
    OBSERVE_ONLY_ALLOWED_KINDS,
    classify_notification_text,
)

_CALL_ELIGIBLE_KINDS = ("STOPPED", "BOOT_OFF", "MAX_AMPS")


class SerialNotifier(INotifier):
    """Prints simulated SMS/call notifications to Serial according to NOTIFY_MODE."""

    def __init__(
        self,
        numbers=None,
        notify_mode: str = "sms",
        ring_seconds: int = 15,
        call_max_repeats: int = 2,
        call_cooldown_minutes: int = 10,
        enable_call: bool = False,
        clock=None,
        observe_only: bool = False,
    ) -> None:
        self._numbers = list(numbers) if numbers else []
        mode = str(notify_mode or "sms").strip().lower()
        if enable_call and mode == "sms":
            mode = "both"
        if mode not in ("sms", "call", "both"):
            raise ValueError("Invalid notify_mode '{}': expected sms, call, or both".format(notify_mode))
        self._observe_only = bool(observe_only)
        self._notify_mode = "sms" if self._observe_only else mode
        self._ring_seconds = max(1, int(ring_seconds))
        self._call_max_repeats = max(1, int(call_max_repeats))
        self._call_cooldown_ms = max(0, int(call_cooldown_minutes)) * 60000
        self._clock = clock
        self._sent_count = 0
        self._call_count = 0
        self._call_episode_counts = {}
        self._last_call_ms = {}

    def reset_call_episode(self, channel: str = "") -> None:
        """Reset call repeat caps when a channel recovers or is re-armed."""
        ch = str(channel) if channel else ""
        if not ch or ch in ("0", "MIXED"):
            self._call_episode_counts.clear()
            return
        for key in list(self._call_episode_counts.keys()):
            if key[0] == ch or key[0] == "MIXED":
                self._call_episode_counts.pop(key, None)

    def send_alert_with_meta(
        self,
        message: str,
        kind: str = "",
        channel: str = "",
        call_eligible=None,
    ) -> bool:
        """Emit simulated SMS and/or experimental call depending on notify_mode."""
        targets = ", ".join(self._numbers) if self._numbers else "NO_NUMBERS"
        msg_kind = str(kind) if kind else classify_notification_text(message)
        ch_key = str(channel) if channel else "0"

        if self._observe_only and msg_kind not in OBSERVE_ONLY_ALLOWED_KINDS:
            return False

        if msg_kind in ("RECOVERED", "MAX_AMPS_OK"):
            self.reset_call_episode(ch_key)

        is_call_ok = (
            bool(call_eligible)
            if call_eligible is not None
            else (msg_kind in _CALL_ELIGIBLE_KINDS)
        )

        emitted = False
        if self._notify_mode in ("sms", "both"):
            self._sent_count += 1
            print("[SIMULATED SMS -> {}] ({} chars) {}".format(targets, len(message), message))
            emitted = True

        if self._notify_mode in ("call", "both") and is_call_ok:
            ep_key = (ch_key, msg_kind)
            ep_count = self._call_episode_counts.get(ep_key, 0)
            now = self._clock.now_ms() if self._clock is not None else None
            cd_key = (msg_kind, ch_key)
            last_ms = self._last_call_ms.get(cd_key)
            cooldown_active = (
                now is not None
                and last_ms is not None
                and self._call_cooldown_ms > 0
                and self._clock.diff_ms(now, last_ms) < self._call_cooldown_ms
            )
            if ep_count < self._call_max_repeats and not cooldown_active:
                self._call_episode_counts[ep_key] = ep_count + 1
                if now is not None:
                    self._last_call_ms[cd_key] = now
                self._call_count += 1
                print(
                    "[SIMULATED CALL (EXPERIMENTAL, UNVERIFIED) -> {} ring {}s] kind={}".format(
                        targets, self._ring_seconds, msg_kind or "CRITICAL"
                    )
                )
                emitted = True

        return emitted

    def send_alert(self, message: str) -> bool:
        """Print the simulated outgoing notification(s) to Serial."""
        return self.send_alert_with_meta(message)

    def tick(self) -> None:
        """No background work needed for Serial output."""
        return None

    def is_busy(self) -> bool:
        """Serial prints immediately and never stays busy."""
        return False

    def signal_strength(self) -> str:
        """Mock notifier has no cellular modem signal."""
        return "N/A"
