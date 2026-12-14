"""
Aerator Monitor — Root Entry Point (Phase 1: Foundation & Simulation).

Runs a non-blocking cooperative loop on ESP32 MicroPython using time.ticks_ms()
and time.ticks_diff(). No time.sleep() is used anywhere in the main logic.
"""

import gc
import machine

import config
from device.button_handler import ButtonHandler
from device.esp_clock import EspClock
from device.serial_notifier import SerialNotifier
from device.sim_current_sensor import SimCurrentSensor
from device.status_led import StatusLed


def _load_alert_numbers():
    """Load phone numbers from git-ignored secrets.py, or warn & use example."""
    try:
        import secrets
        return getattr(secrets, "ALERT_NUMBERS", [])
    except ImportError:
        print("[WARN] secrets.py not found; using secrets_example.py placeholders.")
        import secrets_example
        return getattr(secrets_example, "ALERT_NUMBERS", [])


def _init_watchdog():
    """Initialize hardware watchdog timer if enabled and supported."""
    if not config.ENABLE_WDT:
        print("[WDT] Disabled in config.py")
        return None
    if hasattr(machine, "WDT"):
        print("[WDT] Enabled ({} ms timeout)".format(config.WDT_TIMEOUT_MS))
        return machine.WDT(timeout=config.WDT_TIMEOUT_MS)
    print("[WDT] machine.WDT not available on this build")
    return None


def main() -> None:
    """Initialize Phase 1 simulated hardware and run the cooperative loop."""
    clock = EspClock()
    numbers = _load_alert_numbers()
    sensor = SimCurrentSensor(pin=config.CURRENT_SENSOR_PIN, max_amps=config.SIM_MAX_AMPS)
    notifier = SerialNotifier(numbers=numbers)
    button = ButtonHandler(
        pin=config.BUTTON_PIN,
        clock=clock,
        debounce_ms=config.BUTTON_DEBOUNCE_MS,
    )
    led = StatusLed(pin=config.LED_PIN, clock=clock)
    wdt = _init_watchdog()

    armed = True
    led.set_mode("ARMED")

    # Amendment 1: Emit standard startup status message
    boot_msg = "Aerator Monitor online. Signal: {}. Armed.".format(notifier.signal_strength())
    notifier.send_alert(boot_msg)
    print("[Phase 1] Simulating CT clamp on GPIO34 (0-{} A). Press GPIO27 button to arm/disarm.".format(
        config.SIM_MAX_AMPS
    ))

    last_sample_ms = clock.now_ms()
    last_ui_ms = clock.now_ms()
    sample_count = 0

    while True:
        if wdt is not None:
            wdt.feed()

        now = clock.now_ms()

        # Poll button and refresh LED every UI_POLL_MS (20 ms)
        if clock.diff_ms(now, last_ui_ms) >= config.UI_POLL_MS:
            last_ui_ms = now
            if button.poll():
                armed = not armed
                led.set_mode("ARMED" if armed else "DISARMED")
                print("[Button] Mode -> {}".format("ARMED" if armed else "DISARMED (maintenance)"))
            led.update()

        # Advance any non-blocking notifier tasks
        notifier.tick()

        # Measure and print Irms once per SAMPLE_INTERVAL_MS (1000 ms)
        if clock.diff_ms(now, last_sample_ms) >= config.SAMPLE_INTERVAL_MS:
            last_sample_ms = now
            amps = sensor.read_amps()
            state_label = "ARMED" if armed else "DISARMED"
            print("Irms: {:.2f} A | Mode: {} | Pond: {}".format(amps, state_label, config.POND_NAME))

            sample_count += 1
            if sample_count % 30 == 0:
                gc.collect()

        # Yield briefly to RTOS idle task without blocking/sleeping
        if hasattr(machine, "idle"):
            machine.idle()


if __name__ == "__main__":
    main()
