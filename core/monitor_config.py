"""
Plain-Python configuration container for AeratorStateMachine.

Kept separate from `config.py` so unit tests can pass custom thresholds
and timers without touching global module state.
"""


class MonitorConfig:
    """Holds all thresholds, timers, and labels needed by one AeratorStateMachine."""

    def __init__(
        self,
        pond_name: str = "Pond1",
        normal_amps_hint: str = "5-6A",
        run_on_amps: float = 3.0,
        run_off_amps: float = 2.0,
        run_on_consecutive: int = 3,
        median_window: int = 5,
        arm_on_first_run: bool = True,
        boot_grace_minutes: int = 10,
        alert_delay_seconds: int = 30,
        remind_every_minutes: int = 10,
        max_reminders: int = 6,
        recovery_seconds: int = 10,
        daily_alive_enabled: bool = False,
        daily_alive_minutes: int = 1440,
        aerator_name: str = "",
        aerator_label: str = "",
        alert_if_off_at_boot: bool = True,
        units: int = 1,
        degraded_fraction: float = 0.5,
        expected_unit_amps=None,
        baseline_amps=None,
    ) -> None:
        self.pond_name = pond_name
        self.normal_amps_hint = normal_amps_hint
        self.run_on_amps = run_on_amps
        self.run_off_amps = run_off_amps
        self.run_on_consecutive = run_on_consecutive
        self.median_window = median_window
        self.arm_on_first_run = arm_on_first_run
        self.boot_grace_minutes = boot_grace_minutes
        self.alert_delay_seconds = alert_delay_seconds
        self.remind_every_minutes = remind_every_minutes
        self.max_reminders = max_reminders
        self.recovery_seconds = recovery_seconds
        self.daily_alive_enabled = daily_alive_enabled
        self.daily_alive_minutes = daily_alive_minutes
        self.aerator_name = aerator_name
        self.aerator_label = aerator_label
        self.alert_if_off_at_boot = alert_if_off_at_boot
        self.units = int(units)
        self.degraded_fraction = float(degraded_fraction)
        self.expected_unit_amps = expected_unit_amps
        self.baseline_amps = baseline_amps

    @classmethod
    def from_module(cls, cfg, channel_cfg=None) -> "MonitorConfig":
        """Build a MonitorConfig from a loaded `config` module and optional channel dict."""
        return build_monitor_config(cfg, channel_cfg=channel_cfg)


def build_monitor_config(cfg, channel_cfg=None) -> MonitorConfig:
    """
    Build a MonitorConfig from a `config` module object (plus optional channel dict).

    Shared by both `main.py` and `tests/` so config mapping stays identical.
    """
    ch = channel_cfg or {}
    return MonitorConfig(
        pond_name=cfg.POND_NAME,
        normal_amps_hint=ch.get("normal_amps_hint", cfg.NORMAL_AMPS_HINT),
        run_on_amps=ch.get("run_on_amps", cfg.RUN_ON_AMPS),
        run_off_amps=ch.get("run_off_amps", cfg.RUN_OFF_AMPS),
        run_on_consecutive=cfg.RUN_ON_CONSECUTIVE,
        median_window=cfg.MEDIAN_WINDOW,
        arm_on_first_run=cfg.ARM_ON_FIRST_RUN,
        boot_grace_minutes=cfg.BOOT_GRACE_MINUTES,
        alert_delay_seconds=cfg.ALERT_DELAY_SECONDS,
        remind_every_minutes=cfg.REMIND_EVERY_MINUTES,
        max_reminders=cfg.MAX_REMINDERS,
        recovery_seconds=cfg.RECOVERY_SECONDS,
        daily_alive_enabled=cfg.DAILY_ALIVE_ENABLED,
        daily_alive_minutes=cfg.DAILY_ALIVE_MINUTES,
        aerator_name=ch.get("name", ""),
        aerator_label=ch.get("label", ""),
        alert_if_off_at_boot=ch.get("alert_if_off_at_boot", True),
        units=ch.get("units", 1),
        degraded_fraction=ch.get("degraded_fraction", 0.5),
        expected_unit_amps=ch.get("expected_unit_amps", None),
        baseline_amps=None,
    )
