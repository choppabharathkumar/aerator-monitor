"""
Plain-Python configuration container for AeratorStateMachine.

Kept separate from `config.py` so unit tests can pass custom thresholds
and timers without touching global module state.
"""


class MonitorConfig:
    """Holds all thresholds, timers, and labels needed by the core state machine."""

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

    @classmethod
    def from_module(cls, cfg) -> "MonitorConfig":
        """Build a MonitorConfig from a loaded `config` module."""
        return build_monitor_config(cfg)


def build_monitor_config(cfg) -> MonitorConfig:
    """
    Build a MonitorConfig from a `config` module object.

    Shared by both `main.py` and `tests/` so config mapping stays identical.
    """
    return MonitorConfig(
        pond_name=cfg.POND_NAME,
        normal_amps_hint=cfg.NORMAL_AMPS_HINT,
        run_on_amps=cfg.RUN_ON_AMPS,
        run_off_amps=cfg.RUN_OFF_AMPS,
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
    )
