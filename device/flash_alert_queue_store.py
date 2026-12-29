"""
Persistent flash storage for pending critical alerts & experimental calls.

Reuses atomic write + schema-validated backup recovery from `flash_baseline_store`.
"""

from core.baseline_store import build_alert_queue_payload, is_valid_alert_queue_payload
from core.interfaces import IAlertQueueStore
from device.flash_baseline_store import load_json_with_backup, save_json_atomic


class FlashAlertQueueStore(IAlertQueueStore):
    """Stores and restores critical notification queue items on ESP32 internal flash."""

    def __init__(self, filepath: str = "alert_queue.json") -> None:
        self._path = filepath
        self._tmp_path = filepath + ".tmp"
        self._bak_path = filepath + ".bak"

    def load(self):
        """Load and validate queued alerts; falls back to `.bak` on corrupt/partial writes."""
        return load_json_with_backup(
            self._path,
            self._bak_path,
            validator=is_valid_alert_queue_payload,
            label="alert queue file",
        )

    def save(self, items_or_payload, create_backup: bool = True) -> bool:
        """Atomically write persistent critical alert queue to flash."""
        if isinstance(items_or_payload, list):
            payload = build_alert_queue_payload(items_or_payload)
        else:
            payload = items_or_payload
        return save_json_atomic(
            self._path,
            self._tmp_path,
            self._bak_path,
            payload,
            create_backup=create_backup,
        )
