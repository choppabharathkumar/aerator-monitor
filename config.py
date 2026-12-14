"""
Central configuration for Aerator Monitor (ESP32 MicroPython).

All GPIO pin numbers, current thresholds, timers, and feature flags live here
so you never have to hunt through code to tune your pond setup.
Phone numbers and tokens live in secrets.py (git-ignored).
"""

# ---------------------------------------------------------------------------
# Hardware Pin Assignments (ESP32 DevKit V1 - 30 pin)
# ---------------------------------------------------------------------------
CURRENT_SENSOR_PIN = 34     # ADC1_CH6 (input-only). NEVER use ADC2 pins (Wi-Fi/ADC conflict).
BUTTON_PIN = 27             # Push button to GND (internal pull-up enabled) -> Arm / Disarm
LED_PIN = 2                 # Onboard blue status LED

# SIMCom A7670C 4G Modem (UART2)
MODEM_UART_ID = 2
MODEM_RX_PIN = 16           # ESP32 RX2 <- connect to Modem TX
MODEM_TX_PIN = 17           # ESP32 TX2 -> connect to Modem RX
MODEM_PWRKEY_PIN = 4        # Optional PWRKEY control; set to -1 if your board auto-boots
MODEM_BAUD = 115200

# ---------------------------------------------------------------------------
# Current Sensor & Calibration Constants (SCT-013 family)
# ---------------------------------------------------------------------------
USE_SIM_SENSOR = True       # True = Wokwi pot on GPIO34 (0-10 A); False = real CT clamp (Phase 3)
SIM_MAX_AMPS = 10.0         # Full-scale amps represented by 3.3 V on the Wokwi potentiometer

# Replace these with your chosen SCT-013 model values and tune CAL_FACTOR with a clamp meter
CT_RATIO = 2000.0           # Turns ratio (e.g., SCT-013-000 100A:50mA = 2000.0)
BURDEN_OHMS = 33.0          # Burden resistor value in ohms (1.0 if using voltage-output model + scale)
CAL_FACTOR = 1.0            # Fine-tuning multiplier after comparing with a handheld clamp meter
MAINS_FREQ_HZ = 50          # India grid frequency (50 Hz -> 20 ms per cycle)
ADC_CYCLES = 5              # Sample 5 whole AC cycles (100 ms window) per measurement

# ---------------------------------------------------------------------------
# Sampling & Smoothing
# ---------------------------------------------------------------------------
SAMPLE_INTERVAL_MS = 1000   # Read Irms once per second
MEDIAN_WINDOW = 5           # Median of last 5 readings rejects single-reading electrical spikes

# ---------------------------------------------------------------------------
# Aerator Detection Thresholds (STARTER SIMULATION PLACEHOLDERS)
# IMPORTANT: On a real motor, measure loaded and unloaded (belt-off) amps first,
# then set RUN_OFF_AMPS safely ABOVE the unloaded motor current.
# ---------------------------------------------------------------------------
POND_NAME = "Pond1"
NORMAL_AMPS_HINT = "5-6A"   # Shown in SMS alerts, e.g. "(normal 5-6A)"
RUN_ON_AMPS = 3.0           # Must exceed this for RUN_ON_CONSECUTIVE readings to count as RUNNING
RUN_OFF_AMPS = 2.0          # Below this counts as STOPPED (must be < RUN_ON_AMPS for hysteresis)
RUN_ON_CONSECUTIVE = 3      # Consecutive readings > RUN_ON_AMPS required to enter RUNNING

# ---------------------------------------------------------------------------
# Alert & State Machine Timers
# Note: MicroPython ticks_diff() is valid for intervals < ~6 days. All timers
# below are seconds/minutes/1-day, far below that limit.
# ---------------------------------------------------------------------------
ARM_ON_FIRST_RUN = True     # Wait until first confirmed run after boot before alerting
BOOT_GRACE_MINUTES = 10     # If still off after 10 min since boot, send "OFF since boot" alert
ALERT_DELAY_SECONDS = 30    # Must stay stopped for 30 s before sending STOPPED SMS
REMIND_EVERY_MINUTES = 10   # Resend reminder every 10 min while still stopped
MAX_REMINDERS = 6           # Stop sending reminders after 6 reminders
RECOVERY_SECONDS = 10       # Must run continuously for 10 s before sending RECOVERED SMS

DAILY_ALIVE_ENABLED = False # Optional daily heartbeat SMS (default OFF)
DAILY_ALIVE_MINUTES = 1440  # 24 hours (1440 min)

# ---------------------------------------------------------------------------
# Notifier & Feature Flags (Phase 3 hardware features default OFF in Phase 1)
# ---------------------------------------------------------------------------
USE_MODEM = False           # False = print SMS to Serial/REPL; True = send via A7670C (Phase 3)
CALIBRATION_MODE = False    # True = print raw ADC RMS and Irms every 1 s (Phase 3)
MODEM_TEST_MODE = False     # True = send one test SMS on boot (Phase 3)
ENABLE_CALL = False         # Experimental: place a short ring call after alert (needs VoLTE)
CALL_RING_SECONDS = 15      # Hang up after 15 s if ENABLE_CALL is True
USE_TELEGRAM = False        # Optional Phase 3 Wi-Fi hotspot Telegram alert fallback

# ---------------------------------------------------------------------------
# Watchdog & Cooperative Loop Timing
# ---------------------------------------------------------------------------
ENABLE_WDT = True           # Enable ESP32 hardware watchdog timer
WDT_TIMEOUT_MS = 15000      # 15 seconds (fed every loop iteration; must exceed worst single step)
UI_POLL_MS = 20             # Poll button & refresh LED every 20 ms
BUTTON_DEBOUNCE_MS = 50     # Switch debounce time in ms
