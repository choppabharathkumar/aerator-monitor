"""
Aerator Monitor — Root Entry Point (Phase 3: Simulation + Real Hardware).

Supports both Wokwi simulation (USE_SIM_SENSOR=True, USE_MODEM=False) and
real ESP32 hardware (AdcCurrentSensor + ModemNotifier / optional TelegramNotifier).
Cooperative non-blocking loop using time.ticks_ms() and time.ticks_diff().
"""

import gc
import machine

import config
from core.monitor_config import build_monitor_config
from core.secrets_validator import validate_runtime_secrets
from core.state_machine import AeratorStateMachine
from device.button_handler import ButtonHandler
from device.esp_clock import EspClock
from device.serial_notifier import SerialNotifier
from device.sim_current_sensor import SimCurrentSensor
from device.status_led import StatusLed


def _load_secrets():
    """
    Load secrets module and validate against active sensor/notifier flags.

    Returns `(secrets_mod, is_valid)`. Whenever real CT sensing (USE_SIM_SENSOR=False)
    or real messaging (USE_MODEM=True or USE_TELEGRAM=True) is enabled, refuses startup
    loudly if `secrets.py` is missing, empty, or contains placeholder values.
    """
    import secrets_example
    placeholder_numbers = getattr(secrets_example, "ALERT_NUMBERS", [])

    try:
        import secrets
        secrets_mod = secrets
    except ImportError:
        secrets_mod = None

    ok = validate_runtime_secrets(
        config.USE_SIM_SENSOR,
        secrets_mod,
        placeholder_numbers,
        use_modem=config.USE_MODEM,
        use_telegram=config.USE_TELEGRAM,
        example_mod=secrets_example,
    )
    if not ok:
        return None, False

    return (secrets_mod if secrets_mod is not None else secrets_example), True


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


def _build_sensor():
    if config.USE_SIM_SENSOR:
        print("[Sensor] Using SimCurrentSensor (Wokwi pot on GPIO{})".format(config.CURRENT_SENSOR_PIN))
        return SimCurrentSensor(pin=config.CURRENT_SENSOR_PIN, max_amps=config.SIM_MAX_AMPS)

    from device.adc_current_sensor import AdcCurrentSensor
    print("[Sensor] Using AdcCurrentSensor (CT clamp on GPIO{})".format(config.CURRENT_SENSOR_PIN))
    return AdcCurrentSensor(
        pin=config.CURRENT_SENSOR_PIN,
        ct_ratio=config.CT_RATIO,
        burden_ohms=config.BURDEN_OHMS,
        cal_factor=config.CAL_FACTOR,
        mains_freq_hz=config.MAINS_FREQ_HZ,
        cycles=config.ADC_CYCLES,
        calibration_mode=config.CALIBRATION_MODE,
    )


def _build_notifier(clock: EspClock, secrets_mod):
    numbers = getattr(secrets_mod, "ALERT_NUMBERS", [])
    if config.USE_MODEM:
        from device.modem_notifier import ModemNotifier
        print("[Notifier] Using ModemNotifier (SIMCom A7670C on UART{})".format(config.MODEM_UART_ID))
        return ModemNotifier(
            clock=clock,
            numbers=numbers,
            uart_id=config.MODEM_UART_ID,
            rx_pin=config.MODEM_RX_PIN,
            tx_pin=config.MODEM_TX_PIN,
            baud=config.MODEM_BAUD,
            pwrkey_pin=config.MODEM_PWRKEY_PIN,
            enable_call=config.ENABLE_CALL,
            call_ring_seconds=config.CALL_RING_SECONDS,
        )

    if config.USE_TELEGRAM:
        from device.telegram_notifier import TelegramNotifier
        print("[Notifier] Using TelegramNotifier (Wi-Fi hotspot)")
        return TelegramNotifier(
            clock=clock,
            ssid=getattr(secrets_mod, "WIFI_SSID", ""),
            password=getattr(secrets_mod, "WIFI_PASSWORD", ""),
            bot_token=getattr(secrets_mod, "TELEGRAM_BOT_TOKEN", ""),
            chat_id=getattr(secrets_mod, "TELEGRAM_CHAT_ID", ""),
        )

    print("[Notifier] Using SerialNotifier (mock SMS to Serial)")
    return SerialNotifier(numbers=numbers)


def main() -> bool:
    """Initialize configured sensor, notifier, and state machine, then loop."""
    secrets_mod, secrets_ok = _load_secrets()
    if not secrets_ok:
        return False

    clock = EspClock()
    sensor = _build_sensor()
    notifier = _build_notifier(clock, secrets_mod)
    monitor_cfg = build_monitor_config(config)

    sm = AeratorStateMachine(
        clock=clock,
        sensor=sensor,
        notifier=notifier,
        cfg=monitor_cfg,
    )
    button = ButtonHandler(
        pin=config.BUTTON_PIN,
        clock=clock,
        debounce_ms=config.BUTTON_DEBOUNCE_MS,
    )
    led = StatusLed(pin=config.LED_PIN, clock=clock)
    wdt = _init_watchdog()

    led.set_mode(sm.state())

    # SerialNotifier is ready immediately; ModemNotifier finishes registration first
    boot_announced = False
    if not config.USE_MODEM:
        sm.emit_boot_online()
        boot_announced = True

    last_sample_ms = clock.now_ms()
    last_ui_ms = clock.now_ms()
    prev_state = sm.state()
    sample_count = 0

    while True:
        if wdt is not None:
            wdt.feed()

        now = clock.now_ms()

        # Poll button and refresh LED every UI_POLL_MS (20 ms)
        if clock.diff_ms(now, last_ui_ms) >= config.UI_POLL_MS:
            last_ui_ms = now
            if button.poll():
                new_state = sm.toggle_arm()
                led.set_mode(new_state)
                print("[Button] State -> {}".format(new_state))
                prev_state = new_state
            led.update()

        # Advance non-blocking modem / Wi-Fi state machines
        notifier.tick()

        # Once modem completes SIM/network registration, print boot banner (and send test SMS if enabled)
        if (not boot_announced) and hasattr(notifier, "is_ready") and notifier.is_ready():
            boot_announced = True
            banner = "Aerator Monitor online. Signal: {}. {}.".format(
                notifier.signal_strength(),
                "Disarmed" if sm.state() == "DISARMED" else "Armed",
            )
            print("[BOOT] {}".format(banner))
            if config.MODEM_TEST_MODE:
                print("[MODEM_TEST_MODE] Queuing boot test SMS...")
                notifier.send_alert(banner)

        # Sample current and step state machine once per SAMPLE_INTERVAL_MS (1000 ms)
        if clock.diff_ms(now, last_sample_ms) >= config.SAMPLE_INTERVAL_MS:
            last_sample_ms = now
            cur_state = sm.update()
            if cur_state != prev_state:
                print("[State] {} -> {}".format(prev_state, cur_state))
                led.set_mode(cur_state)
                prev_state = cur_state

            if not config.CALIBRATION_MODE:
                print(
                    "Irms (filtered): {:.2f} A | State: {} | Pond: {}".format(
                        sm.filtered_amps(),
                        cur_state,
                        config.POND_NAME,
                    )
                )

            sample_count += 1
            if sample_count % 30 == 0:
                gc.collect()

        if hasattr(machine, "idle"):
            machine.idle()
    return True


if __name__ == "__main__":
    main()
