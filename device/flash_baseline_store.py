"""
Persistent flash JSON storage helpers and `FlashBaselineStore` for ESP32 MicroPython.

Provides shared atomic write (write `.tmp`, flush/close, rename) and
schema-validated `.bak` fallback shared by baselines and alert-queue persistence.
"""

import json
import os

from core.baseline_store import is_valid_baseline_payload
from core.interfaces import IBaselineStore


def _load_validated_json_file(path: str, validator=None):
    with open(path, "r") as f:
        loaded = json.load(f)
    if not isinstance(loaded, dict):
        raise ValueError("expected JSON object, got {}".format(type(loaded).__name__))
    if validator is not None and (not validator(loaded)):
        raise ValueError("schema validation rejected '{}'".format(path))
    return loaded


def load_json_with_backup(
    path: str,
    bak_path: str,
    validator=None,
    label: str = "file",
    status_out: dict = None,
):
    """
    Load a JSON dict from `path`, falling back to `bak_path` if missing, corrupt,
    or rejected by `validator`. Returns `None` if neither file is usable.
    """
    primary_corrupt = None
    try:
        data = _load_validated_json_file(path, validator=validator)
        if status_out is not None:
            status_out["error"] = None
        return data
    except OSError as exc:
        print("[WARN] {} '{}' unreadable ({}); checking backup.".format(label, path, exc))
    except Exception as exc:
        primary_corrupt = str(exc)
        print("[WARN] Corrupt/invalid {} '{}': {} (trying backup).".format(label, path, exc))

    try:
        restored = _load_validated_json_file(bak_path, validator=validator)
        print("[WARN] Restored {} from backup '{}'.".format(label, bak_path))
        if status_out is not None:
            status_out["error"] = None
        return restored
    except OSError:
        if status_out is not None:
            status_out["error"] = primary_corrupt
        return None
    except Exception as exc:
        print("[WARN] Corrupt/invalid backup {} '{}': {}.".format(label, bak_path, exc))
        if status_out is not None:
            status_out["error"] = str(exc)
        return None


def _copy_file_atomic(src_path: str, dst_path: str) -> None:
    tmp_dst = dst_path + ".tmp"
    try:
        with open(src_path, "r") as src:
            content = src.read()
        with open(tmp_dst, "w") as dst:
            dst.write(content)
            if hasattr(dst, "flush"):
                dst.flush()
        try:
            os.remove(dst_path)
        except OSError:
            pass
        os.rename(tmp_dst, dst_path)
    except OSError:
        pass


def save_json_atomic(path: str, tmp_path: str, bak_path: str, data: dict, create_backup: bool = False) -> bool:
    """Atomically write JSON `data` to `path` via `tmp_path` + rename (with optional `.bak`)."""
    if create_backup:
        _copy_file_atomic(path, bak_path)

    try:
        with open(tmp_path, "w") as f:
            json.dump(data, f)
            if hasattr(f, "flush"):
                f.flush()
        try:
            os.rename(tmp_path, path)
        except OSError:
            # Some FAT ports require removing destination before rename
            try:
                os.remove(path)
            except OSError:
                pass
            os.rename(tmp_path, path)
        return True
    except Exception as exc:
        print("[WARN] Failed to save JSON to '{}': {}".format(path, exc))
        return False


class FlashBaselineStore(IBaselineStore):
    """Stores and reloads validated learned baselines safely on ESP32 internal flash."""

    def __init__(self, filepath: str = "baselines.json") -> None:
        self._path = filepath
        self._tmp_path = filepath + ".tmp"
        self._bak_path = filepath + ".bak"
        self._last_load_status = {"error": None}

    def last_load_error(self):
        """Return error string if primary & backup both failed validation/corruption."""
        return self._last_load_status.get("error")

    def load(self, validator=None):
        """
        Load and validate JSON baseline dict; fall back to `.bak` on missing,
        corrupt JSON, interrupted writes, or invalid schema/units.
        """
        self._last_load_status["error"] = None
        eff_validator = validator if validator is not None else is_valid_baseline_payload
        return load_json_with_backup(
            self._path,
            self._bak_path,
            validator=eff_validator,
            label="baseline file",
            status_out=self._last_load_status,
        )

    def save(self, data: dict, create_backup: bool = False) -> bool:
        """Atomically save baseline JSON via `.tmp` + rename (with optional `.bak`)."""
        return save_json_atomic(
            self._path,
            self._tmp_path,
            self._bak_path,
            data,
            create_backup=create_backup,
        )
