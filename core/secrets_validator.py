"""
Pure-Python secrets validation guard for Aerator Monitor startup.

Ensures real hardware mode (USE_SIM_SENSOR=False) refuses to start monitoring
with missing secrets.py or placeholder phone numbers.
"""


def validate_runtime_secrets(use_sim_sensor: bool, secrets_mod, placeholder_numbers) -> bool:
    """
    Validate secrets before starting monitoring.

    Returns True if startup may proceed, False if monitoring must be refused.
    """
    if use_sim_sensor:
        if secrets_mod is None:
            print("[WARN] secrets.py not found; using secrets_example.py placeholders (simulation mode).")
        return True

    if secrets_mod is None:
        print("=" * 64)
        print("[FATAL ERROR] secrets.py is MISSING while USE_SIM_SENSOR=False!")
        print("Refusing to start monitoring or send any SMS.")
        print("Fix: copy secrets_example.py -> secrets.py and add real phone numbers.")
        print("=" * 64)
        return False

    numbers = getattr(secrets_mod, "ALERT_NUMBERS", None)
    if not numbers or not isinstance(numbers, (list, tuple)):
        print("[FATAL ERROR] secrets.py ALERT_NUMBERS is empty or invalid! Refusing to start.")
        return False

    placeholder_set = set(placeholder_numbers) if placeholder_numbers else set()
    for raw_num in numbers:
        num = str(raw_num).strip()
        if (not num) or ("X" in num.upper()) or ("Y" in num.upper()) or (num in placeholder_set):
            print("=" * 64)
            print("[FATAL ERROR] secrets.py contains placeholder/invalid phone number: '{}'".format(num))
            print("Refusing to start monitoring or send any SMS.")
            print("Fix: replace placeholder numbers in secrets.py with real +91... numbers.")
            print("=" * 64)
            return False

    return True
