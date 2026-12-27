# Change Plan 4 — "Adaptive Level Mode" for One Main-Wire Channel

> **Status:** Approved with 5 conditions (implemented below).

---

## 1. Plain-English Summary & Default Config

- **Default `config.py`:** Channel 1 (`GPIO34`) enabled in `"mode": "level"` with `"sim_max_amps": 40.0` (0–40 A Wokwi pot); Channels 2–4 (`GPIO35, 32, 33`) disabled. Per-channel `"threshold"` and `"shared_wire"` modes remain intact and are tested using their own explicit config objects.
- **No `units` setting in `"level"` mode:** Set `ALERT_DROP_AMPS = 2.0` once (~60% of the smallest single motor) and `MIN_RUN_AMPS = 1.0`.
- **Alert Hints (< 160 ASCII chars):**
  - Partial drop: `"ALERT: Current dropped 3.4A (now 14.8A, normal 18.2A). An aerator may have stopped. Pond1"`
  - Large drop (`>= LARGE_DROP_AMPS`, default `8.0 A`): `"ALERT: Current dropped ... Ground motor off? Press LEARN twice if intended. Pond1"`
  - Total loss (`< 0.2*B` or `< MIN_RUN_AMPS`): `"ALERT: Current 0.3A, normal 18.2A. Power cut, all stopped or sensor unplugged? Pond1"`
- **LEARN & Ratchet Guard:**
  - Higher than active baseline accepts immediately (`"Learned 18.2A (was 15.0A, +3.2A)"`).
  - Every lowering is measured against the **last CONFIRMED baseline** (`confirmed_baseline_amps`). If cumulative lowering exceeds `ALERT_DROP_AMPS`, refuses immediate overwrite, sends `"Learn would LOWER normal from X to Y. Press LEARN again within 30 s to confirm"`, and keeps old baseline unless confirmed within 30 s (saving a `.bak` copy).
- **High-Current Notice:** `> 1.3 * B` for `60 s` sends `"Current higher than learned: X vs Y. Press LEARN if this is normal"` (max 1/hour).
- **No Baseline at Boot:** Sends `"No baseline learned. Press LEARN."` and monitors total loss (`< MIN_RUN_AMPS`) only.
- **`OBSERVE_ONLY` flag (default `False`):** When `True`, sends only daily summary and boot/learn messages (zero alerts, zero calls) and prints an hourly min/max line on Serial.
- **Daily Summary (default ON in `"level"` mode):** Tracks `min / max / avg` incrementally (4 scalar variables, zero buffers) and sends `"Alive. Now 18.1A, learned 18.2A, today min 17.4 max 18.9 avg 18.1"`.
- **Calls:** `ENABLE_CALL` remains `False` by default; SMS is primary.

### Small Change Amendment (Level Mode High-Current Warning, `MAX_AMPS` Ceiling, and Pre-Learn Flush)
- **High-Current Warning (`> HIGH_WARN_FRACTION * B`, default `1.6` for `10 s`):** Sends `"WARNING: Current high X.XA vs normal B.BA. Ground motor on? Press LEARN so aerators stay watched, else check overload. Pond1"` (≤ 160 ASCII chars); repeats every `10 min` (max `3`); recovers when `< 1.3 * B` for `30 s`; supersedes the mild `1.3x..1.6x` notice for the same event.
- **Absolute Ceiling (`MAX_AMPS`, default `0.0` disabled):** When `> 0.0` in `"level"` mode (with or without baseline), `> MAX_AMPS` for `5 s` sends `"DANGER: Current X.XA above limit Y.YA. Check for overload or short circuit. Pond1"`, repeats every `10 min` (max `6`), recovers with hysteresis (`< 0.95 * MAX_AMPS` for `30 s`, max `1` recovery note per `10 min`). When `MAX_AMPS == 0.0` in level mode, prints one Serial warning at boot and appends `", MAX_AMPS: not set"` to the daily summary SMS.
- **Pre-Learn Confirmed-Alert Flush:** Before starting `LEARN` in `"level"` mode, if any channel is in `STOPPED_ALERTED` with pending alert(s) in the batcher, flush immediately (never flush unconfirmed `STOP_PENDING`).
- **Guards:** Level mode only; `OBSERVE_ONLY` suppresses all of these; calls remain behind `ENABLE_CALL`.
