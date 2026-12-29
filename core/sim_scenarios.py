"""
Pure-Python scripted single-channel simulation scenarios for Wokwi & bench tests.

No `machine` or `uos` imports so every scenario runs identically under `pytest`
and on ESP32 MicroPython when `USE_SIM_SENSOR = True` and `SIM_SCENARIO != "pot"`.
"""

from core.interfaces import IClock, ICurrentSensor

VALID_SCENARIOS = (
    "normal",
    "one_stops",
    "several_stop",
    "ground_motor",
    "startup_surge",
    "high_current",
    "total_power_fail",
    "recovery",
    "sensor_fail",
    "network_fail",
)


# Each timeline maps elapsed seconds `[start_s, end_s)` to `(amps, valid, net_up)`.
# The final step repeats indefinitely once reached.
_SCENARIO_DEFINITIONS = {
    "normal": {
        "baseline_amps": 20.5,
        "steps": [
            (0, 20.5, True, True),
        ],
    },
    "one_stops": {
        "baseline_amps": 20.5,
        "steps": [
            (0, 20.5, True, True),
            (10, 17.2, True, True),
        ],
    },
    "several_stop": {
        "baseline_amps": 20.5,
        "steps": [
            (0, 20.5, True, True),
            (10, 11.0, True, True),
        ],
    },
    "ground_motor": {
        "baseline_amps": 20.5,
        "steps": [
            (0, 20.5, True, True),
            (10, 35.0, True, True),
            (40, 20.5, True, True),
        ],
    },
    "startup_surge": {
        "baseline_amps": 10.0,
        "steps": [
            (0, 10.0, True, True),
            (10, 60.0, True, True),
            (13, 10.0, True, True),
        ],
    },
    "high_current": {
        "baseline_amps": 20.5,
        "steps": [
            (0, 20.5, True, True),
            (10, 40.0, True, True),
        ],
    },
    "total_power_fail": {
        "baseline_amps": 20.5,
        "steps": [
            (0, 20.5, True, True),
            (10, 0.2, True, True),
        ],
    },
    "recovery": {
        "baseline_amps": 20.5,
        "steps": [
            (0, 20.5, True, True),
            (10, 14.5, True, True),
            (55, 20.5, True, True),
        ],
    },
    "sensor_fail": {
        "baseline_amps": 20.5,
        "steps": [
            (0, 20.5, True, True),
            (10, 0.0, False, True),
            (20, 20.5, True, True),
        ],
    },
    "network_fail": {
        "baseline_amps": 20.5,
        "steps": [
            (0, 20.5, True, True),
            (10, 20.5, True, False),
            (15, 14.5, True, False),
            (80, 14.5, True, True),
        ],
    },
}


class ScenarioCurrentSensor(ICurrentSensor):
    """Deterministic time-scripted current sensor implementing ICurrentSensor."""

    def __init__(self, clock: IClock, scenario: str = "normal") -> None:
        key = str(scenario or "").strip().lower()
        if key not in _SCENARIO_DEFINITIONS:
            raise ValueError(
                "Unknown SIM_SCENARIO '{}'; expected one of {}".format(
                    scenario, ", ".join(VALID_SCENARIOS)
                )
            )
        self._clock = clock
        self._scenario = key
        spec = _SCENARIO_DEFINITIONS[key]
        self._baseline_amps = float(spec["baseline_amps"])
        self._steps = spec["steps"]
        self._start_ms = self._clock.now_ms()
        self._last_valid = True
        self._last_net_up = True

    def scenario_name(self) -> str:
        """Return active scenario identifier."""
        return self._scenario

    def suggested_baseline_amps(self) -> float:
        """Return nominal baseline amps assumed for this scripted scenario."""
        return self._baseline_amps

    def _current_step(self):
        elapsed_s = self._clock.diff_ms(self._clock.now_ms(), self._start_ms) / 1000.0
        chosen = self._steps[0]
        for step in self._steps:
            if elapsed_s >= step[0]:
                chosen = step
            else:
                break
        return chosen

    def read_amps(self) -> float:
        _, amps, valid, net_up = self._current_step()
        self._last_valid = bool(valid)
        self._last_net_up = bool(net_up)
        return float(amps)

    def is_valid(self) -> bool:
        _, _, valid, _ = self._current_step()
        self._last_valid = bool(valid)
        return self._last_valid

    def fault_reason(self) -> str:
        return "simulated sensor failure" if not self.is_valid() else ""

    def is_network_up(self) -> bool:
        _, _, _, net_up = self._current_step()
        self._last_net_up = bool(net_up)
        return self._last_net_up


class SimNetworkLinkNotifier:
    """
    Wraps a mock notifier (e.g. SerialNotifier) to simulate outage buffering & recovery
    when running scripted `SIM_SCENARIO = "network_fail"` without a physical modem.
    """

    def __init__(self, inner_notifier, clock: IClock, on_recovery=None) -> None:
        self._inner = inner_notifier
        self._clock = clock
        self._on_recovery = on_recovery
        self._net_up = True
        self._offline_since_ms = None
        self._buffered = []

    def set_network_up(self, is_up: bool) -> None:
        now = self._clock.now_ms()
        up = bool(is_up)
        if self._net_up and (not up):
            self._net_up = False
            self._offline_since_ms = now
            print("[SIMULATED NETWORK] Link DOWN — buffering outgoing alerts...")
        elif (not self._net_up) and up:
            self._net_up = True
            off_ms = 0
            if self._offline_since_ms is not None:
                off_ms = max(0, self._clock.diff_ms(now, self._offline_since_ms))
            self._offline_since_ms = None
            print("[SIMULATED NETWORK] Link UP — flushing {} queued alert(s)...".format(len(self._buffered)))
            pending = list(self._buffered)
            self._buffered.clear()
            for msg, kind, ch, elig in pending:
                self._dispatch_to_inner(msg, kind=kind, channel=ch, call_eligible=elig)
            if self._on_recovery is not None:
                rec_msg = self._on_recovery(off_ms)
                if rec_msg:
                    self._dispatch_to_inner(rec_msg, kind="MODEM_RECOVERY", channel="0", call_eligible=False)

    def _dispatch_to_inner(self, message: str, kind: str = "", channel: str = "", call_eligible=None) -> bool:
        fn = getattr(self._inner, "send_alert_with_meta", None)
        if fn is not None:
            try:
                return fn(message, kind=kind, channel=channel, call_eligible=call_eligible)
            except TypeError:
                return fn(message, kind=kind, channel=channel)
        return self._inner.send_alert(message)

    def send_alert_with_meta(
        self,
        message: str,
        kind: str = "",
        channel: str = "",
        call_eligible=None,
    ) -> bool:
        if not self._net_up:
            self._buffered.append((message, kind, channel, call_eligible))
            print("[SIMULATED QUEUED (NET DOWN)] kind={} | {}".format(kind or "INFO", message))
            return True
        return self._dispatch_to_inner(message, kind=kind, channel=channel, call_eligible=call_eligible)

    def send_alert(self, message: str) -> bool:
        return self.send_alert_with_meta(message)

    def tick(self) -> None:
        self._inner.tick()

    def is_busy(self) -> bool:
        return bool(self._buffered) or self._inner.is_busy()

    def signal_strength(self) -> str:
        return self._inner.signal_strength()

    def reset_call_episode(self, channel: str = "") -> None:
        fn = getattr(self._inner, "reset_call_episode", None)
        if fn is not None:
            fn(channel)
