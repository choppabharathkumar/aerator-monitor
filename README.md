# Aerator Monitor (ESP32 MicroPython)

Low-cost aquaculture pond aerator monitor using an ESP32 DevKit V1, an SCT-013 clip-on current transformer, and a SIMCom A7670C 4G LTE modem (Jio SIM) to send SMS alerts when the aerator stops or recovers.

> **Read-Only Monitoring:** This device is strictly read-only monitoring—it measures AC current non-invasively and sends SMS warnings/alerts. It contains **no relays, contactors, or control outputs** and never switches or controls any motor.

> **Folder Name Note:** If you open this folder on Windows with spaces (`Aerator Monitor`), wrap paths in quotes in terminal commands (e.g. `cd "B:\Aerator Monitor"`). If you prefer no spaces, close your editor, rename the folder to `aerator-monitor`, and reopen it.

---

## Project Status

- **Phase 1 (Done):** Foundation, pure-Python interfaces (`core/`), Wokwi simulation circuit, and SDLC docs.
- **Phase 2 (Done):** Pure-Python `MedianFilter` + `AeratorStateMachine`, `pytest` suite, and Wokwi alert/recovery simulation.
- **Phase 3 (Done):** Real hardware drivers (`AdcCurrentSensor` with 50 Hz RMS + clipping/min-sample checks + `CALIBRATION_MODE` + sample-rate check/`@micropython.native` fallback, non-blocking `ModemNotifier` for A7670C with priority queue + critical exponential backoff + bounded RX buffer + experimental `ENABLE_CALL`, and **EXPERIMENTAL / untested** `TelegramNotifier`) and full hardware documentation.
- **Adaptive Level Mode (Default Main-Wire Config):** Channel 1 (`GPIO34`) defaults to `"mode": "level"` (`sim_max_amps = 40.0`, Channels 2–4 disabled) with no aerator count in config, ratchet-guarded `LEARN` button, `OBSERVE_ONLY` option, and daily incremental min/max/avg SMS summary.
- **Version 1.0 Release Freeze (`READY FOR HARDWARE BENCH TESTING` — Software Verified, Hardware `NOT TESTED`):** Complete software architecture frozen at v1.0 (`145/145` `pytest`, `15/15` mutations killed, `compileall = 0`, `26` flat files in `wokwi_flat/`):
  - Flash-backed persistent critical SMS/call queue (`alert_queue.json` + `.tmp` + `.bak`) with uncertain `in_flight` recovery and stale-alert cancellation after recovery.
  - Strict `OBSERVE_ONLY` suppression at both event-generation (`AeratorStateMachine`, `MultiChannelMonitor` blocking `SENSOR_FAULT`/`SENSOR_RECOVERED`) and final dispatch layers (`ModemNotifier`, `SerialNotifier`, `TelegramNotifier`).
  - Full baseline schema validation (version, required fields, units, IDs, finite positive bounds, `confirmed_baseline_amps`) + validated `.bak` recovery.
  - **Physical Hardware `NOT TESTED`:** Real ESP32 ADC sampling/calibration, `SCT-013` selection, Jio 4G SMS, experimental VoLTE calling, backup UPS sizing/hold-up, and `>= 72 h` endurance MUST pass [HARDWARE_VALIDATION_CHECKLIST.md](file:///b:/Aerator%20Monitor/HARDWARE_VALIDATION_CHECKLIST.md) before field deployment (never treat as production-ready without physical evidence).

---

## 1. Parts List (Bill of Materials)

| Qty | Part | Purpose & Notes |
|-----|------|-----------------|
| 1 | **ESP32 DevKit V1 (30-pin)** | Main controller running MicroPython |
| 1 | **SIMCom A7670C 4G LTE Breakout** (with antenna) | 4G Cat-1 modem for Jio SIM SMS (2G SIM800L will NOT work on Jio) |
| 1 | **Active Jio 4G SIM** | Micro/Nano SIM matching your A7670C slot, SMS balance/pack active |
| 1–4 | **SCT-013 CT Clamp** (e.g. SCT-013-000 100A:50mA or SCT-013-030 30A:1V) | Up to 4 aerator channels (`A1`–`A4`); disable unused channels in `config.py` |
| 1–4 | **Burden Resistor** (e.g. `33 Ω` 0.5 W per SCT-013-000) | **Separate burden resistor across each CT's own leads** (omit for SCT-013-030) |
| 2 | **2.2 kΩ resistors** (1% metal film) | Stiff voltage divider creating one shared ~1.65 V DC midpoint bias from `3.3 V` |
| 1 | **47 µF electrolytic capacitor** | Smooths the shared 1.65 V midpoint bias to `GND` (prevents channel cross-talk) |
| 1–4 | **3.5 mm TRS jack breakouts** (or jumper leads) | Connects each SCT-013 plug cleanly to breadboard |
| 1 | **Dedicated 5 V ≥ 2 A DC PSU** + **470–1000 µF cap** + **5 V DC UPS / battery backup (`>= 2 A` peak; size per checklist)** | Powers A7670C & ESP32 (`GPIO` + LTE bursts need 1–2 A spikes). Mains-only adapters die immediately on power cuts; validate actual hold-up time per [HARDWARE_VALIDATION_CHECKLIST.md](file:///b:/Aerator%20Monitor/HARDWARE_VALIDATION_CHECKLIST.md) (`NOT TESTED`). |
| 1 | **Optional 5 V USB power adapter** (feeding UPS input) | Stable indoor panel supply |
| 1 | **Momentary push button** | Arm / Disarm maintenance toggle (`GPIO27`) |
| 1 | **Project box, breadboard/perfboard, jumper wires** | Clean indoor panel enclosure |

---

## 2. 4-Channel Pin-by-Pin Wiring Table

| From | To (ESP32 DevKit V1) | Notes |
|------|----------------------|-------|
| **A1 CT Lead 2** (Lead 1 -> shared 1.65 V) | `GPIO34` (`ADC1_CH6`) | Input-only ADC1 pin. **NEVER use ADC2** (conflicts with Wi-Fi). |
| **A2 CT Lead 2** (Lead 1 -> shared 1.65 V) | `GPIO35` (`ADC1_CH7`) | Input-only ADC1 pin. |
| **A3 CT Lead 2** (Lead 1 -> shared 1.65 V) | `GPIO32` (`ADC1_CH4`) | ADC1 pin. |
| **A4 CT Lead 2** (Lead 1 -> shared 1.65 V) | `GPIO33` (`ADC1_CH5`) | ADC1 pin. |
| **Shared 1.65 V Midpoint** | `3.3 V` via `2.2 kΩ` & `GND` via `2.2 kΩ` + `47 µF` | One shared stiff bias rail feeding Lead 1 of all active CTs. |
| **Push Button (Arm/Disarm)** | `GPIO27` and `GND` | Internal `PULL_UP` enabled; short press disarms/re-arms all 4 channels. |
| **LEARN Button (Shared)** | `GPIO25` and `GND` | Internal `PULL_UP` enabled; hold **3 s** while all aerators run to learn baselines. |
| **Status LED (Shared)** | `GPIO2` (onboard LED) | Shows highest-priority state across all active channels. |
| **A7670C `TXD`** | `GPIO16` (`RX2`) | UART2 RX. **CRITICAL:** Measure A7670C breakout UART logic voltage (`1.8 V` vs `3.3 V` vs `5 V`) first; ESP32 requires `3.3 V` logic (use a level shifter if `1.8 V` or `5 V`). |
| **A7670C `RXD`** | `GPIO17` (`TX2`) | UART2 TX (`3.3 V` out from ESP32). |
| **A7670C `PWRKEY`** | `GPIO4` (optional) | Set `MODEM_PWRKEY_PIN = -1` in `config.py` if your board auto-boots. |
| **A7670C `VCC` / `5V`** | **Dedicated 5 V ≥ 2 A PSU `+`** | **Do NOT connect to ESP32 3V3!** |
| **A7670C `GND` + PSU `GND`** | **ESP32 `GND`** | All grounds MUST be tied together. |

### Shared 1.65 V Bias + Per-CT Burden Circuit (4 Channels)
```text
   3.3V ──[2.2 kΩ]──┬──[2.2 kΩ]── GND
                    ├──[47 µF]─── GND   (shared stiff 1.65 V bias rail)
                    │
                    ├── CT1 Lead 1 ──[33 Ω burden]*── CT1 Lead 2 ── GPIO34 (A1)
                    ├── CT2 Lead 1 ──[33 Ω burden]*── CT2 Lead 2 ── GPIO35 (A2)
                    ├── CT3 Lead 1 ──[33 Ω burden]*── CT3 Lead 2 ── GPIO32 (A3)
                    └── CT4 Lead 1 ──[33 Ω burden]*── CT4 Lead 2 ── GPIO33 (A4)
```
*\*Use a separate burden resistor across each CT's own leads for current-output CTs (`CT_TYPE = "current_output"`, e.g. SCT-013-000 with `CT_RATIO = 2000.0`, `BURDEN_OHMS = 33.0`). Skip the external 33 Ω resistor for voltage-output models like `SCT-013-030` (`CT_TYPE = "voltage_output"`, `CT_FULLSCALE_AMPS = 30.0`, `CT_FULLSCALE_VOLTS = 1.0`).*

---

## 3. Setup Secrets First (Local Only)

Copy `secrets_example.py` to `secrets.py` in the project root and put your real phone numbers inside `secrets.py`:

```powershell
Copy-Item secrets_example.py secrets.py
```

`secrets.py` is listed in `.gitignore` and must **never** be committed to Git.

---

## 4. How to Run in Wokwi Simulator

### Option A: Wokwi Web (Easiest — Flat File Upload)
1. Run `py build_wokwi_flat.py` so `wokwi_flat/` contains all flattened top-level files (Wokwi Web rejects `/` in filenames).
2. Open [https://wokwi.com/projects/new/micropython-esp32](https://wokwi.com/projects/new/micropython-esp32).
3. Replace `diagram.json` with `wokwi_flat/diagram.json` and upload all `.py` files from `wokwi_flat/` at the top level.
4. Ensure `USE_SIM_SENSOR = True` and `USE_MODEM = False` in `config.py`, then press **Play**.

### Option B: Wokwi VS Code Extension + `mpremote`
1. Download `ESP32_GENERIC` `.bin` from [micropython.org/download/ESP32_GENERIC](https://micropython.org/download/ESP32_GENERIC/) into `firmware/ESP32_GENERIC.bin`.
2. Uncomment `firmware` and `rfc2217ServerPort = 4000` in `wokwi.toml`, then start Wokwi (`F1` -> `Wokwi: Start Simulator`).
3. Upload via `mpremote`:
   ```powershell
   py -m mpremote connect port:rfc2217://localhost:4000 cp boot.py main.py config.py secrets_example.py :
   py -m mpremote connect port:rfc2217://localhost:4000 cp -r core device :
   py -m mpremote connect port:rfc2217://localhost:4000 reset
   ```

### What You Should See in Wokwi (Default Main-Wire Pot `MAIN`: 0–40 A)
- Boot lines list only enabled channels (`[Channel] MAIN (GPIO34, mode=level, 1 units) -> ENABLED ...`), followed by `Disabled channels hidden: 3`, and `[Thresholds] MAIN: drop=2.0A, ...`.
- Boot banner: `[SIMULATED SMS -> ...] Aerator Monitor online. Signal: N/A. Armed. Reset: ...` and `No baseline learned. Press LEARN.` (until `baselines.json` has been learned).
- Every 1 s: `MAIN: 20.5A (BOOT|NO_BASE) | Pond: Pond1` -> turns to `MAIN: 20.5A (RUN|NO_BASE) | Pond: Pond1` in ~3 s (`MAIN: 20.5A (RUN) | Pond: Pond1` after `LEARN`).
- Hold the green **LEARN button (`GPIO25`) for 3 s** while the pot is steady (for example `18.2 A`). Wait `20 s` -> prints `Learned 18.2A`.
- Turn the pot down by more than `2.0 A` (`ALERT_DROP_AMPS`, e.g., to `14.8 A`) for `30 s` -> prints `ALERT: Current dropped 3.4A (now 14.8A, normal 18.2A). An aerator or another motor may have stopped. Check the pond. Pond1` (or if drop `>= 8.0 A`, adds `"Multiple motors or large load off? Press LEARN twice if intended."`; if `< 0.2*B` or `< 1.0 A`, prints `"Power cut, all stopped or sensor unplugged?"`).
- Turn the pot back above `17.0 A` (`B - 0.6 * 2.0 A`) for `10 s` -> prints `OK: Current normal again (18.2A, normal 18.2A). Was off 1 min. Pond1`.
- **Scripted Scenarios (`SIM_SCENARIO` in `config.py`):** Instead of turning the knob manually, set `SIM_SCENARIO` to `"normal"`, `"one_stops"`, `"several_stop"`, `"ground_motor"`, `"startup_surge"`, `"high_current"`, `"total_power_fail"`, `"recovery"`, `"sensor_fail"`, or `"network_fail"` (default `"pot"` keeps manual Wokwi potentiometer control). Outputs carry `[SIMULATED]` and never prove physical cellular or CT behavior.
- Press the yellow button (`GPIO27`) to toggle `DISARMED` (1 Hz slow LED blink, zero alerts).
- *(Optional channels 2–4 stay disabled in `config.py` and hidden at boot/status. For example, a second CT clamp on the ground-motor wire could use Channel 2 in a later version; multi-channel setups display `A1`, `A2`, ... or custom per-channel `"name"` labels.)*

---

## 5. How to Run PC Unit Tests (`pytest`)

```powershell
py -m pip install pytest
py -m pytest
```

---

## 6. How to Flash MicroPython & Upload to a Real ESP32 (Windows)

### Method 1: Thonny IDE (Beginner-Friendly GUI)
1. Install **Thonny** ([https://thonny.org/](https://thonny.org/)) and plug in your ESP32 via a **data** USB cable.
2. **Tools -> Options -> Interpreter** -> choose **MicroPython (ESP32)** + your COM port -> click **Install or update MicroPython (esptool)** (first time only).
3. Open `View -> Files`, select `boot.py`, `main.py`, `config.py`, `secrets.py`, `core/`, and `device/`, right-click -> **Upload to /**.
4. Press the ESP32 **EN/RST** button and watch the Shell.

### Method 2: Command Line (`esptool` + `mpremote`)
```powershell
py -m pip install esptool mpremote
py -m esptool --port COM3 erase_flash
py -m esptool --port COM3 --baud 460800 write_flash 0x1000 ESP32_GENERIC.bin
py -m mpremote connect COM3 cp boot.py main.py config.py secrets.py :
py -m mpremote connect COM3 cp -r core device :
py -m mpremote connect COM3 reset
py -m mpremote connect COM3 repl
```

---

## 7. `config.py` Mode Flags (Wokwi -> Bench -> Real Pond)

`config.py` ships with **safe Wokwi simulation defaults**. Change only the flags listed below as you progress:

| Stage | `USE_SIM_SENSOR` | `USE_MODEM` | `BOOT_SMS` | `CALIBRATION_MODE` | `secrets.py` Required? |
|-------|------------------|-------------|------------|--------------------|------------------------|
| **1. Wokwi Simulation (Shipped Default)** | `True` | `False` | `True` | `False` | Optional (falls back to `secrets_example.py`) |
| **2. Desk CT Calibration (Serial only)** | `False` | `False` | `True` | `True` | **Yes** (real phone numbers required) |
| **3. Desk Jio Modem Test (Pot or CT)** | `True` or `False` | `True` | `True` | `False` | **Yes** (real phone numbers required) |
| **4. Real Pond Production Install** | `False` | `True` | `True` | `False` | **Yes** (real phone numbers required) |

*(Optional flags: `NOTIFY_MODE = "sms"` keeps SMS as the proven default until VoLTE calling is tested physically (`"call"` and `"both"` place **EXPERIMENTAL** ring calls for critical events only—`STOPPED`, total loss, `DANGER`—with `RING_SECONDS = 15`, `CALL_RETRY_LIMIT = 1`, `CALL_MAX_REPEATS = 2`, `CALL_COOLDOWN_MINUTES = 10`; sensor faults, warnings, recoveries, and daily summaries never call); `BOOT_SMS = True` sends `"Aerator Monitor online... Reset: <reason>."`; `OBSERVE_ONLY = True` suppresses all operational alerts, `SENSOR_FAULT`/`SENSOR_RECOVERED`, and calls at both generation and dispatch layers (sending only daily summaries & boot/learn SMS plus local Serial logs); `USE_TELEGRAM = True` enables `TelegramNotifier`, which is **EXPERIMENTAL (untested on real ESP32 hardware)** and requires phone hotspot Wi-Fi + Telegram credentials in `secrets.py`.)*

---

## 8. Safe Bench Testing, Calibration & Physical Limitations

**Test at your desk BEFORE touching the pond panel:**
1. **CT Sizing Check:** Select an SCT-013 rated comfortably above your measured peak phase current + starting headroom. **Do not use a `30 A` rated `SCT-013-030` if your feeder runs near `32 A+`!** Use an `SCT-013-050` (`50 A / 1 V`), `SCT-013-060` (`60 A / 1 V`), or `SCT-013-000` (`100 A / 50 mA`) with a burden resistor sized so `1.65 V ± V_peak` stays cleanly inside the ESP32 ADC1 linear window (`~0.15 V–2.5 V`).
2. **Use an off-the-shelf AC line splitter** (such as a commercial clamp-meter line splitter plug/adapter). A normal 2-core mains cable **cannot** be clamped because Live and Neutral currents cancel out to ~0 A, and you must **NEVER cut or strip a mains cord yourself**.
3. Plug a known resistive/motor test load (e.g., a hairdryer or small fan) into the line splitter and clip the SCT-013 around the **1x or 10x single-line loop** of the splitter.
4. In `config.py`, set:
   - `USE_SIM_SENSOR = False`
   - `CALIBRATION_MODE = True`
   - `CT_TYPE = "current_output"` (`CT_RATIO`, `BURDEN_OHMS`) for SCT-013-000 **or** `CT_TYPE = "voltage_output"` (`CT_FULLSCALE_AMPS = 30.0`, `CT_FULLSCALE_VOLTS = 1.0`) for SCT-013-030. Note: the device refuses to boot on an unknown `CT_TYPE` or unsafe `validate_level_thresholds()` thresholds, and warns if your scale could clip at `MAX_AMPS`.
5. Watch the Serial output:
   `[CAL] ch=MAIN | method=standard | n=1050 (10500 sps, 210.0/cyc) | DC=1648.2 mV | Vrms=82.40 mV | Irms=4.99 A`
6. Compare `Irms` with a handheld True-RMS clamp meter on the same line splitter loop and adjust `CAL_FACTOR = clamp_meter_amps / esp32_irms`.
7. Once calibrated, set `CALIBRATION_MODE = False`.

### Limits of One Clamp on One Phase & What Still Needs Physical Validation
- **One clamp monitors one phase conductor only:** Currents on the other two phases of a 3-phase supply are completely unobserved (`Version 2` three-phase expansion is parked and not implemented).
- **Cannot identify specific motors:** Aggregate current cannot distinguish which individual aerator or motor stopped.
- **Masking & simultaneous switching:** One motor starting while another stops can cancel out in net current; a running ground motor can mask a smaller aerator stopping unless `LEARN` is pressed after intentional switching.
- **Voltage fluctuations & zero-current meaning:** Supply voltage sags/surges alter current readings; `0 A` does not necessarily prove a total 3-phase power cut (it may indicate switches off, one phase tripped, or an unplugged CT).
- **Current does not prove aeration:** A broken paddle-wheel coupling or stalled shaft may still draw magnetizing current without moving water.
- **Field thresholds & observe-first rule:** Do not guess production thresholds (`ALERT_DROP_AMPS`, `LARGE_DROP_AMPS`, `MAX_AMPS`)—measure real pond currents and run `OBSERVE_ONLY = True` (e.g., 72 hours) first before enabling live alerts.
- **Unverified hardware (`NOT TESTED`):** Actual Wokwi MicroPython VM execution, real ESP32 ADC sample rate/nonlinearity, physical CT calibration (`CAL_FACTOR`), backup UPS sizing & hold-up runtime, real Jio 4G SMS delivery, experimental VoLTE `ATD` voice calling, and `>= 72 h` field endurance remain **`NOT TESTED`** until verified via [HARDWARE_VALIDATION_CHECKLIST.md](file:///b:/Aerator%20Monitor/HARDWARE_VALIDATION_CHECKLIST.md).

### Configuring Motor Thresholds & Intentionally-Off Aerators (`config.py`)
`config.py` ships with starter defaults for **2–3 A motors** (`RUN_ON_AMPS = 1.5`, `RUN_OFF_AMPS = 1.0`, `NORMAL_AMPS_HINT = "2-3A"`), and all channels inherit those global values unless overridden per channel. **Real production values must come from handheld clamp-meter measurements on your actual motor:**
1. Measure **normal loaded aerator current** on each motor feeder with your clamp meter and set `NORMAL_AMPS_HINT`, `RUN_ON_AMPS`, `RUN_OFF_AMPS`, and `cal_factor` (globally or per channel in `CHANNELS`).
2. Measure **unloaded motor current** (belt disconnected or paddles out of water) and set `RUN_OFF_AMPS` safely **above** unloaded current so a broken belt still alerts.
3. If a channel stays in `BOOT` > 30 s with current `> 0.3 A`, Serial prints `Channel N: BOOT, current X.XA is below start level Y.YA` and displays `BOOT<Y.YA` so a wrong threshold is easy to spot.
4. **Unused channels:** Set `"enabled": False` in `CHANNELS`.
5. **Intentionally off aerator at boot:** Set `"alert_if_off_at_boot": False` for any standby aerator. It stays silently in `BOOT` (no `"OFF since boot"` alert), automatically arms into `RUNNING` as soon as you switch it on, and alerts normally if it later stops.

### Adaptive Level Mode (Default Main-Wire Mode) & Farmer Routine
In `"level"` mode (default on Channel 1 `GPIO34`), there is **no aerator count** in `config.py`. The device remembers your normal total current `B` (in amps) and alerts if current drops by `ALERT_DROP_AMPS` (`2.0 A`, ~60% of one small aerator) or more for `30 s`:

**Plain Farmer Routine (When to Press LEARN):**
1. **At install or when you ADD an aerator / ground motor:** Switch on all motors you want monitored, wait ~10 s for them to settle, then **hold the green LEARN button (`GPIO25`) for 3 seconds**. After `20 s`, the ESP32 accepts higher baselines automatically and texts you `"Learned 18.2A (was 15.0A, +3.2A)"`.
2. **When you deliberately SWITCH OFF or REMOVE an aerator / ground motor:** Hold **LEARN for 3 seconds**. If the total drop from your last **confirmed** baseline is more than `ALERT_DROP_AMPS` (`2.0 A`), the ESP32 protects against accidental re-learning by asking `"Learn would LOWER normal from X to Y. Press LEARN again within 30 s to confirm"`. **Press LEARN again within 30 s** to accept the lower baseline (the previous baseline is saved to `.bak`). Even several small lowerings in a row trigger confirmation once cumulative drop exceeds `2.0 A` (ratchet guard).
3. **Important Limitation:** Make sure **all desired aerators are actually running** when you press LEARN. **An already-stopped aerator at LEARN time is NOT protected**, because the device learns that lower total as the new "normal".
4. **Other Features in Level Mode:**
   - **No baseline at boot:** Sends `"No baseline learned. Press LEARN."` and still watches for total power loss (`< MIN_RUN_AMPS`, default `1.0 A`).
   - **Drop hints:** Drops `>= LARGE_DROP_AMPS` (`8.0 A`) mention `"Multiple motors or large load off? Press LEARN twice if intended."`; drops below `0.2 * B` or `MIN_RUN_AMPS` warn `"Power cut, all stopped or sensor unplugged?"`.
   - **Higher than learned:** Mild current rise (`> 1.3 * B` up to `1.6 * B` for `60 s`) sends `"Current higher than learned: X.XA vs B.BA. Press LEARN if this is normal"` (max once per hour).
   - **High-Current Warning (`> HIGH_WARN_FRACTION * B`, default `1.6×` for `10 s`):** Supersedes the mild notice and warns `"WARNING: Current high X.XA vs normal B.BA. Ground motor on? Press LEARN so aerators stay watched, else check overload. Pond1"` (repeats every `10 min`, max `3` times; clears when `< 1.3 * B` for `30 s`).
   - **Setting `MAX_AMPS` (Absolute Safety Ceiling):** Set `MAX_AMPS` in [config.py](file:///b:/Aerator%20Monitor/config.py) to slightly below your main MCB breaker or main feeder cable rating (e.g. `MAX_AMPS = 45.0` on a `50 A` breaker/wire). While `MAX_AMPS = 0.0` (disabled), the device prints a boot warning on Serial and includes `"MAX_AMPS: not set"` in the daily summary. When set (`> 0.0`), sustained current `> MAX_AMPS` for `5 s` sends `"DANGER: Current X.XA above limit Y.YA..."` (every `10 min`, max `6`; works even before LEARN; clears once `< 0.95 * MAX_AMPS` for `30 s`, max 1 recovery SMS per `10 min`).
   - **Daily Summary:** Enabled by default (`LEVEL_DAILY_ALIVE_ENABLED = True`) — sends `"Alive. Now X.XA, learned B.BA, today min ... max ... avg ..."` every 24 h.

### Shared-Wire "Learned Baseline" Mode (`units = 1..4`, `"threshold"` mode)
When one CT clamp monitors a shared feeder wire powering 1–4 aerators:
1. Set `"units"` (1 to 4) in `CHANNELS` inside `config.py`. (**4 aerators on one wire is the practical maximum**, because `0.5 × unit = 12.5%` leaves only a narrow margin above a normal 10–12% voltage sag.)
2. Switch **all** aerators on that wire **ON**, then hold the **LEARN button (`GPIO25`) for 3 seconds**. The ESP32 suspends alerts, measures for `20 s`, accepts stable (`<= 10%` spread) readings `>= 0.5 A` into `baselines.json`, prints each wire on Serial, and sends a single grouped SMS (splitting automatically if > 160 ASCII chars).
3. **Derived Thresholds & Safety Checks:**
   - Learned channels derive `RUN_ON = 50%` and `RUN_OFF = 35%` of one unit's current automatically; for `units = 1`, fixed `RUN_OFF_AMPS` remains active as an extra stop check so an unloaded motor is still caught.
   - Learning refuses to start while `DISARMED` or while any channel is in alert/fault state.
   - If a new baseline differs by **> 25%** from the stored one, it keeps the old baseline and asks you to press **LEARN again within 30 s** to confirm (saving a `.bak` copy first).
4. **Overload Warning (Warning Only):** If a learned channel stays above `OVERLOAD_FRACTION * baseline` (`1.5×`) continuously for `OVERLOAD_SECONDS` (`60 s`), it sends `"WARNING: Wire N current X.XA, normal Y.YA (overload?)"` (at most 1 SMS/wire/hour, up to `OVERLOAD_MAX_REPEATS`), and sends a recovery note when returning `< 1.3 * baseline`. Brief 6× motor start-up surges do not trigger it, and the device takes zero automatic motor action.
5. **Important Limitations:**
   - **Similar motor sizes only:** Motors sharing one wire should be similar in HP/current; otherwise a small motor stopping may drop current by less than `degraded_fraction` (`0.5 × average unit`) and be missed.
   - **Changing `units`:** Whenever you add or remove an aerator on a wire, update `"units"` in `config.py`, upload it, and **run LEARN again** (the ESP32 detects `stored units != config units` at boot and warns you to re-learn).

### Testing the Jio 4G Modem (`BOOT_SMS`)
1. Insert an active Jio SIM (PIN unlocked, SMS plan active) into the A7670C with antenna attached and 5 V ≥ 2 A PSU connected.
2. Set `USE_MODEM = True` (keep `BOOT_SMS = True`) in `config.py`.
3. Boot the ESP32 and watch the AT log in Serial (`AT` -> `ATE0` -> `AT+CPIN?` -> `AT+CEREG?;+CREG?` -> `AT+CSQ` -> `AT+CIREG?` -> `AT+CMGF=1` -> `AT+CMGS`).
4. Confirm you receive `"Aerator Monitor online. Signal: X. Armed. Reset: PWRON."` on both numbers. Leave `BOOT_SMS = True` in production so unexpected WDT/power resets are reported (set `BOOT_SMS = False` only if you prefer silent reboots). If cellular connectivity drops mid-outage, critical alerts retry with exponential backoff up to 10 min and send ONE consolidated recovery status SMS when signal returns.

---

## 9. Troubleshooting Table

| Symptom | Likely Cause | Fix |
|---------|--------------|-----|
| **`Irms` reads ~`0.0 A` even when motor is ON** | CT clamped around **both** Live & Neutral (or >1 phase) | **Clamp ONE phase wire only!** Opposing currents cancel to 0 A. |
| **`Irms` jumps randomly or reads > 0.5 A when OFF** | Floating `GPIO34` or missing 1.65 V bias / `10 µF` cap | Check both `10 kΩ` divider resistors, `3.3 V`, `GND`, and `10 µF` cap. |
| **Modem keeps resetting / ESP32 browns out** | A7670C powered from ESP32 `3V3` or weak USB port | Use a dedicated **5 V ≥ 2 A** PSU + `470–1000 µF` cap for the modem, sharing `GND` only. |
| **Stuck at `AT+CEREG?;+CREG?` (`0,2` or `0,0`)** | No antenna, indoor metal panel blocking LTE, or inactive Jio SIM | Attach external LTE antenna outside metal panel; test Jio SIM in a phone first. |
| **`AT+CMGS` returns `ERROR`** | Jio SIM has data-only plan / no SMS balance, or `AT+CMGF=1` failed | Verify SMS sends from a phone; check `AT+CPIN?` and `+CSQ` signal (> 10). |
| **ADC throws error when `USE_TELEGRAM=True`** | Used an ADC2 pin instead of `GPIO34` | Keep sensor strictly on **ADC1 (`GPIO34`)**. |
| **`WDT` resets before Thonny can upload** | Tight crash loop with short WDT | Hold **BOOT** button, press **EN**, release **BOOT**, or connect via `mpremote` and set `ENABLE_WDT = False` temporarily. |

---

## 10. ELECTRICAL SAFETY (MUST READ BEFORE PANEL WORK)

> **DANGER — LETHAL MAINS VOLTAGE (230 V / 415 V AC):**
> - **Read-only monitoring:** This hardware only senses current via clip-on CTs; it never switches, trips, or controls any motor.
> - **Clamp ONE phase wire of each motor feeder only!** Never clamp multiple feeders together, never clamp all 3 phases together, and never clamp a normal 2-core cable (opposing Live and Neutral currents cancel out to ~0 A).
> - **Use a commercial line splitter cord for desk testing**—**NEVER cut or strip a mains cord yourself** and never touch bare live conductors. The SCT-013 clips around existing *insulated* single-core wire.
> - **Switch OFF the main isolator/MCB** and verify zero voltage with a tester/multimeter before opening or mounting anything inside the starter panel.
> - Keep the ESP32, modem, and low-voltage breadboard/PCB inside a dry insulated enclosure away from water splash and exposed contactor terminals.
> - **Get a qualified electrician** to build any test adapter or install the 4 CT clamps inside your pond starter panel.
