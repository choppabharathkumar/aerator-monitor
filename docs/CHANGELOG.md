# Changelog — Aerator Monitor

## [0.1.0] - Phase 1: Foundation & Simulation (MicroPython)
### Added
- `PLAN.md` updated for MicroPython (`core/` + `device/` split, root entry files, Wokwi, `pytest`, and hardware/MicroPython risks).
- Root configuration and project files: `config.py` (including `NORMAL_AMPS_HINT`), `secrets_example.py`, `.gitignore`, `pyproject.toml`, `README.md`.
- Pure-Python `core/` abstractions (`IClock`, `ICurrentSensor`, `INotifier`) and `MonitorConfig` with zero `machine`/`uos`/`abc` imports.
- ESP32 MicroPython `device/` drivers: `EspClock` (`ticks_ms`/`ticks_diff`), `SimCurrentSensor` (GPIO34 pot 0–10 A), `SerialNotifier`, `ButtonHandler` (GPIO27), `StatusLed` (GPIO2).
- Root `boot.py` and non-blocking cooperative `main.py` with `machine.WDT` and startup message `"Aerator Monitor online. Signal: N/A. Armed."`.
- Wokwi simulation files (`wokwi.toml`, `diagram.json`) for ESP32 + potentiometer + button + LED.
- SDLC documentation in `docs/`: `requirements.md`, `design.md` (with full state transition table and `ticks_diff` < ~6-day limit), `test-plan.md`, and `CHANGELOG.md`.
