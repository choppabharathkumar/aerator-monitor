# Test Plan — Aerator Monitor

## 1. Test Strategy
1. **PC Unit Tests (`pytest`):** Test `core/` in isolation using `FakeClock` (with 30-bit tick wraparound support) and `FakeNotifier`. Zero hardware required.
2. **Wokwi Simulation Tests:** Verify real MicroPython timing, GPIO34 ADC reading, GPIO27 button debouncing, GPIO2 LED patterns, and Serial alert output end-to-end.
3. **Phase 3 Bench / Hardware Tests:** Verify `AdcCurrentSensor` sample rate and clamp-meter calibration, plus `ModemNotifier` AT command sequences with a live Jio 4G SIM.

## 2. Phase 1 Checks (Foundation & Simulation)

| ID | Check | Expected Result | Status |
|----|-------|-----------------|--------|
| **P1-01** | Python syntax & `core/` pure-Python import check on PC | All `.py` files compile cleanly; `core/` imports without `machine`/`uos`/`abc` | **PASS** (`compileall` + Python 3.13.1 import check) |
| **P1-02** | `secrets.py` protection check | `secrets.py` ignored by `.gitignore`; only `secrets_example.py` present in repo | **PASS** (`git status` verified) |
| **P1-03** | Wokwi circuit & MicroPython smoke test (`diagram.json` + `main.py`) | Boot banner prints (`Signal: N/A. Armed.`); pot sweeps `0.00–10.00 A`; button toggles `ARMED`/`DISARMED` and LED blink | Pending user run in Wokwi (`diagram.json` JSON validated) |

## 3. Phase 2 Planned `pytest` Matrix (Implemented in Phase 2)

| ID | Test Case | Status |
|----|-----------|--------|
| **T-01** | Normal start from `BOOT` (3 consecutive readings > `RUN_ON_AMPS`) | Planned (Phase 2) |
| **T-02** | Stop shorter than 30 s recovers silently (no alert) | Planned (Phase 2) |
| **T-03** | Stop longer than 30 s sends STOPPED alert once with `NORMAL_AMPS_HINT` | Planned (Phase 2) |
| **T-04** | Reminders every 10 min, capped at 6 maximum | Planned (Phase 2) |
| **T-05** | Recovery requires 10 s of continuous running before RECOVERED SMS | Planned (Phase 2) |
| **T-06** | Flapping current around threshold (hysteresis holds, no alert storm) | Planned (Phase 2) |
| **T-07** | First-run arming (`ARM_ON_FIRST_RUN=True` suppresses alert until first run) | Planned (Phase 2) |
| **T-08** | Boot grace alert (`"OFF since boot"` after 10 min if never started) | Planned (Phase 2) |
| **T-09** | Arm/disarm button behaviour (clears timers/counters, re-arming when current already low) | Planned (Phase 2) |
| **T-10** | Threshold boundary edges (`== RUN_ON_AMPS` and `== RUN_OFF_AMPS`) | Planned (Phase 2) |
| **T-11** | 30-bit `ticks_ms()` wraparound (`1073741823 -> 0`) via `FakeClock` | Planned (Phase 2) |
| **T-12** | Worst-case alert delay (~33–35 s with median-of-5 filter lag + 30 s delay) | Planned (Phase 2) |
