import time
import threading
import config
import safety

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
else:
    print("[WARNING] Running outside Raspberry Pi. GPIO commands simulated.")

sensor_left = None
sensor_right = None

if HAS_ADC:
    try:
        i2c = busio.I2C(board.SCL, board.SDA)
        ads = ADS.ADS1115(i2c)
        ads.gain = 2 / 3  # +/- 6.144V range
        sensor_left = AnalogIn(ads, 0)   # Left sensor on A0
        sensor_right = AnalogIn(ads, 1)  # Right sensor on A1
        print("[ADC] ADS1115 initialized successfully.")
    except Exception as e:
        print(f"[WARNING] ADC Hardware Initialization failed: {e}")
        HAS_ADC = False
else:
    print("[WARNING] CircuitPython ADS1115 library not installed. Readings simulated.")

relay_lock = threading.RLock()
relay_state = {"comp": False, "left": False, "right": False, "main": False}
ignore_sensors = False


def read_height_sensors():
    """Returns (left_volts, right_volts) from ADS1115, or mid-height mock values.
    On I2C read failure, returns MAX_HEIGHT_VOLTAGE as a fail-safe to block inflation.
    """
    if HAS_ADC and sensor_left is not None and sensor_right is not None:
        try:
            return round(sensor_left.voltage, 2), round(sensor_right.voltage, 2)
        except Exception as e:
            print(f"[ERROR] Failed reading I2C sensor voltage: {e}")
            return config.MAX_HEIGHT_VOLTAGE_L, config.MAX_HEIGHT_VOLTAGE_R

    return round(config.TARGET_MID_VOLTAGE_L, 2), round(config.TARGET_MID_VOLTAGE_R, 2)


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


def all_off():
    """Turns off all relays immediately and logs stop time."""
    with relay_lock:
        safety.record_stop()
        relay_state.update({"comp": False, "left": False, "right": False, "main": False})
        if ON_PI:
            compressor.off()
            left_valve.off()
            right_valve.off()
            main_valve.off()
        else:
            print("[MOCK] All Relays OFF")


def set_relays(comp=False, left=False, right=False, main=False, bypass_limits=False):
    """Activates specified relays with max-height enforcement (unless overridden/calibrating)."""
    with relay_lock:
        if comp and not ignore_sensors and not bypass_limits:
            if left and is_left_at_max():
                left = False
            if right and is_right_at_max():
                right = False
            if not left and not right:
                all_off()
                return

        safety.record_start()
        relay_state.update({"comp": comp, "left": left, "right": right, "main": main})
        if ON_PI:
            if comp: compressor.on()
            if left: left_valve.on()
            if right: right_valve.on()
            if main: main_valve.on()
        else:
            print(f"[MOCK] Relays -> Comp:{comp}, L:{left}, R:{right}, Main:{main}")


def over_inflation_watchdog():
    """Background thread that cuts off valves/compressor the instant 100% height is reached."""
    while True:
        time.sleep(config.WATCHDOG_INTERVAL_SEC)
        with relay_lock:
            if not relay_state["comp"] or ignore_sensors:
                continue

            v_left, v_right = read_height_sensors()

            if relay_state["left"] and v_left >= config.MAX_HEIGHT_VOLTAGE_L:
                relay_state["left"] = False
                if ON_PI:
                    left_valve.off()
                print("[SAFETY] Left reached 100% - left valve closed.")

            if relay_state["right"] and v_right >= config.MAX_HEIGHT_VOLTAGE_R:
                relay_state["right"] = False
                if ON_PI:
                    right_valve.off()
                print("[SAFETY] Right reached 100% - right valve closed.")

            if not relay_state["left"] and not relay_state["right"]:
                all_off()
                print("[SAFETY] Max height reached - compressor stopped.")


def start_watchdog():
    threading.Thread(target=over_inflation_watchdog, daemon=True).start()