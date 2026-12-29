# Test Plan — Aerator Monitor

## 1. Test Strategy
1. **PC Unit Tests (`pytest`):** Test `core/` and `ModemNotifier` AT state machine in isolation using `FakeClock` (30-bit tick wraparound), `FakeSensor`, `FakeNotifier`, and `FakeUart`. Zero hardware required.
2. **Wokwi Simulation Tests:** Verify MicroPython timing, GPIO34 pot reading, GPIO27 button debouncing, GPIO2 LED patterns, and Serial alert output end-to-end.
3. **Day 4–5 Bench / Hardware Tests:** Verify `AdcCurrentSensor` sample rate and clamp-meter calibration, plus `ModemNotifier` AT command sequences with a live Jio 4G SIM.

## 2. Phase 1 Checks (Foundation & Simulation)

| ID | Check | Expected Result | Status |
|----|-------|-----------------|--------|
| **P1-01** | Python syntax & `core/` pure-Python import check on PC | All `.py` files compile cleanly; `core/` imports without `machine`/`uos`/`abc` | **PASS** |
| **P1-02** | `secrets.py` protection check | `secrets.py` ignored by `.gitignore`; only `secrets_example.py` present in repo | **PASS** |
| **P1-03** | Wokwi circuit & MicroPython smoke test (`diagram.json` + `main.py`) | Boot banner prints; pot sweeps `0.00–10.00 A`; button toggles `ARMED`/`DISARMED` | Manual Wokwi run |

## 3. Phase 2 & Safety-Net `pytest` Results (`tests/test_state_machine.py`)

| ID | Test Function | Requirement Verified | Result |
|----|---------------|----------------------|--------|
| **T-00** | `test_boot_online_message_format` | Startup `"Aerator Monitor online. Signal: X. Armed."` | **PASS** |
| **T-00b** | `test_median_filter_rejects_single_spike_and_resets` | `MedianFilter(5)` rejects single 0 A glitch & resets cleanly | **PASS** |
| **T-01** | `test_normal_start_requires_three_consecutive_readings` | `BOOT` -> `RUNNING` requires 3 consecutive readings `> RUN_ON_AMPS` | **PASS** |
| **T-02** | `test_stop_shorter_than_30s_recovers_silently` | 20 s stop enters `STOP_PENDING` then clears silently on resume | **PASS** |
| **T-03** | `test_stop_longer_than_30s_sends_single_alert_with_normal_hint` | Stop > 30 s sends 1 SMS (<160 ASCII chars) using `NORMAL_AMPS_HINT` | **PASS** |
| **T-04** | `test_reminders_every_10_min_capped_at_max_6` | Reminders every 10 min, stops after 6 reminders (7 total SMS over 85 min) | **PASS** |
| **T-05** | `test_recovery_requires_10s_continuous_run` | Interrupted 8 s recovery resets; continuous 10 s run sends `"OK"` SMS | **PASS** |
| **T-06** | `test_flapping_around_thresholds_holds_hysteresis_no_alert_storm` | Flapping around `RUN_ON_AMPS` or `RUN_OFF_AMPS` triggers zero alert storms | **PASS** |
| **T-07** | `test_first_run_arming_suppresses_alerts_until_boot_grace` | `ARM_ON_FIRST_RUN=True` suppresses alerts for 9 min while off in `BOOT` | **PASS** |
| **T-08** | `test_boot_grace_alert_when_off_since_boot` | Fires `"OFF since boot"` alert at `BOOT_GRACE_MINUTES` (10 min) | **PASS** |
| **T-09a** | `test_disarm_clears_timers_and_reminder_counters_and_suppresses_alerts` | `DISARMED` clears all timers, `reminder_count`, and sends 0 alerts | **PASS** |
| **T-09b** | `test_rearm_when_current_already_low_enters_boot_no_instant_alert` | Re-arming at 0 A enters `BOOT` (no instant alert); boot grace still protects | **PASS** |
| **T-10** | `test_threshold_edges_exact_equality_holds_state` | Exact `3.0 A` (`== RUN_ON_AMPS`) and `2.0 A` (`== RUN_OFF_AMPS`) hold state | **PASS** |
| **T-11** | `test_30bit_tick_wraparound_stop_and_recovery` | `ticks_ms()` rolling past `2^30 -> 0` completes stop & recovery timers accurately | **PASS** |
| **T-12** | `test_worst_case_alert_delay_bound_about_35s` | Sudden motor stop triggers alert within `30 <= t <= 35` s (33 s observed) | **PASS** |
| **T-12b** | `test_alert_delay_fires_at_exact_boundary_not_one_second_late` | Fires at exact `30,000 ms` (`>=`, verified via mutation test) | **PASS** |
| **T-13** | `test_daily_alive_sms_flag` | Daily alive SMS stays OFF by default and fires at 24 h when enabled | **PASS** |
| **T-14** | `test_config_module_matches_state_machine_settings` | `build_monitor_config(config)` matches `config.py` constants 1-to-1 | **PASS** |
| **T-15** | `test_full_alert_scenario_using_config_module_values` | Config-driven stop->alert->recover SLA check | **PASS** |

## 4. Phase 3 Driver & Guard Unit Test Results (`tests/test_phase3_drivers.py`, `tests/test_startup_guard.py`)

| ID | Test Function | Requirement Verified | Result |
|----|---------------|----------------------|--------|
| **P3-01** | `test_rms_math_removes_1650mv_dc_offset_on_50hz_sine_wave` | 50 Hz sine wave + 1650 mV bias gives `82.5 mVrms` / `5.00 A` | **PASS** |
| **P3-02** | `test_at_response_parsers` | `+CSQ` RSSI & `+CEREG`/`+CREG` status parsing | **PASS** |
| **P3-03** | `test_modem_notifier_init_and_send_sms_to_two_numbers` | Normal SMS success + sequential queue for 2 phone numbers | **PASS** |
| **P3-04** | `test_modem_notifier_no_sim_never_ready_and_resets` | No SIM (`+CME ERROR: SIM not inserted`) -> not ready + reset | **PASS** |
| **P3-05** | `test_modem_notifier_no_network_registration_resets` | No network registration (`0,2` / `0,0`) -> not ready + reset | **PASS** |
| **P3-06** | `test_modem_notifier_no_reply_timeout_retries_and_resets` | No reply (timeout) -> retries then `AT+CRESET` | **PASS** |
| **P3-07** | `test_modem_notifier_error_response_3_retries_gives_up_reports_failure_and_resets` | `ERROR` -> 3 retries, `failed_count() == 1`, failure log, modem reset | **PASS** |
| **P3-08** | `test_modem_notifier_slow_sms_never_blocks_measurement_loop` | 15 s slow carrier reply never blocks 1 Hz sampling loop | **PASS** |
| **P3-09** | `test_modem_notifier_experimental_call_behind_flag` | `ATD<num>;` then `ATH` after 15 s when `ENABLE_CALL=True` | **PASS** |
| **P3-10** | `test_main_refuses_to_start_when_sim_false_and_secrets_missing` | Loud `[FATAL ERROR]`, no SMS/notifier started when `USE_SIM_SENSOR=False` & no `secrets.py` | **PASS** |
| **P3-11** | `test_main_refuses_to_start_when_sim_true_modem_true_and_placeholders` | Loud `[FATAL ERROR]`, no SMS/notifier started when `USE_SIM_SENSOR=True`, `USE_MODEM=True` & placeholders | **PASS** |
| **P3-12** | `test_main_load_secrets_succeeds_when_sim_true_modem_true_and_real_numbers` | Accepts real numbers with `USE_SIM_SENSOR=True` & `USE_MODEM=True` | **PASS** |
| **P3-13** | `test_config_ships_with_safe_wokwi_defaults` | `USE_SIM_SENSOR=True`, `USE_MODEM=False`, `CALIBRATION_MODE=False`, `MODEM_TEST_MODE=False` | **PASS** |

## 5. 4-Aerator Multi-Channel Test Results (`tests/test_multi_channel.py`)

| ID | Test Function | Requirement Verified | Result |
|----|---------------|----------------------|--------|
| **MC-01** | `test_config_channels_pins_and_defaults` | `GROUP_WINDOW_SECONDS=5`, `CHANNELS` 1–4 on `GPIO34,35,32,33`, per-channel config | **PASS** |
| **MC-02** | `test_channel_independence_and_label_formatting` | Independent A2 (`label="North"`) stops -> `"Aerator 2 (North) STOPPED..."` | **PASS** |
| **MC-03** | `test_all_four_stop_together_gives_one_grouped_sms` | All 4 stop together -> ONE SMS `"ALERT: Aerators 1,2,3,4 STOPPED. Pond1"` | **PASS** |
| **MC-04** | `test_two_stop_20s_apart_gives_two_separate_alerts` | Two stops 20 s apart (> 5 s window) -> 2 separate SMS messages | **PASS** |
| **MC-05** | `test_per_channel_thresholds` | Different per-channel `run_off_amps` evaluated independently | **PASS** |
| **MC-06** | `test_disabled_channel_is_ignored` | Disabled channel ignored, never alerts, omitted from groups | **PASS** |
| **MC-07** | `test_grouped_reminders_and_grouped_recovery` | Grouped reminders and grouped `"OK: Aerators 1,2,3,4 RUNNING again. Pond1"` | **PASS** |
| **MC-08** | `test_mixed_events_combine_within_160_chars_and_split_if_longer` | Mixed STOPPED+RECOVERED combines if <=160 ASCII chars, splits if >160 (never truncates) | **PASS** |
| **MC-09** | `test_worst_case_alert_time_with_5s_group_window_about_38s` | Worst-case alert latency (~33 s + 5 s = 38 s, <= 40 s) | **PASS** |
| **MC-10** | `test_alert_if_off_at_boot_false_stays_silent_until_started` | `alert_if_off_at_boot=False` stays silent until first run, then arms & alerts normally | **PASS** |
| **MC-11** | `test_sensor_fault_isolated_sends_single_alert_and_other_channels_keep_running` | Read exception / invalid sample sends 1 `"Sensor problem"` SMS; other channels unaffected | **PASS** |
| **MC-12** | `test_shared_button_disarms_all_and_clears_pending_batch` | Shared button disarms all channels & clears pending batch | **PASS** |
| **MC-13** | `test_grouping_window_exact_boundary_for_mutation_check` | Flushes at exact `5,000 ms` (`>=`, verified via mutation test `>=` -> `>`) | **PASS** |

## 6. Learned Baseline Mode Test Results (`tests/test_learned_baseline.py`)

| ID | Test Function | Requirement Verified | Result |
|----|---------------|----------------------|--------|
| **LB-01** | `test_learn_accepted_and_reported_via_sms` | 20 s stable learn saves baseline & sends `"Learned Wire 1: 15.6A..."` | **PASS** |
| **LB-02** | `test_learn_sanity_check_warns_above_40_pct_from_expected` | Warns if learned unit deviates >40% from `expected_unit_amps` | **PASS** |
| **LB-03** | `test_learn_rejected_when_unstable_or_too_low` | Rejects >10% spread & <0.5 A with clear reasons | **PASS** |
| **LB-04** | `test_persistence_reload_and_corrupt_or_mismatched_units_fallback` | Fake/Flash atomic save, `.bak`, corrupt JSON & mismatched `units` fallback | **PASS** |
| **LB-05** | `test_relearn_over_25pct_confirm_timeout_and_rejection` | >25% diff keeps old, sends confirm SMS, commits `.bak` on confirm or discards on 30 s timeout | **PASS** |
| **LB-06** | `test_relearn_exact_25pct_boundary_for_mutation_check` | Exact 25.0% boundary (`>`, verified via mutation test `>` -> `>=`) | **PASS** |
| **LB-07** | `test_units_1_2_3_4_and_10pct_sag_immunity` | Units 1..4 count accuracy + 10% sag never alerts | **PASS** |
| **LB-08** | `test_12pct_voltage_sag_borderline_on_4_units` | 12% sag borderline on 4 units (`0.5` vs `0.45` `degraded_fraction`) | **PASS** |
| **LB-09** | `test_units_1_keeps_fixed_run_off_amps_extra_check` | `units=1` still catches unloaded motor below `RUN_OFF_AMPS` | **PASS** |
| **LB-10** | `test_one_of_three_stops_then_second_stops_then_partial_and_full_recovery` | `1 of 3` -> `2 of 3` escalation -> partial recovery -> full recovery | **PASS** |
| **LB-11** | `test_half_unit_boundary_for_mutation_check` | Exact `B - 0.5*unit` boundary (`<`, verified via mutation test `<` -> `<=`) | **PASS** |
| **LB-12** | `test_boot_sms_and_status_when_units_gt_1_has_no_baseline` | Boot SMS `"Wire 1: no baseline learned. Press LEARN."` + `NO_BASE` status | **PASS** |
| **LB-13** | `test_learning_suspends_alerts_resets_machines_and_refuses_when_disarmed_or_alerted` | Suspends alerts, resets machines, refuses DISARMED / alert / fault | **PASS** |
| **LB-14** | `test_grouping_still_works_with_learned_baselines` | Grouping combines simultaneous learned-wire stops | **PASS** |

## 7. Fast Start, Inheritance, Grouped Learn & Overload Results (`tests/test_fast_start_and_overload.py`)

| ID | Test Function | Requirement Verified | Result |
|----|---------------|----------------------|--------|
| **FS-01** | `test_config_2_to_3a_motor_defaults` | `RUN_ON_AMPS=1.5`, `RUN_OFF_AMPS=1.0`, `NORMAL_AMPS_HINT="2-3A"` | **PASS** |
| **FS-02** | `test_threshold_inheritance_and_boot_printout` | Channels inherit globals unless overridden; boot line logs `(global)`/`(overridden)` | **PASS** |
| **FS-03** | `test_fast_start_detects_running_in_3_seconds_at_boot_and_rearm` | Empty filter in `BOOT` seeds on 1st sample -> `RUNNING` in 3 s | **PASS** |
| **FS-04** | `test_baseline_derived_thresholds_and_units_gt_1_ignores_fixed_run_off` | Derived `50%`/`35%` unit levels; fixed `RUN_OFF_AMPS` applies only for `units=1` | **PASS** |
| **FS-05** | `test_boot_diagnostic_after_30s_once_per_minute_and_status_line` | `>30 s` & `>0.3 A` prints once/min + shows `BOOT<1.5A` in status line | **PASS** |
| **FS-06** | `test_grouped_learn_sms_one_message_and_splits_over_160_chars` | One grouped learn SMS; splits cleanly >160 ASCII chars without truncating | **PASS** |
| **FS-07** | `test_overload_6x_startup_surge_3s_does_not_trigger` | 6× start-up surge for 3 s triggers zero overload warnings | **PASS** |
| **FS-08** | `test_overload_warning_recovery_rate_limit_max_repeats_and_guards` | `>1.5*B` 60 s warning, `<1.3*B` recovery, 1/hr limit, max repeats, DISARMED/no-baseline guards | **PASS** |
| **FS-09** | `test_start_threshold_exact_boundary_for_mutation_check` | Start threshold `>` boundary (verified via mutation `>` -> `>=`) | **PASS** |
| **FS-10** | `test_overload_1_5_and_1_3_boundaries_for_mutation_check` | `1.5*B` (`>`) & `1.3*B` (`<`) boundaries (verified via mutations) | **PASS** |
| **FS-11** | `test_overload_1_per_hour_limit_exact_boundary_for_mutation_check` | Exact 60 min `>=` boundary (verified via mutation `>=` -> `>`) | **PASS** |

## 8. Adaptive Level Mode & Observe-Only Results (`tests/test_adaptive_level.py`)

| ID | Test Function | Requirement Verified | Result |
|----|---------------|----------------------|--------|
| **AL-01** | `test_level_learn_up_accepted_immediately_with_bak` | Learn higher baseline commits immediately, saves `.bak`, formats `"Learned X (was Y, +D)"` | **PASS** |
| **AL-02** | `test_level_learn_down_confirm_timeout_and_rejection` | Lowering > `ALERT_DROP_AMPS` holds old baseline, asks confirmation, accepts on 2nd press / reverts on 30 s timeout | **PASS** |
| **AL-03** | `test_level_ratchet_guard_several_small_learns_confirm_and_timeout` | Cumulative small lowerings exceeding `ALERT_DROP_AMPS` vs `confirmed_baseline_amps` trigger confirm & timeout | **PASS** |
| **AL-04** | `test_level_ratchet_guard_exact_boundary_for_mutation_check` | Exact `== ALERT_DROP_AMPS` ratchet boundary (`>`, verified via mutation `>` -> `>=`) | **PASS** |
| **AL-05** | `test_level_drop_boundary_and_8pct_drop_immunity` | 8% sag stays `RUNNING`; exact `B - 2.0A` boundary (`<`, verified via mutation `<` -> `<=`) | **PASS** |
| **AL-06** | `test_level_30s_delay_exact_boundary_for_mutation_check` | Exact `30,000 ms` delay (`>=`, verified via mutation `>=` -> `>`) | **PASS** |
| **AL-07** | `test_level_partial_drop_large_drop_hint_and_recovery` | Partial drop, `>= 8.0A` ground-motor hint (<160 chars), and `B - 1.2A` 10 s recovery | **PASS** |
| **AL-08** | `test_level_total_loss_alert` | `< 0.2*B` / `< 1.0A` total-loss alert (`Power cut, all stopped or sensor unplugged?`) | **PASS** |
| **AL-09** | `test_level_higher_than_learned_notice_and_hourly_limit` | `> 1.3*B` for 60 s notice capped at max 1/hour | **PASS** |
| **AL-10** | `test_level_persistence_and_corrupt_file_fallback` | Reloads `baseline_amps`, `confirmed_baseline_amps`, `mode`; corrupt JSON falls back safely | **PASS** |
| **AL-11** | `test_level_daily_summary_incremental_min_max_avg` | 24 h daily summary formats incremental min/max/avg (<160 chars) | **PASS** |
| **AL-12** | `test_level_no_baseline_at_boot_monitors_total_loss_only` | Missing baseline boot SMS `"No baseline learned. Press LEARN."` and total-loss-only monitoring | **PASS** |
| **AL-13** | `test_observe_only_suppresses_alerts_keeps_daily_boot_learn_and_hourly_serial` | `OBSERVE_ONLY=True` suppresses all alerts, keeps boot/learn/daily SMS & hourly Serial log | **PASS** |
| **AL-14** | `test_level_learn_during_stop_pending_and_recovery_pending_clears_alert` | `"level"` LEARN during `STOP_PENDING` & `RECOVERY_PENDING` commits, clears alert (`"Learned ... Alert cleared. Pond1"`) | **PASS** |
| **AL-15** | `test_level_learn_during_stopped_alerted_confirm_cancels_reminders_and_sends_to_all_numbers` | Keeps alert/reminders active while confirming; 2nd press sends `"Learned ... Alert cleared."` to all numbers & stops reminders | **PASS** |
| **AL-16** | `test_level_learn_confirm_timeout_and_rejected_confirm_preserve_alert_and_reminders` | Timeout or unstable 2nd/1st press preserves `STOPPED_ALERTED` and reminder cadence | **PASS** |
| **AL-17** | `test_level_refuses_min_learn_amps_in_total_loss_and_other_states_and_keeps_refusing_disarmed_fault` | `< MIN_LEARN_AMPS` (0.5 A) refused even during total-loss alert; `DISARMED` and fault refused | **PASS** |
| **AL-18** | `test_level_state_guard_allows_alert_while_threshold_still_refuses_for_mutation_check` | `"level"` allows alert-state LEARN while `"threshold"` still refuses (verified via mode-guard mutations) | **PASS** |
| **AL-19** | `test_high_warn_threshold_1_6_and_10s_delay_for_mutation_check` | Exact `1.6*B` (`>`) & `10 s` (`>=`) boundaries (mutation-checked) + ≤160 ASCII check with 3-digit amps | **PASS** |
| **AL-20** | `test_high_warn_3s_6x_startup_surge_does_not_trigger` | 6× start-up surge lasting 3 s triggers zero high-current warnings | **PASS** |
| **AL-21** | `test_high_warn_ground_motor_scenario_repeats_recovery_supersedes_mild_and_learn_stops_warnings` | Ground motor (+11 A): 1 warning @ 10 s (supersedes mild notice), 3 repeats @ 10 m, `<1.3*B` 30 s recovery, `LEARN` clears future warnings | **PASS** |
| **AL-22** | `test_max_amps_ceiling_with_and_without_baseline_repeats_hysteresis_and_mutation_check` | `MAX_AMPS` with/without baseline, `>` limit (`==` safe), 6 repeats, hovering no-flap & `<0.95*MAX_AMPS` 30 s recovery (1/10 min cooldown, mutation-checked) | **PASS** |
| **AL-23** | `test_max_amps_unset_boot_serial_warning_and_daily_sms_and_observe_only_and_flush_before_learn` | `MAX_AMPS=0.0` boot Serial warning + daily `"MAX_AMPS: not set"`, `OBSERVE_ONLY` suppression, pre-LEARN flush of `STOPPED_ALERTED` only (never `STOP_PENDING`) | **PASS** |
| **AL-24** | `test_cosmetic_main_status_line_suffixes_and_hidden_disabled_boot_lines` | `MAIN: X.XA (RUN)` single status line, `"Disabled channels hidden: 3"` boot line, `NO_BASE`/`LEARNING`/`BOOT<X.XA`/`FAULT` suffixes kept, SMS wording unchanged | **PASS** |
| **AL-25** | `test_baseline_legacy_numeric_keys_load_unchanged_and_custom_channel_name` | Pre-change `baselines.json` key `"1"` loads/saves unchanged with `"id": "1", "name": "MAIN"`; multi-channel `A1/A2` vs custom `"name"` formatting | **PASS** |

## 9. Reliability Hardening Results (`tests/test_hardening.py`)

| ID | Test Function | Requirement Verified | Result |
|----|---------------|----------------------|--------|
| **RH-01** | `test_modem_3_hour_outage_retains_critical_alerts_and_sends_consolidated_recovery_sms` | 3-hour outage retains critical alerts, reconnects cleanly, sends 1 consolidated recovery status SMS | **PASS** |
| **RH-02** | `test_modem_queue_coalescing_priority_eviction_backoff_and_rx_buffer_cap` | Coalescing `(kind, channel)`, P3 protection, `(5s, 15s, 60s, 5m, 10m)` backoff, `MAX_RX_BUF=1024` noise cap | **PASS** |
| **RH-03** | `test_baseline_save_failure_retains_in_memory_alerts_once_retries_and_shows_unsaved` | Unsaved flash warning sent once, RAM baseline kept, `|UNSAVED` badge, auto-cleared on 60 s retry | **PASS** |
| **RH-04** | `test_sensor_fault_debounce_recovery_and_one_per_hour_cap` | 3-sample fault debounce, 5-sample `OK: Sensor recovered`, max 1 fault SMS/hr on flapping | **PASS** |
| **RH-05** | `test_ct_config_validation_voltage_output_clipping_and_min_samples` | `voltage_output` math, invalid `CT_TYPE` boot refusal, `MAX_AMPS` clip warning, 2% saturation, 1st-read & dynamic min samples | **PASS** |
| **RH-06** | `test_boot_sms_reset_reason_and_level_boot_grace_60s_restart_during_alert` | `Reset: <reason>` banner, `BOOT_SMS` flag, 60 s `"level"` boot grace on restart mid-alert | **PASS** |

## 10. Untested on Real Hardware (Pending Day 4–5 Bench Testing)
- Real ESP32 `AdcCurrentSensor` sample rate measurement & `ADC.read_uv()` on physical silicon
- Real SIMCom A7670C + Jio 4G SMS delivery, `PWRKEY` timing, and VoLTE `ENABLE_CALL` behavior
- Physical SCT-013 calibration factor tuning against a handheld clamp meter
- Physical Telegram Bot HTTPS send via `TelegramNotifier` (if used)
