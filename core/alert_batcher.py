"""
Pure-Python alert batcher for grouping multi-channel alerts within a time window.

Rules:
- Events arriving within `group_window_seconds` of the first buffered event are batched.
- Same-kind multiple events combine into one summary SMS (e.g., "ALERT: Aerators 1,2,3,4 STOPPED. Pond1").
- Single-event kinds keep their detailed per-aerator message (including label if set).
- Mixed events in one window (e.g., STOPPED + RECOVERED): combined into ONE SMS if the
  joined ASCII text fits within 160 characters; otherwise sent as separate SMS messages.
  Never truncates silently.
"""

from core.interfaces import IClock, INotifier


def _is_plain_ascii(text: str) -> bool:
    for ch in text:
        if ord(ch) >= 128:
            return False
    return True


def _sort_channel_names(items):
    def key_fn(item):
        name = item[0]
        return (0, int(name)) if name.isdigit() else (1, name)
    return sorted(items, key=key_fn)


class AlertBatcher:
    """Groups simultaneous or near-simultaneous channel alerts into concise SMS."""

    MAX_SMS_CHARS = 160
    _KIND_ORDER = (
        "MAX_AMPS",
        "STOPPED",
        "BOOT_OFF",
        "REMINDER",
        "HIGH_WARN",
        "PARTIAL_RECOVERY",
        "MAX_AMPS_OK",
        "HIGH_WARN_OK",
        "RECOVERED",
        "HIGH_CURRENT",
        "OVERLOAD",
        "OVERLOAD_OK",
        "SENSOR_FAULT",
        "ALIVE",
    )

    def __init__(
        self,
        clock: IClock,
        notifier: INotifier,
        pond_name: str = "Pond1",
        group_window_seconds: int = 5,
    ) -> None:
        self._clock = clock
        self._notifier = notifier
        self._pond_name = pond_name
        self._group_window_ms = int(group_window_seconds) * 1000
        self._batches = {}
        self._batch_start_ms = None

    def has_pending(self) -> bool:
        """Return True if any alerts are currently waiting in the batch window."""
        return len(self._batches) > 0

    def clear(self) -> None:
        """Discard any unsent buffered alerts (e.g. when disarmed)."""
        self._batches = {}
        self._batch_start_ms = None

    def enqueue(
        self,
        kind: str,
        channel_name: str,
        channel_label: str,
        single_message: str,
    ) -> None:
        """Add an alert event to the active batch window."""
        if self._batch_start_ms is None:
            self._batch_start_ms = self._clock.now_ms()

        bucket = self._batches.get(kind)
        if bucket is None:
            bucket = {}
            self._batches[kind] = bucket
        bucket[channel_name] = (channel_name, channel_label, single_message)

        if self._group_window_ms <= 0:
            self._flush_now()

    def _format_group_message(self, kind: str, items) -> str:
        ordered = _sort_channel_names(items)
        if len(ordered) == 1:
            return ordered[0][2]

        names_csv = ",".join(item[0] for item in ordered)
        if kind == "STOPPED":
            return "ALERT: Aerators {} STOPPED. {}".format(names_csv, self._pond_name)
        if kind == "BOOT_OFF":
            return "ALERT: Aerators {} OFF since boot. {}".format(names_csv, self._pond_name)
        if kind == "REMINDER":
            return "REMINDER: Aerators {} still STOPPED. {}".format(names_csv, self._pond_name)
        if kind == "PARTIAL_RECOVERY":
            return "OK: Aerators {} partial recovery. {}".format(names_csv, self._pond_name)
        if kind == "RECOVERED":
            return "OK: Aerators {} RUNNING again. {}".format(names_csv, self._pond_name)
        if kind == "MAX_AMPS":
            return "DANGER: Wires {} above ceiling. {}".format(names_csv, self._pond_name)
        if kind == "MAX_AMPS_OK":
            return "OK: Wires {} below ceiling. {}".format(names_csv, self._pond_name)
        if kind == "HIGH_WARN":
            return "WARNING: Wires {} current high. {}".format(names_csv, self._pond_name)
        if kind == "HIGH_WARN_OK":
            return "OK: Wires {} high current cleared. {}".format(names_csv, self._pond_name)
        if kind == "HIGH_CURRENT":
            return "Wires {} current higher than learned. {}".format(names_csv, self._pond_name)
        if kind == "OVERLOAD":
            return "WARNING: Wires {} overloaded. {}".format(names_csv, self._pond_name)
        if kind == "OVERLOAD_OK":
            return "OK: Wires {} current normal again. {}".format(names_csv, self._pond_name)
        if kind == "SENSOR_FAULT":
            return "ALERT: Sensor problem on Aerators {}. {}".format(names_csv, self._pond_name)
        return "ALIVE: Aerators {} OK. {}".format(names_csv, self._pond_name)

    def _flush_kinds(self, items_dict) -> int:
        if not items_dict:
            return 0

        per_kind_msgs = []
        for kind in self._KIND_ORDER:
            bucket = items_dict.get(kind)
            if bucket:
                per_kind_msgs.append(self._format_group_message(kind, list(bucket.values())))

        for kind, bucket in items_dict.items():
            if kind not in self._KIND_ORDER and bucket:
                per_kind_msgs.append(self._format_group_message(kind, list(bucket.values())))

        if not per_kind_msgs:
            return 0

        if len(per_kind_msgs) == 1:
            self._notifier.send_alert(per_kind_msgs[0])
            return 1

        # Mixed events rule: combine into one SMS ONLY if <= 160 ASCII chars; never truncate silently
        combined = " | ".join(per_kind_msgs)
        if len(combined) <= self.MAX_SMS_CHARS and _is_plain_ascii(combined):
            self._notifier.send_alert(combined)
            return 1

        sent = 0
        for msg in per_kind_msgs:
            self._notifier.send_alert(msg)
            sent += 1
        return sent

    def _flush_now(self) -> int:
        if not self._batches:
            self._batch_start_ms = None
            return 0

        batches = self._batches
        self.clear()
        return self._flush_kinds(batches)

    def flush_now(self, kinds=None) -> int:
        """Immediately flush all pending alerts, or only matching `kinds`."""
        if not self._batches:
            return 0
        if kinds is None:
            return self._flush_now()

        extracted = {}
        for k in kinds:
            bucket = self._batches.pop(k, None)
            if bucket:
                extracted[k] = bucket
        if not self._batches:
            self._batch_start_ms = None
        return self._flush_kinds(extracted)

    def flush_due(self) -> int:
        """Flush buffered alerts if `group_window_seconds` has elapsed."""
        if not self._batches or self._batch_start_ms is None:
            return 0
        now = self._clock.now_ms()
        if self._clock.diff_ms(now, self._batch_start_ms) >= self._group_window_ms:
            return self._flush_now()
        return 0
