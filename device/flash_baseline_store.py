"""
Persistent flash JSON storage for learned baselines on ESP32 MicroPython.

Uses atomic write (write to .tmp file, flush/close, rename) and optionally
writes a .bak copy of the previous baseline before overwriting.
"""

import json
import os

from core.interfaces import IBaselineStore


class FlashBaselineStore(IBaselineStore):
    """Stores and reloads learned baselines safely on ESP32 internal flash."""

    def __init__(self, filepath: str = "baselines.json") -> None:
        self._path = filepath
        self._tmp_path = filepath + ".tmp"
        self._bak_path = filepath + ".bak"

    def load(self):
        """Load JSON dict from flash; returns None on missing or corrupt files."""
        try:
            with open(self._path, "r") as f:
                return json.load(f)
        except OSError:
            return None
        except Exception as exc:
            print("[WARN] Corrupt baseline file '{}': {} (falling back to config).".format(self._path, exc))
            return None

    def _copy_to_backup(self) -> None:
        try:
            with open(self._path, "r") as src:
                content = src.read()
            with open(self._bak_path, "w") as bak:
                bak.write(content)
                if hasattr(bak, "flush"):
                    bak.flush()
        except OSError:
            pass

    def save(self, data: dict, create_backup: bool = False) -> bool:
        """Atomically save JSON dict via `.tmp` + rename (with optional `.bak`)."""
        if create_backup:
            self._copy_to_backup()

        try:
            with open(self._tmp_path, "w") as f:
                json.dump(data, f)
                if hasattr(f, "flush"):
                    f.flush()
            try:
                os.rename(self._tmp_path, self._path)
            except OSError:
                # Some FAT ports require removing destination before rename
                try:
                    os.remove(self._path)
                except OSError:
                    pass
                os.rename(self._tmp_path, self._path)
            return True
        except Exception as exc:
            print("[WARN] Failed to save baselines to '{}': {}".format(self._path, exc))
            return False
