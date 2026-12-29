# Hardware Validation Checklist — Aerator Monitor (Single-Phase Black Box)

**Document Status:** **`READY FOR HARDWARE BENCH TESTING`** — **All physical hardware checks remain `NOT TESTED`.**  
**Scope:** Single-phase feeder monitoring (`MAIN`, `GPIO34` ADC1, `"level"` mode) using 1× ESP32 DevKit V1, 1× SCT-013 CT clamp, and 1× SIMCom A7670C 4G LTE modem with Jio 4G SIM. Strictly read-only (no relays/motor control; three-phase expansion parked for Version 2).  
**Software Baseline:** Version `1.0` (`145` passing `pytest` tests, `15/15` mutations killed, `26` flat files in `wokwi_flat/`).

> [!NOTE]
> The UPS hold-up and battery figures below are **initial engineering estimates—NOT finalized hardware specifications**. Final battery sizing must be validated on the physical bench using measured current consumption and real rural Jio cellular conditions.

> [!CAUTION]
> Do **NOT** install inside the pond electrical panel or mark the system production-ready until **every checklist gate below passes with recorded physical measurements**.

---

## 1. Exact Component Model Verification (`NOT TESTED`)

| Item | Component to Inspect | Required Verification on Bench | Status |
|---|---|---|---|
| 1.1 | **MCU** | Confirm **ESP32 DevKit V1 (30-pin)** with `ADC1_CH6` (`GPIO34`) functional and intact flash filesystem. Record MicroPython firmware version (e.g., `ESP32_GENERIC` v1.22+). | `[ ] NOT TESTED` |
| 1.2 | **CT Clamp Sensor** | Read exact nameplate on sensor body (`SCT-013-000` 100A:50mA current-output vs `SCT-013-030` 30A:1V vs `SCT-013-050`/`060`/`100` voltage-output). Confirm matched `CT_TYPE` in `config.py`. | `[ ] NOT TESTED` |
| 1.3 | **Burden Resistor (if current-output CT)** | Confirm physical resistor value & wattage across CT leads (`>= 0.5 W`, 1% metal film); **omit** external burden for voltage-output CTs. | `[ ] NOT TESTED` |
| 1.4 | **DC Bias Network** | Verify two matched `2.2 kΩ` (or `10 kΩ`) 1% divider resistors + bypass capacitors (`47 µF` electrolytic + `100 nF` ceramic) create a stable `~1.65 V` midpoint from `3.3 V`. | `[ ] NOT TESTED` |
| 1.5 | **SIMCom A7670C Module** | Record exact PCB silkscreen/revision (e.g., A7670C / A7670E, `5 V` VIN pin presence, onboard buck/LDO, `PWRKEY` active polarity, **exact UART I/O voltage**). | `[ ] NOT TESTED` |
| 1.6 | **LTE Antenna & Coax** | Verify external SMA/IPEX LTE antenna (full-band including Jio LTE bands B3/B5/B40) suitable for mounting **outside** a metal panel enclosure. | `[ ] NOT TESTED` |
| 1.7 | **SIM Card** | Active **Jio 4G SIM**, PIN lock disabled, active outgoing SMS pack/balance confirmed in a handset before inserting into A7670C. | `[ ] NOT TESTED` |
| 1.8 | **Backup Battery / UPS Module** | Verify continuous `5 V` UPS/battery module capacity, peak `>= 2.0–2.5 A` discharge rating, and low-voltage cutoff recovery behavior (see **Section 6 Calculation**). | `[ ] NOT TESTED` |
| 1.9 | **Enclosure, Buttons & LED** | Weatherproof dry enclosure (`>= IP65` near humid pond), sealed cable glands, momentary `ARM/DISARM` (`GPIO27`) and `LEARN` (`GPIO25`) switches, status LED (`GPIO2`). | `[ ] NOT TESTED` |

---

## 2. ESP32 Bench Testing & CT Range Selection (`NOT TESTED`)

- [ ] **2.1 Clean USB/Bench Boot (`NOT TESTED`):** Flash MicroPython, upload `boot.py`, `main.py`, `config.py`, clean `secrets.py` (never committed), `core/`, `device/`. Verify `[Channel] MAIN`, `[Thresholds] MAIN: ...`, `WDT`, and `ButtonHandler` on REPL without brownouts.
- [ ] **2.2 Measure Real Feeder Peak Current First (`NOT TESTED`):** Have a qualified electrician measure steady-state **all-motors-ON current**, **single-aerator current**, and **ground-motor starting surge** on the target incoming phase conductor with a calibrated True-RMS clamp meter.
- [ ] **2.3 Verify CT Headroom Against Real Load (`NOT TESTED`):**
  - If normal + ground motor steady current approaches or exceeds **`25–30 A`** (or surges exceed `30 A`), **do NOT use `SCT-013-030` (`30 A` rated)**. Select `SCT-013-050` (`50 A / 1 V`), `SCT-013-060` (`60 A / 1 V`), or `SCT-013-000` (`100 A / 50 mA`).
  - For `SCT-013-000` (`2000:1`), size burden resistor `R_b` so peak voltage at `MAX_AMPS` stays safely inside ESP32 ADC1's linear range (~`0.15 V` to `2.50 V` with `1.65 V` bias -> `V_peak <= 0.85 V`, i.e. `V_rms <= 0.60 V`):
    - With `R_b = 33 Ω`: `V_rms = 0.60 V` occurs at `36.4 A` (`22 Ω` extends linear headroom to `54.5 A`; `18 Ω` extends to `66.7 A`).

---

## 3. ADC Sampling Rate & Line-Splitter Calibration (`NOT TESTED`)

> **Safety Rule:** NEVER cut or strip a mains power cord. Perform desk calibration exclusively using a commercial **AC line splitter** plug (`1×` / `10×` loop) feeding a known portable appliance (fan/heater/hairdryer).

- [ ] **3.1 Real Sample Rate Check (`NOT TESTED`):** Enable `USE_SIM_SENSOR = False` and `CALIBRATION_MODE = True`. Record the `[ADC] Measured standard sample rate:` printout:
  - Must achieve `>= 1,000 samples/s` (`>= 20 samples / 20 ms cycle`). Verify whether `@micropython.native` fallback triggers and record steady `n`, `sps`, and `DC` mV (`~1650 mV ± 50 mV`).
- [ ] **3.2 Zero-Load Noise Floor (`NOT TESTED`):** With zero AC load on the CT, record `Irms` for `5 minutes`. Confirm reading settles cleanly well below `MIN_LEARN_AMPS` (`0.5 A`) and `MIN_RUN_AMPS` (`1.0 A`).
- [ ] **3.3 Two-Point Clamp-Meter Calibration (`NOT TESTED`):** Measure with a handheld True-RMS clamp meter alongside `CALIBRATION_MODE`:
  - Low point (~`2–5 A`): record clamp meter vs ESP32 `Vrms` / `Irms`.
  - High point (`>= 10–15 A` via `10×` line splitter loop): verify linearity and set `CAL_FACTOR = clamp_amps / esp32_raw_amps`.
- [ ] **3.4 Upper-Rail Clipping Verification (`NOT TESTED`):** Confirm `ADC_CLIP_TOLERANCE_PCT` / `saturated` behavior near expected surge currents; remember hardware `ATTN_11DB` nonlinearity begins around `2.5–3.1 V` before software `2%` (`3.234 V`) catches rail hits.

---

## 4. A7670C Power Supply & UART Voltage Compatibility (`NOT TESTED`)

- [ ] **4.1 UART Logic-Level Check BEFORE Connecting Wires (`NOT TESTED`):** Power the A7670C breakout alone (USB/5 V PSU) and measure voltage from `TXD` to `GND` and pull-up voltage on `RXD` with a digital multimeter:
  - `3.3 V` idle TXD -> compatible directly with ESP32 `GPIO16`/`GPIO17`.
  - **`1.8 V` idle TXD -> DO NOT connect directly; install a 1.8 V <-> 3.3 V bidirectional level shifter** (ESP32 high threshold may misread 1.8 V or over-voltage-damage 1.8 V RXD!).
  - `5.0 V` idle TXD -> install a resistor divider or `5 V <-> 3.3 V` level shifter to protect `GPIO16`.
- [ ] **4.2 High-Current Rail Stability (`NOT TESTED`):** Verify A7670C `VCC`/`5V` rail voltage on an oscilloscope/min-max meter during LTE TX bursts (`>= 2.0 A` peak transient) with `470–1000 µF` low-ESR bulk capacitor across `VCC–GND`. Voltage must not dip below breakout minimum (`~4.5 V` on `5 V` VIN modules or `3.4 V` on direct `VBAT` modules), and ESP32 must never brownout-reset.

---

## 5. Jio 4G SIM Registration, SMS & Experimental VoLTE Call Proof (`NOT TESTED`)

- [ ] **5.1 AT Initialization & Registration (`NOT TESTED`):** Set `USE_MODEM = True`, `NOTIFY_MODE = "sms"`, `BOOT_SMS = True`. Record real AT logs:
  - `AT+CPIN?` -> `+CPIN: READY`
  - `AT+CEREG?;+CREG?` -> `+CEREG: 0,1` (or `0,5`)
  - `AT+CSQ` -> RSSI `>= 10` (ideally `>= 14–22`) inside the mounted enclosure location.
  - `AT+CIREG?` -> record exact firmware response (`+CIREG: 1,1` vs `ERROR`).
- [ ] **5.2 Real SMS End-to-End Delivery (`NOT TESTED`):** Confirm both target phone numbers in `secrets.py` physically receive:
  - Boot SMS (`"Aerator Monitor online. Signal: ... Reset: PWRON."`)
  - Triggered simulated stoppage SMS (`<= 160` ASCII chars) + recovery SMS
  - Measure actual latency from `+CMGS:` / `OK` to phone handset receipt.
- [ ] **5.3 Experimental VoLTE Call Proof (`NOT TESTED`):** Keep `NOTIFY_MODE = "sms"` until tested:
  - Temporarily test `NOTIFY_MODE = "both"` (`RING_SECONDS = 15`) on bench; confirm whether `ATD<num>;` actually rings both Jio handsets (`AT+CIREG?` IMS must be registered), verify hangup via `ATH` after `15 s`, and test reject/busy retry (`CALL_RETRY_LIMIT = 1`) + `10 min` cooldown.
- [ ] **5.4 Outage Recovery Check (`NOT TESTED`):** Unscrew/disconnect LTE antenna (with terminator/attenuation or Faraday wrap) for `15+ minutes` while generating an alert, reconnect, and verify retry + `"Modem back online (<min> offline)..."` SMS actually arrive on handsets.

---

## 6. Backup Power Sizing & Hold-Up Calculation (`NOT TESTED`)

> **Why `60–90 seconds` is NOT sufficient:** A complete mains outage must sustain both **worst-case alert detection**, **cellular re-registration if tower congestion occurs**, **SMS retries with backoff**, and **optional call rings**.

### Step-by-Step Worst-Case Hold-Up Timing Budget

| Phase | Worst-Case Time (s) | Source / Rationale |
|---|---:|---|
| 1. Median filter propagation (5-sample window) | `3–5 s` | 3 of 5 samples below threshold (`SAMPLE_INTERVAL_MS = 1000`). |
| 2. Level-drop / total-loss confirmation (`ALERT_DELAY_SECONDS`) | `30 s` | `config.py` confirmation timer. |
| 3. Batch grouping window (`GROUP_WINDOW_SECONDS`) | `5 s` | `AlertBatcher` flush delay. |
| 4. Normal 2-number SMS TX (`AT+CMGS` × 2) | `10–15 s` | Typically `4–7 s` per SMS on LTE. |
| 5. Modem hang / reset + Jio LTE re-registration + 1–2 backoff retries (`5 s` + `15 s`) | `50–80 s` | If cellular tower briefly drops during grid cut (`PWRKEY`/reset + `CEREG` + 2 retries). |
| 6. Optional `"both"` VoLTE calls (`RING_SECONDS = 15` × 2 numbers) | `35–45 s` | Dial setup + `15 s` ring + `ATH` × 2 numbers. |
| **Subtotal (Critical Event + Retry + Calls)** | **`~133–180 s` (`~3.0 min`)** | Add **Extended Grid-Loss Resilience** (e.g., survive a **15–30 min** rural power cut while sending recovery / reminders): **1,800 s (30 min)**! |
| **Minimum Recommended UPS Hold-Up Target (with 2× Safety Margin)** | **Minimum: `>= 10 minutes` (`600 s`)**<br>**Recommended Rural Pond Target: `>= 1–2 hours`** | `60–90 s` fails if even **one** SMS retry or modem re-registration occurs, and leaves zero margin for grid brownouts before generator/restoration! |

### Power & Battery Capacity Sizing Calculation

- **ESP32 DevKit V1 + divider + LED continuous draw (`3.3–5 V` input):** `~80–120 mA` avg (`~0.5 W`, peaks `~250 mA` if Wi-Fi unused/idle).
- **SIMCom A7670C LTE Cat-1 draw (`5 V` rail):**
  - Registered idle: `~25–50 mA` (`~0.2 W`).
  - Active LTE SMS TX / `ATD` call burst: `~400–700 mA` RMS (`~2.0 A` micro-bursts for `ms`).
- **Combined Active Alerting Average Load at `5 V`:** `~600 mA` (`3.0 W`) during TX; `~150 mA` (`0.75 W`) idle.
- **Energy Requirement (accounting for `~80%` boost/UPS DC-DC efficiency + `80%` usable battery capacity / aging factor -> `~0.64` derating):**
  - **2-hour full monitoring + alerting survival:**  
    `Average ~0.25 A @ 5 V = 1.25 W avg` -> `2 h × 1.25 W = 2.5 Wh` electrical -> `2.5 Wh / 0.64 = ~3.9 Wh` battery -> **`~1,100 mAh` (`3.7 V` Li-ion)**.
- **Estimated Practical Rural UPS Starting Target (pending physical bench measurement):** A **`>= 2,500–5,000 mAh` (`3.7 V` Li-ion) UPS or `12 V 7 Ah` SLA + `5 V 3 A` buck** is an *initial bench starting estimate* only—**validate actual runtime empirically** against measured average current, cellular LTE burst droop, and rural tower conditions before finalizing the BOM spec.
- [ ] **6.1 Physical Power-Cut Pull-the-Plug Test (`NOT TESTED`):** Run system `RUNNING` on mains + UPS, pull mains plug cleanly, and confirm: (a) **zero ESP32 reset**, (b) `"Power cut, all stopped or sensor unplugged?"` SMS arrives on both phones at `~38–45 s`, and (c) device stays alive cleanly through configured test window (`>= 30 min` without voltage droop below `4.75 V`).

---

## 7. Electrician-Assisted Panel Installation & Pond Commissioning (`NOT TESTED`)

> **MANDATORY SAFETY:** Switch OFF main isolator/MCB, lock/tag out, and verify `0 V` with a tester before opening or wiring inside the pond starter panel. Work must be performed by a **qualified electrician**.

- [ ] **7.1 Clamp Installation (`NOT TESTED`):** Clamp **ONLY ONE insulated incoming phase conductor** supplying the monitored pond feeders (`MAIN`). Verify enclosure stays dry, insect-proofed, and physically clear of high-voltage contactors; external LTE antenna mounted outside metal box with RSSI `>= 14`.
- [ ] **7.2 Live Clamp-Meter Correlation (`NOT TESTED`):** With aerators running normally, verify ESP32 reported amps (`CAL_FACTOR` tuned) match handheld True-RMS clamp meter within `±5%` across normal pond operation.

---

## 8. Field Validation Progression (`OBSERVE_ONLY` -> Controlled Tests -> 72 h Endurance) (`NOT TESTED`)

- [ ] **8.1 Multi-Night `OBSERVE_ONLY = True` Baseline Logging (`NOT TESTED`):**
  - Run `3–5 nights` (`72–120 hours`) with `OBSERVE_ONLY = True`, `MAX_AMPS = 0.0` initially, logging actual daytime/nighttime mains-voltage current variations, all-aerators load, ground-motor step changes, and starting surges.
  - Use measured data (NEVER guesses) to set real production constants in `config.py`: `ALERT_DROP_AMPS`, `LARGE_DROP_AMPS`, `MIN_RUN_AMPS`, `MAX_AMPS` (slightly below actual main MCB/cable limit).
- [ ] **8.2 Controlled Alert & Recovery Field Tests (`NOT TESTED`):** Temporarily switch `OBSERVE_ONLY = False` (`NOTIFY_MODE = "sms"`):
  - Press `LEARN` (`GPIO25` for `3 s`, wait `20 s`) with normal load running -> confirm `"Learned ..."` SMS.
  - Intentionally switch OFF one aerator for `> 35 s` -> confirm `"ALERT: Current dropped ... An aerator or another motor may have stopped."` arrives on both phones.
  - Switch aerator back ON -> confirm `"OK: Current normal again..."` arrives after `~15 s`.
  - Test `LEARN` twice (`<= 30 s`) after deliberate shutdown -> confirm alert clears and new baseline persists across a hard ESP32 power cycle (`flash` `.bak` test).
  - Test `ARM/DISARM` button (`GPIO27`) -> confirm `DISARMED` silences alerts during maintenance and re-arming resumes cleanly.
- [ ] **8.3 Minimum 72-Hour Continuous Endurance Test (`NOT TESTED`):**
  - Operate continuously for **`>= 72 hours`** under live `"sms"` alerting (or `"both"` only after VoLTE passed Step 5.3):
  - Record: zero unexpected `WDT` resets, zero false night-time voltage-sag alerts, `3` accurate daily `"Alive..."` min/max/avg SMS deliveries, stable ADC DC midpoint, and zero missed real stop/start events.
