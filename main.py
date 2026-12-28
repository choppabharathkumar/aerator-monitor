"""
Aerator Monitor — Root Entry Point (4-Aerator + Learned Baseline Mode).

Supports up to 4 independent aerators/shared wires on ADC1 pins GPIO34, GPIO35,
GPIO32, GPIO33, persistent flash baseline learning via LEARN button (GPIO25, 3s hold),
shared arm/disarm button (GPIO27), alert grouping, and non-blocking AT SMS.
"""

import array
import gc
import machine

import config
from core.learn_manager import LearnManager
from core.monitor_config import build_monitor_config
from core.multi_channel import MultiChannelMonitor
from core.secrets_validator import validate_runtime_secrets
from device.button_handler import ButtonHandler
from device.esp_clock import EspClock
from device.flash_baseline_store import FlashBaselineStore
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


def _build_channel_sensor(ch: dict, shared_adc_buf):
    pin = ch["pin"]
    name = ch.get("name", "")
    if config.USE_SIM_SENSOR:
        return SimCurrentSensor(pin=pin, max_amps=ch.get("sim_max_amps", config.SIM_MAX_AMPS))

    from device.adc_current_sensor import AdcCurrentSensor
    return AdcCurrentSensor(
        pin=pin,
        ct_ratio=config.CT_RATIO,
        burden_ohms=config.BURDEN_OHMS,
        cal_factor=ch.get("cal_factor", config.CAL_FACTOR),
        mains_freq_hz=config.MAINS_FREQ_HZ,
        cycles=config.ADC_CYCLES,
        calibration_mode=config.CALIBRATION_MODE,
        shared_buf=shared_adc_buf,
        channel_name=name,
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
            enable_call=(config.ENABLE_CALL and (not getattr(config, "OBSERVE_ONLY", False))),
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
    """Initialize 4-channel monitor, persistent baseline store, buttons, and loop."""
    secrets_mod, secrets_ok = _load_secrets()
    if not secrets_ok:
        return False

    clock = EspClock()
    notifier = _build_notifier(clock, secrets_mod)
    baseline_store = FlashBaselineStore(config.BASELINE_FILE)

    monitor = MultiChannelMonitor(
        clock=clock,
        notifier=notifier,
        pond_name=config.POND_NAME,
        group_window_seconds=config.GROUP_WINDOW_SECONDS,
        baseline_store=baseline_store,
        learn_seconds=config.LEARN_SECONDS,
        learn_stability_pct=config.LEARN_STABILITY_PCT,
        min_learn_amps=config.MIN_LEARN_AMPS,
        learn_sanity_pct=config.LEARN_SANITY_PCT,
        relearn_diff_pct=config.RELEARN_DIFF_PCT,
        relearn_confirm_seconds=config.RELEARN_CONFIRM_SECONDS,
    )

    shared_adc_buf = None
    if not config.USE_SIM_SENSOR:
        from device.adc_current_sensor import AdcCurrentSensor
        shared_adc_buf = array.array("i", [0] * AdcCurrentSensor.BUFFER_SIZE)

    for ch in config.CHANNELS:
        enabled = bool(ch.get("enabled", True))
        sensor = _build_channel_sensor(ch, shared_adc_buf) if enabled else None
        ch_cfg = build_monitor_config(config, channel_cfg=ch)
        ch_id = ch_cfg.aerator_name or str(ch.get("id") or ch.get("name") or "1")
        monitor.add_channel(
            name=ch_id,
            pin=ch["pin"],
            enabled=enabled,
            sensor=sensor,
            cfg=ch_cfg,
            label=ch.get("label", ""),
            serial_name=ch_cfg.serial_name,
        )
    monitor.log_disabled_channels()

    monitor.load_stored_baselines()

    arm_button = ButtonHandler(
        pin=config.BUTTON_PIN,
        clock=clock,
        debounce_ms=config.BUTTON_DEBOUNCE_MS,
    )
    learn_button = ButtonHandler(
        pin=config.LEARN_BUTTON_PIN,
        clock=clock,
        debounce_ms=config.BUTTON_DEBOUNCE_MS,
    )
    led = StatusLed(pin=config.LED_PIN, clock=clock)
    wdt = _init_watchdog()

    led.set_mode(monitor.aggregate_led_state())

    if getattr(config, "OBSERVE_ONLY", False):
        print("[BOOT] OBSERVE_ONLY=True: alerts and calls are suppressed; daily summary active.")

    boot_announced = False
    if not config.USE_MODEM:
        monitor.emit_boot_online()
        monitor.notify_missing_baselines()
        boot_announced = True

    enabled_indices = monitor.enabled_indices()
    last_sweep_start_ms = clock.now_ms()
    sweep_start_ms = last_sweep_start_ms
    sweep_pending = []
    last_ui_ms = clock.now_ms()
    sweep_count = 0
    learn_hold_ms = int(config.LEARN_HOLD_SECONDS) * 1000

    while True:
        if wdt is not None:
            wdt.feed()

        now = clock.now_ms()

        # Poll shared buttons and refresh LED every UI_POLL_MS (20 ms)
        if clock.diff_ms(now, last_ui_ms) >= config.UI_POLL_MS:
            last_ui_ms = now
            if arm_button.poll():
                new_state = monitor.toggle_arm_all()
                led.set_mode(monitor.aggregate_led_state())
                print("[Button] All channels -> {}".format(new_state))

            if monitor.learn_manager().state() == LearnManager.STATE_CONFIRM_PENDING:
                if learn_button.poll():
                    monitor.trigger_learn()
                    led.set_mode(monitor.aggregate_led_state())
            elif learn_button.poll_hold(learn_hold_ms):
                monitor.trigger_learn()
                led.set_mode(monitor.aggregate_led_state())

            led.update()

        # Advance non-blocking modem / learn / batcher state machines
        notifier.tick()
        monitor.tick_background()

        if (not boot_announced) and hasattr(notifier, "is_ready") and notifier.is_ready():
            boot_announced = True
            banner = "Aerator Monitor online. Signal: {}. {}.".format(
                notifier.signal_strength(),
                "Disarmed" if monitor.aggregate_led_state() == "DISARMED" else "Armed",
            )
            print("[BOOT] {}".format(banner))
            if config.MODEM_TEST_MODE:
                print("[MODEM_TEST_MODE] Queuing boot test SMS...")
                notifier.send_alert(banner)
            monitor.notify_missing_baselines()

        # Start a new sequential channel sweep every SAMPLE_INTERVAL_MS (1000 ms)
        if (not sweep_pending) and clock.diff_ms(now, last_sweep_start_ms) >= config.SAMPLE_INTERVAL_MS:
            last_sweep_start_ms = now
            sweep_start_ms = now
            sweep_pending = list(enabled_indices)

        # Sample ONE channel per loop pass so WDT, modem.tick(), and buttons stay responsive
        if sweep_pending:
            ch_idx = sweep_pending.pop(0)
            monitor.step_channel(ch_idx)
            if wdt is not None:
                wdt.feed()

            if not sweep_pending:
                sweep_elapsed = clock.diff_ms(clock.now_ms(), sweep_start_ms)
                if sweep_elapsed > config.SAMPLE_INTERVAL_MS:
                    print(
                        "[WARN] Cycle overrun: {} ms > {} ms".format(
                            sweep_elapsed, config.SAMPLE_INTERVAL_MS
                        )
                    )
                led.set_mode(monitor.aggregate_led_state())
                if not config.CALIBRATION_MODE:
                    print(monitor.format_status_line())
                sweep_count += 1
                if sweep_count % 30 == 0:
                    gc.collect()

        if hasattr(machine, "idle"):
            machine.idle()
    return True


if __name__ == "__main__":
    main()
