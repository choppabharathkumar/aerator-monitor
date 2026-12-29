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
from core.monitor_config import (
    build_monitor_config,
    format_reset_reason,
    resolve_notify_mode,
    validate_level_thresholds,
)
from core.multi_channel import MultiChannelMonitor
from core.rms_math import validate_ct_config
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


def _build_channel_sensor(ch: dict, shared_adc_buf, clock=None):
    pin = ch["pin"]
    name = ch.get("name") or str(ch.get("id", ""))
    if config.USE_SIM_SENSOR:
        scen = str(getattr(config, "SIM_SCENARIO", "pot") or "pot").strip().lower()
        if scen != "pot" and clock is not None:
            from core.sim_scenarios import ScenarioCurrentSensor
            print("[Sim] Using scripted SIM_SCENARIO='{}'".format(scen))
            return ScenarioCurrentSensor(clock=clock, scenario=scen)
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
        ct_type=getattr(config, "CT_TYPE", "current_output"),
        ct_fullscale_amps=getattr(config, "CT_FULLSCALE_AMPS", 30.0),
        ct_fullscale_volts=getattr(config, "CT_FULLSCALE_VOLTS", 1.0),
        max_amps=ch.get("max_amps", getattr(config, "MAX_AMPS", 0.0)),
        clip_tol_pct=getattr(config, "ADC_CLIP_TOLERANCE_PCT", 2.0),
        clip_share_pct=getattr(config, "ADC_CLIP_SHARE_PCT", 2.0),
        min_samples_per_cycle=getattr(config, "ADC_MIN_SAMPLES_PER_CYCLE", 20.0),
    )


def _build_notifier(clock: EspClock, secrets_mod, on_recovery=None):
    numbers = getattr(secrets_mod, "ALERT_NUMBERS", [])
    observe_only = bool(getattr(config, "OBSERVE_ONLY", False))
    eff_mode = "sms" if observe_only else resolve_notify_mode(config)
    ring_s = int(getattr(config, "RING_SECONDS", getattr(config, "CALL_RING_SECONDS", 15)))
    call_retry = int(getattr(config, "CALL_RETRY_LIMIT", 1))
    call_repeats = int(getattr(config, "CALL_MAX_REPEATS", 2))
    call_cooldown = int(getattr(config, "CALL_COOLDOWN_MINUTES", 10))

    if config.USE_MODEM:
        from device.flash_alert_queue_store import FlashAlertQueueStore
        from device.modem_notifier import ModemNotifier
        print(
            "[Notifier] Using ModemNotifier (SIMCom A7670C on UART{}, mode={})".format(
                config.MODEM_UART_ID, eff_mode
            )
        )
        q_store = FlashAlertQueueStore(getattr(config, "ALERT_QUEUE_FILE", "alert_queue.json"))
        return ModemNotifier(
            clock=clock,
            numbers=numbers,
            uart_id=config.MODEM_UART_ID,
            rx_pin=config.MODEM_RX_PIN,
            tx_pin=config.MODEM_TX_PIN,
            baud=config.MODEM_BAUD,
            pwrkey_pin=config.MODEM_PWRKEY_PIN,
            enable_call=False,
            notify_mode=eff_mode,
            ring_seconds=ring_s,
            call_retry_limit=call_retry,
            call_max_repeats=call_repeats,
            call_cooldown_minutes=call_cooldown,
            observe_only=observe_only,
            queue_store=q_store,
            on_recovery=on_recovery,
        )

    if config.USE_TELEGRAM:
        from device.telegram_notifier import TelegramNotifier
        print("[Notifier] Using TelegramNotifier (EXPERIMENTAL Wi-Fi hotspot)")
        return TelegramNotifier(
            clock=clock,
            ssid=getattr(secrets_mod, "WIFI_SSID", ""),
            password=getattr(secrets_mod, "WIFI_PASSWORD", ""),
            bot_token=getattr(secrets_mod, "TELEGRAM_BOT_TOKEN", ""),
            chat_id=getattr(secrets_mod, "TELEGRAM_CHAT_ID", ""),
            observe_only=observe_only,
        )

    print("[Notifier] Using SerialNotifier (SIMULATED mode={})".format(eff_mode))
    serial_n = SerialNotifier(
        numbers=numbers,
        notify_mode=eff_mode,
        ring_seconds=ring_s,
        call_max_repeats=call_repeats,
        call_cooldown_minutes=call_cooldown,
        clock=clock,
        observe_only=observe_only,
    )
    scen = str(getattr(config, "SIM_SCENARIO", "pot") or "pot").strip().lower()
    if getattr(config, "USE_SIM_SENSOR", True) and scen == "network_fail":
        from core.sim_scenarios import SimNetworkLinkNotifier
        return SimNetworkLinkNotifier(serial_n, clock=clock, on_recovery=on_recovery)
    return serial_n


def _validate_ct_settings() -> bool:
    """Validate global + per-channel CT_TYPE/scale & level thresholds at boot."""
    try:
        warn = validate_ct_config(
            ct_type=getattr(config, "CT_TYPE", "current_output"),
            ct_ratio=getattr(config, "CT_RATIO", 2000.0),
            burden_ohms=getattr(config, "BURDEN_OHMS", 33.0),
            ct_fullscale_amps=getattr(config, "CT_FULLSCALE_AMPS", 30.0),
            ct_fullscale_volts=getattr(config, "CT_FULLSCALE_VOLTS", 1.0),
            cal_factor=getattr(config, "CAL_FACTOR", 1.0),
            max_amps=getattr(config, "MAX_AMPS", 0.0),
            clip_tol_pct=getattr(config, "ADC_CLIP_TOLERANCE_PCT", 2.0),
        )
        if warn:
            print(warn)

        seen_warnings = set()
        if warn:
            seen_warnings.add(warn)

        enabled_chs = [ch for ch in getattr(config, "CHANNELS", []) if ch.get("enabled", True)]
        if not enabled_chs:
            summary = validate_level_thresholds(config, None)
            print(summary)
            return True

        for ch in enabled_chs:
            ch_warn = validate_ct_config(
                ct_type=ch.get("ct_type", getattr(config, "CT_TYPE", "current_output")),
                ct_ratio=ch.get("ct_ratio", getattr(config, "CT_RATIO", 2000.0)),
                burden_ohms=ch.get("burden_ohms", getattr(config, "BURDEN_OHMS", 33.0)),
                ct_fullscale_amps=ch.get("ct_fullscale_amps", getattr(config, "CT_FULLSCALE_AMPS", 30.0)),
                ct_fullscale_volts=ch.get("ct_fullscale_volts", getattr(config, "CT_FULLSCALE_VOLTS", 1.0)),
                cal_factor=ch.get("cal_factor", getattr(config, "CAL_FACTOR", 1.0)),
                max_amps=ch.get("max_amps", getattr(config, "MAX_AMPS", 0.0)),
                clip_tol_pct=getattr(config, "ADC_CLIP_TOLERANCE_PCT", 2.0),
            )
            if ch_warn and ch_warn not in seen_warnings:
                seen_warnings.add(ch_warn)
                print(ch_warn)
            summary = validate_level_thresholds(config, ch)
            print(summary)
        return True
    except ValueError as exc:
        print("[FATAL] Invalid configuration in config.py: {}".format(exc))
        return False


def handle_boot_announcement(monitor: MultiChannelMonitor, notifier, cfg, reset_reason: str = "UNKNOWN") -> bool:
    """Log boot banner and queue boot SMS with reset reason before missing-baseline warnings."""
    armed_word = "Disarmed" if monitor.aggregate_led_state() == "DISARMED" else "Armed"
    banner = "Aerator Monitor online. Signal: {}. {}. Reset: {}.".format(
        notifier.signal_strength(),
        armed_word,
        reset_reason,
    )
    print("[BOOT] {}".format(banner))
    sent = False
    fn = getattr(notifier, "send_alert_with_meta", None)

    def _emit_boot():
        if fn is not None:
            try:
                return bool(fn(banner, kind="BOOT_SMS", channel="0", call_eligible=False))
            except TypeError:
                return bool(fn(banner, kind="BOOT_SMS", channel="0"))
        return bool(notifier.send_alert(banner))

    if not getattr(cfg, "USE_MODEM", False):
        sent = _emit_boot()
    elif getattr(cfg, "BOOT_SMS", True) or getattr(cfg, "MODEM_TEST_MODE", False):
        print("[BOOT_SMS] Queuing boot online SMS (reset={})...".format(reset_reason))
        sent = _emit_boot()
    monitor.notify_missing_baselines()
    return sent


def main() -> bool:
    """Initialize 4-channel monitor, persistent baseline store, buttons, and loop."""
    if not _validate_ct_settings():
        return False

    secrets_mod, secrets_ok = _load_secrets()
    if not secrets_ok:
        return False

    reset_reason = format_reset_reason(machine)
    clock = EspClock()
    holder = {"mon": None}
    notifier = _build_notifier(
        clock,
        secrets_mod,
        on_recovery=lambda off_ms: (
            holder["mon"].format_offline_recovery_sms(off_ms) if holder["mon"] is not None else ""
        ),
    )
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
        fault_debounce_samples=getattr(config, "FAULT_DEBOUNCE_SAMPLES", 3),
        fault_recover_samples=getattr(config, "FAULT_RECOVER_SAMPLES", 5),
        fault_cooldown_minutes=getattr(config, "FAULT_SMS_COOLDOWN_MINUTES", 60),
        observe_only=bool(getattr(config, "OBSERVE_ONLY", False)),
    )
    holder["mon"] = monitor

    shared_adc_buf = None
    if not config.USE_SIM_SENSOR:
        from device.adc_current_sensor import AdcCurrentSensor
        shared_adc_buf = array.array("i", [0] * AdcCurrentSensor.BUFFER_SIZE)

    for ch in config.CHANNELS:
        enabled = bool(ch.get("enabled", True))
        sensor = _build_channel_sensor(ch, shared_adc_buf, clock=clock) if enabled else None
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
    scen = str(getattr(config, "SIM_SCENARIO", "pot") or "pot").strip().lower()
    if config.USE_SIM_SENSOR and scen != "pot":
        for idx in monitor.enabled_indices():
            slot = monitor.slots()[idx]
            if (not slot.machine.has_baseline()) and hasattr(slot.sensor, "suggested_baseline_amps"):
                b_val = slot.sensor.suggested_baseline_amps()
                slot.machine.apply_learned_baseline(b_val, units=1, reset_to_running=False)
                print("[Sim] Seeded simulated baseline {:.1f}A for scenario '{}'".format(b_val, scen))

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
    boot_start_ms = clock.now_ms()
    if not config.USE_MODEM:
        handle_boot_announcement(monitor, notifier, config, reset_reason=reset_reason)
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

        if not boot_announced:
            ready_now = hasattr(notifier, "is_ready") and notifier.is_ready()
            boot_wait_expired = clock.diff_ms(now, boot_start_ms) >= 15000
            if ready_now or boot_wait_expired:
                boot_announced = True
                handle_boot_announcement(monitor, notifier, config, reset_reason=reset_reason)

        # Start a new sequential channel sweep every SAMPLE_INTERVAL_MS (1000 ms)
        if (not sweep_pending) and clock.diff_ms(now, last_sweep_start_ms) >= config.SAMPLE_INTERVAL_MS:
            last_sweep_start_ms = now
            sweep_start_ms = now
            sweep_pending = list(enabled_indices)

        # Sample ONE channel per loop pass so WDT, modem.tick(), and buttons stay responsive
        if sweep_pending:
            ch_idx = sweep_pending.pop(0)
            slot = monitor.slots()[ch_idx]
            if hasattr(notifier, "set_network_up") and hasattr(slot.sensor, "is_network_up"):
                notifier.set_network_up(slot.sensor.is_network_up())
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
