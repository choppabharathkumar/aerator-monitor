"""
Plain-Python configuration container for AeratorStateMachine.

Kept separate from `config.py` so unit tests can pass custom thresholds
and timers without touching global module state.
"""


def format_reset_reason(machine_mod) -> str:
    """Map MicroPython `machine.reset_cause()` integer to a short ASCII label."""
    if machine_mod is None or not hasattr(machine_mod, "reset_cause"):
        return "UNKNOWN"
    try:
        cause = machine_mod.reset_cause()
    except Exception:
        return "UNKNOWN"

    mapping = (
        ("WDT_RESET", "WDT"),
        ("PWRON_RESET", "PWRON"),
        ("HARD_RESET", "HARD"),
        ("DEEPSLEEP_RESET", "DEEPSLEEP"),
        ("SOFT_RESET", "SOFT"),
    )
    for attr, label in mapping:
        if hasattr(machine_mod, attr) and cause == getattr(machine_mod, attr):
            return label
    return str(cause)


class MonitorConfig:
    """Holds all thresholds, timers, and labels needed by one AeratorStateMachine."""

    def __init__(
        self,
        pond_name: str = "Pond1",
        normal_amps_hint: str = "2-3A",
        run_on_amps: float = 1.5,
        run_off_amps: float = 1.0,
        run_on_consecutive: int = 3,
        median_window: int = 5,
        arm_on_first_run: bool = True,
        boot_grace_minutes: int = 10,
        boot_grace_level_seconds: int = 60,
        alert_delay_seconds: int = 30,
        remind_every_minutes: int = 10,
        max_reminders: int = 6,
        recovery_seconds: int = 10,
        daily_alive_enabled: bool = False,
        daily_alive_minutes: int = 1440,
        aerator_name: str = "",
        aerator_label: str = "",
        serial_name: str = "",
        alert_if_off_at_boot: bool = True,
        units: int = 1,
        degraded_fraction: float = 0.5,
        expected_unit_amps=None,
        baseline_amps=None,
        confirmed_baseline_amps=None,
        overload_fraction: float = 1.5,
        overload_recover_fraction: float = 1.3,
        overload_seconds: int = 60,
        overload_repeat_minutes: int = 60,
        overload_max_repeats: int = 3,
        threshold_source: str = "global",
        mode: str = "threshold",
        alert_drop_amps: float = 2.0,
        large_drop_amps: float = 8.0,
        min_run_amps: float = 1.0,
        level_recover_fraction: float = 0.6,
        level_high_fraction: float = 1.3,
        high_warn_fraction: float = 1.6,
        high_warn_seconds: int = 10,
        high_warn_recover_fraction: float = 1.3,
        high_warn_recover_seconds: int = 30,
        high_warn_repeat_minutes: int = 10,
        high_warn_max_repeats: int = 3,
        max_amps: float = 0.0,
        max_amps_seconds: int = 5,
        max_amps_recover_fraction: float = 0.95,
        max_amps_recover_seconds: int = 30,
        max_amps_repeat_minutes: int = 10,
        max_amps_max_repeats: int = 6,
        max_amps_recover_cooldown_minutes: int = 10,
        observe_only: bool = False,
    ) -> None:
        self.pond_name = pond_name
        self.normal_amps_hint = normal_amps_hint
        self.run_on_amps = run_on_amps
        self.run_off_amps = run_off_amps
        self.run_on_consecutive = run_on_consecutive
        self.median_window = median_window
        self.arm_on_first_run = arm_on_first_run
        self.boot_grace_minutes = boot_grace_minutes
        self.boot_grace_level_seconds = int(boot_grace_level_seconds)
        self.alert_delay_seconds = alert_delay_seconds
        self.remind_every_minutes = remind_every_minutes
        self.max_reminders = max_reminders
        self.recovery_seconds = recovery_seconds
        self.daily_alive_enabled = daily_alive_enabled
        self.daily_alive_minutes = daily_alive_minutes
        self.aerator_name = aerator_name
        self.aerator_label = aerator_label
        self.serial_name = str(serial_name) if serial_name else ""
        self.alert_if_off_at_boot = alert_if_off_at_boot
        self.units = int(units)
        self.degraded_fraction = float(degraded_fraction)
        self.expected_unit_amps = expected_unit_amps
        self.baseline_amps = baseline_amps
        self.confirmed_baseline_amps = confirmed_baseline_amps
        self.overload_fraction = float(overload_fraction)
        self.overload_recover_fraction = float(overload_recover_fraction)
        self.overload_seconds = int(overload_seconds)
        self.overload_repeat_minutes = int(overload_repeat_minutes)
        self.overload_max_repeats = int(overload_max_repeats)
        self.threshold_source = threshold_source
        self.mode = str(mode)
        self.alert_drop_amps = float(alert_drop_amps)
        self.large_drop_amps = float(large_drop_amps)
        self.min_run_amps = float(min_run_amps)
        self.level_recover_fraction = float(level_recover_fraction)
        self.level_high_fraction = float(level_high_fraction)
        self.high_warn_fraction = float(high_warn_fraction)
        self.high_warn_seconds = int(high_warn_seconds)
        self.high_warn_recover_fraction = float(high_warn_recover_fraction)
        self.high_warn_recover_seconds = int(high_warn_recover_seconds)
        self.high_warn_repeat_minutes = int(high_warn_repeat_minutes)
        self.high_warn_max_repeats = int(high_warn_max_repeats)
        self.max_amps = float(max_amps)
        self.max_amps_seconds = int(max_amps_seconds)
        self.max_amps_recover_fraction = float(max_amps_recover_fraction)
        self.max_amps_recover_seconds = int(max_amps_recover_seconds)
        self.max_amps_repeat_minutes = int(max_amps_repeat_minutes)
        self.max_amps_max_repeats = int(max_amps_max_repeats)
        self.max_amps_recover_cooldown_minutes = int(max_amps_recover_cooldown_minutes)
        self.observe_only = bool(observe_only)

    @classmethod
    def from_module(cls, cfg, channel_cfg=None) -> "MonitorConfig":
        """Build a MonitorConfig from a loaded `config` module and optional channel dict."""
        return build_monitor_config(cfg, channel_cfg=channel_cfg)


def build_monitor_config(cfg, channel_cfg=None) -> MonitorConfig:
    """
    Build a MonitorConfig from a `config` module object (plus optional channel dict).

    Per-channel `run_on_amps`, `run_off_amps`, and `normal_amps_hint` inherit global
    `cfg` values unless explicitly overridden (non-None) in `channel_cfg`.
    """
    ch = channel_cfg or {}

    has_on = ("run_on_amps" in ch) and (ch["run_on_amps"] is not None)
    has_off = ("run_off_amps" in ch) and (ch["run_off_amps"] is not None)
    has_hint = ("normal_amps_hint" in ch) and (ch["normal_amps_hint"] is not None)

    run_on = ch["run_on_amps"] if has_on else cfg.RUN_ON_AMPS
    run_off = ch["run_off_amps"] if has_off else cfg.RUN_OFF_AMPS
    hint = ch["normal_amps_hint"] if has_hint else cfg.NORMAL_AMPS_HINT
    source = "overridden" if (has_on or has_off or has_hint) else "global"

    mode = ch.get("mode", "threshold")
    ch_id = ch.get("id") or ch.get("name") or ""
    if "id" in ch:
        serial_name = ch.get("name") or ""
    else:
        raw_name = ch.get("name") or ""
        serial_name = "" if (not raw_name or str(raw_name).isdigit()) else str(raw_name)

    if "daily_alive_enabled" in ch and ch["daily_alive_enabled"] is not None:
        daily_enabled = bool(ch["daily_alive_enabled"])
    elif mode == "level":
        daily_enabled = bool(getattr(cfg, "LEVEL_DAILY_ALIVE_ENABLED", True))
    else:
        daily_enabled = bool(cfg.DAILY_ALIVE_ENABLED)

    return MonitorConfig(
        pond_name=cfg.POND_NAME,
        normal_amps_hint=hint,
        run_on_amps=run_on,
        run_off_amps=run_off,
        run_on_consecutive=cfg.RUN_ON_CONSECUTIVE,
        median_window=cfg.MEDIAN_WINDOW,
        arm_on_first_run=cfg.ARM_ON_FIRST_RUN,
        boot_grace_minutes=cfg.BOOT_GRACE_MINUTES,
        boot_grace_level_seconds=getattr(cfg, "BOOT_GRACE_LEVEL_SECONDS", 60),
        alert_delay_seconds=cfg.ALERT_DELAY_SECONDS,
        remind_every_minutes=cfg.REMIND_EVERY_MINUTES,
        max_reminders=cfg.MAX_REMINDERS,
        recovery_seconds=cfg.RECOVERY_SECONDS,
        daily_alive_enabled=daily_enabled,
        daily_alive_minutes=cfg.DAILY_ALIVE_MINUTES,
        aerator_name=ch_id,
        aerator_label=ch.get("label", ""),
        serial_name=serial_name,
        alert_if_off_at_boot=ch.get("alert_if_off_at_boot", True),
        units=ch.get("units", 1),
        degraded_fraction=ch.get("degraded_fraction", 0.5),
        expected_unit_amps=ch.get("expected_unit_amps", None),
        baseline_amps=None,
        confirmed_baseline_amps=None,
        overload_fraction=getattr(cfg, "OVERLOAD_FRACTION", 1.5),
        overload_recover_fraction=getattr(cfg, "OVERLOAD_RECOVER_FRACTION", 1.3),
        overload_seconds=getattr(cfg, "OVERLOAD_SECONDS", 60),
        overload_repeat_minutes=getattr(cfg, "OVERLOAD_REPEAT_MINUTES", 60),
        overload_max_repeats=getattr(cfg, "OVERLOAD_MAX_REPEATS", 3),
        threshold_source=source,
        mode=mode,
        alert_drop_amps=ch.get("alert_drop_amps", getattr(cfg, "ALERT_DROP_AMPS", 2.0)),
        large_drop_amps=ch.get("large_drop_amps", getattr(cfg, "LARGE_DROP_AMPS", 8.0)),
        min_run_amps=ch.get("min_run_amps", getattr(cfg, "MIN_RUN_AMPS", 1.0)),
        level_recover_fraction=getattr(cfg, "LEVEL_RECOVER_FRACTION", 0.6),
        level_high_fraction=getattr(cfg, "LEVEL_HIGH_FRACTION", 1.3),
        high_warn_fraction=getattr(cfg, "HIGH_WARN_FRACTION", 1.6),
        high_warn_seconds=getattr(cfg, "HIGH_WARN_SECONDS", 10),
        high_warn_recover_fraction=getattr(cfg, "HIGH_WARN_RECOVER_FRACTION", 1.3),
        high_warn_recover_seconds=getattr(cfg, "HIGH_WARN_RECOVER_SECONDS", 30),
        high_warn_repeat_minutes=getattr(cfg, "HIGH_WARN_REPEAT_MINUTES", 10),
        high_warn_max_repeats=getattr(cfg, "HIGH_WARN_MAX_REPEATS", 3),
        max_amps=ch.get("max_amps", getattr(cfg, "MAX_AMPS", 0.0)),
        max_amps_seconds=getattr(cfg, "MAX_AMPS_SECONDS", 5),
        max_amps_recover_fraction=getattr(cfg, "MAX_AMPS_RECOVER_FRACTION", 0.95),
        max_amps_recover_seconds=getattr(cfg, "MAX_AMPS_RECOVER_SECONDS", 30),
        max_amps_repeat_minutes=getattr(cfg, "MAX_AMPS_REPEAT_MINUTES", 10),
        max_amps_max_repeats=getattr(cfg, "MAX_AMPS_MAX_REPEATS", 6),
        max_amps_recover_cooldown_minutes=getattr(cfg, "MAX_AMPS_RECOVER_COOLDOWN_MINUTES", 10),
        observe_only=bool(getattr(cfg, "OBSERVE_ONLY", False)),
    )


VALID_NOTIFY_MODES = ("sms", "call", "both")
VALID_SIM_SCENARIOS = (
    "pot",
    "normal",
    "one_stops",
    "several_stop",
    "ground_motor",
    "startup_surge",
    "high_current",
    "total_power_fail",
    "recovery",
    "sensor_fail",
    "network_fail",
)


def resolve_notify_mode(cfg) -> str:
    """Resolve effective NOTIFY_MODE ('sms', 'call', or 'both'), honoring legacy ENABLE_CALL."""
    mode = str(getattr(cfg, "NOTIFY_MODE", "sms") or "sms").strip().lower()
    if bool(getattr(cfg, "ENABLE_CALL", False)) and mode == "sms":
        mode = "both"
    return mode


def validate_level_thresholds(cfg, channel_cfg=None) -> str:
    """
    Validate level-mode thresholds, notification mode, and simulation flags at boot.

    Raises `ValueError` on unsafe/contradictory combinations; otherwise returns a
    concise one-line active threshold summary string.
    """
    ch = channel_cfg or {}
    notify_mode = resolve_notify_mode(cfg)
    if notify_mode not in VALID_NOTIFY_MODES:
        raise ValueError(
            "Invalid NOTIFY_MODE '{}'; expected 'sms', 'call', or 'both'".format(notify_mode)
        )

    sim_scenario = str(getattr(cfg, "SIM_SCENARIO", "pot") or "pot").strip().lower()
    if sim_scenario not in VALID_SIM_SCENARIOS:
        raise ValueError(
            "Invalid SIM_SCENARIO '{}'; expected one of {}".format(
                sim_scenario, ", ".join(VALID_SIM_SCENARIOS)
            )
        )

    alert_drop = float(ch.get("alert_drop_amps", getattr(cfg, "ALERT_DROP_AMPS", 2.0)))
    large_drop = float(ch.get("large_drop_amps", getattr(cfg, "LARGE_DROP_AMPS", 8.0)))
    min_run = float(ch.get("min_run_amps", getattr(cfg, "MIN_RUN_AMPS", 1.0)))
    run_on = float(ch.get("run_on_amps", getattr(cfg, "RUN_ON_AMPS", 1.5)))
    run_off = float(ch.get("run_off_amps", getattr(cfg, "RUN_OFF_AMPS", 1.0)))
    mild_frac = float(getattr(cfg, "LEVEL_HIGH_FRACTION", 1.3))
    high_warn_frac = float(getattr(cfg, "HIGH_WARN_FRACTION", 1.6))
    max_amps = float(ch.get("max_amps", getattr(cfg, "MAX_AMPS", 0.0)))
    ring_s = int(getattr(cfg, "RING_SECONDS", getattr(cfg, "CALL_RING_SECONDS", 15)))
    call_repeats = int(getattr(cfg, "CALL_MAX_REPEATS", 2))

    if alert_drop <= 0.0:
        raise ValueError("ALERT_DROP_AMPS must be > 0.0 (got {})".format(alert_drop))
    if large_drop < alert_drop:
        raise ValueError(
            "LARGE_DROP_AMPS ({}) must be >= ALERT_DROP_AMPS ({})".format(large_drop, alert_drop)
        )
    if min_run <= 0.0:
        raise ValueError("MIN_RUN_AMPS must be > 0.0 (got {})".format(min_run))
    if run_off >= run_on:
        raise ValueError("RUN_OFF_AMPS ({}) must be < RUN_ON_AMPS ({})".format(run_off, run_on))
    if mild_frac <= 1.0:
        raise ValueError("LEVEL_HIGH_FRACTION must be > 1.0 (got {})".format(mild_frac))
    if high_warn_frac <= mild_frac:
        raise ValueError(
            "HIGH_WARN_FRACTION ({}) must be > LEVEL_HIGH_FRACTION ({})".format(
                high_warn_frac, mild_frac
            )
        )
    if max_amps < 0.0:
        raise ValueError("MAX_AMPS must be >= 0.0 (got {})".format(max_amps))
    if max_amps > 0.0:
        if max_amps <= min_run:
            raise ValueError(
                "MAX_AMPS ({}) must be > MIN_RUN_AMPS ({}) when enabled".format(max_amps, min_run)
            )
        if alert_drop >= max_amps:
            raise ValueError(
                "ALERT_DROP_AMPS ({}) must be < MAX_AMPS ({}) when enabled".format(alert_drop, max_amps)
            )
    if ring_s <= 0:
        raise ValueError("RING_SECONDS must be > 0 (got {})".format(ring_s))
    if call_repeats < 1:
        raise ValueError("CALL_MAX_REPEATS must be >= 1 (got {})".format(call_repeats))

    disp = ch.get("name") or ("MAIN" if ch.get("mode", "level") == "level" else "A{}".format(ch.get("id", "1")))
    max_label = "{:.1f}A (enabled)".format(max_amps) if max_amps > 0.0 else "0.0A (disabled)"
    return (
        "[Thresholds] {}: drop={:.1f}A, large_drop={:.1f}A, min_run={:.1f}A, "
        "mild={:.1f}x, high_warn={:.1f}x, max_amps={}, notify={}".format(
            disp,
            alert_drop,
            large_drop,
            min_run,
            mild_frac,
            high_warn_frac,
            max_label,
            notify_mode,
        )
    )
