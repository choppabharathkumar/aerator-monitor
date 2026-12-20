# Requirements — Aerator Monitor

## 1. Problem Statement
Aquaculture pond paddle-wheel aerators must run continuously during critical hours. If an aerator stops—due to manual switch-off, breaker trip, motor burnout, or a broken belt/gearbox causing the motor to spin unloaded—dissolved oxygen drops rapidly. Because the farm has no Wi-Fi and no smartphone app is desired, the controller must alert two caretakers via standard 4G SMS (Jio SIM). **The system is strictly read-only monitoring with zero motor control or switching outputs.**

## 2. User Stories & Acceptance Criteria

| ID | User Story | Acceptance Criteria | Phase |
|----|------------|---------------------|-------|
| **US-1** | As a pond owner, I want the device to monitor motor current non-invasively every ~1 s without blocking. | Reads `Irms` once per `SAMPLE_INTERVAL_MS` (1000 ms) using cooperative loop (`ticks_ms`/`ticks_diff`, zero `time.sleep()`); WDT active. | Phase 1–3 |
| **US-2** | As a pond owner, I want noisy spikes and brief power dips ignored. | Median-of-5 smoothing; hysteresis (`RUN_ON_AMPS` for 3 consecutive readings vs. `RUN_OFF_AMPS`); stops < `ALERT_DELAY_SECONDS` (30 s) cause zero alerts. | Phase 2 |
| **US-3** | As a pond owner, I want an SMS to 2 numbers when the aerator stays stopped for 30 s. | Sends concise ASCII SMS (<160 chars) containing current, `NORMAL_AMPS_HINT`, duration, and `POND_NAME` to all numbers in `secrets.py`. | Phase 2–3 |
| **US-4** | As a pond owner, I want reminders while the aerator remains stopped, without spamming forever. | Sends reminder every `REMIND_EVERY_MINUTES` (10 min), capped at `MAX_REMINDERS` (6). | Phase 2 |
| **US-5** | As a pond owner, I want confirmation when the aerator actually stays running again. | Requires continuous run >= `RECOVERY_SECONDS` (10 s) before transitioning `STOPPED_ALERTED` -> `RUNNING` and sending `OK` SMS with outage minutes. | Phase 2 |
| **US-6** | As a farmer installing or rebooting the box, I don't want false alerts before the motor starts, yet I still want to know if it stays off too long. | `ARM_ON_FIRST_RUN=True` waits in `BOOT` until first `RUNNING`; if off for `BOOT_GRACE_MINUTES` (10 min), sends `"OFF since boot"` alert. | Phase 2 |
| **US-7** | As a technician servicing the motor, I want a button to disarm/arm alerts with a clear LED indicator. | Short press on `GPIO27` toggles `DISARMED`; no alerts sent while disarmed; `GPIO2` LED shows distinct blink pattern. | Phase 1–2 |
| **US-8** | As a beginner, I want to verify the hardware on a bench and tune calibration easily. | Boot status message (`"Aerator Monitor online. Signal: X. Armed."`), `CALIBRATION_MODE` raw+Irms printout, `MODEM_TEST_MODE` SMS test, optional daily alive flag (default OFF), optional `ENABLE_CALL=False`. | Phase 1–3 |
| **US-9** | As a pond owner with up to 4 aerators, I want one ESP32 to watch A1–A4 independently and group simultaneous alerts. | Per-channel `CHANNELS` (`GPIO34, 35, 32, 33`), `enabled` & `alert_if_off_at_boot` flags, optional `label`, 5 s `GROUP_WINDOW_SECONDS` batching (mixed events combined if <= 160 ASCII chars else split), fault isolation (`"Sensor problem on Aerator N"`). | Change 1 |
| **US-10** | As a pond owner with shared motor wires (1–4 aerators per wire), I want a LEARN button to calibrate baselines persistently. | `GPIO25` 3 s hold -> 20 s stable learn, atomic `baselines.json` + `.bak`, >25% re-learn 30 s confirmation, `B - 0.5*unit` / `B - 0.3*unit` hysteresis, escalation & partial recovery, `units=1` fixed `RUN_OFF_AMPS` check, `units>1` missing-baseline boot SMS. | Change 2 |
