"""
Tests for startup secrets validation, safe Wokwi config defaults, and main.py guard.
"""

import builtins
import sys
import types

import config
from core.secrets_validator import validate_runtime_secrets


def test_config_ships_with_safe_wokwi_defaults():
    assert config.USE_SIM_SENSOR is True
    assert config.USE_MODEM is False
    assert config.CALIBRATION_MODE is False
    assert config.MODEM_TEST_MODE is False
    assert config.ENABLE_CALL is False
    assert config.USE_TELEGRAM is False


def test_validator_allows_missing_secrets_in_simulation_only_mode(capsys):
    assert validate_runtime_secrets(True, None, ["+919800000001"], use_modem=False, use_telegram=False) is True
    out = capsys.readouterr().out
    assert "simulation mode" in out


def test_validator_refuses_missing_secrets_when_sim_false(capsys):
    assert validate_runtime_secrets(False, None, ["+919800000001"]) is False
    out = capsys.readouterr().out
    assert "[FATAL ERROR]" in out
    assert "secrets.py is MISSING" in out


def test_validator_refuses_placeholder_numbers_when_sim_false(capsys):
    fake_secrets = types.SimpleNamespace(ALERT_NUMBERS=["+919800000001", "+919800000002"])
    assert validate_runtime_secrets(False, fake_secrets, ["+919800000001", "+919800000002"]) is False
    out = capsys.readouterr().out
    assert "[FATAL ERROR]" in out
    assert "placeholder" in out


def test_validator_refuses_sim_true_with_modem_true_and_placeholders(capsys):
    fake_secrets = types.SimpleNamespace(ALERT_NUMBERS=["+919800000001", "+919800000002"])
    assert (
        validate_runtime_secrets(
            True,
            fake_secrets,
            ["+919800000001", "+919800000002"],
            use_modem=True,
        )
        is False
    )
    out = capsys.readouterr().out
    assert "[FATAL ERROR]" in out
    assert "placeholder" in out


def test_validator_accepts_sim_true_with_modem_true_and_real_numbers():
    real_secrets = types.SimpleNamespace(ALERT_NUMBERS=["+919912345678", "+919987654321"])
    assert (
        validate_runtime_secrets(
            True,
            real_secrets,
            ["+919800000001", "+919800000002"],
            use_modem=True,
        )
        is True
    )


def test_validator_refuses_sim_true_with_telegram_true_and_placeholder_secrets(capsys):
    bad_telegram = types.SimpleNamespace(
        ALERT_NUMBERS=["+919912345678", "+919987654321"],
        WIFI_SSID="your-hotspot-name",
        WIFI_PASSWORD="real-password",
        TELEGRAM_BOT_TOKEN="real-token",
        TELEGRAM_CHAT_ID="987654321",
    )
    assert (
        validate_runtime_secrets(
            True,
            bad_telegram,
            ["+919800000001", "+919800000002"],
            use_telegram=True,
        )
        is False
    )
    out = capsys.readouterr().out
    assert "[FATAL ERROR]" in out
    assert "WIFI_SSID" in out


def test_validator_accepts_real_numbers_when_sim_false():
    real_secrets = types.SimpleNamespace(ALERT_NUMBERS=["+919912345678", "+919987654321"])
    assert validate_runtime_secrets(False, real_secrets, ["+919800000001", "+919800000002"]) is True


def test_main_refuses_to_start_when_sim_false_and_secrets_missing(monkeypatch, capsys):
    fake_machine = types.ModuleType("machine")
    fake_machine.Pin = object
    fake_machine.ADC = object
    fake_machine.UART = object
    monkeypatch.setitem(sys.modules, "machine", fake_machine)
    monkeypatch.delitem(sys.modules, "secrets", raising=False)

    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "secrets":
            raise ImportError("No module named 'secrets'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setattr(config, "USE_SIM_SENSOR", False)

    import main
    called_sensor = []
    called_notifier = []
    monkeypatch.setattr(main, "_build_channel_sensor", lambda ch, buf: called_sensor.append(True))
    monkeypatch.setattr(main, "_build_notifier", lambda c, s: called_notifier.append(True))

    result = main.main()
    out = capsys.readouterr().out

    assert result is False
    assert "[FATAL ERROR]" in out
    assert called_sensor == []
    assert called_notifier == []


def test_main_refuses_to_start_when_sim_true_modem_true_and_placeholders(monkeypatch, capsys):
    fake_machine = types.ModuleType("machine")
    fake_machine.Pin = object
    fake_machine.ADC = object
    fake_machine.UART = object
    monkeypatch.setitem(sys.modules, "machine", fake_machine)

    fake_secrets = types.ModuleType("secrets")
    fake_secrets.ALERT_NUMBERS = ["+919800000001", "+919800000002"]
    monkeypatch.setitem(sys.modules, "secrets", fake_secrets)
    monkeypatch.setattr(config, "USE_SIM_SENSOR", True)
    monkeypatch.setattr(config, "USE_MODEM", True)

    import main
    called_notifier = []
    monkeypatch.setattr(main, "_build_notifier", lambda c, s: called_notifier.append(True))

    result = main.main()
    out = capsys.readouterr().out

    assert result is False
    assert "[FATAL ERROR]" in out
    assert "placeholder" in out
    assert called_notifier == []


def test_main_load_secrets_succeeds_when_sim_true_modem_true_and_real_numbers(monkeypatch):
    fake_machine = types.ModuleType("machine")
    fake_machine.Pin = object
    fake_machine.ADC = object
    fake_machine.UART = object
    monkeypatch.setitem(sys.modules, "machine", fake_machine)

    real_secrets = types.ModuleType("secrets")
    real_secrets.ALERT_NUMBERS = ["+919912345678", "+919987654321"]
    monkeypatch.setitem(sys.modules, "secrets", real_secrets)
    monkeypatch.setattr(config, "USE_SIM_SENSOR", True)
    monkeypatch.setattr(config, "USE_MODEM", True)

    import main
    mod, ok = main._load_secrets()
    assert ok is True
    assert mod is real_secrets
