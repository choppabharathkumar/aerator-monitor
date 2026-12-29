# Design — Aerator Monitor (MicroPython)

## 1. Architecture Overview

> **Read-Only Monitoring:** This system only measures motor current non-invasively via CT clamps and sends alerts/warnings. It has no relays, contactors, or control outputs and never switches or controls any motor.

The firmware is split cleanly into two layers:
- **`core/` (Pure Python, Hardware-Independent):** Contains `IClock`, `ICurrentSensor`, `INotifier`, `IBaselineStore`, `MonitorConfig` (`build_monitor_config`), `MedianFilter`, `rms_math`, `secrets_validator`, `baseline_store`, `LearnManager`, `AeratorStateMachine`, `AlertBatcher`, and `MultiChannelMonitor`. Zero `machine`, `uos`, `utime`, `abc`, or `typing` imports—runs identically on ESP32 MicroPython and PC `pytest`.
- **`device/` (ESP32 Hardware Layer):** Implements `EspClock`, `SimCurrentSensor`, `AdcCurrentSensor` (5x50Hz-cycle ADC1 RMS + `@micropython.native` auto-fallback + shared 12 KB sample buffer), `FlashBaselineStore` (atomic `.tmp` + rename + `.bak`), `SerialNotifier`, `ModemNotifier` (non-blocking A7670C UART2 AT queue + reset), `TelegramNotifier`, `ButtonHandler` (short press + `poll_hold`), and `StatusLed`.
- **Root (`/`):** `boot.py`, `main.py`, `config.py`, `secrets_example.py` (plus git-ignored `secrets.py` & `baselines.json`), matching the exact ESP32 flash root layout.

## 2. Pinout Table (ESP32 DevKit V1 — 30-pin)

| Signal | ESP32 Pin | Direction / Type | Notes |
|--------|-----------|------------------|-------|
| A1 CT Clamp / Potentiometer | `GPIO34` | Analog Input (`ADC1_CH6`) | Input-only ADC1 pin; `ATTN_11DB` (0–3.3 V). Never use ADC2. |
| A2 CT Clamp / Potentiometer | `GPIO35` | Analog Input (`ADC1_CH7`) | Input-only ADC1 pin. |
| A3 CT Clamp / Potentiometer | `GPIO32` | Analog Input (`ADC1_CH4`) | ADC1 pin. |
| A4 CT Clamp / Potentiometer | `GPIO33` | Analog Input (`ADC1_CH5`) | ADC1 pin. |
| Arm / Disarm Button (Shared) | `GPIO27` | Digital Input (`PULL_UP`) | Active-low momentary switch to GND; toggles all channels. |
| LEARN Button (Shared) | `GPIO25` | Digital Input (`PULL_UP`) | Hold 3 s to learn shared-wire baselines (short press confirms >25% diff). |
| Status LED (Shared) | `GPIO2` | Digital Output | Onboard LED (highest-priority state across channels + LEARNING). |
| A7670C Modem RX2 | `GPIO16` | UART2 RX | Connect to Modem `TX`. |
| A7670C Modem TX2 | `GPIO17` | UART2 TX | Connect to Modem `RX`. |
| A7670C `PWRKEY` | `GPIO4` | Digital Output (Optional) | Set `MODEM_PWRKEY_PIN = -1` in `config.py` if board auto-boots. |

### 2.1 Multi-Channel Alert Grouping, Mixed Events & Intentionally-Off Aerators
- **Grouping Window (`GROUP_WINDOW_SECONDS = 5`):** Simultaneous or near-simultaneous alerts/recoveries/reminders within 5 s combine into one SMS (`"ALERT: Aerators 1,2,3,4 STOPPED. Pond1"`). Worst-case alert latency is ~33 s (1 s cadence + 3 s median-of-5 + 30 s `ALERT_DELAY_SECONDS`) + 5 s `GROUP_WINDOW_SECONDS` = **~38 s** (<= 40 s).
- **Mixed Events Rule:** If distinct event kinds (e.g. `STOPPED` + `RECOVERED`) arrive in one 5 s window, `AlertBatcher` combines them into **one** SMS if `len(combined) <= 160` ASCII chars; otherwise it sends **separate** SMS messages (never truncating silently).
- **Intentionally Off at Boot (`alert_if_off_at_boot = False`):** Standby channels remain quietly in `BOOT` past `BOOT_GRACE_MINUTES` (no `"OFF since boot"` alert) and arm automatically to `RUNNING` once started.
- **Sensor Fault Isolation:** Read errors or invalid samples on one channel emit **one** `"ALERT: Sensor problem on Aerator N. Pond1"` SMS without affecting other channels.
- **Fast Start & `BOOT` Diagnostic:** On the first valid sample in `BOOT`, `MedianFilter.seed()` fills the window so an already-running motor transitions to `RUNNING` in 3 readings (`~3 s`). If a channel stays in `BOOT` `> 30 s` while `I > 0.3 A`, it prints once/min `"Channel N: BOOT, current X.XA is below start level Y.YA"` and displays `BOOT<Y.YA` in Serial status.
- **Baseline-Derived Thresholds & Overload Warning:** With a learned baseline $B$, `RUN_ON = 0.50 * unit`, `RUN_OFF = 0.35 * unit` (with fixed `RUN_OFF_AMPS` extra check only for `units == 1`). If `I > 1.5 * B` continuously for `60 s` (when armed & not learning), emits `"WARNING: Wire N current X.XA, normal Y.YA (overload?)"` (<= 1/hour, capped at `OVERLOAD_MAX_REPEATS`), and a recovery note when `I < 1.3 * B`.

## 3. Timekeeping & `ticks_diff()` Validity Limit

On 32-bit ESP32 MicroPython, `time.ticks_ms()` is a 30-bit unsigned counter wrapping at $2^{30}$ ms ($\approx 12.42$ days). `time.ticks_diff(new_ms, old_ms)` returns a signed value in $[-2^{29}, +2^{29}-1]$ ms ($\approx \pm 6.21$ days).
- **Rule:** `ticks_diff()` is **only valid for intervals shorter than ~6 days**.
- Every timer in this project (`20 ms` UI poll, `1000 ms` sample interval, `10 s` recovery, `30 s` alert delay, `10 min` boot grace, `10 min` reminder, `24 h` optional daily alive) is **far below 6 days** (max 1 day = 24 hours).

## 4. State Diagram (Text)

```text
                    +------------------------------------------+
                    |                 DISARMED                 |
                    |  (All timers & counters cleared;         |
                    |   no alerts sent; LED slow blink 1 Hz)   |
                    +-----+------------------------------+-----+
                          ^                              |
        Button press      |                              | Button press (re-arm)
     (from ANY armed      |                              | -> resets boot timer &
          state)          |                              |    filters/counters
                          |                              v
+-------------------------+------------------------------+-------------------------+
|                                      BOOT                                        |
|  (Wait for 1st confirmed run if ARM_ON_FIRST_RUN=True;                           |
|   if still not running after BOOT_GRACE_MINUTES -> send "OFF since boot" alert)  |
+-------------------+---------------------------------------------+----------------+
                    |                                             |
   3 consecutive    |                                             | Boot grace
   > RUN_ON_AMPS    |                                             | expired (still off)
                    v                                             v
            +-------+--------+      < RUN_OFF_AMPS      +---------+--------+
            |    RUNNING     +------------------------->|   STOP_PENDING   |
            | (LED heartbeat)|                          | (Wait ALERT_DELAY|
            +-------+--------+                          |  30s; silent if  |
                    ^        <--------------------------+  >= RUN_OFF_AMPS |
                    |           recovers before 30s     +---------+--------+
                    |                                             |
   Continuous run   |                                             | >= 30s stopped
   >= RECOVERY_SECS |                                             | -> send STOPPED SMS
      (10s) ->      |                                             v
   send OK SMS      |                                   +---------+--------+
            +-------+----------+   > RUN_ON_AMPS (x3)   | STOPPED_ALERTED  |
            | RECOVERY_PENDING |<-----------------------+ (Resend reminder |
            | (Reset to        |                        |  every 10 min,   |
            |  STOPPED_ALERTED |----------------------->|  max 6 times)    |
            |  if < RUN_OFF)   |   < RUN_OFF_AMPS       +------------------+
            +------------------+
```

## 5. Full State Transition Table

*Note on hysteresis:* `filtered_amps` is the median of the last `MEDIAN_WINDOW` (5) readings.
- **Run condition:** `filtered_amps > RUN_ON_AMPS` for `RUN_ON_CONSECUTIVE` (3) consecutive 1 s samples.
- **Stop condition:** `filtered_amps < RUN_OFF_AMPS` (where `RUN_OFF_AMPS < RUN_ON_AMPS`).
- **Deadband / Threshold edge:** Values `RUN_OFF_AMPS <= filtered_amps <= RUN_ON_AMPS` (including exact equality with either threshold) hold the current run/stop status and reset `consecutive_run_count` if `<= RUN_ON_AMPS`.

| Current State | Event / Condition | Next State | Action & Timer / Counter Effects |
|---------------|-------------------|------------|----------------------------------|
| *(Power On)* | Startup complete | `BOOT` | `boot_since_ms = now`; clear `stop_since_ms`, `recovery_since_ms`, `last_reminder_ms`, `reminder_count = 0`, `consecutive_run_count = 0`. Emit `"Aerator Monitor online. Signal: X. Armed."`. |
| `BOOT` | `filtered_amps > RUN_ON_AMPS` for 3 consecutive samples | `RUNNING` | `consecutive_run_count = 0` (or latched); clear `boot_since_ms`. Normal monitoring active. |
| `BOOT` | `ARM_ON_FIRST_RUN == False` and `filtered_amps < RUN_OFF_AMPS` | `STOP_PENDING` | `stop_since_ms = now`; `consecutive_run_count = 0`. |
| `BOOT` | `ARM_ON_FIRST_RUN == True` and `diff_ms(now, boot_since_ms) >= BOOT_GRACE_MINUTES * 60_000` (and still not running) | `STOPPED_ALERTED` | `outage_since_ms = boot_since_ms`; `last_reminder_ms = now`; `reminder_count = 0`; send `"OFF since boot"` alert SMS. |
| `BOOT` | Button short press | `DISARMED` | **Clear all timers & counters** (`stop_since_ms = None`, `recovery_since_ms = None`, `last_reminder_ms = None`, `outage_since_ms = None`, `reminder_count = 0`, `consecutive_run_count = 0`). |
| `RUNNING` | `filtered_amps < RUN_OFF_AMPS` | `STOP_PENDING` | `stop_since_ms = now`; `consecutive_run_count = 0`. |
| `RUNNING` | `DAILY_ALIVE_ENABLED` and `24h` elapsed | `RUNNING` | Reset `last_alive_ms = now`; send daily alive SMS. |
| `RUNNING` | Button short press | `DISARMED` | Clear all timers & counters (see `DISARMED` entry action above). |
| `STOP_PENDING` | `filtered_amps > RUN_ON_AMPS` for 3 consecutive samples (before `ALERT_DELAY_SECONDS`) | `RUNNING` | Cancel silently: clear `stop_since_ms = None`; no SMS sent. |
| `STOP_PENDING` | `filtered_amps < RUN_OFF_AMPS` and `diff_ms(now, stop_since_ms) >= ALERT_DELAY_SECONDS * 1000` | `STOPPED_ALERTED` | `outage_since_ms = stop_since_ms`; `last_reminder_ms = now`; `reminder_count = 0`; send STOPPED alert SMS (`NORMAL_AMPS_HINT`). |
| `STOP_PENDING` | Button short press | `DISARMED` | Clear all timers & counters; cancel pending stop without alerting. |
| `STOPPED_ALERTED` | `diff_ms(now, last_reminder_ms) >= REMIND_EVERY_MINUTES * 60_000` and `reminder_count < MAX_REMINDERS` | `STOPPED_ALERTED` | `last_reminder_ms = now`; `reminder_count += 1`; send reminder SMS. |
| `STOPPED_ALERTED` | `filtered_amps > RUN_ON_AMPS` for 3 consecutive samples | `RECOVERY_PENDING` | `recovery_since_ms = now`. |
| `STOPPED_ALERTED` | Button short press | `DISARMED` | Clear all timers & counters (including `reminder_count = 0` and `outage_since_ms = None`). |
| `RECOVERY_PENDING` | `filtered_amps < RUN_OFF_AMPS` | `STOPPED_ALERTED` | Clear `recovery_since_ms = None`; `consecutive_run_count = 0` (must restart 10 s recovery window). |
| `RECOVERY_PENDING` | `diff_ms(now, recovery_since_ms) >= RECOVERY_SECONDS * 1000` (while not stopped) | `RUNNING` | Send RECOVERED `"OK"` SMS (reporting outage duration from `outage_since_ms`); clear `stop_since_ms`, `recovery_since_ms`, `last_reminder_ms`, `outage_since_ms`, `reminder_count = 0`. |
| `RECOVERY_PENDING` | Button short press | `DISARMED` | Clear all timers & counters; no recovery SMS sent. |
| `DISARMED` | Any current reading (`0 A` or `10 A`) or timer tick | `DISARMED` | Do nothing: all timers/counters stay cleared; **zero alerts** sent. |
| `DISARMED` | Button short press (**re-arm**, including when current is already low) | `BOOT` | Reset `boot_since_ms = now`, clear filter history (`MedianFilter.reset()`), ensure all stop/recovery/reminder counters & timers are `0`/`None`. If current is already low and `ARM_ON_FIRST_RUN == True`, stays in `BOOT` (no instant false alert) until first run or `BOOT_GRACE_MINUTES` expires. |

### Why `DISARMED` Clears Timers & Counters and Re-Arms into `BOOT`
Clearing all timers and counters on `DISARMED` guarantees no stale outage timestamps, partial 30 s timers, or reminder counts carry over after maintenance. Re-arming into `BOOT` ensures that if the technician re-arms the box *before* switching the aerator back on (current already low), the device does not fire an immediate nuisance alert—yet if they forget to switch the aerator on, the `BOOT_GRACE_MINUTES` (10 min) timer catches it safely.

---

## 6. Adaptive Level Mode (`mode="level"`) & Ratchet Guard

When a channel uses `"mode": "level"` (default on Channel 1 `GPIO34`, `sim_max_amps=40.0`, `alert_drop_amps=2.0`, `large_drop_amps=8.0`, `min_run_amps=1.0`), no `units` count is required:

1. **Hysteresis:** With a learned baseline `B`:
   - `is_degraded` when `filtered_amps < B - ALERT_DROP_AMPS` (held `30 s` -> `STOPPED_ALERTED`).
   - `is_recovered` when `filtered_amps >= B - 0.6 * ALERT_DROP_AMPS` (3 consecutive readings + `10 s` -> `RUNNING`).
   - `is_total` when `filtered_amps < 0.2 * B` or `filtered_amps < MIN_RUN_AMPS`. If a partial drop escalates to `is_total` for `30 s`, an immediate total-loss alert is emitted.
   - Without a learned baseline, `is_degraded = filtered_amps < MIN_RUN_AMPS` (total loss only).
2. **Ratchet Guard on LEARN:**
   - Raising baseline (or `(confirmed_baseline - new_baseline) <= ALERT_DROP_AMPS`) commits immediately and advances `confirmed_baseline` upward.
   - Any single or cumulative lowering where `(confirmed_baseline - new_baseline) > ALERT_DROP_AMPS` does **not** overwrite the active baseline; instead it enters `CONFIRM_PENDING` (`30 s`) and requires a second `LEARN` press to accept and update `confirmed_baseline` (saving a `.bak` copy first).
3. **High-Current Warning (`> 1.6 * B`) vs Mild Notice (`> 1.3 * B`):**
   - When `filtered_amps > HIGH_WARN_FRACTION * B` (`1.6 * B`) for `HIGH_WARN_SECONDS` (`10 s`), emits `"WARNING: Current high X.XA vs normal B.BA. Ground motor on? Press LEARN so aerators stay watched, else check overload. <Pond>"`, repeats every `10 min` (max `3` repeats), and clears when `< 1.3 * B` for `30 s` (`"OK: High current cleared ..."`). This supersedes the mild `1.3x..1.6x` (`60 s`, once/hr) `"Current higher than learned"` notice for the same event.
4. **Absolute Ceiling (`MAX_AMPS`):** When `MAX_AMPS > 0.0` in `"level"` mode (with or without baseline, whenever not `DISARMED`), `filtered_amps > MAX_AMPS` for `5 s` emits `"DANGER: Current X.XA above limit Y.YA. Check for overload or short circuit. <Pond>"` (repeats every `10 min`, max `6`), recovering once `< 0.95 * MAX_AMPS` for `30 s` (max `1` recovery SMS per `10 min`). When `MAX_AMPS == 0.0` in `"level"` mode, prints one boot Serial warning and appends `", MAX_AMPS: not set"` to daily alive SMS.
5. **Pre-Learn Confirmed-Alert Flush:** Starting `LEARN` flushes any queued `STOPPED`/`REMINDER` batch immediately if a `"level"` channel is already in `STOPPED_ALERTED` (never flushes unconfirmed `STOP_PENDING`).
6. **Daily Summary & `OBSERVE_ONLY`:** Daily min/max/avg is tracked with 4 scalar variables (no sample arrays). When `OBSERVE_ONLY = True`, all alerts/warnings/ceiling notifications and voice calls are suppressed while `ALIVE`, boot/learn SMS, and hourly Serial min/max logs continue normally.

---

## 7. Reliability Hardening Controls

- **Priority Modem Queue & Exponential Backoff (`device/modem_notifier.py`):** Coalesces pending SMS by `(kind, channel, number)`, protects priority `STOPPED`/`DANGER`/total-loss messages (`P3`) from eviction by `REMINDER` (`P2`) or info (`P1`), retries critical items with `(5 s, 15 s, 60 s, 5 min, 10 min)` backoff while offline, drops info items after `3` retries, caps `_rx_buf` at `1024` chars, and sends ONE consolidated recovery SMS (`offline duration`, `level`, `state`) upon reconnection.
- **Persistent Store Guard (`core/learn_manager.py`):** Checks `save()` return value; on failure retains in-memory baseline, emits `"Baseline NOT saved to flash"` once, shows `|UNSAVED`, and retries every `60 s`.
- **Sensor Fault Debounce & Clipping (`core/rms_math.py`, `device/adc_current_sensor.py`, `core/multi_channel.py`):** Debounces `3` consecutive faults (`>= 2%` samples within `2%` of `0 V`/`3.3 V` -> `"saturated"`, or samples `<` dynamic minimum >= `20/cycle`), limits fault SMS to `1/hr/channel`, and requires `5` valid reads for `OK: Sensor recovered`.
- **Boot Telemetry & Restart Grace (`config.py`, `main.py`, `core/state_machine.py`):** `BOOT_SMS = True` includes `Reset: <reason>`; `"level"` mode with stored baseline uses `BOOT_GRACE_LEVEL_SECONDS = 60` on reboot. `TelegramNotifier` (`USE_TELEGRAM`) is marked **EXPERIMENTAL** (untested on hardware).
