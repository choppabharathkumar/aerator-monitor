# Aerator Monitor (ESP32 MicroPython)

Low-cost aquaculture pond aerator monitor using an ESP32 DevKit V1, an SCT-013 clip-on current transformer, and a SIMCom A7670C 4G LTE modem (Jio SIM) to send SMS alerts when the aerator stops or recovers.

> **Folder Name Note:** If you open this folder on Windows with spaces (`Aerator Monitor`), wrap paths in quotes in terminal commands (e.g. `cd "B:\Aerator Monitor"`). If you prefer no spaces, you can safely close your editor, rename the folder to `aerator-monitor`, and reopen it.

---

## Project Status

- **Phase 1 (Current):** Foundation, pure-Python interfaces (`core/`), Phase 1 MicroPython drivers (`device/`), Wokwi circuit & simulation setup, and SDLC documentation (`docs/`).
- **Phase 2 (Next):** Core state machine, `pytest` unit tests with `FakeClock`, and full Wokwi alert/recovery simulation.
- **Phase 3 (Later):** Real 50 Hz `AdcCurrentSensor` (with calibration mode), `ModemNotifier` (A7670C AT commands), optional Telegram fallback, full wiring & troubleshooting guide.

---

## 1. Setup Secrets First (Local Only)

Before uploading to a real ESP32, copy `secrets_example.py` to `secrets.py` in the project root and put your real phone numbers in `secrets.py`:

```powershell
Copy-Item secrets_example.py secrets.py
```

`secrets.py` is listed in `.gitignore` and must **never** be committed to Git. (In Phase 1 Wokwi testing, if `secrets.py` is absent, `main.py` falls back cleanly to `secrets_example.py` with a warning.)

---

## 2. How to Run in Wokwi Simulator (Phase 1)

### Option A: Wokwi Web (Fastest for Beginners — No Local Firmware Download Needed)
1. Open [https://wokwi.com/projects/new/micropython-esp32](https://wokwi.com/projects/new/micropython-esp32).
2. Click the **`diagram.json`** tab in Wokwi and replace its contents with this repo's `diagram.json`.
3. Add project files in Wokwi (`New File` / upload) keeping the exact root layout:
   - `boot.py`, `main.py`, `config.py`, `secrets_example.py`
   - `core/__init__.py`, `core/interfaces.py`, `core/monitor_config.py`
   - `device/__init__.py`, `device/esp_clock.py`, `device/sim_current_sensor.py`, `device/serial_notifier.py`, `device/button_handler.py`, `device/status_led.py`
   *(Tip: if Wokwi Web's file drawer prefers flat files or folders, Wokwi supports `/` paths like `core/interfaces.py` directly via the `+` -> New File menu.)*
4. Click the green **Play** button.

### Option B: Wokwi VS Code Extension + `mpremote`
1. Install the **Wokwi Simulator** extension in VS Code and **mpremote** (`py -m pip install mpremote`).
2. Download the latest `ESP32_GENERIC` `.bin` from [micropython.org/download/ESP32_GENERIC](https://micropython.org/download/ESP32_GENERIC/) into `firmware/ESP32_GENERIC.bin` (do not commit `.bin` files).
3. Uncomment `firmware` and `rfc2217ServerPort = 4000` in `wokwi.toml` and start the Wokwi simulator (`F1` -> `Wokwi: Start Simulator`).
4. In a PowerShell terminal, copy the root files and `core/` + `device/` folders into the simulated ESP32 flash:
   ```powershell
   py -m mpremote connect port:rfc2217://localhost:4000 cp boot.py main.py config.py secrets_example.py :
   py -m mpremote connect port:rfc2217://localhost:4000 cp -r core device :
   py -m mpremote connect port:rfc2217://localhost:4000 reset
   ```

### What You Should See in Phase 1
- Serial Monitor prints:
  - `[boot] Aerator Monitor starting...`
  - `[WDT] Enabled (15000 ms timeout)`
  - `[SMS -> +919800000001, +919800000002] (44 chars) Aerator Monitor online. Signal: N/A. Armed.`
  - `Irms: X.XX A | Mode: ARMED | Pond: Pond1` every 1 second.
- Turning the **potentiometer** smoothly changes `Irms` between `0.00 A` and `10.00 A`.
- Pressing the **yellow button (GPIO27)** prints `[Button] Mode -> DISARMED (maintenance)` and changes the **blue LED (GPIO2)** from a steady heartbeat to a 1 Hz slow blink.

---

## 3. How to Run PC Unit Tests (`pytest`)

Install `pytest` once on Windows:
```powershell
py -m pip install pytest
```
Run all tests:
```powershell
py -m pytest
```
*(In Phase 1, `core/` contains interfaces and config only; the full state machine test suite is added in Phase 2.)*

---

## 4. How to Flash MicroPython & Upload Files to a Real ESP32 (Windows)

### Method 1: Thonny IDE (Easiest Graphical Tool for Beginners)
1. Download and install **Thonny** from [https://thonny.org/](https://thonny.org/).
2. Plug your ESP32 DevKit V1 into your PC via a **data-capable** USB cable (if no COM port appears, install the CP2102 or CH340 USB-UART driver).
3. In Thonny: **Tools -> Options -> Interpreter**:
   - Select **MicroPython (ESP32)** and your COM port.
   - Click **Install or update MicroPython (esptool)** (first time only) to flash the latest `ESP32_GENERIC` MicroPython firmware.
4. In Thonny's left **Files** pane (`View -> Files`), browse to this project folder.
5. Select `boot.py`, `main.py`, `config.py`, `secrets.py`, `core/`, and `device/`, right-click -> **Upload to /**.
6. Press the **EN/RST** button on the ESP32 and watch the Thonny Shell.

### Method 2: Command Line (`esptool` + `mpremote`)
```powershell
# 1. Install tools once
py -m pip install esptool mpremote

# 2. First time only: erase flash and flash MicroPython .bin (replace COM3 with your port)
py -m esptool --port COM3 erase_flash
py -m esptool --port COM3 --baud 460800 write_flash 0x1000 ESP32_GENERIC.bin

# 3. Upload root files + core/ + device/ to ESP32 flash root
py -m mpremote connect COM3 cp boot.py main.py config.py secrets.py :
py -m mpremote connect COM3 cp -r core device :

# 4. Reset and watch serial output
py -m mpremote connect COM3 reset
py -m mpremote connect COM3 repl
```

---

## 5. Electrical Safety Notice (Read Before Touching Any Pond Panel!)

> **DANGER — HIGH VOLTAGE:**
> - **Clamp ONE phase wire only!** Never clamp both Live and Neutral together (or multiple phases of a 3-phase supply), because opposing magnetic fields cancel out to ~0 A and give false readings.
> - **NEVER cut, strip, or touch live AC conductors.** An SCT-013 clips around the insulated wire.
> - **Always switch off the main breaker/isolator** and verify with a tester before opening or wiring inside the starter panel.
> - If your pond uses a **3-phase motor** or you are unsure which wire is a single phase, **get a qualified electrician** to install the CT clamp inside the panel.

*(Full wiring pin table, SCT-013 burden/bias circuit, clamp-meter calibration steps, and troubleshooting table will be completed in Phase 3.)*
