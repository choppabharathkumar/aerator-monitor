"""
Central configuration for Aerator Monitor (ESP32 MicroPython).

Supports up to 4 aerator channels (A1-A4) on ADC1 pins GPIO34, GPIO35, GPIO32,
and GPIO33. Unused channels can be disabled in CHANNELS.
Phone numbers and tokens live in secrets.py (git-ignored).
"""

# ---------------------------------------------------------------------------
# Hardware Pin Assignments (ESP32 DevKit V1 - 30 pin)
# ---------------------------------------------------------------------------
CURRENT_SENSOR_PIN = 34     # Legacy single-channel default (Channel 1 = GPIO34)
BUTTON_PIN = 27             # Shared push button to GND (internal pull-up) -> Arm / Disarm all
LEARN_BUTTON_PIN = 25       # Shared LEARN button to GND (hold 3 s to learn baselines)
LED_PIN = 2                 # Shared onboard blue status LED

# SIMCom A7670C 4G Modem (UART2)
MODEM_UART_ID = 2
MODEM_RX_PIN = 16           # ESP32 RX2 <- connect to Modem TX
MODEM_TX_PIN = 17           # ESP32 TX2 -> connect to Modem RX
MODEM_PWRKEY_PIN = 4        # Optional PWRKEY control; set to -1 if your board auto-boots
MODEM_BAUD = 115200

# ---------------------------------------------------------------------------
# Current Sensor & Calibration Constants (SCT-013 family)
# ---------------------------------------------------------------------------
USE_SIM_SENSOR = True       # True = Wokwi pots (0-10 A); False = real CT clamps (Phase 3)
SIM_MAX_AMPS = 10.0         # Full-scale amps represented by 3.3 V on each Wokwi potentiometer

# Replace these with your chosen SCT-013 model values and tune CAL_FACTOR per channel
CT_RATIO = 2000.0           # Turns ratio (e.g., SCT-013-000 100A:50mA = 2000.0)
BURDEN_OHMS = 33.0          # Burden resistor value in ohms (1.0 if using voltage-output model + scale)
CAL_FACTOR = 1.0            # Default calibration multiplier
MAINS_FREQ_HZ = 50          # India grid frequency (50 Hz -> 20 ms per cycle)
ADC_CYCLES = 5              # Sample 5 whole AC cycles (100 ms window) per channel

# ---------------------------------------------------------------------------
# Sampling & Smoothing
# ---------------------------------------------------------------------------
SAMPLE_INTERVAL_MS = 1000   # Sweep enabled channels once per second (~100 ms per channel)
MEDIAN_WINDOW = 5           # Median of last 5 readings rejects single-reading electrical spikes

# ---------------------------------------------------------------------------
# Default Aerator Detection Thresholds (2-3 A MOTOR STARTER DEFAULTS)
# IMPORTANT: On a real motor, measure loaded and unloaded (belt-off) amps with
# a clamp meter first, then set RUN_OFF_AMPS safely ABOVE unloaded motor current.
# Channels in CHANNELS inherit these globals unless overridden per channel.
# ---------------------------------------------------------------------------
POND_NAME = "Pond1"
NORMAL_AMPS_HINT = "2-3A"   # Default hint shown in SMS alerts
RUN_ON_AMPS = 1.5           # Default run-on threshold (must hold for RUN_ON_CONSECUTIVE readings)
RUN_OFF_AMPS = 1.0          # Default stop threshold (must be < RUN_ON_AMPS for hysteresis)
RUN_ON_CONSECUTIVE = 3      # Consecutive readings > RUN_ON_AMPS required to enter RUNNING

# ---------------------------------------------------------------------------
# Multi-Channel Definitions (Default: Channel 1 Main-Wire Adaptive Level Mode)
# Channel 1 ("id": "1", optional "name": "MAIN", GPIO34) monitors the main feeder wire
# in "level" mode (0-40A pot in Wokwi).
# Channels 2-4 ("id": "2".."4", GPIO35, 32, 33) stay optional and disabled by default
# (hidden from the status line and summarized at boot). For example, a second clamp
# on the ground motor wire could use Channel 2 in a later version.
# ---------------------------------------------------------------------------
GROUP_WINDOW_SECONDS = 5    # Batch alerts/recoveries/reminders within 5s into one SMS

CHANNELS = [
    {
        "id": "1",
        "name": "MAIN",
        "label": "",
        "pin": 34,
        "enabled": True,
        "mode": "level",
        "sim_max_amps": 40.0,
        "units": 1,
        "degraded_fraction": 0.5,
        "expected_unit_amps": None,
        "cal_factor": CAL_FACTOR,
        "alert_if_off_at_boot": True,
    },
    {
        "id": "2",
        "label": "",
        "pin": 35,
        "enabled": False,
        "mode": "threshold",
        "units": 1,
        "degraded_fraction": 0.5,
        "expected_unit_amps": None,
        "cal_factor": CAL_FACTOR,
        "alert_if_off_at_boot": True,
    },
    {
        "id": "3",
        "label": "",
        "pin": 32,
        "enabled": False,
        "mode": "threshold",
        "units": 1,
        "degraded_fraction": 0.5,
        "expected_unit_amps": None,
        "cal_factor": CAL_FACTOR,
        "alert_if_off_at_boot": True,
    },
    {
        "id": "4",
        "label": "",
        "pin": 33,
        "enabled": False,
        "mode": "threshold",
        "units": 1,
        "degraded_fraction": 0.5,
        "expected_unit_amps": None,
        "cal_factor": CAL_FACTOR,
        "alert_if_off_at_boot": True,
    },
]

# ---------------------------------------------------------------------------
# Adaptive Level Mode & Shared-Wire Learned Baseline Settings
# ---------------------------------------------------------------------------
ALERT_DROP_AMPS = 2.0           # ~60% of smallest single aerator current (set once)
LARGE_DROP_AMPS = 8.0           # Drop >= 8.0 A adds ground-motor/re-learn hint
MIN_RUN_AMPS = 1.0              # Floor for total-loss / no-baseline monitoring
LEVEL_RECOVER_FRACTION = 0.6    # Recover when I >= B - 0.6 * ALERT_DROP_AMPS
LEVEL_HIGH_FRACTION = 1.3       # Mild notice (>1.3x..<=1.6x B for 60 s, once/hr)
HIGH_WARN_FRACTION = 1.6        # Level-mode high-current warning if I > 1.6 * B
HIGH_WARN_SECONDS = 10          # Hold 10 s above 1.6 * B before WARNING SMS
HIGH_WARN_RECOVER_FRACTION = 1.3
HIGH_WARN_RECOVER_SECONDS = 30
HIGH_WARN_REPEAT_MINUTES = 10
HIGH_WARN_MAX_REPEATS = 3
MAX_AMPS = 0.0                  # Level-mode absolute ceiling (0.0 = disabled; set from breaker/cable rating)
MAX_AMPS_SECONDS = 5            # Hold 5 s above MAX_AMPS before DANGER SMS
MAX_AMPS_RECOVER_FRACTION = 0.95 # Hysteresis: must stay < 0.95 * MAX_AMPS for 30 s
MAX_AMPS_RECOVER_SECONDS = 30
MAX_AMPS_REPEAT_MINUTES = 10
MAX_AMPS_MAX_REPEATS = 6
MAX_AMPS_RECOVER_COOLDOWN_MINUTES = 10
LEVEL_DAILY_ALIVE_ENABLED = True # Daily min/max/avg summary ON by default in level mode

LEARN_HOLD_SECONDS = 3      # Hold LEARN button (GPIO25) for 3 s to begin learning
LEARN_SECONDS = 20          # Measure every enabled channel for 20 s
LEARN_STABILITY_PCT = 10.0  # Reject if (max - min) / median * 100 > 10%
MIN_LEARN_AMPS = 0.5        # Reject if median amps < 0.5 A
LEARN_SANITY_PCT = 40.0     # Warn if learned unit amps differs >40% from expected_unit_amps
RELEARN_DIFF_PCT = 25.0     # Threshold-mode confirmation if new baseline differs >25%
RELEARN_CONFIRM_SECONDS = 30
BASELINE_FILE = "baselines.json"

OVERLOAD_FRACTION = 1.5         # Shared-wire warning if current > 1.5 * learned baseline
OVERLOAD_RECOVER_FRACTION = 1.3 # Recovery note when current returns < 1.3 * baseline
OVERLOAD_SECONDS = 60           # Must stay above threshold continuously for 60 s
OVERLOAD_REPEAT_MINUTES = 60    # At most 1 overload/high-current SMS per wire per hour
OVERLOAD_MAX_REPEATS = 3        # Maximum hourly repeats after initial warning

# ---------------------------------------------------------------------------
# Alert & State Machine Timers
# Note: MicroPython ticks_diff() is valid for intervals < ~6 days. All timers
# below are seconds/minutes/1-day, far below that limit.
# ---------------------------------------------------------------------------
ARM_ON_FIRST_RUN = True     # Wait until first confirmed run after boot before alerting
BOOT_GRACE_MINUTES = 10     # If still off after 10 min since boot (when alert_if_off_at_boot=True), alert
ALERT_DELAY_SECONDS = 30    # Must stay stopped for 30 s before entering STOPPED_ALERTED
REMIND_EVERY_MINUTES = 10   # Resend reminder every 10 min while still stopped
MAX_REMINDERS = 6           # Stop sending reminders after 6 reminders
RECOVERY_SECONDS = 10       # Must run continuously for 10 s before sending RECOVERED SMS

DAILY_ALIVE_ENABLED = False # Optional daily heartbeat SMS (default OFF)
DAILY_ALIVE_MINUTES = 1440  # 24 hours (1440 min)

# ---------------------------------------------------------------------------
# Notifier & Feature Flags (Safe Wokwi defaults)
# ---------------------------------------------------------------------------
USE_MODEM = False           # False = print SMS to Serial/REPL; True = send via A7670C
OBSERVE_ONLY = False        # True = send only daily summary & boot/learn SMS (no alerts/calls)
CALIBRATION_MODE = False    # True = print raw ADC RMS and Irms every 1 s
MODEM_TEST_MODE = False     # True = send one test SMS on boot
ENABLE_CALL = False         # Experimental: place a short ring call after alert (needs VoLTE)
CALL_RING_SECONDS = 15      # Hang up after 15 s if ENABLE_CALL is True
USE_TELEGRAM = False        # Optional Wi-Fi hotspot Telegram alert fallback

# ---------------------------------------------------------------------------
# Watchdog & Cooperative Loop Timing
# ---------------------------------------------------------------------------
ENABLE_WDT = True           # Enable ESP32 hardware watchdog timer
WDT_TIMEOUT_MS = 15000      # 15 seconds (fed between channels and every loop iteration)
UI_POLL_MS = 20             # Poll button & refresh LED every 20 ms
BUTTON_DEBOUNCE_MS = 50     # Switch debounce time in ms
