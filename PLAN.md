# Aerator Monitor — Project Plan (MicroPython)

## 1. Plain-English Overview

**Aerator Monitor** is an ESP32-based controller running **MicroPython** that watches the electric motor powering an aquaculture pond's paddle-wheel aerator. A clip-on current transformer (SCT-013) measures motor current safely without cutting any mains wires. If the aerator stops for any reason—switched off, breaker tripped, motor burnt out, or belt/gearbox broken so the motor spins unloaded—the device sends an SMS over a Jio 4G SIM (SIMCom A7670C) to two phone numbers, sends periodic reminders while still down, and sends an "OK" SMS when normal load returns.

We will build and test this in three phases:
- **Phase 1 (Foundation & Simulation):** Set up the MicroPython project layout (root `boot.py`, `main.py`, `config.py`, `secrets_example.py`, `.gitignore`, plus `core/` and `device/` folders), pure-Python interfaces (`IClock`, `ICurrentSensor`, `INotifier`), simulated drivers (`SimCurrentSensor` mapped 0–10 A on GPIO34, `SerialNotifier`), cooperative non-blocking `main.py` printing `Irms`, Wokwi simulation files (`diagram.json`, `wokwi.toml`), `/docs` SDLC baselines, and beginner run/upload instructions.
- **Phase 2 (Core Logic & Unit Tests):** Implement `MedianFilter` and `AeratorStateMachine` in `core/` (zero ESP32/MicroPython-only imports so `pytest` runs natively on Windows), write the full `pytest` suite in `tests/` using `FakeClock` and `FakeNotifier` (including 30-bit tick wraparound and ~35 s worst-case delay), run all tests, and wire the state machine into `main.py` for Wokwi verification.
- **Phase 3 (Real Hardware Drivers & Docs):** Implement `AdcCurrentSensor` (5 whole 50 Hz cycles on GPIO34, DC removal, RMS math, `CALIBRATION_MODE`, MicroPython `ADC.read_uv()` version check, real samples/sec measurement, and automatic switch to a faster method such as `@micropython.native` if below ~20 samples per 50 Hz cycle), `ModemNotifier` (non-blocking AT command state machine for A7670C on UART2, 3 retries, modem reset on hang, experimental `ENABLE_CALL=False`), optional Wi-Fi `TelegramNotifier`, complete `README.md` (wiring, calibration, 3-phase "clamp ONE phase only" safety note, troubleshooting), and a Day 4–5 breadboard checklist.

---

## 2. Planned Folder Structure

```text
Aerator Monitor/                   (recommended local folder name: aerator-monitor, no spaces)
├── PLAN.md                        # Approved project plan
├── README.md                      # Beginner guide: Wokwi, pytest, Thonny/mpremote, wiring & safety
├── .gitignore                     # Ignores secrets.py, __pycache__/, .pytest_cache/, .venv/
├── pyproject.toml                 # pytest configuration (testpaths = ["tests"])
├── wokwi.toml                     # Wokwi config for MicroPython simulation
├── diagram.json                   # Wokwi circuit: ESP32, pot on GPIO34, button GPIO27, LED GPIO2
│
├── boot.py                        # Root ESP32 MicroPython boot script
├── main.py                        # Root ESP32 cooperative non-blocking loop + machine.WDT
├── config.py                      # All pins, thresholds, NORMAL_AMPS_HINT, timers & feature flags
├── secrets_example.py             # Committed template for phone numbers (and optional Telegram/Wi-Fi)
├── secrets.py                     # Local only (git-ignored) — real phone numbers
│
├── core/                          # Pure Python (NO machine/uos/utime imports) -> runs in pytest & ESP32
│   ├── __init__.py
│   ├── interfaces.py              # Base classes: IClock, ICurrentSensor, INotifier (no abc dependency)
│   ├── median_filter.py           # Fixed-window median-of-5 smoother (no extra allocations)
│   ├── monitor_config.py          # Config container populated from config.py
│   └── state_machine.py           # AeratorStateMachine (states, hysteresis, boot grace, reminders, SMS text)
│
├── device/                        # ESP32 MicroPython hardware drivers
│   ├── __init__.py
│   ├── esp_clock.py               # IClock using time.ticks_ms() and time.ticks_diff()
│   ├── sim_current_sensor.py      # ICurrentSensor reading Wokwi potentiometer on GPIO34 (0-10 A)
│   ├── adc_current_sensor.py      # (Phase 3) 5x50Hz-cycle ADC1 GPIO34 RMS + DC offset removal
│   ├── serial_notifier.py         # INotifier printing SMS messages to Serial/REPL
│   ├── modem_notifier.py          # (Phase 3) Non-blocking A7670C UART2 AT-command SMS queue + reset
│   ├── telegram_notifier.py       # (Phase 3 optional) Wi-Fi hotspot Telegram Bot API notifier
│   ├── button_handler.py          # Debounced short-press button on GPIO27 (arm/disarm)
│   └── status_led.py              # Non-blocking LED blink patterns on GPIO2
│
├── tests/                         # Native PC unit tests run via pytest
│   ├── fakes.py                   # FakeClock (supports 30-bit wraparound) + FakeNotifier + FakeSensor
│   └── test_state_machine.py      # All required state machine & edge-case tests
│
└── docs/
    ├── requirements.md            # User stories and acceptance criteria
    ├── design.md                  # Architecture, pinout, text state diagram & full transition table
    ├── test-plan.md               # Test cases and recorded results per phase
    └── CHANGELOG.md               # Progress log updated at the end of each phase
```

> **Flash Layout Match:** Because `boot.py`, `main.py`, `config.py`, `secrets.py`, `core/`, and `device/` sit directly at the project root, the exact same folder layout is copied onto the ESP32 root `/` via `mpremote` or Thonny.

---

## 3. Class Diagram (Text)

```text
                        +----------------------------------------+
                        |          AeratorStateMachine           |
                        |----------------------------------------|
                        | - clock: IClock                        |
                        | - sensor: ICurrentSensor               |
                        | - notifier: INotifier                  |
                        | - cfg: MonitorConfig                   |
                        | - state: str (BOOT, DISARMED, ...)     |
                        | - filter: MedianFilter(5)              |
                        |----------------------------------------|
                        | + update() -> None                     |
                        | + toggle_arm() -> None                 |
                        | + state() -> str                       |
                        | + filtered_amps() -> float             |
                        +-------+---------------+----------------+
                                |               |                |
                   uses         |               | uses           | uses
                                v               v                v
                  +-----------------+  +------------------+  +------------------------+
                  | <<interface>>   |  |  <<interface>>   |  |     <<interface>>      |
                  |     IClock      |  |  ICurrentSensor  |  |       INotifier        |
                  +-----------------+  +------------------+  +------------------------+
                  | + now_ms()      |  | + read_amps()    |  | + send_alert(msg)      |
                  | + diff_ms(a, b) |  | + is_valid()     |  | + tick()               |
                  +--------+--------+  +--------+---------+  | + is_busy()            |
                           ^                    ^            +-----------+------------+
                           |                    |                        ^
             +-------------+-----+              |        +---------------+---------------+
             |                   |              |        |               |               |
      +------+-----+      +------+-----+        |  +-----+------+ +------+-------+ +-----+------------+
      |  EspClock  |      | FakeClock  |        |  |SerialNotifier| |ModemNotifier | |TelegramNotifier  |
      | (ticks_ms/ |      | (pytest    |        |  |(Phase 1/2   | |(Phase 3      | |(Phase 3 opt.     |
      | ticks_diff)|      | wraparound)|        |  | print/REPL) | | A7670C UART2)| | urequests Wi-Fi) |
      +------------+      +------------+        |  +--------------+ +--------------+ +------------------+
                                     +----------+---------+
                                     |                    |
                              +------+---------+   +------+----------+
                              |SimCurrentSensor|   |AdcCurrentSensor |
                              |(Wokwi pot on   |   |(Phase 3 50Hz    |
                              | GPIO34 -> 0-10A)|  | RMS on GPIO34)  |
                              +---------------+   +-----------------+

   Device Helpers (device/):
   - ButtonHandler (GPIO27, Pin.PULL_UP, debounced short press -> state_machine.toggle_arm())
   - StatusLed (GPIO2, non-blocking blink patterns using IClock.diff_ms())
```

---

## 4. Core Behaviour & Timing Design

- **Cooperative Loop (no `time.sleep()`, no `uasyncio`):**
  Root `main.py` runs a `while True:` loop checking elapsed time with `clock.diff_ms(clock.now_ms(), last_ms)`:
  - Poll `ButtonHandler` & update `StatusLed` every ~20 ms.
  - Step `notifier.tick()` every loop pass (non-blocking AT command state machine in Phase 3).
  - Sample current every `SAMPLE_INTERVAL_MS` (1000 ms) and update the state machine (Phase 2).
  - Feed `machine.WDT` on every loop pass.
- **30-bit `ticks_diff()` Validity Limit (< ~6 days):**
  On 32-bit ESP32 MicroPython, `time.ticks_ms()` wraps modulo $2^{30}$ (period $\approx 12.42$ days), and `time.ticks_diff(a, b)` is signed over half that range ($\pm 2^{29}$ ms $\approx \pm 6.21$ days). Therefore, **every timer interval checked via `ticks_diff()` must stay well below ~6 days**. In this project, all intervals are seconds or minutes (`ALERT_DELAY_SECONDS = 30`, `BOOT_GRACE_MINUTES = 10`, `REMIND_EVERY_MINUTES = 10`, `RECOVERY_SECONDS = 10`, `DAILY_ALIVE_HOURS = 24` = 1 day), all far under 6 days.
- **Boot & Alert Messages:**
  - Startup message: `"Aerator Monitor online. Signal: X. Armed."` (with `Signal: N/A` when using `SerialNotifier`, and real `AT+CSQ` value in Phase 3).
  - Normal load text in alert messages comes from `NORMAL_AMPS_HINT` in `config.py` (e.g. `"5-6A"`), never hard-coded.
- **States & Transitions:** Full state transition table (including `DISARMED` timer/counter resets and re-arming when current is already low) is documented in `docs/design.md`.

---

## 5. Risks and Mitigations (Hardware + MicroPython-Specific)

| # | Risk | Impact | Mitigation |
|---|------|--------|------------|
| 1 | **MicroPython lacks Python's `abc` module** | `from abc import ABC` crashes with `ImportError` on ESP32 | Define `IClock`, `ICurrentSensor`, and `INotifier` as plain base classes whose methods raise `NotImplementedError` (works identically in MicroPython and `pytest`). |
| 2 | **MicroPython `ticks_ms()` 30-bit wraparound & ~6-day `ticks_diff` horizon** | Direct subtraction fails every ~12.4 days; intervals >= ~6.2 days flip sign in `ticks_diff` | Always use `time.ticks_diff(a, b)` via `IClock.diff_ms(a, b)`, keep every timer <= 24 h (well below ~6 days), and test 30-bit wraparound (`1073741823 -> 0`) in `pytest`. |
| 3 | **MicroPython Garbage Collection (GC) & heap fragmentation** | Temporary allocations in loops can trigger GC pauses or `MemoryError` over weeks | Pre-allocate sample buffers (`array.array`), avoid per-sample object allocations, and call `gc.collect()` periodically between 1 s intervals. |
| 4 | **MicroPython ADC sampling speed & `ADC.read_uv()` support** | Older MicroPython builds may lack `ADC.read_uv()`, or a slow Python loop may capture too few samples per 50 Hz cycle | In Phase 3, check MicroPython version/method availability for `ADC.read_uv()`, measure real samples/sec on ESP32, and automatically switch to a faster method (e.g. `@micropython.native` + `read_u16()`/`read()`) if below ~20 samples per 50 Hz cycle (1,000 samples/sec). |
| 5 | **`machine.WDT` lockout during development/flashing** | Short WDT reset right after boot interrupts Thonny/`mpremote` uploads | Use a safe `WDT_TIMEOUT_MS` (e.g. `15000` ms), enable `WDT` after initialization, and provide a config flag (`ENABLE_WDT`) + recovery steps. |
| 6 | **Wokwi MicroPython workflow differences** | Wokwi VS Code extension vs Wokwi Web (`wokwi.com`) handles MicroPython differently | Provide `wokwi.toml` + `diagram.json` plus clear step-by-step instructions for Wokwi Web and VS Code/local `mpremote` fallback. |
| 7 | **Jio SIM requires 4G LTE/VoLTE** | 2G modems fail; voice calls (`ATD`) fail without VoLTE active | Use SIMCom A7670C (4G LTE Cat-1) for SMS; keep `ENABLE_CALL = False` by default and mark experimental. |
| 8 | **Unloaded motor vs. broken belt/gearbox** | If `RUN_OFF_AMPS` is set too low, an unloaded spinning motor looks "running" | Measure both loaded and unloaded current with a clamp meter during setup and set `RUN_OFF_AMPS` safely above unloaded current. |
| 9 | **A7670C TX current spikes (1–2 A)** | Powering modem from ESP32 3.3 V/USB causes brownout resets | Power A7670C from a dedicated 5 V >= 2 A supply with decoupling capacitor and shared GND only. |
| 10 | **Electrical safety & 3-phase / single-phase panels** | Clamping multiple wires cancels magnetic fields (~0 A) or risks electric shock | Document clearly: **clamp ONE phase wire only**, never cut or touch live conductors, isolate mains before panel work, and consult a qualified electrician. |
| 11 | **Accidental commit of `secrets.py`** | Real phone numbers or tokens leaked to Git | Add `secrets.py` to `.gitignore`, commit only `secrets_example.py`, and verify `git status` after every phase. |
