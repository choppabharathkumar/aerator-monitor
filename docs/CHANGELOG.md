# Changelog — Aerator Monitor

## [1.0.0] - Version 1.0 Release Freeze (`READY FOR HARDWARE BENCH TESTING`)
### Added
- `device/flash_alert_queue_store.py` & `core/interfaces.py` (`IAlertQueueStore`): Flash-backed persistent critical alert & call queue (`ALERT_QUEUE_FILE = "alert_queue.json"`) preserving structured metadata, SMS vs call attempts, uncertain `in_flight` state, bounded storage (`<= 16` items), minimal dirty-only flash writes, and storage-error isolation.
- `tests/test_v1_final_fixes.py`: 21 regression & 72-hour endurance tests covering crash/power-loss queue recovery, partial completion, interrupted writes, `.bak` fallback, two-layer `OBSERVE_ONLY` suppression across all 3 notify modes, all 13 malformed baseline schemas + `NaN`/`inf` + both-corrupt safe fallback, and persistent queue flash-write bounds.
- `HARDWARE_VALIDATION_CHECKLIST.md` & `PROJECT_CROSS_VERIFICATION.md`: Complete bench/panel/field physical validation protocol (with bottom-up UPS hold-up estimation marked pending measurement) and final software audit report (`145/145` pytest, `15/15` mutations killed, `26` flat `wokwi_flat/` files).

### Fixed
- `device/modem_notifier.py`, `device/serial_notifier.py`, `device/telegram_notifier.py`, `core/multi_channel.py`, `main.py`: Enforced `OBSERVE_ONLY` at both event-generation (blocking `SENSOR_FAULT`/`SENSOR_RECOVERED` in `MultiChannelMonitor`) and final dispatch layers (including purging pre-reboot queued operational items); cancelled stale un-transmitted alerts/calls upon recovery or `STATE_RUNNING`.
- `core/baseline_store.py` & `device/flash_baseline_store.py`: Enforced full strict baseline schema validation (`is_valid_baseline_payload`) before accepting primary OR `.bak` files; consolidated atomic JSON write & validated backup recovery helpers; added safe error status reporting (`has_baseline_storage_error()`) when both files fail.
- `.gitignore`, `README.md`: Excluded `alert_queue.json*`, `*.tmp`, and `*.bak` from Git; documented Version 1.0 release freeze status and remaining hardware `NOT TESTED` gates (actual Wokwi VM execution, real CT calibration, real SMS, VoLTE calls, backup power sizing, and physical endurance).

## [0.9.0] - Stage 2 Controls, Audit Fixes & Physical Limitation Docs (Hardware Validation Pending)
### Added
- `core/sim_scenarios.py`: Pure-Python scripted single-channel simulation engine (`ScenarioCurrentSensor` + `SimNetworkLinkNotifier`) covering all 10 Stage 2 scenarios (`normal`, `one_stops`, `several_stop`, `ground_motor`, `startup_surge`, `high_current`, `total_power_fail`, `recovery`, `sensor_fail`, `network_fail`).
- `config.py` & `core/monitor_config.py`: `NOTIFY_MODE` (`"sms"` default, `"call"`, `"both"`), `RING_SECONDS = 15`, `CALL_RETRY_LIMIT = 1`, `CALL_MAX_REPEATS = 2`, `CALL_COOLDOWN_MINUTES = 10`, `SIM_SCENARIO = "pot"`, `resolve_notify_mode()`, and `validate_level_thresholds()` boot consistency checker with single-line `[Thresholds]` summary.
- `tests/test_stage2_and_audit_fixes.py`: 16 regression & Stage 2 tests covering structured call policy, `NOTIFY_MODE`, call retries/cooldowns/repeat limits, idle `AT+CEREG?` link checks, post-reset backoff preservation, dual `DANGER`+`WARNING` suppression, per-channel CT validation, `ch=MAIN` logging, boot threshold validator, and all 10 scripted `SIM_SCENARIO` runs.

### Fixed
- `core/interfaces.py`, `core/alert_batcher.py`, `device/modem_notifier.py`: Replaced unstructured `"ALERT:"` prefix call trigger with explicit `call_eligible` metadata (`STOPPED`, `BOOT_OFF`, `MAX_AMPS` only — sensor faults never place phone calls). Added `NOTIFY_MODE` routing, call retry (`CALL_RETRY_LIMIT`), duplicate-call cooldown, episode repeat cap with recovery/disarm reset, periodic idle `AT+CEREG?` link check, and post-reset backoff preservation when cellular registration remains active.
- `device/flash_baseline_store.py`: Implemented `load()` fallback to `baselines.json.bak` when primary `baselines.json` is missing or corrupt.
- `core/state_machine.py`, `core/multi_channel.py`, `device/adc_current_sensor.py`, `device/serial_notifier.py`, `main.py`: Suppressed redundant `1.6x` `HIGH_WARN` when `MAX_AMPS` ceiling is exceeded/active; updated level-drop wording (`"An aerator or another motor may have stopped. Check the pond."` / `"Multiple motors or large load off?"`); fixed `"ch=MAIN"` and `"MAIN"` sensor fault SMS naming; added `[SIMULATED]` Serial tags, per-channel CT validation in sim mode, and 15 s boot registration grace before queuing `BOOT_SMS`.
- `README.md` & `PROJECT_CROSS_VERIFICATION.md`: Documented required `5 V` DC UPS/battery backup (`>= 2 A`, `>= 60–90 s`), `SCT-013` sizing, A7670C UART logic-level verification (`1.8 V / 3.3 V`), Stage 2 flags, Section 13 single-phase limits, and post-fix verification results (`124` tests passed, `12/12` mutations killed; hardware validation still pending).
- `tests/test_adaptive_level.py`, `tests/test_hardening.py`, `tests/test_learned_baseline.py`: Updated assertions for corrected motor-agnostic drop text, `"MAIN"` fault text, and `.bak` restore behaviour.

## [0.8.0] - Reliability Hardening & CI Workflow
### Added
- `device/modem_notifier.py`: Queue coalescing by `(kind, channel, number)`, strict priority eviction (never drops `STOPPED`/`DANGER`/total-loss for `REMINDER`/info), critical exponential backoff (`5s, 15s, 60s, 5m, 10m` cap), consolidated offline recovery SMS callback, and `MAX_RX_BUF = 1024` software buffer cap.
- `core/rms_math.py` & `device/adc_current_sensor.py`: `CT_TYPE` (`"current_output"` / `"voltage_output"`), `CT_FULLSCALE_AMPS`/`CT_FULLSCALE_VOLTS`, boot CT validation & `MAX_AMPS` clip warning, `2%` near-rail `"saturated"` detection, and rate-based minimum sample count on every read (including 1st).
- `core/learn_manager.py` & `core/multi_channel.py`: Flash save verification + `"Baseline NOT saved to flash"` alert + 60 s retry + `|UNSAVED` status; sensor fault debounce (`3`), `SENSOR_RECOVERED` (`5`), and 1/hr cooldown.
- `config.py`, `core/monitor_config.py`, `core/state_machine.py`, `main.py`: `BOOT_SMS = True` with `machine.reset_cause()` mapping, and `BOOT_GRACE_LEVEL_SECONDS = 60` for mid-alert restarts.
- `.github/workflows/tests.yml`: CI workflow running `pytest`, `build_wokwi_flat.py`, and `compileall`.
- `tests/test_hardening.py`: 6 comprehensive hardening tests (`RH-01`..`RH-06`).

### Changed
- `README.md` & `docs/`: Fixed `SCT-013-030` `"voltage_output"` config example, documented `BOOT_SMS`, marked `TelegramNotifier` clearly as **EXPERIMENTAL**, and updated SDLC docs.
- `tests/test_adaptive_level.py`, `tests/test_learned_baseline.py`, `tests/test_phase3_drivers.py`: Adjusted debounced fault sample counts (3 bad / 5 good) and updated retry-give-up test to use an informational `"OK:"` payload.

## [0.7.3] - Cosmetic Status Line & Boot Output Cleanup
### Changed
- `config.py`, `core/monitor_config.py`, `main.py`: Added stable internal `"id"` (`"1"`..`"4"`) matching `baselines.json` keys and optional `"name"` (default `"MAIN"` for Channel 1 level mode) used for Serial/status lines while keeping SMS wording unchanged.
- `core/multi_channel.py` & `core/state_machine.py`: Serial status line now shows enabled channels only (e.g. `"MAIN: 20.5A (RUN) | Pond: Pond1"` for single level channel, `"A1/A2/..."` when >1 channel enabled, keeping `NO_BASE`, `LEARNING`, `BOOT<X.XA`, `FAULT` suffixes). Boot prints list only enabled channels plus `"Disabled channels hidden: <N>"`.
- `README.md`, `tests/test_multi_channel.py`, `tests/test_fast_start_and_overload.py`, `tests/test_adaptive_level.py`: Documented optional future Channel 2 ground-motor clamp; updated status/boot assertions and added `AL-24` & `AL-25` (including legacy `baselines.json` load compatibility).

## [0.7.2] - Level-Mode High-Current Warning, `MAX_AMPS` Ceiling & Pre-Learn Alert Flush
### Added
- `config.py` & `core/monitor_config.py`: `HIGH_WARN_FRACTION=1.6`, `HIGH_WARN_SECONDS=10`, `HIGH_WARN_RECOVER_FRACTION=1.3`, `HIGH_WARN_RECOVER_SECONDS=30`, `HIGH_WARN_REPEAT_MINUTES=10`, `HIGH_WARN_MAX_REPEATS=3`, `MAX_AMPS=0.0`, `MAX_AMPS_SECONDS=5`, `MAX_AMPS_RECOVER_FRACTION=0.95`, `MAX_AMPS_RECOVER_SECONDS=30`, `MAX_AMPS_REPEAT_MINUTES=10`, `MAX_AMPS_MAX_REPEATS=6`, `MAX_AMPS_RECOVER_COOLDOWN_MINUTES=10`.
- `core/state_machine.py` & `core/multi_channel.py`: Level-mode `> 1.6*B` (`10 s`) warning superseding the mild `1.3x` notice (3 repeats @ 10 min, recovery `< 1.3*B` for 30 s), `MAX_AMPS` ceiling with/without baseline (`0.95*MAX_AMPS` 30 s hysteresis + 10 min recovery cooldown), and boot/daily `"MAX_AMPS: not set"` notices when `MAX_AMPS == 0.0`.
- `core/alert_batcher.py` & `core/learn_manager.py`: Public `flush_now(kinds=...)` flushing already-confirmed `STOPPED_ALERTED` alerts immediately before `LEARN` starts (never `STOP_PENDING`).
- `README.md` & `tests/test_adaptive_level.py`: Documented setting `MAX_AMPS`, added 5 comprehensive tests (`AL-19`..`AL-23`) + mutation checks on `1.6`, `10 s`, `MAX_AMPS`, and `0.95` hysteresis.

## [0.7.1] - Level-Mode LEARN During Active Alerts (Bug Fix)
### Fixed
- `core/learn_manager.py` & `core/multi_channel.py`: Allowed `mode="level"` to run `LEARN` during `STOP_PENDING`, `STOPPED_ALERTED`, and `RECOVERY_PENDING` (while `"threshold"` / `units > 1` modes keep refusing), preserving active alerts and reminders during confirmation, timeout, or rejected attempts.
- `core/learn_manager.py`: Added live sample/stability/fault/`DISARMED`/`MIN_LEARN_AMPS` validation on the confirmation press (`_validate_confirm_press`) and emitted `"Learned X (was Y, +/-D). Alert cleared. Pond1"` (<= 160 ASCII chars) to all configured numbers when clearing an alert.
- `tests/test_adaptive_level.py`: Added 5 bug-fix tests (`AL-14`..`AL-18`) covering `STOP_PENDING`/`RECOVERY_PENDING`/`STOPPED_ALERTED` learn & cancel-reminders, both-number `ModemNotifier` SMS delivery, `< MIN_LEARN_AMPS` refusal during total-loss alerts, unstable/timed-out confirm preservation, and mode-guard mutation check.

## [0.7.0] - Adaptive Level Mode, Ratchet Guard & Observe-Only Mode
### Added
- `core/state_machine.py` & `core/monitor_config.py`: Adaptive `"level"` mode (`ALERT_DROP_AMPS=2.0`, `LARGE_DROP_AMPS=8.0`, `MIN_RUN_AMPS=1.0`, `LEVEL_RECOVER_FRACTION=0.6`, `LEVEL_HIGH_FRACTION=1.3`), total-loss & large-drop SMS hints, incremental daily min/max/avg summary (`LEVEL_DAILY_ALIVE_ENABLED=True`), hourly `"Current higher than learned"` notice, and `OBSERVE_ONLY` mode (daily/boot/learn SMS + hourly Serial log, zero alerts/calls).
- `core/learn_manager.py` & `core/baseline_store.py`: Cumulative lowering ratchet guard against `confirmed_baseline_amps`, `.bak` backup on confirmed writes, `"Learn would LOWER normal from X to Y. Press LEARN again within 30 s to confirm"`, and `"Learned X (was Y, +/-D)"`.
- `tests/test_adaptive_level.py`: 13 tests covering learn up/down confirm/timeout, ratchet guard (multi-step + boundary mutation), 8% drop immunity + exact drop threshold boundary, 30 s delay boundary, large-drop & total-loss hints, high-current hourly notice, persistence/corruption, incremental daily summary, no-baseline total-loss monitoring, and `OBSERVE_ONLY`.

### Changed
- `config.py`, `diagram.json`, `main.py`: Default Channel 1 (`GPIO34`) set to `"mode": "level"` with `sim_max_amps=40.0` (Channels 2–4 disabled); single main-wire Wokwi pot (`0–40 A`) + buttons + LED.
- `tests/test_multi_channel.py` & `tests/test_learned_baseline.py`: Isolated threshold-mode tests onto explicit `_THRESHOLD_CHANNELS` config and updated assertions for new `config.py` defaults and `confirmed_baseline_amps`/`mode` store fields.
- `README.md` & `docs/`: Documented adaptive level mode, farmer LEARN routine, already-stopped aerator limitation, `OBSERVE_ONLY`, and `ENABLE_CALL=False`.

## [0.6.0] - Fast Start, Threshold Inheritance, Grouped Learn SMS & Overload Warning
### Added
- `core/median_filter.py`: `seed(value)` fills empty buffer in `BOOT` for ~3 s fast start.
- `core/state_machine.py`: Baseline-derived `RUN_ON`/`RUN_OFF` (50%/35% of unit, with fixed `RUN_OFF_AMPS` extra check only for `units == 1`), stuck-in-`BOOT` diagnostic (>30 s & >0.3 A, once/min + Serial status `BOOT<Y.YA`), and guard-railed overload warning (`> 1.5*B` for `60 s`, recovery `< 1.3*B`, 1 SMS/wire/hour, max repeats, warning-only).
- `tests/test_fast_start_and_overload.py`: Tests covering ~3 s fast start, threshold inheritance & boot printout, baseline-derived thresholds, `BOOT` diagnostic, grouped learn SMS + >160-char split, 6x 3s start-up surge immunity, overload warning/recovery/rate limit, and mutation checks on start threshold, `1.5`, `1.3`, and 1/hr limit.

### Changed
- `config.py` & `core/monitor_config.py`: Updated 2–3 A starter defaults (`RUN_ON_AMPS = 1.5`, `RUN_OFF_AMPS = 1.0`, `NORMAL_AMPS_HINT = "2-3A"`), per-channel inheritance unless explicitly overridden, and `OVERLOAD_*` constants.
- `core/learn_manager.py`: Sends ONE grouped SMS (`<= 160` ASCII chars, splitting cleanly if longer) across multi-channel learns while keeping per-wire Serial prints.
- `README.md` & `docs/`: Explicitly documented read-only monitoring (no motor control), clamp-meter measurement requirement, `BOOT` diagnostic, grouped learn SMS, and overload warning.

## [0.5.0] - Shared-Wire Learned Baseline Mode
### Added
- `core/baseline_store.py` & `device/flash_baseline_store.py`: Persistent JSON baseline store with atomic `.tmp` + rename writes, `.bak` backup on confirmed overwrites, schema/units validation, and safe corrupt-file fallback.
- `core/learn_manager.py`: Non-blocking 20 s learn workflow (`GPIO25` 3 s hold), stability (<= 10%) & min-current (>= 0.5 A) validation, optional > 40% sanity warning, > 25% re-learn 30 s confirmation safety, and DISARMED/alert/fault refusal guards.
- `tests/test_learned_baseline.py`: 14 tests covering learn accept/reject, persistence/corruption, >25% confirm/timeout/boundary, units 1–4, 10% & 12% voltage sag, `units=1` `RUN_OFF_AMPS` extra check, escalation/partial/full recovery, boot missing-baseline SMS, and `0.5*unit` boundary/mutation check.

### Changed
- `config.py`, `core/interfaces.py`, `core/monitor_config.py`, `core/state_machine.py`, `core/multi_channel.py`, `core/alert_batcher.py`: Added `IBaselineStore`, per-channel `units`, `degraded_fraction`, `expected_unit_amps`, learned-mode thresholds (`B - 0.5*unit` / `B - 0.3*unit`), escalation, partial recovery, and `units > 1` boot warning.
- `device/button_handler.py`, `device/status_led.py`, `main.py`, `diagram.json`: Added `poll_hold()` for `GPIO25` LEARN button (3 s hold), `LEARNING` LED pattern, and Wokwi `LEARN` pushbutton.
- `README.md` & `docs/`: Documented shared-wire learning, `units=4` practical limit, similar-motor-size constraint, and re-learning after changing `units`.

## [0.4.0] - 4-Aerator Multi-Channel Support
### Added
- `core/alert_batcher.py`: Pure-Python `AlertBatcher` (`GROUP_WINDOW_SECONDS = 5`) grouping simultaneous STOPPED/BOOT_OFF/REMINDER/RECOVERED/FAULT events, combining mixed events <= 160 ASCII chars and splitting if > 160 (never truncating).
- `core/multi_channel.py`: Pure-Python `MultiChannelMonitor` managing independent per-channel `AeratorStateMachine`s, shared `toggle_arm_all()`, LED priority, and single-channel sensor fault isolation (`"ALERT: Sensor problem on Aerator N. Pond1"`).
- `tests/test_multi_channel.py`: 13 tests covering 4-channel independence, labels, grouping, 20 s separation, per-channel thresholds, disabled channels, mixed events, ~38 s worst-case bound, `alert_if_off_at_boot=False`, fault isolation, and exact 5 s boundary mutation check.

### Changed
- `config.py`, `core/monitor_config.py`, `core/state_machine.py`: Added `CHANNELS` (`1`–`4` on `GPIO34, 35, 32, 33`), optional `label`, `alert_if_off_at_boot`, and `GROUP_WINDOW_SECONDS = 5`.
- `device/adc_current_sensor.py`, `device/modem_notifier.py`, `main.py`, `diagram.json`: Shared 12 KB ADC buffer across sequential channels, `rxbuf=512` on UART2, sequential loop with inter-channel WDT/modem/button servicing, overrun warning, and 4 Wokwi potentiometers.
- `README.md` & `docs/`: 4-channel wiring table, stiff shared 1.65 V bias + per-CT burden circuit, standby aerator docs, and updated safety instructions.

## [0.3.0] - Phase 3: Real Hardware Drivers, Safety Net, and Full Documentation
### Added
- `core/monitor_config.py`: Shared `build_monitor_config(cfg)` helper used by both `main.py` and `tests/`.
- `core/secrets_validator.py`: Pure-Python `validate_runtime_secrets()` refusing real-hardware startup if `secrets.py` is missing or contains placeholder numbers.
- `core/rms_math.py`: Pure-Python DC-offset removal and RMS-to-Amps math (`compute_ac_rms_mv`, `mv_rms_to_amps`).
- `device/adc_current_sensor.py`: 5x50Hz-cycle ADC1 (`GPIO34`) sampling driver with MicroPython `ADC.read_uv()` version check, real samples/sec reporting, automatic `@micropython.native` switch below 20 samples/cycle, and `CALIBRATION_MODE`.
- `device/modem_notifier.py`: Non-blocking SIMCom A7670C UART2 AT-command state machine (`AT`, `ATE0`, `CPIN?`, `CEREG?/CREG?`, `CSQ`, `CMGF=1`, `CMGS` + `0x1A`), 3 retries per SMS, `failed_count()` reporting, `AT+CRESET`/`PWRKEY` reset on hang, AT serial logging, and experimental `ENABLE_CALL=False`.
- `device/telegram_notifier.py`: Optional Wi-Fi hotspot Telegram Bot API notifier (`USE_TELEGRAM=False`).
- `tests/test_phase3_drivers.py` & `tests/test_startup_guard.py`: Unit tests for 50 Hz RMS math, all mocked UART `ModemNotifier` cases (normal SMS, no SIM, no registration, timeout, ERROR, 3 retries + failure report, modem reset, 2-number queue, non-blocking slow SMS, experimental call), and `main.py` startup refusal guard.

### Changed
- `tests/test_state_machine.py`: Added config-module sync test and config-driven full-scenario SLA test.
- `main.py`: Wired sensor/notifier selection (`USE_SIM_SENSOR`, `USE_MODEM`, `USE_TELEGRAM`), `CALIBRATION_MODE`, and `MODEM_TEST_MODE`.
- `README.md`, `docs/design.md`, `docs/test-plan.md`: Completed BOM, pin-by-pin wiring, bias circuit, safe lamp/hairdryer bench test, calibration, troubleshooting, 3-phase "clamp ONE phase only" safety section, and test records.

## [0.2.0] - Phase 2: Core Logic, Unit Tests, and Wokwi Wiring
### Added
- `core/median_filter.py`: Pure-Python `MedianFilter(5)` for spike rejection with `reset()`.
- `core/state_machine.py`: Pure-Python `AeratorStateMachine` (`BOOT`, `DISARMED`, `RUNNING`, `STOP_PENDING`, `STOPPED_ALERTED`, `RECOVERY_PENDING`), hysteresis (`RUN_ON_AMPS` x3 vs `RUN_OFF_AMPS`), boot grace, 30 s stop delay, reminders (10 min, max 6), 10 s continuous recovery, `NORMAL_AMPS_HINT` alert formatting (<160 ASCII chars), optional daily alive flag, and `IClock.diff_ms()` wraparound-safe timing.
- `tests/fakes.py` & `tests/test_state_machine.py`: `pytest` unit tests including 30-bit tick wraparound, ~35 s worst-case alert delay bound, low-current re-arm, and `DISARMED` timer/counter clearing.

### Changed
- `main.py`: Wired `AeratorStateMachine` with `EspClock`, `SimCurrentSensor`, `SerialNotifier`, `ButtonHandler`, `StatusLed`, and `machine.WDT`.
- `README.md` & `docs/test-plan.md`: Documented Phase 2 Wokwi behaviour and recorded unit test results.

## [0.1.0] - Phase 1: Foundation & Simulation (MicroPython)
### Added
- `PLAN.md` updated for MicroPython (`core/` + `device/` split, root entry files, Wokwi, `pytest`, and hardware/MicroPython risks).
- Root configuration and project files: `config.py` (including `NORMAL_AMPS_HINT`), `secrets_example.py`, `.gitignore`, `pyproject.toml`, `README.md`.
- Pure-Python `core/` abstractions (`IClock`, `ICurrentSensor`, `INotifier`) and `MonitorConfig` with zero `machine`/`uos`/`abc` imports.
- ESP32 MicroPython `device/` drivers: `EspClock` (`ticks_ms`/`ticks_diff`), `SimCurrentSensor` (GPIO34 pot 0–10 A), `SerialNotifier`, `ButtonHandler` (GPIO27), `StatusLed` (GPIO2).
- Root `boot.py` and non-blocking cooperative `main.py` with `machine.WDT` and startup message `"Aerator Monitor online. Signal: N/A. Armed."`.
- Wokwi simulation files (`wokwi.toml`, `diagram.json`) for ESP32 + potentiometer + button + LED.
- SDLC documentation in `docs/`: `requirements.md`, `design.md` (with full state transition table and `ticks_diff` < ~6-day limit), `test-plan.md`, and `CHANGELOG.md`.
