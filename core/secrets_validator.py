"""
Pure-Python secrets validation guard for Aerator Monitor startup.

Refuses startup (loud error, zero SMS/alerts) whenever real hardware sensing
(USE_SIM_SENSOR=False) OR an external notifier (USE_MODEM=True or USE_TELEGRAM=True)
is enabled while `secrets.py` is missing, empty, or contains placeholder values.
"""


def _is_placeholder_number(raw_num, placeholder_set) -> bool:
    num = str(raw_num).strip()
    return (not num) or ("X" in num.upper()) or ("Y" in num.upper()) or (num in placeholder_set)


def _is_placeholder_text(val, example_val: str = "") -> bool:
    text = str(val).strip() if val is not None else ""
    if not text:
        return True
    if example_val and text == str(example_val).strip():
        return True
    if text.startswith("your-") or "your-bot-token" in text:
        return True
    return False


def validate_runtime_secrets(
    use_sim_sensor: bool,
    secrets_mod,
    placeholder_numbers,
    use_modem: bool = False,
    use_telegram: bool = False,
    example_mod=None,
) -> bool:
    """
    Validate secrets before starting monitoring.

    Returns True if startup may proceed, False if monitoring must be refused.
    """
    requires_real_secrets = (not use_sim_sensor) or bool(use_modem) or bool(use_telegram)
    if not requires_real_secrets:
        if secrets_mod is None:
            print("[WARN] secrets.py not found; using secrets_example.py placeholders (simulation mode).")
        return True

    if secrets_mod is None:
        print("=" * 64)
        print("[FATAL ERROR] secrets.py is MISSING while hardware/network mode is enabled!")
        print("  USE_SIM_SENSOR={}, USE_MODEM={}, USE_TELEGRAM={}".format(
            use_sim_sensor, use_modem, use_telegram
        ))
        print("Refusing to start monitoring or send any SMS/alerts.")
        print("Fix: copy secrets_example.py -> secrets.py and add real phone numbers/tokens.")
        print("=" * 64)
        return False

    numbers = getattr(secrets_mod, "ALERT_NUMBERS", None)
    if not numbers or not isinstance(numbers, (list, tuple)):
        print("[FATAL ERROR] secrets.py ALERT_NUMBERS is empty or invalid! Refusing to start.")
        return False

    placeholder_set = set(placeholder_numbers) if placeholder_numbers else set()
    for raw_num in numbers:
        if _is_placeholder_number(raw_num, placeholder_set):
            print("=" * 64)
            print("[FATAL ERROR] secrets.py contains placeholder/invalid phone number: '{}'".format(raw_num))
            print("Refusing to start monitoring or send any SMS/alerts.")
            print("Fix: replace placeholder numbers in secrets.py with real +91... numbers.")
            print("=" * 64)
            return False

    if use_telegram:
        ex_ssid = getattr(example_mod, "WIFI_SSID", "your-hotspot-name") if example_mod else "your-hotspot-name"
        ex_pass = getattr(example_mod, "WIFI_PASSWORD", "your-hotspot-password") if example_mod else "your-hotspot-password"
        ex_tok = getattr(example_mod, "TELEGRAM_BOT_TOKEN", "123456:ABC-your-bot-token") if example_mod else "123456:ABC-your-bot-token"
        ex_chat = getattr(example_mod, "TELEGRAM_CHAT_ID", "123456789") if example_mod else "123456789"
        checks = [
            ("WIFI_SSID", ex_ssid),
            ("WIFI_PASSWORD", ex_pass),
            ("TELEGRAM_BOT_TOKEN", ex_tok),
            ("TELEGRAM_CHAT_ID", ex_chat),
        ]
        for attr, ex_val in checks:
            if _is_placeholder_text(getattr(secrets_mod, attr, None), ex_val):
                print("=" * 64)
                print("[FATAL ERROR] secrets.py {} is missing or placeholder while USE_TELEGRAM=True!".format(attr))
                print("Refusing to start monitoring.")
                print("=" * 64)
                return False

    return True
