# Reliability Hardening Plan — Aerator Monitor

**Status:** APPROVED WITH 6 CONDITIONS (Implementing)

Only items verified as missing or partially implemented in the codebase audit are included below.

---

## 1. Confirmed Hardening Scope & Design

### 1.1 Critical Alert Delivery, Coalescing Queue, Backoff & Offline Recovery Summary (Item 1)
- **Where:** `core/interfaces.py` (optional metadata/hook), `core/state_machine.py`, `core/multi_channel.py`, `core/alert_batcher.py`, `device/modem_notifier.py`
- **Problem verified:** `ModemNotifier` (`MAX_QUEUE = 16`, `MAX_RETRIES = 3`) drops oldest items on queue overflow (`device/modem_notifier.py:197-200`) and drops `self._active` permanently after 3 retries (`device/modem_notifier.py:451-470`). No offline duration tracking or recovery summary SMS exists.
- **Design:**
  1. Mark **critical** alert kinds (`STOPPED`, `BOOT_OFF`, `REMINDER`, `HIGH_WARN`, `MAX_AMPS`, `SENSOR_FAULT`) vs normal/informational messages (`RECOVERED`, `ALIVE`, `LEARN`, etc.). Keep existing SMS text wording identical.
  2. When modem is offline/not ready or send fails, retry critical alerts (`STOPPED`, `BOOT_OFF`, `REMINDER`, `HIGH_WARN`, `OVERLOAD`, `SENSOR_FAULT`, `MAX_AMPS`) with exponential backoff (`5 s -> 15 s -> 60 s -> 5 min -> 10 min` cap) for as long as the network is down. Informational kinds may be dropped after `MAX_RETRIES = 3`.
  3. Bound the queue (`MAX_QUEUE`) by coalescing `(kind, channel, number)` (keep only the newest message per `(kind, channel)`) and enforcing strict priority eviction: **never** evict a `STOPPED`, `DANGER` (`MAX_AMPS`), or total-loss message to make room for a `REMINDER` or informational note.
  4. Track `_offline_since_ms` during outages; once cellular connectivity recovers, send **ONE** consolidated status SMS (`current level`, `state`, `offline duration`).

### 1.2 Baseline Save Verification, Failure Alert, Retry & Status Flag (Item 2)
- **Where:** `core/learn_manager.py`, `core/multi_channel.py`, `main.py`
- **Problem verified:** `LearnManager._save_store()` ignores the `bool` returned by `self._store.save(...)` (`core/learn_manager.py:345-349`).
- **Design:**
  1. Check `ok = self._store.save(...)`.
  2. On `False`: keep the learned baseline active in RAM (`_stored_baselines` and `slot.machine`), set `baseline_unsaved = True`, emit `"Baseline NOT saved to flash"` **once** per failure streak (respecting `OBSERVE_ONLY`?), Wait: keep it clear as a system warning, and retry `_save_store()` cleanly on a background backoff timer (e.g., every `60 s`) until `save()` returns `True`.
  3. Clear `baseline_unsaved` when retry succeeds.
  4. While `baseline_unsaved` is `True`, append `|UNSAVED` to the `MAIN` (or enabled channel) status suffix in `format_status_line()`.

### 1.3 Sensor Fault Debounce, Recovery SMS & Hourly Rate Limit (Item 3)
- **Where:** `config.py`, `core/multi_channel.py` (`ChannelSlot`, `_report_sensor_fault`, `step_channel`)
- **Problem verified:** `step_channel()` fires `_report_sensor_fault()` on 1 single bad sample, clears immediately on 1 good sample, emits no `SENSOR_RECOVERED` SMS, and resets `fault_reported` on every valid reading causing SMS storms on flapping sensors (`core/multi_channel.py:276-315`).
- **Design:**
  1. Add configurable debounce/cooldown constants in `config.py`: `FAULT_DEBOUNCE_SAMPLES = 3` (or seconds), `FAULT_RECOVER_SAMPLES = 5`, `FAULT_SMS_COOLDOWN_MINUTES = 60`.
  2. Enter `fault_active = True` only after `N` consecutive invalid/clipping/exception reads; emit `"ALERT: Sensor problem on Aerator <id> (<reason>). <pond>"` at most **once per hour per channel**.
  3. Recover (`fault_active = False`) only after `M` consecutive valid reads; send ONE `"OK: Sensor recovered on Aerator <id>. <pond>"` SMS when clearing an alerted fault (rate-limited safely against flapping).

### 1.4 Bound Modem Software Receive Buffer (Item 4)
- **Where:** `device/modem_notifier.py`
- **Problem verified:** Hardware UART uses `rxbuf=512` (`line 141`), **but** software `self._rx_buf += text` (`line 229`) has no max-length cap when idle or flooded by URC noise.
- **Design:** Enforce `MAX_RX_BUF = 1024` bytes/chars in `_read_uart()`, keeping only the trailing window (`self._rx_buf = self._rx_buf[-self.MAX_RX_BUF:]`) when exceeded.

### 1.5 Boot SMS with Reset Reason & `BOOT_SMS` Flag (Item 5)
- **Where:** `config.py`, `device/esp_clock.py` (or `main.py` helper), `main.py`, `README.md`
- **Problem verified:** Boot banner lacks `machine.reset_cause()` (`main.py:230-238`) and is gated on `MODEM_TEST_MODE = False` instead of a dedicated `BOOT_SMS = True` flag.
- **Design:**
  1. Add `BOOT_SMS = True` in `config.py` (separate from `MODEM_TEST_MODE`, which can remain as an optional alias/force flag or clearly documented).
  2. Map MicroPython `machine.reset_cause()` (`PWRON_RESET`, `WDT_RESET`, `HARD_RESET`, `DEEPSLEEP_RESET`, `SOFT_RESET`) to a short label (e.g. `PWRON`, `WDT`, `SOFT`, `DEEPSLEEP`, `UNKNOWN`) inside a pure-Python helper so it is unit-testable.
  3. Include `Reset: <reason>` in the boot banner (`"Aerator Monitor online. Signal: X. Armed. Reset: WDT."`, <= 160 ASCII chars) and send it when `USE_MODEM=True` and `BOOT_SMS=True` (and on Serial when `USE_MODEM=False`).
  4. Update `README.md` flag table and modem section to document `BOOT_SMS`.

### 1.6 CT Type Config, Clipping Detection & Minimum Samples (Item 6)
- **Where:** `config.py`, `core/rms_math.py`, `device/adc_current_sensor.py`, `README.md`, `tests/test_phase3_drivers.py`
- **Problem verified:** Only `CT_RATIO`/`BURDEN_OHMS` exist (`config.py:30-32`), `README.md:68` uses `BURDEN_OHMS=1.0, CT_RATIO=30.0` for `SCT-013-030`, no clipping detection exists near `0 V` / `3.3 V`, and `AdcCurrentSensor.is_valid()` hardcodes `>= 10` samples after the first sweep (`device/adc_current_sensor.py:248-250`).
- **Design:**
  1. Add `CT_TYPE = "current_output"` (`"current_output"` or `"voltage_output"`), `CT_FULLSCALE_AMPS = 30.0`, `CT_FULLSCALE_VOLTS = 1.0`, `ADC_MIN_SAMPLES = 100` (`>= 20/cycle * 5 cycles`), `ADC_CLIP_LOW_MV = 50.0`, `ADC_CLIP_HIGH_MV = 3250.0`, `ADC_CLIP_MIN_COUNT = 3` (configurable tolerances near `0 V` and `3.3 V`). Keep backward compatibility with `mv_rms_to_amps` and per-channel CT overrides if needed.
  2. Put pure clipping + sample-count validation in `core/rms_math.py` (`analyze_adc_window(...)` / `detect_clipping(...)`) so it runs under `pytest` on PC with synthetic buffers.
  3. When samples < `ADC_MIN_SAMPLES` (including on the very first read!) or clipping is detected near `0`/`3.3 V`, `AdcCurrentSensor.is_valid()` returns `False` with `fault_reason()` (`"sensor saturated"` or `"too few ADC samples"`), feeding directly into the debounced sensor-fault handler in `MultiChannelMonitor`.
  4. Fix `README.md` (`SCT-013-030` example using `CT_TYPE = "voltage_output"`, `CT_FULLSCALE_AMPS = 30.0`, `CT_FULLSCALE_VOLTS = 1.0`).

### 1.7 Mark `TelegramNotifier` Experimental in Docs (Item 7)
- **Where:** `README.md`, `docs/design.md` (and module docstring comment if appropriate, zero functional changes to `device/telegram_notifier.py`)
- **Design:** Clearly label `TelegramNotifier` (`USE_TELEGRAM`) as **EXPERIMENTAL (untested on hardware; requires phone Wi-Fi hotspot)** in `README.md` and `docs/`. Make no functional changes to it.

### 1.8 GitHub Actions CI Workflow (Item 8)
- **Where:** `.github/workflows/tests.yml`
- **Problem verified:** Directory `.github/workflows/` does not exist.
- **Design:** Create `.github/workflows/tests.yml` running on every `push` (and `pull_request`):
  1. Checkout & setup Python 3.13
  2. Install `pytest`
  3. Run `python -m pytest`
  4. Run `python build_wokwi_flat.py`
  5. Run `python -m compileall -q core device tests wokwi_flat boot.py main.py config.py`

### 1.9 Alert Persistence Across Reboot (Item 9 — Restart While Alert Active)
- **Where:** `core/baseline_store.py`, `core/learn_manager.py` / `core/state_machine.py`, `core/multi_channel.py`
- **Problem verified:** If the ESP32 restarts mid-outage (e.g., WDT reset or power brownout while `STOPPED_ALERTED` was active), the restarted `AeratorStateMachine` enters `STATE_BOOT` and (with `ARM_ON_FIRST_RUN=True`) waits the full `BOOT_GRACE_MINUTES = 10` before alerting again.
- **Design:** Record active-alert status (`alert_active: True/False`) safely in the persistent store (backward-compatible optional boolean field, defaulting to `False` if absent). If the device boots with `alert_active == True` and current is still degraded, skip the 10-min `BOOT_GRACE` and enter `STOP_PENDING` (30 s confirm -> re-alert!). Clear `alert_active = False` when recovered, disarmed, or cleared by `LEARN`.

---

## 2. Planned New & Updated Tests (Item 9)

Add a dedicated `tests/test_hardening.py` covering:
1. **3-hour cellular outage & recovery:** Network down 3 h while `STOPPED`, `REMINDER`, `MAX_AMPS`, etc. occur -> critical alerts retained/coalesced without overflow drop; once modem recovers, queued alerts drain + ONE consolidated offline-recovery SMS arrives reporting current level, state, and `"180 min offline"`.
2. **Queue overflow & `(kind, channel)` coalescing:** Rapid stream of mixed `REMINDER` / `HIGH_WARN` / `MAX_AMPS` / `STOPPED` / `SENSOR_FAULT` events exceeding `MAX_QUEUE = 16` keeps newest state per `(kind, channel)` and never silently drops critical alert types.
3. **Baseline save failure & recovery:** Store `save()` returns `False` -> keeps baseline active in RAM, sends `"Baseline NOT saved to flash"` once, shows `|UNSAVED` in status line, retries periodically until `save()` returns `True`, and clears `|UNSAVED`.
4. **Sensor fault debounce, recovery & 1/hr cap:** 1 transient glitch is ignored; 3 consecutive faults trigger `"ALERT: Sensor problem..."`; rapid flapping (`fault -> ok -> fault -> ok`) sends at most 1 fault SMS per hour; `M` consecutive good samples send ONE `"OK: Sensor recovered..."` SMS.
5. **UART RX buffer cap & CT config / ADC clipping / min samples:** Oversized UART noise caps `self._rx_buf <= MAX_RX_BUF`; `CT_TYPE = "voltage_output"` math (`30 A -> 1 V`); clipping near `0 V` / `3.3 V` reports `"sensor saturated"`; `< ADC_MIN_SAMPLES` triggers invalid/fault even on first sweep.
6. **Boot SMS & reset reason:** `BOOT_SMS = True` (default) sends `"Aerator Monitor online... Reset: <reason>."` when modem ready; `BOOT_SMS = False` suppresses it.
7. **Mid-alert restart re-alert:** Device saves active alert, restarts (new `MultiChannelMonitor` instance loading store) while current remains degraded -> re-alerts after `30 s` without waiting 10-min boot grace, and clears flag once recovered.

*(Any pre-existing test adjusted for `BOOT_SMS` / CT math / UART cap will be listed explicitly with old assertion, new assertion, and reason; existing `baselines.json` compatibility will be preserved.)*

---

## 3. Risks & Mitigations
- **Flash wear during mid-alert persistence:** Only write `alert_active` transitions (`RUNNING -> STOPPED_ALERTED`, recovery/clear/disarm), never every 1-second loop tick, keeping ESP32 SPI flash writes to a handful per outage.
- **Modem retry during real outage:** Backoff interval (`5 s .. 120 s`) prevents flooding AT UART while the module is offline or searching (`AT+CEREG?`), keeping WDT and measurement sweeps smooth.
- **MicroPython `machine.reset_cause()` differences:** Guard attribute lookup with `getattr(machine, "reset_cause", None)` and fallback to `"UNKNOWN"` on PC / simulator builds.
