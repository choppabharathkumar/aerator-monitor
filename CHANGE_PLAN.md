# Change Plan — 4-Aerator Multi-Channel Support

> **Status:** Approved with 5 conditions (implemented below).

---

## 1. Plain-English Summary of the Change

One ESP32 DevKit V1 monitors up to **4 aerators (`1`–`4`)** on **4 ADC1 pins (`GPIO34`, `GPIO35`, `GPIO32`, `GPIO33`)**:
- Each enabled channel has an independent `AeratorStateMachine` and `MedianFilter(5)` with per-channel `run_on_amps`, `run_off_amps`, `normal_amps_hint`, `cal_factor`, `alert_if_off_at_boot` (default `True`), and optional `label`.
- Channel `name` stays `"1"`–`"4"`; when `label` is set, single alerts read `"Aerator 2 (<label>)"`.
- One shared `INotifier` and one shared Arm/Disarm button (`GPIO27`) serve all channels.
- **Alert Grouping (`GROUP_WINDOW_SECONDS = 5`):**
  - Alerts, reminders, and recoveries arriving within `5 s` are grouped into one SMS (`"ALERT: Aerators 1,2,3,4 STOPPED. Pond1"`).
  - **Mixed events rule (e.g., `STOPPED` + `RECOVERED` in the same 5 s window):** Combined into **one SMS** if the combined ASCII text fits within **160 characters**; otherwise sent as **separate SMS messages** (never truncated silently).
  - **Worst-case alert latency:** ~33 s (1 s cadence + 3-sample median-of-5 lag + 30 s `ALERT_DELAY_SECONDS`) + 5 s `GROUP_WINDOW_SECONDS` = **~38 s** (bounded `<= 40 s`).
- **Intentionally Off Aerator (`alert_if_off_at_boot = False`):** Remains silently in `BOOT` if off at startup (no `"OFF since boot"` alert), then automatically arms into `RUNNING` once started.
- **Fault Isolation:** If one channel raises an exception or reports invalid readings (`is_valid() == False`), that channel logs the error and sends **one** `"ALERT: Sensor problem on Aerator N. Pond1"` SMS while the other channels keep running normally.
- **Sequential Sampling:** Reads enabled channels one after another (~100 ms each = ~400 ms total), feeds `WDT` and steps `notifier.tick()` + `button.poll()` between every channel, and warns if total sweep time exceeds `1000 ms`.

---

## 2. Files Created or Updated

| File | Purpose |
|------|---------|
| `config.py` | `GROUP_WINDOW_SECONDS = 5` and `CHANNELS` list (`1`–`4` on `GPIO34, 35, 32, 33`, optional `label`, `alert_if_off_at_boot`) |
| `core/monitor_config.py` | Added `aerator_name`, `aerator_label`, `alert_if_off_at_boot`, and `channel_cfg` support in `build_monitor_config()` |
| `core/state_machine.py` | Aerator name/label formatting, `alert_if_off_at_boot` check in `BOOT`, and optional `alert_sink` hook for `AlertBatcher` |
| `core/alert_batcher.py` | Pure-Python `AlertBatcher` grouping same-kind events & combining mixed events <= 160 ASCII chars |
| `core/multi_channel.py` | Pure-Python `MultiChannelMonitor` with per-channel machines, fault isolation, `toggle_arm_all()`, and LED priority |
| `device/adc_current_sensor.py` | Supports shared pre-allocated `sample_buf` so 4 channels reuse 12 KB RAM cleanly |
| `device/modem_notifier.py` | Added `rxbuf=512` on `UART2` to avoid RX drops during 100 ms ADC bursts |
| `main.py` | Sequential multi-channel sampling, `wdt.feed()` + `notifier.tick()` between channels, overrun warning, 4-channel serial log |
| `diagram.json` + `wokwi_flat/` | 4 potentiometers (`GPIO34, 35, 32, 33`), button (`GPIO27`), LED (`GPIO2`); regenerated flat build |
| `tests/test_multi_channel.py` | Unit tests for all 4-channel, grouping, mixed-event, boot-off, fault-isolation, worst-case bound, and mutation cases |
| `README.md` + `docs/*` | 4-channel wiring, stiff shared 1.65 V bias, per-CT burden, safety rules, updated SDLC docs |

---

## 3. Risks and Mitigations

- **Shared 1.65 V bias cross-talk:** Mitigated in `README.md` by using a stiff divider (`2.2 kΩ / 2.2 kΩ` + `47 µF` cap) and separate burden resistor across each CT's own leads.
- **4-channel RAM usage:** Mitigated by passing one shared `array.array('i', [0] * 3000)` (12 KB total) to all 4 sequential `AdcCurrentSensor` objects.
- **UART2 overflow during ADC sampling:** Mitigated with `rxbuf=512` and `notifier.tick()` between each channel.
- **Mixed-event SMS truncation:** Strictly forbidden — messages > 160 ASCII chars automatically split into separate SMS.
