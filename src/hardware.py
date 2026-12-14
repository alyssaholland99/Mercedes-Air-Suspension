import logging
import os
import statistics
import subprocess
import time
import threading
from collections import deque
import config
import safety
from logger import get_logger

log = get_logger("hardware")

try:
    from gpiozero import OutputDevice
    ON_PI = True
except ImportError:
    ON_PI = False

try:
    import board
    import busio
    import adafruit_ads1x15.ads1115 as ADS
    from adafruit_ads1x15.analog_in import AnalogIn
    HAS_ADC = True
except (ImportError, ValueError):
    HAS_ADC = False

if ON_PI:
    compressor = OutputDevice(config.PIN_COMPRESSOR, active_high=True, initial_value=False)
    left_valve = OutputDevice(config.PIN_LEFT_VALVE, active_high=True, initial_value=False)
    right_valve = OutputDevice(config.PIN_RIGHT_VALVE, active_high=True, initial_value=False)
    main_valve = OutputDevice(config.PIN_MAIN_VALVE, active_high=True, initial_value=False)
    log.info("[HW] GPIO relays initialized (comp=%s, left=%s, right=%s, main=%s)",
             config.PIN_COMPRESSOR, config.PIN_LEFT_VALVE, config.PIN_RIGHT_VALVE, config.PIN_MAIN_VALVE)
else:
    log.warning("[HW] Running outside Raspberry Pi. GPIO commands simulated.")

sensor_left = None
sensor_right = None
_adc_init_failed = False

if HAS_ADC:
    try:
        i2c = busio.I2C(board.SCL, board.SDA)
        ads = ADS.ADS1115(i2c)
        ads.gain = 2 / 3  # +/- 6.144V range
        sensor_left = AnalogIn(ads, 0)   # Left sensor on A0
        sensor_right = AnalogIn(ads, 1)  # Right sensor on A1
        log.info("[ADC] ADS1115 initialized successfully.")
    except Exception as e:
        log.error("[ADC] Hardware initialization failed: %s", e)
        HAS_ADC = False
        _adc_init_failed = True
else:
    log.warning("[ADC] CircuitPython ADS1115 library not installed. Readings simulated.")

relay_lock = threading.RLock()
relay_state = {"comp": False, "left": False, "right": False, "main": False}
ignore_sensors = False

inflate_timer_lock = threading.Lock()
inflate_start_time = {"left": None, "right": None}

sensor_lock = threading.Lock()
i2c_lock = threading.Lock()
sensor_history_l = deque()  # Stores (monotonic_timestamp, voltage)
sensor_history_r = deque()  # Stores (monotonic_timestamp, voltage)

_i2c_healthy = True
_last_i2c_error_log_at = 0.0
_suppressed_i2c_errors = 0
_sensors_available = None
_last_logged_outlier_ts = {"left": 0.0, "right": 0.0}
_low_voltage_streak = {"left": 0, "right": 0}
_low_voltage_active = {"left": False, "right": False}
_high_voltage_streak = {"left": 0, "right": 0}
_high_voltage_active = {"left": False, "right": False}
_boot_monotonic = time.monotonic()
_last_valid_sensor_time = {"left": _boot_monotonic, "right": _boot_monotonic}


def _prune_history(now):
    cutoff = now - config.SENSOR_AVG_WINDOW_SEC
    while sensor_history_l and sensor_history_l[0][0] < cutoff:
        sensor_history_l.popleft()
    while sensor_history_r and sensor_history_r[0][0] < cutoff:
        sensor_history_r.popleft()


def _filtered_average(history, side):
    """Computes mean of samples after rejecting outliers via median/MAD."""
    values = [v for _, v in history]
    if not values:
        return None
    if len(values) < 3:
        return round(sum(values) / len(values), 2)

    med = statistics.median(values)
    deviations = [abs(v - med) for v in values]
    mad = statistics.median(deviations)
    threshold = max(config.SENSOR_ANOMALY_THRESHOLD_V, 3.0 * 1.4826 * mad)

    filtered = []
    for ts, v in history:
        if abs(v - med) <= threshold:
            filtered.append(v)
        elif ts > _last_logged_outlier_ts[side]:
            _last_logged_outlier_ts[side] = ts
            log.warning("[SENSOR] Filtered anomalous %s reading: %.2fV (median=%.2fV)", side, v, med)

    if not filtered:
        return round(med, 2)
    return round(sum(filtered) / len(filtered), 2)


def _check_sensor_dropout(side, raw_v, min_cal):
    """Logs state transitions if a sensor continuously drops near 0V or spikes above 3.5V."""
    if raw_v > 3.5:
        _high_voltage_streak[side] += 1
        if _high_voltage_streak[side] >= 5 and not _high_voltage_active[side]:
            _high_voltage_active[side] = True
            log.warning("[SENSOR] %s sensor reading unusually high (%.2fV > 3.5V) — check sensor wiring",
                        side.capitalize(), raw_v)
    else:
        if _high_voltage_active[side]:
            _high_voltage_active[side] = False
            log.info("[SENSOR] %s sensor high-voltage condition cleared (%.2fV)", side.capitalize(), raw_v)
        _high_voltage_streak[side] = 0

    if min_cal <= 0.2:
        return
    if raw_v <= 0.05:
        _low_voltage_streak[side] += 1
        if _low_voltage_streak[side] >= 5 and not _low_voltage_active[side]:
            _low_voltage_active[side] = True
            log.error("[SENSOR] %s sensor reading near 0V (%.2fV) continuously — check sensor wiring or 3.3V supply",
                      side.capitalize(), raw_v)
    else:
        if _low_voltage_active[side]:
            _low_voltage_active[side] = False
            log.info("[SENSOR] %s sensor signal restored (%.2fV)", side.capitalize(), raw_v)
        _low_voltage_streak[side] = 0


def has_valid_sensor_readings():
    """Returns True if both sensors currently have valid recent readings."""
    if _adc_init_failed:
        return False
    now = time.monotonic()
    with sensor_lock:
        _prune_history(now)
        if not sensor_history_l or not sensor_history_r:
            return False
        return _i2c_healthy and not _low_voltage_active["left"] and not _low_voltage_active["right"]


def sample_height_sensors():
    """Reads raw voltages from ADS1115 (or simulation) and appends to 1s rolling history."""
    global _i2c_healthy, _last_i2c_error_log_at, _suppressed_i2c_errors
    now = time.monotonic()

    if _adc_init_failed:
        return False

    if HAS_ADC and sensor_left is not None and sensor_right is not None:
        try:
            with i2c_lock:
                v_left = sensor_left.voltage
                v_right = sensor_right.voltage
            if not _i2c_healthy:
                log.info("[SENSOR] I2C sensor communication recovered (suppressed_errors=%d)", _suppressed_i2c_errors)
                _i2c_healthy = True
                _suppressed_i2c_errors = 0
        except Exception as e:
            _i2c_healthy = False
            if now - _last_i2c_error_log_at >= 5.0:
                extra = f" (+{_suppressed_i2c_errors} repeated)" if _suppressed_i2c_errors else ""
                log.error("[SENSOR] Failed reading I2C sensor voltage: %s%s", e, extra)
                _last_i2c_error_log_at = now
                _suppressed_i2c_errors = 0
            else:
                _suppressed_i2c_errors += 1
            return False
    else:
        v_left = config.TARGET_MID_VOLTAGE_L
        v_right = config.TARGET_MID_VOLTAGE_R

    with sensor_lock:
        sensor_history_l.append((now, v_left))
        sensor_history_r.append((now, v_right))
        _prune_history(now)
        _check_sensor_dropout("left", v_left, config.MIN_HEIGHT_VOLTAGE_L)
        _check_sensor_dropout("right", v_right, config.MIN_HEIGHT_VOLTAGE_R)
        if config.MIN_HEIGHT_VOLTAGE_L <= 0.2 or v_left > 0.05:
            _last_valid_sensor_time["left"] = now
        if config.MIN_HEIGHT_VOLTAGE_R <= 0.2 or v_right > 0.05:
            _last_valid_sensor_time["right"] = now
    return True


def read_height_sensors():
    """Returns anomaly-filtered (left_volts, right_volts) averaged over the past second.
    On sustained I2C read failure, returns MAX_HEIGHT_VOLTAGE as a fail-safe to block inflation.
    """
    global _sensors_available
    now = time.monotonic()
    with sensor_lock:
        _prune_history(now)
        avg_l = _filtered_average(sensor_history_l, "left")
        avg_r = _filtered_average(sensor_history_r, "right")

    if avg_l is not None and avg_r is not None:
        if _sensors_available is False:
            log.info("[SENSOR] Valid sensor readings restored (L=%.2fV, R=%.2fV)", avg_l, avg_r)
        _sensors_available = True
        return avg_l, avg_r

    # Fallback if called before sampler populated the buffer (or after >1s of I2C errors)
    if sample_height_sensors():
        with sensor_lock:
            avg_l = _filtered_average(sensor_history_l, "left")
            avg_r = _filtered_average(sensor_history_r, "right")
            if avg_l is not None and avg_r is not None:
                if _sensors_available is False:
                    log.info("[SENSOR] Valid sensor readings restored (L=%.2fV, R=%.2fV)", avg_l, avg_r)
                _sensors_available = True
                return avg_l, avg_r

    if _sensors_available is not False:
        _sensors_available = False
        log.error("[SENSOR] No valid sensor readings in the past %.1fs — fail-safe max-height active",
                  config.SENSOR_AVG_WINDOW_SEC)
    return config.MAX_HEIGHT_VOLTAGE_L, config.MAX_HEIGHT_VOLTAGE_R


def volts_to_percent(v_left, v_right):
    """Converts raw sensor voltages to clamped 0.0% - 100.0% suspension height."""
    span_l = config.MAX_HEIGHT_VOLTAGE_L - config.MIN_HEIGHT_VOLTAGE_L
    span_r = config.MAX_HEIGHT_VOLTAGE_R - config.MIN_HEIGHT_VOLTAGE_R
    pct_l = ((v_left - config.MIN_HEIGHT_VOLTAGE_L) / span_l) * 100 if span_l > 0 else 0.0
    pct_r = ((v_right - config.MIN_HEIGHT_VOLTAGE_R) / span_r) * 100 if span_r > 0 else 0.0

    pct_l = max(0.0, min(100.0, pct_l))
    pct_r = max(0.0, min(100.0, pct_r))
    return round(pct_l, 1), round(pct_r, 1)


def is_left_at_max():
    v_left, _ = read_height_sensors()
    return v_left >= config.MAX_HEIGHT_VOLTAGE_L


def is_right_at_max():
    _, v_right = read_height_sensors()
    return v_right >= config.MAX_HEIGHT_VOLTAGE_R


def _get_relay_active(name):
    """Reads actual GPIO output state when on Pi, falling back to tracked relay_state."""
    if ON_PI:
        device_map = {
            "comp": compressor,
            "left": left_valve,
            "right": right_valve,
            "main": main_valve,
        }
        try:
            return bool(device_map[name].is_active)
        except Exception:
            pass
    return bool(relay_state.get(name, False))


def force_all_off():
    """Forcefully turns off all relays immediately without waiting on relay_lock."""
    relay_state.update({"comp": False, "left": False, "right": False, "main": False})
    with inflate_timer_lock:
        inflate_start_time["left"] = None
        inflate_start_time["right"] = None

    if ON_PI:
        for name, dev in (
            ("compressor", compressor),
            ("left_valve", left_valve),
            ("right_valve", right_valve),
            ("main_valve", main_valve),
        ):
            try:
                dev.off()
            except Exception as e:
                log.error("[SAFETY] Failed turning off %s forcefully: %s", name, e)
    else:
        log.warning("[SAFETY] Forcefully turned all relays OFF (mock)")


def _restart_service():
    """Flushes logs, restarts systemd air_suspension service, and exits current process."""
    for handler in logging.getLogger().handlers:
        try:
            handler.flush()
        except Exception:
            pass

    if ON_PI:
        try:
            subprocess.Popen(
                ["systemctl", "restart", "air_suspension"],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            log.critical("[SAFETY] Triggered 'systemctl restart air_suspension'")
        except Exception as e:
            log.critical("[SAFETY] Failed to execute 'systemctl restart air_suspension': %s", e)
        time.sleep(0.5)
        os._exit(1)
    else:
        log.critical("[SAFETY] Mock mode: would execute 'systemctl restart air_suspension'")


def _check_continuous_inflate_timeout():
    """Checks each side individually; cuts off and restarts if side + compressor stay ON past limit at >=100% height."""
    now = time.monotonic()
    comp_on = _get_relay_active("comp")
    side_active = {
        "left": comp_on and _get_relay_active("left"),
        "right": comp_on and _get_relay_active("right"),
    }

    if any(side_active.values()) and not ignore_sensors:
        v_left, v_right = read_height_sensors()
        at_or_over_max = {
            "left": v_left >= config.MAX_HEIGHT_VOLTAGE_L,
            "right": v_right >= config.MAX_HEIGHT_VOLTAGE_R,
        }
    else:
        at_or_over_max = {
            "left": ignore_sensors,
            "right": ignore_sensors,
        }

    triggered_side = None
    triggered_elapsed = 0.0
    with inflate_timer_lock:
        for side, active in side_active.items():
            if active and at_or_over_max[side]:
                if inflate_start_time[side] is None:
                    inflate_start_time[side] = now
                elapsed = now - inflate_start_time[side]
                if elapsed > config.MAX_CONTINUOUS_INFLATE_SEC:
                    triggered_side = side
                    triggered_elapsed = elapsed
                    break
            else:
                inflate_start_time[side] = None

    if triggered_side is not None:
        log.critical(
            "[SAFETY] %s valve + compressor ON continuously at >=100%% for %.2fs (> %.2fs) — forcefully turning relays OFF and restarting air_suspension",
            triggered_side.capitalize(), triggered_elapsed, config.MAX_CONTINUOUS_INFLATE_SEC
        )
        force_all_off()
        _restart_service()


def all_off():
    """Turns off all relays immediately and logs stop time."""
    with relay_lock:
        was_active = any(relay_state.values())
        safety.record_stop()
        relay_state.update({"comp": False, "left": False, "right": False, "main": False})
        with inflate_timer_lock:
            inflate_start_time["left"] = None
            inflate_start_time["right"] = None
        if ON_PI:
            compressor.off()
            left_valve.off()
            right_valve.off()
            main_valve.off()
        if was_active:
            log.info("[HW] All relays OFF%s", "" if ON_PI else " (mock)")


def set_relays(comp=False, left=False, right=False, main=False, bypass_limits=False):
    """Activates specified relays with max-height enforcement (unless overridden/calibrating)."""
    with relay_lock:
        if comp and not ignore_sensors and not bypass_limits:
            if left and is_left_at_max():
                left = False
                log.info("[SAFETY] Left at max height — skipped left valve")
            if right and is_right_at_max():
                right = False
                log.info("[SAFETY] Right at max height — skipped right valve")
            if not left and not right:
                all_off()
                return

        safety.record_start()
        relay_state.update({"comp": comp, "left": left, "right": right, "main": main})
        now = time.monotonic()
        with inflate_timer_lock:
            for side, valve_on in (("left", left), ("right", right)):
                if comp and valve_on:
                    if inflate_start_time[side] is None:
                        inflate_start_time[side] = now
                else:
                    inflate_start_time[side] = None

        if ON_PI:
            if comp: compressor.on()
            if left: left_valve.on()
            if right: right_valve.on()
            if main: main_valve.on()
        log.info("[HW] Relays ON -> comp=%s, left=%s, right=%s, main=%s%s",
                 comp, left, right, main, "" if ON_PI else " (mock)")


def _check_sensor_loss_timeout():
    """Restarts air_suspension if no valid reading is detected for > 30s and bypass is off."""
    if ignore_sensors:
        return

    now = time.monotonic()
    with sensor_lock:
        elapsed_l = now - _last_valid_sensor_time["left"]
        elapsed_r = now - _last_valid_sensor_time["right"]

    failed_side = None
    failed_elapsed = 0.0
    if elapsed_l > config.SENSOR_LOSS_RESTART_SEC:
        failed_side = "left"
        failed_elapsed = elapsed_l
    elif elapsed_r > config.SENSOR_LOSS_RESTART_SEC:
        failed_side = "right"
        failed_elapsed = elapsed_r

    if failed_side is not None:
        log.critical(
            "[SAFETY] No valid %s sensor reading for %.1fs (> %.1fs) with sensor bypass OFF — turning relays OFF and restarting air_suspension",
            failed_side, failed_elapsed, config.SENSOR_LOSS_RESTART_SEC
        )
        force_all_off()
        _restart_service()


def over_inflation_watchdog():
    """Background thread enforcing continuous-inflation timeout, sensor-loss restart, and 100% max-height cutoff."""
    while True:
        time.sleep(config.WATCHDOG_INTERVAL_SEC)
        _check_continuous_inflate_timeout()
        _check_sensor_loss_timeout()

        if not relay_lock.acquire(timeout=0.05):
            continue
        try:
            if any(relay_state.values()) and not safety.can_activate():
                all_off()
                log.warning("[SAFETY] Thermal duty cycle limit reached (%.1fs / %.1fs) — relays stopped",
                            safety.get_recent_run_time(), config.MAX_RUN_TIME)
                continue

            if not relay_state["comp"] or ignore_sensors:
                continue

            v_left, v_right = read_height_sensors()

            if relay_state["left"] and v_left >= config.MAX_HEIGHT_VOLTAGE_L:
                relay_state["left"] = False
                with inflate_timer_lock:
                    inflate_start_time["left"] = None
                if ON_PI:
                    left_valve.off()
                log.warning("[SAFETY] Left reached 100%% (%.2fV >= %.2fV) — left valve closed",
                            v_left, config.MAX_HEIGHT_VOLTAGE_L)

            if relay_state["right"] and v_right >= config.MAX_HEIGHT_VOLTAGE_R:
                relay_state["right"] = False
                with inflate_timer_lock:
                    inflate_start_time["right"] = None
                if ON_PI:
                    right_valve.off()
                log.warning("[SAFETY] Right reached 100%% (%.2fV >= %.2fV) — right valve closed",
                            v_right, config.MAX_HEIGHT_VOLTAGE_R)

            if not relay_state["left"] and not relay_state["right"]:
                all_off()
                log.warning("[SAFETY] Max height reached — compressor stopped")
        finally:
            relay_lock.release()


def sensor_sampler_loop():
    """Continuously samples height sensors so the 1-second rolling average stays fresh."""
    while True:
        sample_height_sensors()
        time.sleep(config.SENSOR_SAMPLE_INTERVAL_SEC)


def start_watchdog():
    sample_height_sensors()
    threading.Thread(target=sensor_sampler_loop, daemon=True).start()
    threading.Thread(target=over_inflation_watchdog, daemon=True).start()