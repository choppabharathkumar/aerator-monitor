"""
Tests for startup secrets validation and main.py hardware-mode refusal guard.
"""

import builtins
import sys
import types

import config
from core.secrets_validator import validate_runtime_secrets


def test_validator_allows_missing_secrets_in_simulation_mode(capsys):
    assert validate_runtime_secrets(True, None, ["+919800000001"]) is True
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


def test_validator_accepts_real_numbers_when_sim_false():
    real_secrets = types.SimpleNamespace(ALERT_NUMBERS=["+919912345678", "+919987654321"])
    assert validate_runtime_secrets(False, real_secrets, ["+919800000001", "+919800000002"]) is True


def test_main_refuses_to_start_when_sim_false_and_secrets_missing(monkeypatch, capsys):
    # Provide a stub `machine` module so main.py can be imported on PC
    fake_machine = types.ModuleType("machine")
    fake_machine.Pin = object
    fake_machine.ADC = object
    fake_machine.UART = object
    monkeypatch.setitem(sys.modules, "machine", fake_machine)
    monkeypatch.delitem(sys.modules, "secrets", raising=False)

    # Simulate ImportError when `import secrets` is attempted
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
    monkeypatch.setattr(main, "_build_sensor", lambda: called_sensor.append(True))
    monkeypatch.setattr(main, "_build_notifier", lambda c, s: called_notifier.append(True))

    result = main.main()
    out = capsys.readouterr().out

    assert result is False
    assert "[FATAL ERROR]" in out
    assert called_sensor == []
    assert called_notifier == []


def test_main_refuses_to_start_when_sim_false_and_secrets_has_placeholders(monkeypatch, capsys):
    fake_machine = types.ModuleType("machine")
    fake_machine.Pin = object
    fake_machine.ADC = object
    fake_machine.UART = object
    monkeypatch.setitem(sys.modules, "machine", fake_machine)

    fake_secrets = types.ModuleType("secrets")
    fake_secrets.ALERT_NUMBERS = ["+919800000001", "+919800000002"]
    monkeypatch.setitem(sys.modules, "secrets", fake_secrets)
    monkeypatch.setattr(config, "USE_SIM_SENSOR", False)

    import main
    called_notifier = []
    monkeypatch.setattr(main, "_build_notifier", lambda c, s: called_notifier.append(True))

    result = main.main()
    out = capsys.readouterr().out

    assert result is False
    assert "[FATAL ERROR]" in out
    assert "placeholder" in out
    assert called_notifier == []
