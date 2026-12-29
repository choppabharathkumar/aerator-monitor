# Stage 2 Plan — Single-Channel Level Mode Polish & Wokwi Scenarios

**Status:** PENDING APPROVAL (no code modified yet)  
**Scope:** Single-channel only (`MAIN`, GPIO34 in `"level"` mode). Three-phase expansion is cancelled/parked. Built on top of the approved reliability hardening baseline.

---

## 1. `NOTIFY_MODE` (`"sms"`, `"call"`, `"both"`) & Experimental Voice Calls

### Configuration (`config.py`, `core/monitor_config.py`)
- `NOTIFY_MODE = "sms"` — valid values: `"sms"` (default), `"call"`, `"both"`.
- `RING_SECONDS = 15` — duration to ring before hanging up with `ATH` (replaces/supersedes `CALL_RING_SECONDS`; keep `CALL_RING_SECONDS` backward compatible if set).
- `CALL_RETRY_LIMIT = 1` — at most 1 retry per phone number on failed/timed-out dial (2 attempts max).
- `CALL_MAX_REPEATS = 2` — repeat cap on calls per alert episode.
- `CALL_COOLDOWN_MINUTES = 10` — duplicate-call suppression window per `(kind, number)`.
- Keep `ENABLE_CALL = False` backward compatible; in single-channel mode `"call"` or `"both"` activates experimental calls (while `"sms"` keeps calls off). Calls remain **EXPERIMENTAL** until verified on physical Jio VoLTE hardware and never claim call delivery.

### Behaviour (`device/modem_notifier.py`, `device/serial_notifier.py`, `core/alert_batcher.py`, `main.py`)
- **Critical kinds eligible for calls:** `STOPPED`, `BOOT_OFF` / total-loss, and `MAX_AMPS` (`DANGER:`). Non-critical kinds (`REMINDER`, `HIGH_WARN`, `SENSOR_FAULT`, `RECOVERED`, `ALIVE`, `LEARN`, `BOOT_SMS`, `HIGH_CURRENT`, `MODEM_RECOVERY`) NEVER place calls.
- **Mode routing:**
  - `"sms"`: SMS only (no calls).
  - `"call"`: experimental calls only for critical kinds (no SMS queued).
  - `"both"`: SMS + experimental calls for critical kinds.
- **Call reliability & safety guards in `ModemNotifier`:**
  - One retry per phone number (`retries <= CALL_RETRY_LIMIT`, i.e., max 2 `ATD` dials) before giving up quietly; failed calls never block critical SMS.
  - Duplicate-call prevention: skip queueing if a call for the same `(kind, channel, number)` is already pending/active, or within `CALL_COOLDOWN_MINUTES` of the last call for that number.
  - Repeat cap per episode (`CALL_MAX_REPEATS`): enforce limit and reset on recovery / re-arm / disarm.
  - Clear log text: `[MODEM] Experimental call attempted -> <num> (VoLTE required; delivery unverified)`.
- **Guards:** `OBSERVE_ONLY = True` suppresses all alerts, SMS, and calls (except boot/learn/daily SMS in `"sms"`/`"both"`).

---

## 2. Threshold Validation at Boot

### Design (`core/monitor_config.py`, `main.py`)
Add pure-Python `validate_level_thresholds(cfg, channel_cfg=None)` called at startup in `main.py`:
- **Checks (fail loudly and return `False` from `main()` with `[FATAL] ...` on Serial if violated):**
  1. `NOTIFY_MODE` must be `"sms"`, `"call"`, or `"both"`.
  2. `ALERT_DROP_AMPS > 0.0`.
  3. `LARGE_DROP_AMPS >= ALERT_DROP_AMPS`.
  4. `MIN_RUN_AMPS > 0.0` (and `RUN_OFF_AMPS < RUN_ON_AMPS`).
  5. `HIGH_WARN_FRACTION > LEVEL_HIGH_FRACTION` and `LEVEL_HIGH_FRACTION > 1.0`.
  6. If `MAX_AMPS > 0.0`: `MAX_AMPS > MIN_RUN_AMPS` (and `ALERT_DROP_AMPS < MAX_AMPS`).
  7. `RING_SECONDS > 0` and `CALL_MAX_REPEATS >= 1`.
- **Single-line boot summary:** On valid config, print ONE clear line at boot:
  `[Thresholds] MAIN: drop=2.0A, large_drop=8.0A, min_run=1.0A, mild=1.3x, high_warn=1.6x, max_amps=0.0A (disabled), notify=sms`

---

## 3. Wokwi Scripted Scenarios (`SIM_SCENARIO`) & `"SIMULATED"` Tag

### Configuration & Engine (`config.py`, `core/sim_scenarios.py`, `device/sim_current_sensor.py`, `device/serial_notifier.py`, `main.py`)
- Add `SIM_SCENARIO = "pot"` in `config.py`:
  - `"pot"`: interactive Wokwi potentiometer on `GPIO34` (`0–40 A`, default for manual Wokwi knob testing).
  - Scripted single-channel scenarios (`core/sim_scenarios.py`, pure Python using `IClock`):
    1. `"normal"` — steady `20.5 A`
    2. `"one_stops"` — `20.5 A` -> drops to `17.2 A` (`-3.3 A`, partial drop alert)
    3. `"several_stop"` — `20.5 A` -> drops to `11.0 A` (`-9.5 A`, large drop + ground-motor hint)
    4. `"ground_motor"` — `20.5 A` -> rises to `35.0 A` (`> 1.6×`, `WARNING`) -> returns to `20.5 A` (recovery)
    5. `"startup_surge"` — `10.0 A` -> `60.0 A` for `3 s` -> returns to `10.0 A` (no false warning)
    6. `"high_current"` — `20.5 A` -> sustained `40.0 A` (`> 1.6×`, `WARNING` + repeats)
    7. `"total_power_fail"` — `20.5 A` -> `0.2 A` (total loss alert)
    8. `"recovery"` — `20.5 A` -> `14.5 A` (`40 s`, alert) -> back to `20.5 A` (`15 s`, OK recovery)
    9. `"sensor_fail"` — `20.5 A` -> invalid (`10 s`, debounced `SENSOR_FAULT`) -> valid (`10 s`, `SENSOR_RECOVERED`)
    10. `"network_fail"` — `20.5 A` -> simulated network drop + `14.5 A` stop -> simulated network recovery (consolidated status printout)
- Unknown `SIM_SCENARIO` fails boot validation cleanly (`validate_level_thresholds` / scenario lookup).
- **Simulated `"SIMULATED"` tag:**
  - `SerialNotifier` formats outputs as `[SIMULATED SMS -> ...]` and `[SIMULATED CALL (EXPERIMENTAL, UNVERIFIED) -> ... ring Xs]`, honoring `NOTIFY_MODE`.

---

## 4. README Updates (`README.md`) & SDLC Docs (`docs/`)

Add a clear **"Limits of One Clamp on One Phase & What Needs Physical Validation"** section in `README.md`:
- **Physics & observability limits of one CT on one phase wire:**
  - Sees total combined current on that one wire only; cannot tell which specific motor stopped.
  - A motor stopping at the exact time another motor starts can cancel out in net current.
  - Running a large ground motor adds current/noise that can mask a smaller aerator stopping unless `LEARN` is pressed after turning the ground motor on/off.
  - Other phases on a 3-phase motor supply are not observed (three-phase monitoring is parked).
- **Physical bench & pond validation checklist:**
  - Real ESP32 ADC sample rate & noise floor (`CALIBRATION_MODE`)
  - Handheld clamp-meter correlation for `CAL_FACTOR`
  - Real Jio 4G SIM SMS delivery (`AT+CEREG?`, `AT+CSQ`, `AT+CMGS`)
  - Experimental VoLTE ring calls (`AT+CIREG?`, `ATD` on physical SIM; never assume call delivery until tested)
- Document `NOTIFY_MODE`, `RING_SECONDS`, boot threshold validation, and `SIM_SCENARIO` options.

---

## 5. Planned Tests (`tests/test_stage2.py`) & Mutation Checks

1. **`NOTIFY_MODE` & calls:** `"sms"` sends SMS only (no `ATD`); `"call"` places calls only for critical kinds (`STOPPED`, total loss, `DANGER`) and not for `REMINDER`/`HIGH_WARN`/`RECOVERED`/`ALIVE`; `"both"` sends SMS + critical call; 1 retry per number (`2` attempts max); duplicate-call cooldown blocks repeats inside `CALL_COOLDOWN_MINUTES`; `CALL_MAX_REPEATS` cap; reset on recovery; `"EXPERIMENTAL"` / unverified logging; `OBSERVE_ONLY` suppression.
2. **Threshold validation at boot:** Invalid combinations rejected cleanly (`ALERT_DROP_AMPS <= 0`, `LARGE_DROP_AMPS < ALERT_DROP_AMPS`, `MIN_RUN_AMPS <= 0`, `HIGH_WARN_FRACTION <= LEVEL_HIGH_FRACTION`, `MAX_AMPS > 0 and MAX_AMPS <= MIN_RUN_AMPS`, invalid `NOTIFY_MODE`, invalid `SIM_SCENARIO`); active threshold summary line printed on valid boot; boundary mutation checks on `LARGE_DROP_AMPS >= ALERT_DROP_AMPS`, `HIGH_WARN_FRACTION > LEVEL_HIGH_FRACTION`, `CALL_MAX_REPEATS`, and `CALL_COOLDOWN_MINUTES`.
3. **Scripted `SIM_SCENARIO` & `SIMULATED` tag:** Every single scripted scenario (`normal`, `one_stops`, `several_stop`, `ground_motor`, `startup_surge`, `high_current`, `total_power_fail`, `recovery`, `sensor_fail`, `network_fail`) executed with `SimCurrentSensor`/scenario driver + `SerialNotifier`, verifying exact expected events/messages and `"SIMULATED"` tag in output.
4. Regenerate `wokwi_flat/`, run `compileall` and full `pytest`, list any modified pre-existing tests (none expected, or listed explicitly with old/new assertion and reason), no commit.
