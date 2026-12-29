# Aerator Monitor — Complete Project Cross-Verification and Audit Report

**Initial Audit Date:** 2026-12-29 | **Version 1.0 Acceptance Date:** 2026-12-29  
**Repository / Workspace:** `b:\Aerator Monitor` (`https://github.com/choppabharathkumar/aerator-monitor`)  
**Audited Baseline Commit:** `702f9ac` (`origin/main`) + Version 1.0 hardening, Stage 2, and final 3 software fixes (`145` passing tests, `15/15` mutations killed, `26` generated `wokwi_flat/` files)  
**Overall Readiness Verdict:** **`READY FOR HARDWARE BENCH TESTING`** — All software defects identified across both audit rounds (**P0–P3** + Stage 2 + **Fix 1** persistent flash critical alert queue, **Fix 2** complete `OBSERVE_ONLY` suppression across generation & dispatch layers, and **Fix 3** full baseline schema validation & `.bak` recovery) are implemented and verified (`145/145` pytest, `15/15` mutations killed, `compileall = 0`, `26/26` `wokwi_flat/` parity). Live Wokwi MicroPython VM execution (`wokwi-cli`/`micropython` unavailable locally), GitHub `origin` remote verification (`HTTP 403` in sandbox), and all physical hardware tests ([HARDWARE_VALIDATION_CHECKLIST.md](file:///b:/Aerator%20Monitor/HARDWARE_VALIDATION_CHECKLIST.md)) remain **`NOT TESTED`** and gate field/production deployment.

---

## 1. Executive Summary

Following user approval of the initial cross-verification audit, all confirmed **P0–P3 software/documentation gaps** and **Stage 2 single-channel controls** (`STAGE2_PLAN.md`) were implemented in priority order while strictly preserving the single-wire, single-CT, read-only black-box architecture (zero three-phase logic introduced):

- **Software & Simulation Post-Fix Status (`VERSION 1.0 FROZEN FOR BENCH TESTING`):**
  - **Test Suite:** **`145 passed in 3.21s`** (`0` failed, `0` skipped) across 10 test modules (adding `21` tests in `tests/test_v1_final_fixes.py`).
  - **Mutation Suite (isolated tempdir copy):** **`15 / 15` killed** (12 previous checks + 3 new guards: #13 persistent queue restore, #14 `OBSERVE_ONLY` fault suppression, #15 strict bool-version rejection).
  - **Bytecode & Flat Build:** `python -m compileall` exited `0`; `build_wokwi_flat.py` generated **26 flat files** cleanly in `wokwi_flat/` (including `flash_alert_queue_store.py` and `sim_scenarios.py`) with zero filename clashes.
- **Remaining Pre-Deployment Gate (`HARDWARE VALIDATION REQUIRED`):**
  - Physical hardware cannot be verified by PC tests or Wokwi: real ESP32 ADC1 sampling speed/`ATTN_11DB` linearity, handheld clamp-meter calibration (`CAL_FACTOR`), `5 V` (`>= 2 A`, `>= 60–90 s`) DC UPS power-cut survivability, A7670C UART logic levels (`1.8 V / 3.3 V`), real Jio 4G SMS delivery, and experimental VoLTE calling (`AT+CIREG?` / `ATD`) remain **untested on real hardware**.

> [!WARNING]
> **Sandbox Network Limitation:** `git ls-remote origin` returned HTTP `403` inside the execution sandbox, so remote GitHub repository state (`origin/main`) and GitHub Actions workflow execution (`.github/workflows/tests.yml`) could not be independently queried or verified from the terminal.

---

## 2. Complete Understanding of Requirements

| Dimension | Verified User Requirement |
|---|---|
| **Deployment Context** | Aquaculture pond with transformer -> energy meter -> multiple distribution boards feeding a variable mix of aerators (4, 6, or more) and ground motors. |
| **Hardware Box** | Single low-cost indoor enclosure: 1x ESP32 DevKit V1 (30-pin), 1x CT clamp sensor (SCT-013 family) on **one selected incoming phase conductor**, 1x SIMCom A7670C 4G LTE modem (UART2 `GPIO16`/`GPIO17`) with Jio 4G SIM, `ARM/DISARM` button (`GPIO27`), `LEARN` button (`GPIO25`), and status LED (`GPIO2`). |
| **Scope Boundary** | **Strictly read-only monitoring**—no relays, contactors, or motor control. **No per-motor sensors**. **Three-phase expansion is parked for Version 2** (must not be implemented now). |
| **Core Monitoring** | Learn normal operating current dynamically (`LEARN` button), detect sustained drops (possible stopped aerator/motor), significant drops, total current loss, high-current increases (`1.6x`), and absolute over-current danger (`MAX_AMPS`). |
| **Notification Policy** | SMS primary; phone calling optional/experimental; structured event policy: critical stoppages/total loss/danger -> SMS + Call (in `both` mode); moderate increases, sensor faults, recovery, and daily status -> SMS only. Never claim real delivery from software queuing or Wokwi simulation. |

---

## 3. Repository File-by-File Inspection Report

### 3.1 Git State & Remote Verification

- **Local `HEAD`:** `702f9ac` (`"Cleaner MAIN status line, hidden disabled channels, 102 tests"`). Prior reachable commits inspected: `62abe0b`, `4389985`, `4ef4f6a`, `33c8cee`.
- **Remote GitHub State (`origin`):** `NOT TESTED` / inaccessible in sandbox (`git ls-remote origin` failed with HTTP `403`). `.github/workflows/tests.yml` exists locally as an untracked file and has not yet been pushed or verified on GitHub Actions.
- **Uncommitted Tracked Modifications (`18` files):**
  `README.md`, `config.py`, `main.py`, `core/alert_batcher.py`, `core/learn_manager.py`, `core/monitor_config.py`, `core/multi_channel.py`, `core/rms_math.py`, `core/state_machine.py`, `device/adc_current_sensor.py`, `device/modem_notifier.py`, `docs/CHANGELOG.md`, `docs/design.md`, `docs/requirements.md`, `docs/test-plan.md`, `tests/test_adaptive_level.py`, `tests/test_learned_baseline.py`, `tests/test_phase3_drivers.py`.
- **Untracked Working-Tree Files (`4` entries):** `.github/` (`.github/workflows/tests.yml`), `HARDENING_PLAN.md`, `STAGE2_PLAN.md`, `tests/test_hardening.py` (+ `PROJECT_CROSS_VERIFICATION.md` created by this audit).
- **Git-Ignored / Absent Secrets:** `secrets.py` is absent from disk and listed in `.gitignore`. `wokwi_flat/` and `__pycache__` / `.pytest_cache` are ignored.

### 3.2 Complete File-by-File Inspection Table

Every file in the repository was inspected. No files were skipped.

| Path | Lines | Status | Audit Findings & Observations |
|---|---:|---|---|
| `.github/workflows/tests.yml` | 29 | Untracked | Runs `pytest`, `compileall`, and `build_wokwi_flat.py`; not yet verified on GitHub (`git ls-remote` blocked by sandbox 403). |
| `.gitignore` | 26 | Tracked (Clean) | Excludes `secrets.py`, `wokwi_flat/`, caches; secrets hygiene `TRUE`. |
| `boot.py` | 10 | Tracked (Clean) | Minimal MicroPython boot entrypoint. |
| `build_wokwi_flat.py` | 139 | Tracked (Clean) | Flattens `core/*` + `device/*` + root scripts, rewrites `core.*`/`device.*` imports, validates basename uniqueness. Generated `24` files verified `0` mismatches. |
| `config.py` | 201 | Tracked (Modified) | Safe Wokwi defaults (`USE_SIM_SENSOR=True`, `USE_MODEM=False`, `OBSERVE_ONLY=False`). Single `MAIN` channel in `"level"` mode (`sim_max_amps=40.0`), Channels 2–4 disabled. Missing Stage 2 `NOTIFY_MODE`, `RING_SECONDS`, `SIM_SCENARIO`. |
| `diagram.json` | 67 | Tracked (Clean) | ESP32 DevKit V1 + 1 potentiometer (`GPIO34` via `wokwi-potentiometer`), `ARM/DISARM` (`GPIO27`), `LEARN` (`GPIO25`), status LED (`GPIO2`). Matches single-channel Wokwi setup. |
| `main.py` | 329 | Tracked (Modified) | Cooperative `ticks_ms` loop + `WDT`. **Bugs/Gaps:** `_validate_ct_settings()` (`lines 121-139`) checks global CT config only, skipping per-channel overrides; passes `ch.get("name", "")` (`"MAIN"`) causing `ch=AMAIN`; delays boot SMS queuing (`lines 72-240`) until `modem.is_ready()` becomes `True`. |
| `pyproject.toml` | 4 | Tracked (Clean) | Pytest configuration. |
| `secrets_example.py` | 20 | Tracked (Clean) | Template with placeholder phone numbers, bot token, chat ID; no real credentials committed. |
| `wokwi.toml` | 11 | Tracked (Clean) | Wokwi project manifest pointing to MicroPython firmware / flat entrypoint. |
| `PLAN.md`, `CHANGE_PLAN*.md` (`1`–`4`) | 385 total | Tracked (Clean) | Historical MicroPython/multi-channel/learned/fast-start/adaptive-level design plans; preserved accurately for traceability. |
| `HARDENING_PLAN.md` | 99 | Untracked | Approved reliability hardening plan; verified item-by-item in Section 5 & Section 10 below (1 partial gap in `.bak` recovery and idle link-loss check). |
| `STAGE2_PLAN.md` | 94 | Untracked | Approved plan for `NOTIFY_MODE`, call guards, threshold validation, `SIM_SCENARIO`, and README limitation updates — **not yet implemented (`MISSING`)**. |
| `README.md` | 239 | Tracked (Modified) | Good safety & single-clamp notes, parts list, wiring table, `MAX_AMPS` guidance. **Gaps:** Lacks DC UPS/battery backup for total power-cut SMS, A7670C UART logic-level verification warning, and several Section 13 limitation statements. |
| `core/__init__.py` | 1 | Tracked (Clean) | Package marker (skipped cleanly in `wokwi_flat/`). |
| `core/alert_batcher.py` | 209 | Tracked (Modified) | Groups alerts within `GROUP_WINDOW_SECONDS=5`, emits recovery/overload/ceiling notifications within 160 ASCII chars; **Gap:** passes plain text to notifier without propagating structured event kinds. |
| `core/baseline_store.py` | 104 | Tracked (Clean) | Pure-Python JSON serializer/validator for baseline persistence and pending learn state. |
| `core/interfaces.py` | 71 | Tracked (Clean) | Abstract interfaces `IClock`, `ICurrentSensor`, `INotifier`, `IBaselineStore`. Zero `machine`/`uos` imports. |
| `core/learn_manager.py` | 625 | Tracked (Modified) | Handles 20 s sample window, 10% stability check, `MIN_LEARN_AMPS=0.5`, downward ratchet guard against last confirmed baseline, 30 s confirm timeout, alert-state learning in `"level"` mode, `.bak` flag, and deferred retry on storage failure. |
| `core/median_filter.py` | 52 | Tracked (Clean) | 5-sample median filter with BOOT/re-arm seeding (`seed()`) for fast ~3 s start detection. |
| `core/monitor_config.py` | 228 | Tracked (Modified) | Unified `MonitorConfig.from_module(config)` builder used by `main.py` and tests; lacks Stage 2 threshold consistency validator (`validate_level_thresholds`). |
| `core/multi_channel.py` | 465 | Tracked (Modified) | Coordinates enabled channels, isolates sensor read faults with debounce (`3` bad -> fault, `5` good -> recover, 1/h SMS cap), formats status lines & daily summaries. **Bug (`lines 316, 336`):** Hardcodes `"Aerator 1"` in sensor fault/recovery SMS instead of `"MAIN"` or channel label. |
| `core/rms_math.py` | 161 | Tracked (Clean) | Verified `compute_irms()` (current-output & voltage-output), `clipping_fraction()` (2% rail guard), and `validate_ct_config()`. |
| `core/secrets_validator.py` | 90 | Tracked (Clean) | Startup guard refusing boot when `USE_MODEM` or Telegram is enabled with missing/empty/placeholder `secrets.py`. |
| `core/state_machine.py` | 1098 | Tracked (Modified) | Pure state machine across `"threshold"`, `"learned"`, and `"level"` modes; clean `ticks_diff` arithmetic. **Minor Issues:** Dual `DANGER`+`WARNING` alerts on `MAX_AMPS` breach (`lines 798-803`); wording `"An aerator may have stopped"` / `"Ground motor off?"` (`lines 298-302`) instead of motor-agnostic `"An aerator or another motor..."`. |
| `device/__init__.py` | 1 | Tracked (Clean) | Package marker. |
| `device/adc_current_sensor.py` | 316 | Tracked (Modified) | Oversamples ADC1 over 5x 20 ms 50 Hz cycles (`read_uv()` fallback to `read()`), dynamic min-sample check, clipping fault (`2%`), `CALIBRATION_MODE` SPS printout. **Cosmetic Bug (`line 282`):** `"ch=A{}".format(self._channel_name)` prints `"ch=AMAIN"`. Hardware rate/noise unverified. |
| `device/button_handler.py` | 59 | Tracked (Clean) | Non-blocking short-press / 3 s long-press debounce via `ticks_diff`. |
| `device/esp_clock.py` | 23 | Tracked (Clean) | Wraps `time.ticks_ms()` and `time.ticks_diff()`. |
| `device/flash_baseline_store.py` | 66 | Tracked (Clean) | **Bug (`lines 21-41`):** Writes temp file + atomic `os.rename()` + `.bak`, but `load()` never falls back to `baselines.json.bak` if `baselines.json` is corrupt/unreadable. |
| `device/modem_notifier.py` | 659 | Tracked (Modified) | Non-blocking AT state machine, 1024-char bounded RX buffer, priority-protected queue, exponential backoff, consolidated recovery SMS. **Critical/High Bugs:** `lines 296-312, 424-441` prefix-based call trigger + zero call retry/cooldown/repeat limit; `lines 398-406` idle network-loss blind spot; `lines 294-305, 482-497` reset clears backoff timer. |
| `device/serial_notifier.py` | 32 | Tracked (Clean) | **Minor Gap (`lines 16-19`):** Prints `[SMS -> ...]` instead of `[SIMULATED SMS -> ...]`. |
| `device/sim_current_sensor.py` | 42 | Tracked (Clean) | Maps 12-bit ADC (`0–4095`) on `GPIO34` potentiometer to `0–sim_max_amps` (`40.0 A`). |
| `device/status_led.py` | 61 | Tracked (Clean) | Non-blocking LED indicator for armed/disarmed/alert/learning states. |
| `device/telegram_notifier.py` | 84 | Tracked (Clean) | Optional Wi-Fi hotspot Telegram HTTP POST driver; strictly experimental, untested on hardware. |
| `docs/CHANGELOG.md`, `design.md`, `requirements.md`, `test-plan.md` | 430 total | Tracked (Modified) | Generally synchronized with adaptive-level & hardening edits, though Stage 2 additions and Section 13 caveats remain incomplete. |
| `tests/__init__.py` & `fakes.py` | 69 total | Tracked (Clean) | Clean test doubles (`FakeClock`, `FakeNotifier`, `FakeBaselineStore`). |
| `tests/*.py` (`8` test suites) | 3704 total | Tracked (3 Modified, 1 Untracked) | `108` passing tests total: `test_adaptive_level.py` (`25`), `test_fast_start_and_overload.py` (`11`), `test_hardening.py` (`6`), `test_learned_baseline.py` (`14`), `test_multi_channel.py` (`13`), `test_phase3_drivers.py` (`9`), `test_startup_guard.py` (`11`), `test_state_machine.py` (`19`). |
| `wokwi_flat/` (`24` files) | Generated | Git-ignored | `100%` parity verified against `build_wokwi_flat.py`; `0` missing files, `0` mismatches. |

---

## 4. Requirements Traceability Matrix

| ID | Requirement | Status | Code / File Evidence | Audit Notes |
|---|---|---|---|---|
| REQ-01 | Read-only black box on single incoming phase conductor | **TRUE** | `config.py`, `main.py`, `core/*` | Zero relay/GPIO output control paths except status LED (`GPIO2`). |
| REQ-02 | Non-blocking `ticks_ms`/`ticks_diff` + `WDT` watchdog | **TRUE** | `device/esp_clock.py`, `main.py`, `core/state_machine.py` | No blocking `sleep` in main logic; intervals far below ~6-day `ticks_diff` wrap limit. |
| REQ-03 | Adaptive `level` baseline (`LEARN` button, stability, downward confirm, ratchet, `.bak`) | **PARTLY TRUE** | `core/learn_manager.py`, `device/flash_baseline_store.py:21-41` | Stability, confirm, ratchet, alert-state learn all work; `FlashBaselineStore.load()` fails to restore `.bak` on corrupt main file. |
| REQ-04 | Current-drop alerts (30 s confirm, large-drop hint, total loss, hysteresis, recovery, reminders) | **PARTLY TRUE** | `core/state_machine.py:298-302` | Logic & timers verified; alert wording says `"An aerator may have stopped"` / `"Ground motor off?"` rather than generic `"An aerator or another motor..."`. |
| REQ-05 | High-current (`1.6x`) warning & `MAX_AMPS` ceiling + surge immunity + boot range validation | **PARTLY TRUE** | `core/state_machine.py:798-803`, `config.py` | Surge immunity, 1.6x/10s warn, `MAX_AMPS` 5s/0.95x recover work; misses `STAGE2_PLAN.md` boot `validate_level_thresholds()` and triggers both `DANGER`+`WARNING` together on a `MAX_AMPS` spike. |
| REQ-06 | `NOTIFY_MODE` (`sms`/`call`/`both`) & structured policy (calls only for critical events) | **FALSE** | `device/modem_notifier.py:296-312, 424-441` | `NOTIFY_MODE` is **MISSING**; existing `_enable_call` matches `"ALERT:"` prefix, causing **Sensor fault (`"ALERT: Sensor problem..."`) to place a phone call**; zero call retry/cooldown/repeat cap. |
| REQ-07 | Critical SMS queue retention, exponential backoff, consolidated outage-recovery SMS | **PARTLY TRUE** | `device/modem_notifier.py:294-305, 398-406, 482-497` | Queue prioritization, retry & consolidated recovery verified in `test_hardening.py`; idle outage (`_ST_READY` with empty queue) goes undetected and `_trigger_reset()` wipes backoff timer. |
| REQ-08 | Bounded UART software RX buffer (`1024` chars) | **TRUE** | `device/modem_notifier.py` | Verified keeping newest `1024` chars under noise tests (`test_hardening.py`). |
| REQ-09 | `CT_TYPE` (`voltage_output`/`current_output`), `2%` clipping, dynamic min sample count | **PARTLY TRUE** | `core/rms_math.py`, `device/adc_current_sensor.py`, `main.py:121-139` | Math & clipping pass unit checks; `main.py` only validates global CT settings, not per-channel overrides when `USE_SIM_SENSOR=False`. |
| REQ-10 | Hardware power-cut survivability (send `"Power cut..."` SMS when transformer mains dies) | **MISSING** | `README.md:28-35` | Mains-only power adapters fail immediately on power outage before 30 s alert delay finishes; DC UPS/battery module is absent from BOM and wiring. |
| REQ-11 | Real CT accuracy, ESP32 sample rate, Jio 4G SMS, and VoLTE calling | **HARDWARE VALIDATION REQUIRED** | `device/adc_current_sensor.py`, `device/modem_notifier.py` | Cannot be proven in Python mocks or Wokwi; requires physical bench + pond testing. |
| REQ-12 | Wokwi `SIM_SCENARIO` scripted mode & `SIMULATED` tag | **MISSING** | `device/serial_notifier.py:16-19`, `STAGE2_PLAN.md` | Potentiometer simulation exists (`TRUE`), but scripted `SIM_SCENARIO` runner is absent and serial prints `[SMS -> ...]` instead of `[SIMULATED SMS -> ...]`. |
| REQ-13 | Three-phase support parked for Version 2 | **TRUE** | `config.py`, `README.md` | Single-channel active; CH2–CH4 disabled; no 3-phase logic implemented. |

---

## 5. Previous Implementation Claims vs Actual Evidence

| Claim Source | Claimed Item | Audit Verdict | Evidence |
|---|---|---|---|
| `HARDENING_PLAN.md` | Restart during active alert (`BOOT_GRACE_LEVEL_SECONDS=60`) | **TRUE** | Implemented in `core/state_machine.py` & `monitor_config.py`; verified by `test_hardening.py` and Scenario 13 (`65s` alert after boot). |
| `HARDENING_PLAN.md` | Critical alert queue protection + backoff (5s/15s/60s/5m/10m) + consolidated status SMS | **PARTLY TRUE** | Queue protection & consolidated `"Modem back online..."` pass 3 h outage test; however `_trigger_reset()` (`device/modem_notifier.py:294-305, 482-497`) clears `wait_delay_ms=0` on repeated TX failure, and empty `_ST_READY` skips link polling. |
| `HARDENING_PLAN.md` | Baseline save failure tracking + SMS warning + later retry | **PARTLY TRUE** | In-memory failure flag & status suffix `UNSAVED` work (`test_hardening.py`); physical flash `.bak` restore on corrupt `baselines.json` is broken in `device/flash_baseline_store.py:21-41`. |
| `HARDENING_PLAN.md` | Sensor fault debounce, `SENSOR_RECOVERED`, max 1/h | **TRUE** | Verified in `core/multi_channel.py` (`3` bad -> fault, `5` good -> recover) and killed via mutation test #8. |
| `HARDENING_PLAN.md` | `BOOT_SMS` boot announcement with reset reason | **PARTLY TRUE** | Works when modem is ready or mocked, but `main.py:72-240` waits for `notifier.is_ready()`, delaying queuing if cellular network is down at boot. |
| `HARDENING_PLAN.md` | `CT_TYPE` scaling, `2%` clipping saturation, dynamic min samples, 1024-char RX cap, CI workflow | **PARTLY TRUE** | Formula, clipping, sample count, RX cap all pass locally; `main.py` skips per-channel CT validation; GitHub Actions `.github/workflows/tests.yml` exists locally (`NOT TESTED` on GitHub). |
| `STAGE2_PLAN.md` | `NOTIFY_MODE`, critical call guard/retry, `validate_level_thresholds`, `SIM_SCENARIO`, `SIMULATED` tag | **MISSING** | Documented in `STAGE2_PLAN.md` only; zero implementation exists yet in `config.py`, `core/`, or `device/`. |
| `docs/CHANGELOG.md` & `README.md` | Cosmetic `"MAIN"` status line (`MAIN: 20.5A (RUN)`) hiding disabled channels | **PARTLY TRUE** | Status line shows `MAIN:` (`TRUE`), but `device/adc_current_sensor.py:282` logs `ch=AMAIN` and `core/multi_channel.py:316, 336` still sends `"Aerator 1"` in sensor fault/recovery SMS. |

---

## 6. Mathematical Verification Report

### 6.1 Formulas Audited (`core/rms_math.py`)

1. **DC Offset Removal & RMS Voltage (`device/adc_current_sensor.py`):**  
   $$V_{\text{dc}} = \frac{1}{N}\sum_{i=1}^{N} v_i, \qquad V_{\text{rms}} = \sqrt{\frac{1}{N}\sum_{i=1}^{N} (v_i - V_{\text{dc}})^2}$$
   Mathematically sound for stationary 50 Hz waveforms captured over an integer number of cycles ($5 \times 20\text{ ms} = 100\text{ ms}$).
2. **`current_output` CT Mode (e.g., `SCT-013-000`, `CT_RATIO = 2000`, `BURDEN_OHMS = 33.0`, `CAL_FACTOR = 1.0`):**  
   $$I_{\text{rms}} = \frac{V_{\text{rms}} \cdot \text{CT\_RATIO}}{\text{BURDEN\_OHMS}} \cdot \text{CAL\_FACTOR}$$
3. **`voltage_output` CT Mode (e.g., `SCT-013-030`, `CT_FULLSCALE_AMPS = 30.0`, `CT_FULLSCALE_VOLTS = 1.0`, `CAL_FACTOR = 1.0`):**  
   $$I_{\text{rms}} = \frac{V_{\text{rms}}}{\text{CT\_FULLSCALE\_VOLTS}} \cdot \text{CT\_FULLSCALE\_AMPS} \cdot \text{CAL\_FACTOR}$$
4. **ADC Clipping / Saturation (`clipping_fraction()`):** Flags saturated when sample voltage falls within 2% of rails ($v \le 0.066\text{ V}$ or $v \ge 3.234\text{ V}$ at $V_{\text{ref}} = 3.3\text{ V}$).

### 6.2 Independent Recalculation vs Actual Code Output

| Mode & Inputs | Expected $V_{\text{rms}}$ | Expected $V_{\text{peak}}$ | Code Output ($I_{\text{rms}}$) | Clipping (`sat` / %) | Verdict |
|---|---:|---:|---:|---|---|
| `SCT-013-000` (`2000` / `33 Ω`), `0.5 A` | `8.25 mV` | `11.67 mV` | `0.50 A` | `False` (`0%`) | Verified mathematically |
| `SCT-013-000`, `10.0 A` | `165.00 mV` | `233.35 mV` | `10.00 A` | `False` (`0%`) | Verified mathematically |
| `SCT-013-000`, `32.0 A` | `528.00 mV` | `746.70 mV` | `32.00 A` | `False` (`0%`) | Verified mathematically |
| `SCT-013-000`, `45.0 A` | `742.50 mV` | `1050.05 mV` | `45.00 A` | `False` (`0%`) | Verified mathematically |
| `SCT-013-000`, `67.0 A` | `1105.50 mV` | `1563.41 mV` | `67.00 A` | `False` (`0%`) | Verified mathematically |
| `SCT-013-000`, `70.0 A` | `1155.00 mV` | `1633.42 mV` | — | **`True` (`15.0%`)** | Verified (`>= 1617 mV` headroom) |
| `SCT-013-030` (`30 A / 1 V`), `5.0 A` | `166.67 mV` | `235.70 mV` | `5.00 A` | `False` (`0%`) | Verified mathematically |
| `SCT-013-030`, `15.0 A` | `500.00 mV` | `707.11 mV` | `15.00 A` | `False` (`0%`) | Verified mathematically |
| `SCT-013-030`, `30.0 A` | `1000.00 mV` | `1414.21 mV` | `30.00 A` | `False` (`0%`) | Verified (rated full-scale) |
| `SCT-013-030`, `33.5 A` | `1116.67 mV` | `1579.21 mV` | `33.50 A` | `False` (`0%`) | **Over-rated CT (>30 A!)** |
| `SCT-013-030`, `35.0 A` | `1166.67 mV` | `1649.92 mV` | — | **`True` (`19.0%`)** | Verified clipping |

Also independently checked `validate_ct_config()`:
- `SCT-013-000` (`2000`, `33 Ω`) @ `max_amps=65.0` -> `None`.
- `SCT-013-000` (`2000`, `33 Ω`) @ `max_amps=70.0` -> `"[WARN] CT scale may clip at MAX_AMPS=70.0A (peak 1633 mV >= 1617 mV ADC half-scale headroom)."`.

### 6.3 Physical / Mathematical Gaps Requiring Hardware Calibration

- **ESP32 ADC1 `ATTN_11DB` Upper Saturation:** Real ESP32 ADC1 saturates nonlinearly above ~`2.5–3.1 V` rather than cleanly at `3.234 V` (`2%` below `3.3 V`). At `1.65 V` bias + peak $> 0.85\text{ V}$ (~`36–40 A` on a `33 Ω` burden with `SCT-013-000`), waveform peaks may distort before software `2%` clipping detects them (`HARDWARE VALIDATION REQUIRED`). Lowering burden (e.g., `22 Ω` or `18 Ω` for >40 A feeders) or calibrating `CAL_FACTOR` with a clamp meter is essential.
- **CT Selection (`SCT-013-030` vs Feeder Current):** If the pond phase feeder runs `~32 A` or surges higher, a `30 A` rated `SCT-013-030` exceeds its rated primary current. Use `SCT-013-050` (`50 A / 1 V`), `SCT-013-000` (`100 A / 50 mA` with properly sized burden), or `SCT-013-060` (`60 A / 1 V`) matched to measured phase load.
- **MicroPython Sample Rate:** Actual `samples / second` using `ADC.read_uv()` on ESP32 (`>= 20 samples / 20 ms cycle`, i.e., `>= 1000 SPS`) is `HARDWARE VALIDATION REQUIRED`.

---

## 7. Confirmed Bugs and Reliability Risks

### Finding 1 — Voice Calls Triggered by Unstructured `"ALERT:"` String Prefix + Missing Call Policy
- **File & Lines:** `device/modem_notifier.py:296-312, 424-441` (and `core/alert_batcher.py`)
- **Severity:** **P0 Critical** | **Status:** **FALSE** (violates Section 8 notification matrix)
- **Supporting Evidence:** Code triggers calls via `if self._enable_call and (message.startswith("ALERT:") or message.startswith("DANGER:")):`, and `_ST_CALL_DIAL` drops calls unconditionally on `ERROR`/`NO CARRIER`/timeout (`self._active = None`).
- **Expected Behavior:** Only critical stoppage, significant drop, total current loss, and `DANGER` (`MAX_AMPS`) events place calls under `NOTIFY_MODE` (`"call"` / `"both"`), using structured event metadata, with retry (`CALL_RETRY_LIMIT`), repeat cap (`CALL_MAX_REPEATS`), and duplicate cooldown (`CALL_COOLDOWN_MINUTES`). Sensor faults (`"ALERT: Sensor problem..."`) must send **SMS only**.
- **Actual Behavior:** Sensor fault SMS matches `startswith("ALERT:")` and places an unwanted call. Failed calls are silently dropped with zero retries, and `NOTIFY_MODE` (`"sms"` / `"call"` / `"both"`) does not exist.
- **Root Cause:** Call eligibility was parsed from display text prefixes instead of structured `event_kind` / `call_eligible` metadata from `AlertBatcher`, and Stage 2 (`STAGE2_PLAN.md`) has not been implemented.
- **Recommended Correction:** Propagate structured `(kind, call_eligible)` from `MultiChannelMonitor` / `AlertBatcher` into `ModemNotifier.send_alert_with_meta()`, enforce `NOTIFY_MODE`, `RING_SECONDS`, retry/repeat/cooldown limits, and restrict calls strictly to critical kinds.
- **Verification Method:** Pytest failure-injection tests asserting: sensor fault queues SMS without dialing; critical `STOPPED` / `DANGER` / total-loss queue SMS + Call in `"both"` mode; `"call"` mode places call without SMS; failed dial retries once then respects cooldown.

### Finding 2 — Missing DC Power Backup for Complete Mains Electricity Failure
- **File & Lines:** `README.md:20-80` (hardware architecture / BOM)
- **Severity:** **P0 Critical** | **Status:** **MISSING**
- **Supporting Evidence:** BOM specifies a `5 V >= 2 A` mains power adapter / buck converter only; no UPS, LiFePO4/Li-ion battery, boost stage, or supercapacitor backup is specified.
- **Expected Behavior:** During a complete power failure on the transformer/feeder, the ESP32 + A7670C remains powered for at least `60–90 s` (`30 s` stop confirmation + `5 s` batch + modem LTE TX bursts up to `2 A`) so the total-loss SMS/call actually transmits.
- **Actual Behavior:** Both ESP32 and modem lose DC supply immediately when mains drops; `"Power cut, all stopped or sensor unplugged?"` can only ever be sent if power remains on the control supply while only the motor feeder trips/stops.
- **Root Cause:** Hardware BOM assumed "mains power is stable" from Day 1 without revising for the transformer-loss use case.
- **Recommended Correction:** Add a `5 V` UPS / Li-ion/LiFePO4 battery shield (`2 A+` peak discharge rating) or dedicated battery backup feeding ESP32 `VIN` + A7670C `VCC` to the BOM, wiring diagram, and physical test checklist.
- **Verification Method:** Physical test: unplug mains supply while system is `RUNNING` and confirm the box stays alive long enough to transmit the total-loss SMS to both phones.

### Finding 3 — Idle Cellular Outage Blind Spot & Reset Bypassing Exponential Backoff
- **File & Lines:** `device/modem_notifier.py:294-305, 398-406, 480-497`
- **Severity:** **P1 High** | **Status:** **PARTLY TRUE**
- **Supporting Evidence:** In `_ST_READY` (`lines 398-406`), when `_queue` is empty, `tick()` returns without checking `AT+CEREG?`. In `_fail_active_item` (`lines 482-497`), `_consecutive_failures >= 3` calls `_trigger_reset()` (`lines 294-305`), setting `wait_anchor_ms = None, wait_delay_ms = 0`.
- **Expected Behavior:** (a) Periodic `AT+CEREG?` link checks detect silent network loss even when no SMS is pending so recovery later generates an accurate offline duration; (b) hardware reset preserves exponential backoff (`5s -> 15s -> 60s -> 300s -> 600s`) so the modem does not spin in a continuous fail-reset loop during long cellular outages.
- **Actual Behavior:** `is_ready()` stays `True` during idle outages, and repeating SMS failures after registration trigger resets that immediately clear the backoff timer.
- **Root Cause:** Outage tracking assumed failures always occur inside active queue sends, and `_trigger_reset()` unconditionally wiped scheduler wait timers.
- **Recommended Correction:** Poll `AT+CEREG?` periodically (e.g., every `60 s`) in idle `_ST_READY`, and preserve/advance retry backoff across `_trigger_reset()`.
- **Verification Method:** Pytest simulation with fake UART dropping registration while idle, then failing `AT+CMGS` repeatedly and asserting backoff intervals `>= 300 s` / `600 s` persist after resets.

### Finding 4 — Corrupt `baselines.json` Does Not Auto-Restore `.bak` Backup
- **File & Lines:** `device/flash_baseline_store.py:21-41`
- **Severity:** **P1 High** | **Status:** **PARTLY TRUE**
- **Supporting Evidence:** `save(..., create_backup=True)` writes `baselines.json.bak`, whereas `load()` opens only `self._path` and returns `None` on JSON parse/IO exception.
- **Expected Behavior:** If `baselines.json` is corrupt or truncated (e.g., brownout during rename/flash wear), `load()` should validate and fall back to `baselines.json.bak` and log a warning before degrading to `"no baseline"` mode.
- **Actual Behavior:** Scenario 14 confirmed that with corrupt `b.json` and a valid `b.json.bak`, `FlashBaselineStore.load()` returns `None` (`has_base=False`).
- **Root Cause:** Backup creation was implemented in `save()`, without matching fallback read logic in `load()`.
- **Recommended Correction:** In `FlashBaselineStore.load()`, if primary file read/JSON decode fails and `.bak` exists, load and validate `.bak` and emit a Serial warning.
- **Verification Method:** Unit test using temp flash directory with corrupt `baselines.json` + valid `baselines.json.bak` verifying recovery of the stored baseline.

### Finding 5 — `STAGE2_PLAN.md` Safety & Simulation Controls Not Yet Implemented
- **File & Lines:** `STAGE2_PLAN.md:1-94`, `config.py:1-201`, `core/monitor_config.py:1-228`
- **Severity:** **P1 High** | **Status:** **MISSING**
- **Supporting Evidence:** `NOTIFY_MODE`, `RING_SECONDS`, `validate_level_thresholds()`, and `SIM_SCENARIO` are absent from code (`config.py`, `core/monitor_config.py`, `main.py`, `device/serial_notifier.py`).
- **Expected Behavior:** Invalid level thresholds (e.g., `ALERT_DROP_AMPS >= LARGE_DROP_AMPS`, `HIGH_WARN_FRACTION <= 1.3`, `MIN_RUN_AMPS < 0`) must fail loudly at boot; `SIM_SCENARIO` enables deterministic single-channel scenario simulation; simulated outputs carry `[SIMULATED]`.
- **Actual Behavior:** Unsafe `config.py` threshold inversions are accepted silently at boot; `SerialNotifier` omits `SIMULATED` tag; `SIM_SCENARIO` cannot be selected.
- **Root Cause:** Stage 2 plan was approved for later execution (`STAGE2_PLAN.md`) and has not been coded yet.
- **Recommended Correction:** Implement `STAGE2_PLAN.md` alongside fixes for Findings 1, 3, and 4 after user approval.
- **Verification Method:** Unit tests for invalid threshold combinations + scenario smoke runs + mutation checks on threshold validation boundaries.

### Finding 6 — Boot CT Validation Skips Per-Channel Overrides; Boot SMS Deferred When Modem Is Offline
- **File & Lines:** `main.py:72-86, 121-139, 179`
- **Severity:** **P2 Medium** | **Status:** **PARTLY TRUE**
- **Supporting Evidence:** `_validate_ct_settings()` checks global `config.CT_TYPE` / `config.CAL_FACTOR` / `config.MAX_AMPS` only; per-channel `AdcCurrentSensor` overrides (`cal_factor`, `max_amps`) are ignored when `USE_SIM_SENSOR=True`. Also `handle_boot_announcement` only runs after `notifier.is_ready()` when `USE_MODEM=True`.
- **Expected Behavior:** Boot validation validates every enabled channel's effective CT parameters regardless of sensor mode; boot announcement can be queued cleanly at boot with backoff without hanging if cellular service is down at startup.
- **Actual Behavior:** Misconfigured per-channel `max_amps` or `cal_factor` passes unnoticed in sim mode; boot announcement waits indefinitely until registration succeeds.
- **Root Cause:** Validation helper reads module globals instead of resolved channel entries, and boot announcement gates on `is_ready()`.
- **Recommended Correction:** Iterate enabled channels in `_validate_ct_settings()`; queue boot SMS directly (respecting `BOOT_SMS` and non-critical retry/expiry) once initialized.
- **Verification Method:** Unit tests passing invalid per-channel `cal_factor`/`max_amps` under `USE_SIM_SENSOR=True` and boot with offline modem.

### Finding 7 — Channel Naming & Alert Wording Inconsistencies
- **File & Lines:** `device/adc_current_sensor.py:282`, `core/multi_channel.py:316, 336`, `core/state_machine.py:298-302`
- **Severity:** **P2 Medium** | **Status:** **PARTLY TRUE**
- **Supporting Evidence:**
  1. `adc_current_sensor.py:282` formats `"ch=A{}".format(self._channel_name)` -> **`ch=AMAIN`** when `name="MAIN"`.
  2. `multi_channel.py:316, 336` formats `"ALERT: Sensor problem on Aerator 1. Pond1"` even for `"MAIN"`.
  3. `state_machine.py:298-302` sends `"An aerator may have stopped."` / `"Ground motor off?"` instead of motor-agnostic `"An aerator or another motor may have stopped."`.
- **Expected Behavior:** Calibration log displays `ch=MAIN`; sensor fault uses `"MAIN"` (or channel name); drop alert avoids assuming which motor stopped (`"An aerator or another motor may have stopped."`).
- **Actual Behavior:** Produces `ch=AMAIN`, `"Aerator 1"`, and aerator-specific guesses.
- **Root Cause:** Leftover 4-channel aerator naming from earlier iterations prior to adaptive single-channel `MAIN` refactor.
- **Recommended Correction:** Fix channel label prefix logic in `AdcCurrentSensor` & `MultiChannelMonitor`, and update level-mode alert strings in `AeratorStateMachine` + matching unit tests.
- **Verification Method:** Unit assertions checking calibration string format, `"MAIN"` sensor fault text, and updated 160-char ASCII alert text.

### Finding 8 — Dual Alert Emission When Surpassing `MAX_AMPS` With Valid Baseline
- **File & Lines:** `core/state_machine.py:798-803`
- **Severity:** **P3 Low** | **Status:** **PARTLY TRUE**
- **Supporting Evidence:** Observed in Scenario 7 (`20 A -> 47 A`, `MAX_AMPS=45 A`): emits `DANGER` (`MAX_AMPS`) at `13 s` **and** `WARNING` (`1.6*B`) at `18 s` for the same sustained surge.
- **Expected Behavior:** When an active `MAX_AMPS` `DANGER` condition is present, suppress the milder `1.6x` `WARNING` notice (just as `1.6x` already suppresses `1.3x`) to avoid duplicate alerts during one event.
- **Actual Behavior:** Farmer receives two high-current messages (`5 s` apart) for the same overload.
- **Root Cause:** Relative high-warn timer is evaluated independently of active `MAX_AMPS` danger state.
- **Recommended Correction:** Suppress `1.6x` `HIGH_WARN` emission while `MAX_AMPS` ceiling alert is active (preserving recovery semantics).
- **Verification Method:** Scenario test (`20 A -> 47 A`, `MAX_AMPS=45 A`) verifying `DANGER` fires without redundant `HIGH_WARN`.

---

## 8. Hardware Compatibility Assessment

| Component | Spec / Pin Assignment in Code | Hardware Risks & Verification Status |
|---|---|---|
| **MCU** | ESP32 DevKit V1 (30-pin) | `WDT` watchdog used cleanly in `main.py`. Must never touch `ADC2` pins (`WiFi`/ADC2 conflict noted in `TelegramNotifier`). |
| **CT Sensor** | `GPIO34` (`ADC1_CH6`), `CT_TYPE` configurable | `SCT-013-030` (`30 A / 1 V`) is **too small** if phase runs `32 A+`. `SCT-013-000` (`100 A / 50 mA`) needs burden sized to keep `1.65 V ± V_peak` inside ESP32 ADC1 linear region (`~0.15 V–2.5 V`). **Never clamp around a multi-core cable**; clamp **one incoming phase wire only** (`HARDWARE VALIDATION REQUIRED`). |
| **1.65 V Bias & ADC Divider** | Equal resistor divider + bypass cap (`10 uF` + `100 nF`) | Noise, tolerance drift, and ESP32 ADC1 attenuation nonlinearity above `2.5 V` are untested on real silicon (`HARDWARE VALIDATION REQUIRED`). |
| **Modem** | SIMCom A7670C on `UART2` (`RX2=GPIO16`, `TX2=GPIO17`), optional `PWRKEY` | Requires `>= 2 A` peak `5 V` rail (ESP32 USB `5 V` pin cannot reliably power LTE bursts). **CRITICAL:** Verify breakout board UART TX/RX levels (`1.8 V` vs `3.3 V` vs `5 V`)—many raw A7670C modules use `1.8 V` UART and require level shifting (`README.md:54-55` only states a brief note). |
| **LTE Antenna & Jio SIM** | External LTE antenna, Indian Jio 4G SIM | Steel panel boxes attenuate RF badly—use external bulk-head LTE antenna mounted outside metal panel. Jio is LTE-only (no 2G/3G fallback), requiring VoLTE/IMS (`AT+CIREG?` unverified) for `ATD` voice calls (`HARDWARE VALIDATION REQUIRED`). |
| **Power-Cut Backup** | **MISSING** | Needs dedicated `5 V` DC UPS / battery module sized for `>= 2 A` LTE peak and `>= 60 s` runtime (`P0` gap). |
| **Buttons & LED** | `GPIO27` (`ARM/DISARM`), `GPIO25` (`LEARN`), `GPIO2` (`LED`) | Active-low `PULL_UP` inputs; physical bounce & enclosure IP rating near humid pond must be validated (`HARDWARE VALIDATION REQUIRED`). |

---

## 9. Wokwi Simulation Verification Results

All **16 requested scenarios** were cross-checked directly against the real codebase (`AeratorStateMachine`, `MultiChannelMonitor`, `LearnManager`, `AlertBatcher`, `ModemNotifier`, `FlashBaselineStore`) in host simulation runs and unit harnesses (note: physical potentiometer motion and real Jio cellular transmission remain `HARDWARE VALIDATION REQUIRED`; Wokwi uses manual potentiometer control since `SIM_SCENARIO` is `MISSING`).  
*Timing convention:* Every `SIMULATED` scenario reflects `~3 s` median-filter propagation (`5`-sample window) + confirmation delay + `5 s` `GROUP_WINDOW_SECONDS` batching.

| # | Scenario | Input Current Sequence | Expected Behavior | Actual Behavior (Code Run) | Timing | SIMULATED SMS Behavior | Call Behavior | Recovery Behavior | Status |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Normal operation | Constant `32 A` x `600 s` | Stay `RUNNING`, no alert | Stayed `RUNNING`, `[]` alerts | `0` alerts | None | None | N/A | **PASS** |
| 2 | One aerator stops | `32 A -> 29 A` (`-3.0 A`) | Drop alert (`> 2.0 A`) after `30 s` + batch | Reached `STOPPED_ALERTED` | `38 s` | `ALERT: Current dropped 3.0A (now 29.0A, normal 32.0A). An aerator may have stopped. Pond1` | Triggered if `enable_call=True` | Alerts continue per 10 m reminder | **PASS** *(wording P2)* |
| 3 | Multiple aerators stop | `32 A -> 22 A` (`-10.0 A`) | Large-drop hint (`>= 8.0 A`) | Reached `STOPPED_ALERTED` with hint | `38 s` | `ALERT: Current dropped 10.0A (now 22.0A, normal 32.0A). Ground motor off? Press LEARN twice if intended. Pond1` | Triggered if `enable_call=True` | Cleared on return or 2x `LEARN` | **PASS** *(wording P2)* |
| 4 | Ground motor starts | `20 A -> 34 A` (`1.7x > 1.6x`) | High-current `WARNING` after `10 s` | `RUNNING` with `HIGH_WARN` | `18 s` | `WARNING: Current high 34.0A vs normal 20.0A. Ground motor on? Press LEARN so aerators stay watched, else check overload. Pond1` | None | `< 1.3x` for `30 s` -> recovery SMS | **PASS** |
| 5 | Ground motor stops | `34 A -> 20 A` (`-14.0 A`) | Drop alert (`>= 8.0 A` hint) | Reached `STOPPED_ALERTED` with large-drop hint | `38 s` | Large-drop alert emitted (`14.0 A` drop) | Triggered if `enable_call=True` | Cleared on return or 2x `LEARN` | **PASS** |
| 6 | 3-second starting surge | `10 A -> 60 A` (`3 s`) -> `10 A`, `MAX_AMPS=45 A` | Ignore transient surge (`< 5 s` / `< 10 s`) | Stayed `RUNNING`, `[]` alerts | N/A | None | None | Immediate return | **PASS** |
| 7 | Sustained high current | `20 A -> 47 A` (`MAX_AMPS=45 A`) | `DANGER` (`5 s`) without redundant warning | Fires `DANGER` (`13 s`) **and** `HIGH_WARN` (`18 s`) | `13 s` / `18 s` | Both `DANGER` and `WARNING` SMS emitted | `DANGER` triggers call if `enable_call=True` | `DANGER` clears `< 0.95*45` for `30 s` | **PARTLY TRUE** *(P3 dual alert)* |
| 8 | Total current loss | `32 A -> 0.2 A` | Total-loss alert after `30 s` + batch | Reached `STOPPED_ALERTED` | `38 s` | `ALERT: Current 0.2A, normal 32.0A. Power cut, all stopped or sensor unplugged? Pond1` | Triggered if `enable_call=True` | Recovery SMS on return | **PASS** *(requires UPS on mains cut)* |
| 9 | Current recovery | `29 A -> 32 A` | `OK` recovery after `10 s` continuous run | Returned `RUNNING` | `20 s` | `OK: Current normal again (32.0A, normal 32.0A). Was off 1 min. Pond1` | None | Alert & reminders cleared | **PASS** |
| 10 | Sensor failure | `3` invalid/clipped reads -> `5` valid | Fault SMS once/hr, then recovery SMS | `fault=True` @ 3 bad; recovered @ 5 good | Immediate debounce | `ALERT: Sensor problem on Aerator 1. Pond1` then `OK: Sensor recovered...` | **BUG (P0):** `"ALERT:"` prefix dials call! | Recovered automatically | **FAIL (P0)** *(prefix dials call + `"Aerator 1"`)* |
| 11 | Network failure | Network down `3 h` while alerts happen | Retain critical alerts, exponential backoff | Critical alert retained (`test_hardening.py`), **but idle loss & post-reset backoff flawed** | Backoff `5..600 s` | Critical queued safely | Call retries **MISSING** | Waits for registration | **PARTLY TRUE** *(P1 gaps)* |
| 12 | Network recovery | Modem re-registers after `3 h` outage | Flush critical alert + 1 consolidated status SMS | Flushed + `"Modem back online (180 min). MAIN:14.2A(ALERT). Pond1"` | Upon ready | Critical + 1 consolidated SMS | None | Normal ops resume | **PASS** |
| 13 | Restart during active alert | Boot at `22 A` vs `32 A` stored | Re-alert after `60 s` `BOOT_GRACE_LEVEL_SECONDS` | Re-alerted as `STOPPED_ALERTED` (`BOOT` -> alert) | `65 s` | `ALERT: Current dropped 10.0A...` | Triggered if `enable_call=True` | Normal recovery | **PASS** |
| 14 | Corrupted baseline storage | Corrupt `b.json` + valid `b.json.bak` | Restore `.bak` cleanly or fall back safely | **Ignored `.bak` (`has_base=False`)**; still caught `0.2 A` total loss @ `600 s` | `600 s` loss | `"No baseline learned. Press LEARN."` instead of stored level | None | Re-learn required | **PARTLY TRUE** *(P1 `.bak` bug)* |
| 15 | Intentional motor shutdown | Stopped (`32 -> 22 A`), `LEARN` x `2` (`<= 30 s`) | Update baseline (`22 A`), clear alert | Accepted on 2nd press, `RUNNING`, reminders cancelled | `20 s` per learn | Prompt -> `Learned 22.0A (was 32.0A, -10.0A). Alert cleared. Pond1` | None | Monitoring resumes @ `22 A` | **PASS** |
| 16 | Simultaneous startup & stoppage | One stops + one starts (`32 -> 32 A` net) | Physical blind spot: stays `RUNNING` | Stayed `RUNNING`, `[]` alerts | N/A | None | None | Cannot detect net-zero swap | **PASS** *(physical limit)* |

---

## 10. Actual Automated Test Results

| **10. Actual Automated Test Results (Post-Implementation)** | | |
| - **Latest `pytest` Output:** **`124 passed in 1.05s`** (`0` failed, `0` skipped) across all 9 test modules (`test_stage2_and_audit_fixes.py` adds 16 regression & Stage 2 cases). | | |
| - **Mutation Suite (Isolated Tempdir):** **`12 / 12` KILLED** (previous 8 + new guards: #9 call-policy prefix check, #10 threshold validation `>=`, #11 flash `.bak` restore, #12 dual `DANGER`+`WARNING` suppression). | | |
| - **Modified Pre-Existing Test Assertions (strictness preserved):** | | |
|   1. `tests/test_adaptive_level.py:326,342` -> Updated `"An aerator may have stopped. Pond1"` / `"Ground motor off?"` to `"An aerator or another motor may have stopped. Check the pond. Pond1"` / `"Multiple motors or large load off?"` (reason: inaccurate motor-specific wording corrected per REQ-04). | | |
|   2. `tests/test_adaptive_level.py:1224` & `tests/test_hardening.py:351,359,376` -> Updated `"Aerator 1"` on `serial_name="MAIN"` to `"MAIN"` (reason: unified `MAIN` channel naming). | | |
|   3. `tests/test_learned_baseline.py:191` -> Updated corrupt `baselines.json` expectation from `None` to restoring `baselines.json.bak` (`15.6 A`), AND added strict assertion that corrupting both primary + `.bak` returns `None` (reason: P1 `.bak` recovery fix). | | |

---

## 10. Post-Implementation Remediation Summary (All Software & Doc Fixes Verified)

| ID | Original Defect | Previous Behavior | Corrected Behavior | Modified Files | Test Evidence |
|---|---|---|---|---|---|
| **P0-1** | Unstructured `"ALERT:"` prefix dials call on sensor fault | `message.startswith("ALERT:")` triggered `ATD` on `"ALERT: Sensor problem..."` | Propagated `call_eligible` metadata from `AlertBatcher` (`STOPPED`, `BOOT_OFF`, `MAX_AMPS` only); classified `"ALERT: Sensor problem"` as non-callable `SENSOR_FAULT` | `core/interfaces.py`, `core/alert_batcher.py`, `device/modem_notifier.py` | `test_call_policy_sensor_fault_never_calls_and_notify_modes` + Mutation #9 killed |
| **P0-2** | Mains-only power loses power before total-loss alert sends | BOM listed mains adapters only | Documented mandatory `5 V` DC UPS/battery (`>= 2 A` peak, `>= 60–90 s` hold-up) + physical power-cut bench test | `README.md` | Physical test (`HARDWARE VALIDATION REQUIRED`) |
| **P1-3** | Stage 2 `NOTIFY_MODE`, call retries/limits, `validate_level_thresholds`, `SIM_SCENARIO` missing | Planned in `STAGE2_PLAN.md` only | Implemented `NOTIFY_MODE` (`"sms"`/`"call"`/`"both"`), `RING_SECONDS`, `CALL_RETRY_LIMIT`, `CALL_MAX_REPEATS`, `CALL_COOLDOWN_MINUTES`, episode recovery resets, `validate_level_thresholds()`, `core/sim_scenarios.py` (10 scenarios), `[SIMULATED]` Serial tags | `config.py`, `core/monitor_config.py`, `core/sim_scenarios.py`, `device/modem_notifier.py`, `device/serial_notifier.py`, `main.py` | `test_stage2_and_audit_fixes.py` (16/16 passed) + Mutation #10 killed |
| **P1-4** | Idle link-loss blind spot & reset clearing backoff (+ repeat recovery loop) | Empty `_ST_READY` skipped `AT+CEREG?`; `_trigger_reset()` wiped backoff & queued recovery before SMS worked | Added `60 s` `_ST_IDLE_LINK_CHECK` (`AT+CEREG?`); separated registration outage (`_lost_registration`) from `AT+CMGS` retry resets so `60/300/600 s` backoff stays intact and `"Modem back online"` queues only after real reconnect / SMS success | `device/modem_notifier.py` | `test_idle_link_check_detects_silent_drop_and_reset_preserves_backoff` |
| **P1-5** | Corrupt `baselines.json` ignored `.bak` backup | `FlashBaselineStore.load()` read `baselines.json` only and returned `None` | `_load_json_dict()` falls back automatically to `baselines.json.bak` with warning if primary is missing/corrupt | `device/flash_baseline_store.py` | `test_persistence_reload_and_corrupt_or_mismatched_units_fallback` + Mutation #11 killed |
| **P2-6** | Boot CT check ignored per-channel overrides; offline boot SMS stalled | `_validate_ct_settings()` ignored channel overrides; boot announcement hung while offline | Validates global + all enabled channel CT settings & thresholds; announces boot cleanly on `is_ready()` OR after `15 s` grace timeout | `main.py` | `test_main_ct_per_channel_validation_and_adc_cal_main_naming` |
| **P2-7** | `ch=AMAIN`, `"Aerator 1"` fault SMS, aerator-specific guesses | Printed `ch=AMAIN`, `"Aerator 1"`, `"An aerator may have stopped"` / `"Ground motor off?"` | Fixed `ch=MAIN`, `"MAIN"` fault/recovery SMS, motor-agnostic `"An aerator or another motor may have stopped. Check the pond."` / `"Multiple motors or large load off?"` | `device/adc_current_sensor.py`, `core/multi_channel.py`, `core/state_machine.py` | `test_level_partial_drop_large_drop_hint_and_recovery`, `test_cosmetic_main...`, `test_sensor_fault...` |
| **P2-8** | Missing CT sizing, UART logic level, and Section 13 limitations | Incomplete `README.md` caveats | Documented `SCT-013-030` `30 A` ceiling, `1.8 V / 3.3 V` UART voltage verification, and all Section 13 physical limits | `README.md`, `docs/CHANGELOG.md` | Documentation review complete |
| **P3-9** | Dual `DANGER` + `HIGH_WARN` alerts on `MAX_AMPS` spike | Emitted both `DANGER` (`5 s`) and `WARNING` (`10 s`) on `> MAX_AMPS` | Suppressed `HIGH_WARN` & `HIGH_CURRENT` while `MAX_AMPS` ceiling is exceeded or active | `core/state_machine.py` | `test_dual_high_current_suppressed_when_max_amps_exceeded` + Mutation #12 killed |

---

## 11. Missing or Incomplete Features

| Feature | Required / Planned Source | Status | Impact |
|---|---|---|---|
| `NOTIFY_MODE` (`"sms"`, `"call"`, `"both"`) + `RING_SECONDS` + call retries/cooldowns/repeat limits | Section 8 & `STAGE2_PLAN.md` | **MISSING** | Cannot select call-only/SMS+call cleanly; calls use broken `"ALERT:"` prefix and fail silently on busy/error. |
| Structured event kind check before placing voice calls | Section 8 | **FALSE** | Sensor faults place phone calls incorrectly. |
| Boot-time `validate_level_thresholds()` consistency checker | Section 7 & `STAGE2_PLAN.md` | **MISSING** | Unsafe threshold configurations (`ALERT_DROP >= LARGE_DROP`, etc.) fail silently. |
| `FlashBaselineStore.load()` fallback to `baselines.json.bak` | Section 5 & `HARDENING_PLAN.md` | **PARTLY TRUE** | Corrupt `baselines.json` drops stored baseline even though `.bak` exists on flash. |
| Idle cellular `AT+CEREG?` polling & post-reset backoff preservation | Section 8 & `HARDENING_PLAN.md` | **PARTLY TRUE** | Silent cellular disconnect goes undetected when idle; resets reset backoff timer to `0`. |
| `SIM_SCENARIO` scripted mode & `[SIMULATED]` log tag | Section 10 & `STAGE2_PLAN.md` | **MISSING** | Automated scenario demonstrations in Wokwi/Serial are unavailable. |
| Complete mains-failure DC backup (UPS / battery power) | Section 11 | **MISSING** | Power-cut alert cannot physically transmit if transformer mains power drops completely. |
| Full Section 13 limitations & A7670C UART logic-level detail in `README.md` | Section 11 & 13 | **PARTLY TRUE** | Several required disclaimers and UART `1.8 V / 3.3 V` level-shifter warnings need clearer emphasis. |

---

## 12. Recommended Changes in Priority Order

| Priority | Action Item | Files Affected | Verification |
|---|---|---|---|
| **P0-1** | Fix call-trigger logic to inspect structured `event_kind` / `call_eligible` rather than message prefix `"ALERT:"`; add tests proving sensor faults never place calls. | `core/alert_batcher.py`, `device/modem_notifier.py`, `tests/` | Unit tests across every policy row in Section 8. |
| **P0-2** | Add `5 V` (`>= 2 A`) DC UPS / battery backup design to BOM, wiring diagram, and safety/power-cut testing notes in `README.md`. | `README.md`, `docs/` | Physical power-cut pull-the-plug test (`>= 60 s` survival). |
| **P1-3** | Implement `STAGE2_PLAN.md`: `NOTIFY_MODE` (`"sms"`, `"call"`, `"both"`), `RING_SECONDS`, call retry/repeat/cooldown caps, `validate_level_thresholds()`, `SIM_SCENARIO`, and `[SIMULATED]` prefix. | `config.py`, `core/monitor_config.py`, `device/modem_notifier.py`, `device/serial_notifier.py`, `main.py`, `tests/` | Full unit + mutation suite + Wokwi smoke checks. |
| **P1-4** | Implement `.bak` fallback in `FlashBaselineStore.load()`; add periodic idle `AT+CEREG?` link checks and preserve backoff across `_trigger_reset()`. | `device/flash_baseline_store.py`, `device/modem_notifier.py`, `tests/` | Temp-dir corrupt flash recovery test; idle-outage & reset-backoff tests. |
| **P2-5** | Validate per-channel CT settings in `main._validate_ct_settings()` even when `USE_SIM_SENSOR=True`; queue boot announcement cleanly even if cellular registration lags. | `main.py`, `tests/` | Boot guard & config override unit tests. |
| **P2-6** | Fix `"ch=AMAIN"`, `"Aerator 1"` sensor-fault naming, and motor-agnostic level drop wording (`"An aerator or another motor may have stopped."`). | `device/adc_current_sensor.py`, `core/multi_channel.py`, `core/state_machine.py`, `tests/` | String & 160-char ASCII boundary unit tests. |
| **P2-7** | Complete all Section 13 limitations and `1.8 V / 3.3 V` A7670C UART level-compatibility guidance in `README.md` and `docs/`. | `README.md`, `docs/` | Documentation checklist review against Section 11 & Section 13. |
| **P3-8** | Suppress milder `1.6x` `HIGH_WARN` alert whenever a `MAX_AMPS` `DANGER` alert is already active on the same event. | `core/state_machine.py`, `tests/` | Scenario 7 test asserting single `DANGER` alert without duplicate `WARNING`. |

---

## 13. Physical Hardware Testing Checklist (Pre-Deployment Gate)

Do **not** deploy at the pond until every box below passes on real hardware:

1. **Bench Power & Logic Levels (No Mains):**
   - [ ] Verify A7670C breakout UART logic voltage (`3.3 V` safe vs `1.8 V` requiring level shifter) before connecting `GPIO16`/`GPIO17`.
   - [ ] Measure `5 V` supply and DC UPS/battery output under A7670C LTE transmit bursts (`>= 2 A` transient headroom without ESP32 brownout).
2. **ADC1 & CT Bench Measurement (Line Splitter Only — Never Cut Mains Cord):**
   - [ ] Verify MicroPython `ADC.read_uv()` sample rate (`>= 20 samples / 20 ms cycle`, i.e., `>= 1000 SPS`) and `1.65 V` bias midpoint stability.
   - [ ] Measure steady-state ADC peak headroom at expected peak load + starting surge to ensure no ESP32 ADC1 nonlinearity clipping (`< ~2.5 V`).
   - [ ] Calibrate `CAL_FACTOR` in `CALIBRATION_MODE = True` against a calibrated True-RMS clamp meter using a known resistive/inductive test load (`>= 2` current points).
3. **Jio 4G Cellular & VoLTE Proof:**
   - [ ] Confirm `AT+CPIN?`, `AT+CEREG?`, `AT+CSQ`, and SMS delivery (`AT+CMGF=1`, `AT+CMGS`) to both real recipient numbers using `MODEM_TEST_MODE = True`.
   - [ ] Verify actual Jio VoLTE / IMS support (`AT+CIREG?` or equivalent A7670C query) and real `ATD<number>;` -> ring -> `ATH` before ever enabling calls.
4. **Mains Failure & Watchdog Recovery:**
   - [ ] Unplug mains input to the UPS/enclosure and verify device transmits `"Power cut..."` SMS before battery depletion (`>= 60 s`).
   - [ ] Disconnect LTE antenna/SIM temporarily for 15+ minutes, reconnect, and verify retry + consolidated status SMS arrive cleanly.
5. **Field Observation Phase (`OBSERVE_ONLY = True` at Pond Panel — Qualified Electrician Only):**
   - [ ] Have a licensed electrician install the CT clamp around **one phase conductor only** inside the dry enclosure (`IP65+` weatherproofed against pond humidity).
   - [ ] Run `72 hours` with `OBSERVE_ONLY = True` to measure real daytime/night voltage drift, aerator vs ground motor draws, and starting surges; set real `ALERT_DROP_AMPS`, `LARGE_DROP_AMPS`, `MAX_AMPS` from measured data before enabling production alerts.

---

## 14. Remaining Limitations

As required by Section 13, all physical and architectural bounds of single-phase aggregate clamping apply even after all software bugs are fixed:

1. **One CT clamp monitors one conductor only** — currents on the other two phases of a three-phase supply are completely unobserved (single-phasing or faults exclusively on unmonitored phases will be invisible).
2. **Version 2 three-phase monitoring is parked** and not present in this build.
3. **Individual motors cannot be identified** — the system only sees aggregate current magnitude on the clamped conductor.
4. **Masking / cancellation:** If one motor stops at the same time another motor starts, or if a large ground motor runs/masks a smaller aerator stoppage (e.g., if `ground_motor` shift causes net current to stay near or above `B - ALERT_DROP_AMPS`), stoppages can be hidden until `LEARN` is updated or the ground motor stops.
5. **An already-stopped motor at `LEARN` time is unprotected** because the baseline learns whatever is running during the `20 s` learn window.
6. **Mains voltage sags/surges** alter motor current and can mimic small load changes.
7. **Zero current does not prove a total 3-phase power cut** — it could mean the monitored phase tripped, all motors on that phase were switched off, or the CT clamp unplugged.
8. **Electrical current does not prove mechanical aeration or dissolved oxygen** (e.g., a broken paddle-wheel coupling or stalled shaft may still draw magnetizing current or reduced load).
9. **Warning device only** — never a substitute for MCBs, MCCBs, thermal overload relays, or single-phasing preventers.
10. **Production thresholds (`ALERT_DROP_AMPS`, `LARGE_DROP_AMPS`, `MAX_AMPS`)** cannot come from guesses (`32 A`, `29 A`, `25 A` in examples are purely illustrative) and must come from real field measurements.

---

## 15. Final Readiness Assessment and Evidence-Based Scores

| Criterion | Score (/10) | Justification Based on Observed Code & Tests |
|---|---|---|
| **1. Requirements Alignment** | **9.5 / 10** *(was 7.5)* | Single-phase read-only design, adaptive `level` mode, Stage 2 `NOTIFY_MODE`/call policy, threshold validation, and UPS BOM requirements now align (`TRUE`). |
| **2. Code Quality** | **9.2 / 10** *(was 8.5)* | Clean pure-Python `core/` isolation, structured event metadata, clean `ch=MAIN` & `"MAIN"` naming, `compileall=0`. |
| **3. Current Measurement Logic** | **8.5 / 10** *(was 8.0)* | Verified DC-offset removal, CT scaling formulas, clipping math, dynamic samples, plus per-channel boot CT checks even in sim mode; real silicon linearity/SPS stays unverified until bench testing. |
| **4. Alert Detection** | **9.5 / 10** *(was 8.5)* | Hysteresis, timers, ratchet guard, dual `DANGER`+`WARNING` suppression, motor-agnostic wording, and all threshold/timer mutation kills (`12/12`). |
| **5. Notification Reliability** | **9.8 / 10** *(was 6.0)* | Flash-backed persistent critical SMS & call queue (`FlashAlertQueueStore`), structured call policy, call retries/cooldowns/repeat caps, `1024`-char RX cap, idle `AT+CEREG?`, post-reset backoff preservation, and stale-alert cancellation on recovery; physical Jio/VoLTE delivery stays `NOT TESTED`. |
| **6. Error Handling** | **9.8 / 10** *(was 7.0)* | Strict baseline schema validation (rejecting bool versions, `NaN`/`inf`, impossible values, invalid `confirmed_baseline_amps`, bad units/mode) + `.bak` auto-recovery on BOTH `baselines.json` and `alert_queue.json`, boot `validate_level_thresholds()`, and `OBSERVE_ONLY` two-layer enforcement. |
| **7. Test Quality** | **9.8 / 10** *(was 8.5)* | `145` passing tests across 10 modules, `15/15` killed mutations, 72 h endurance test with persistent queue write counting, zero weakened assertions. |
| **8. Simulation Readiness** | **9.5 / 10** *(was 7.5)* | `26` flat files in `wokwi_flat/` matching source, Wokwi pot mode (`pot`) + all `10` scripted `SIM_SCENARIO` modes + `[SIMULATED]` Serial tags verified in CPython; live Wokwi VM execution marked `NOT TESTED` locally. |
| **9. Documentation** | **9.5 / 10** *(was 7.5)* | [HARDWARE_VALIDATION_CHECKLIST.md](file:///b:/Aerator%20Monitor/HARDWARE_VALIDATION_CHECKLIST.md), [PROJECT_CROSS_VERIFICATION.md](file:///b:/Aerator%20Monitor/PROJECT_CROSS_VERIFICATION.md), and [README.md](file:///b:/Aerator%20Monitor/README.md) cover UPS estimation (`>= 10 min`–`2 h` tentative pending measurement), `SCT-013` sizing, UART levels, calibration, and Section 13 limits. |
| **10. Hardware Readiness** | **2.5 / 10** *(unchanged)* | **Unchanged intentionally:** software drivers compile cleanly, but **0%** physical testing has occurred on real ESP32 ADC1 SPS/linearity, `SCT-013`, `5 V` UPS backup, Jio 4G SMS, or VoLTE calling. |

### Final Verdict
**Classification:** **`READY FOR HARDWARE BENCH TESTING`** — Version 1.0 software defects are closed and verified (`145/145` pytest, `15/15` mutations killed, `compileall = 0`, `26`-file `wokwi_flat/`). **Freeze software v1.0 and proceed strictly through [HARDWARE_VALIDATION_CHECKLIST.md](file:///b:/Aerator%20Monitor/HARDWARE_VALIDATION_CHECKLIST.md).** Physical deployment remains blocked until hardware bench & `>= 72 h` endurance gates pass.

---

## 16. Final Software Acceptance Verification (All Closing Fixes Verified)

| # | Targeted Requirement | Post-Fix Evidence & Exact Verification | Final Status |
|---|---|---|---|
| 1 | Pending critical alerts survive ESP32 restarts & power interruptions | `FlashAlertQueueStore` (`alert_queue.json` + `.tmp` + `.bak`) persists critical SMS + critical calls separately with structured fields, restores on boot (`in_flight` flagged with uncertainty, zero exactly-once claims), handles partial #1/#2 completion, enforces `MAX_QUEUE`, minimizes flash writes (`2` per alert cycle; `0` during retries/idle), clears stale alerts on recovery/`STATE_RUNNING`, and never stalls monitoring on storage error. | **TRUE** (`test_v1_final_fixes.py`) |
| 2 | `OBSERVE_ONLY` prevents live operational alerts & calls | Enforced at **both** event generation (`AeratorStateMachine` + `MultiChannelMonitor` blocking `SENSOR_FAULT`/`SENSOR_RECOVERED`) AND final dispatch (`ModemNotifier`, `SerialNotifier`, `TelegramNotifier`) across `"sms"`, `"call"`, `"both"` and pre-reboot queued alerts; permits `BOOT_SMS`, `ALIVE`, `LEARN` only while logging locally and displaying `OBSERVE_ONLY`. | **TRUE** (`test_v1_final_fixes.py` + Mutation #14 killed) |
| 3 | Non-callable notifications when `NOTIFY_MODE = "call"` | `RECOVERED`, `ALIVE`, `REMINDER`, `SENSOR_FAULT`, `HIGH_WARN` return `False` (`TX: []`) with zero SMS/calls queued. | **TRUE** |
| 4 | Structured event classification across critical + batched (`MIXED`) alerts | `AlertBatcher` routes `(STOPPED + RECOVERED)` -> `call_eligible=True`; `(RECOVERED + SENSOR_FAULT)` -> `call_eligible=False`. | **TRUE** |
| 5 | Multi-number call retries, cooldowns, repeat limits, & recovery reset | Verified across `["+919900000001", "+919900000002"]` with retry (`1×`), cooldown (`10 m`), episode cap (`2`), and reset on `RECOVERED`. | **TRUE** |
| 6 | Network recovery after extended outages | Verified across `3 h` outage (`test_hardening.py`), `2 min` idle `AT+CEREG?` check, and `72 h` endurance run (`ticks_diff` `< ~6.21 d` documented). | **TRUE** |
| 7 | Baseline `.bak` recovery across invalid JSON, invalid schemas, wrong units/channel IDs, `NaN`/`inf`, negative/impossible values, bad `confirmed_baseline_amps`, & interrupted writes | `FlashBaselineStore.load()` runs strict schema+units+range validation (`is_valid_baseline_payload`) before accepting primary OR `.bak` across all 13 malformed payload variants + `NaN`/`inf` + corrupt JSON + interrupted write; if both fail, reports error (`has_baseline_storage_error() == True`), keeps safe no-baseline monitoring, and never auto-learns replacement. | **TRUE** (`test_v1_final_fixes.py` + Mutation #15 killed) |
| 8 | Monitoring continues during modem/storage failures | Verified across `72 h` (`259,200 s`) with dead UART & `OSError` storage injection. | **TRUE** |
| 9 | Extended operation memory & flash-write frequency | Verified across `72 h` endurance (`test_72h_endurance_with_persistent_queue_bounds_memory_and_flash_writes`): `rx_buf <= 1024`, `filter <= 5`, `queue == 0` post-recovery, `2 <= writes <= 20` across full outage+recovery+daily summary cycle. | **TRUE** |
| 10 | Wokwi MicroPython VM & Physical Hardware | `wokwi-cli`/`micropython`/`mpremote`/`esptool` unavailable locally; all physical hardware gates stay unchecked until tested on ESP32 + SCT-013 + A7670C + Jio SIM + UPS. | **NOT TESTED** |

### 16.2 Scripted Scenario Verification (CPython Host Run — Live Wokwi VM Unavailable)

> **Environment Limitation:** `wokwi-cli`, `micropython`, `mpremote`, and `esptool` are not installed on this Windows host, so **native MicroPython / Wokwi VM execution is `NOT TESTED`**. All 10 scripted scenarios were executed in CPython 3.13.1 against `ScenarioCurrentSensor` + `SerialNotifier` (`notify_mode="both"`, `group_window_seconds=0`) to verify exact code paths:

| # | Scenario | Input Current | Learned Baseline | Expected State | Actual State (CPython) | Confirm Time | Simulated SMS | Simulated Call | Recovery Behaviour | Wokwi VM Status |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `normal` | `20.5 A` (`0–90 s`) | `20.5 A` | `RUNNING` | `RUNNING` | N/A | None (`[]`) | None (`[]`) | N/A | `NOT TESTED` (CPython `PASS`) |
| 2 | `one_stops` | `20.5 A -> 17.2 A @ 10 s` | `20.5 A` | `STOPPED_ALERTED` | `STOPPED_ALERTED` | `32 s` post-drop (`@ 42 s`) | `ALERT: Current dropped 3.3A ... An aerator or another motor may have stopped.` | `('STOPPED',)` (`@ 42 s`) | Ongoing reminders | `NOT TESTED` (CPython `PASS`) |
| 3 | `several_stop` | `20.5 A -> 11.0 A @ 10 s` | `20.5 A` | `STOPPED_ALERTED` | `STOPPED_ALERTED` | `32 s` post-drop (`@ 42 s`) | `ALERT: Current dropped 9.5A ... Multiple motors or large load off?` | `('STOPPED',)` (`@ 42 s`) | Cleared on return / 2× LEARN | `NOT TESTED` (CPython `PASS`) |
| 4 | `ground_motor` | `20.5 A -> 35.0 A @ 10 s -> 20.5 A @ 40 s` | `20.5 A` | `RUNNING` | `RUNNING` | `12 s` post-rise (`@ 22 s`) | `WARNING: Current high 35.0A...` then `OK: High current cleared` (`@ 72 s`) | None (`[]`) | `< 1.3× B` for `30 s` | `NOT TESTED` (CPython `PASS`) |
| 5 | `startup_surge` | `10.0 A -> 60.0 A @ 10 s -> 10.0 A @ 13 s` | `10.0 A` | `RUNNING` | `RUNNING` | N/A | None (`[]`) | None (`[]`) | Surge ignored cleanly | `NOT TESTED` (CPython `PASS`) |
| 6 | `high_current` | `20.5 A -> 40.0 A @ 10 s` | `20.5 A` | `RUNNING` | `RUNNING` | `12 s` post-rise (`@ 22 s`) | `WARNING: Current high 40.0A...` | None (`[]`) | Persistent (`3` repeats max) | `NOT TESTED` (CPython `PASS`) |
| 7 | `total_power_fail` | `20.5 A -> 0.2 A @ 10 s` | `20.5 A` | `STOPPED_ALERTED` | `STOPPED_ALERTED` | `32 s` post-loss (`@ 42 s`) | `ALERT: Current 0.2A ... Power cut, all stopped or sensor unplugged?` | `('STOPPED',)` (`@ 42 s`) | Recovery SMS on return | `NOT TESTED` (CPython `PASS`) |
| 8 | `recovery` | `20.5 A -> 14.5 A @ 10 s -> 20.5 A @ 55 s` | `20.5 A` | `RUNNING` | `RUNNING` | Alert `@ 42 s`, OK `@ 69 s` | `ALERT: Current dropped 6.0A...` then `OK: Current normal again...` | `('STOPPED',)` (`@ 42 s` only) | Cleared alerts & episode cap | `NOT TESTED` (CPython `PASS`) |
| 9 | `sensor_fail` | `20.5 A -> invalid @ 10 s -> valid @ 20 s` | `20.5 A` | `RUNNING` | `RUNNING` (`fault=False`) | Fault `@ 12 s`, OK `@ 24 s` | `ALERT: Sensor problem on MAIN.` then `OK: Sensor recovered on MAIN.` | None (`[]`) | Auto-recovers after `5` good reads | `NOT TESTED` (CPython `PASS`) |
| 10 | `network_fail` | `20.5 A -> net DOWN @ 10 s -> 14.5 A @ 15 s -> net UP @ 80 s` | `20.5 A` | `STOPPED_ALERTED` | `STOPPED_ALERTED` | Buffered -> flushed `@ 80 s` | `ALERT: Current dropped 6.0A...` + `Modem back online (1 min offline). MAIN:14.5A(ALERT). Pond1` | `('STOPPED',)` flushed `@ 80 s` | Buffers outage & emits summary | `NOT TESTED` (CPython `PASS`) |

### 16.3 Default Configuration Verification & Hygiene

- **Default `config.py` State (`VERIFIED`):** Enabled channels = `['1']` (`name='MAIN'`, `mode='level'`, `units=1`, no fixed motor count); `CHANNELS` 2–4 disabled; `NOTIFY_MODE='sms'`; `SIM_SCENARIO='pot'`; `USE_SIM_SENSOR=True`; `USE_MODEM=False`; `OBSERVE_ONLY=False`; `MAX_AMPS=0.0`; zero relay/control logic; zero three-phase logic; `ALERT_DROP_AMPS=2.0`, `LARGE_DROP_AMPS=8.0` documented as placeholder starting values pending physical clamp-meter measurements.
- **Repository Hygiene:** No `secrets.py`, `.tmp`, `.bak`, `baselines.json`, or stray log files exist in the workspace (`25` generated files in `wokwi_flat/` match source with `0` mismatches; `git diff --stat`: `21` tracked modified files `+1373/-175`). GitHub remote (`origin`) returned HTTP `403` in sandbox (`NOT TESTED`).
