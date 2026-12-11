import threading
from flask import Flask, render_template, jsonify, request
import config
import safety
import hardware

app = Flask(__name__)
stop_event = threading.Event()

hardware.start_watchdog()


@app.route('/')
def index():
    return render_template('index.html', max_run_time=config.MAX_RUN_TIME)


@app.route('/calibrate')
def calibrate_page():
    return render_template('calibrate.html')


@app.route('/api/sensors', methods=['GET'])
def get_sensors():
    v_left, v_right = hardware.read_height_sensors()
    pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
    remaining = max(0.0, round(config.MAX_RUN_TIME - safety.get_recent_run_time(), 1))
    return jsonify({
        "left": pct_l,
        "right": pct_r,
        "left_volts": v_left,
        "right_volts": v_right,
        "remaining_time": remaining,
        "ignore_sensors": hardware.ignore_sensors
    })


@app.route('/api/calibrate/low', methods=['POST'])
def calibrate_low():
    """Saves current sensor voltages as the 0% minimum height thresholds."""
    hardware.all_off()
    v_left, v_right = hardware.read_height_sensors()
    with hardware.relay_lock:
        config.MIN_HEIGHT_VOLTAGE_L = v_left
        config.MIN_HEIGHT_VOLTAGE_R = v_right
        config.update_mid_targets()
        config.save_calibration()
    return jsonify({
        "status": "ok",
        "message": f"Low Position Saved (L: {v_left:.2f}V, R: {v_right:.2f}V)"
    })


@app.route('/api/calibrate/high', methods=['POST'])
def calibrate_high():
    """Saves current sensor voltages as the 100% maximum height thresholds."""
    hardware.all_off()
    v_left, v_right = hardware.read_height_sensors()
    with hardware.relay_lock:
        config.MAX_HEIGHT_VOLTAGE_L = v_left
        config.MAX_HEIGHT_VOLTAGE_R = v_right
        config.update_mid_targets()
        config.save_calibration()
    return jsonify({
        "status": "ok",
        "message": f"High Position Saved (L: {v_left:.2f}V, R: {v_right:.2f}V)"
    })


@app.route('/api/ignore-sensors', methods=['POST'])
def set_ignore_sensors():
    """Toggles the sensor height bypass on or off."""
    data = request.get_json() or {}
    with hardware.relay_lock:
        hardware.ignore_sensors = bool(data.get('ignore', False))
    print(f"[SAFETY] Ignore Sensor Height set to: {hardware.ignore_sensors}")
    return jsonify({"status": "ok", "ignore_sensors": hardware.ignore_sensors})


@app.route('/api/estop', methods=['POST'])
def estop():
    """Immediately kills all relays and aborts any running preset."""
    stop_event.set()
    hardware.all_off()
    return jsonify({"status": "ok", "message": "Emergency Stop Activated - All Relays OFF"})


@app.route('/api/control', methods=['POST'])
def control():
    data = request.get_json() or {}
    action = data.get('action')
    bypass_limits = bool(data.get('bypass_limits', False))

    if action == 'stop':
        hardware.all_off()
        return jsonify({"status": "ok", "action": "stop"})

    if not hardware.ignore_sensors and not bypass_limits:
        if action == 'all_up' and hardware.is_left_at_max() and hardware.is_right_at_max():
            hardware.all_off()
            return jsonify({"status": "error", "message": "Both Sides at Max Height!"}), 400
        if action == 'left_up' and hardware.is_left_at_max():
            hardware.all_off()
            return jsonify({"status": "error", "message": "Left Side at Max Height!"}), 400
        if action == 'right_up' and hardware.is_right_at_max():
            hardware.all_off()
            return jsonify({"status": "error", "message": "Right Side at Max Height!"}), 400

    if not safety.can_activate():
        hardware.all_off()
        return jsonify({"status": "error", "message": f"Thermal Limit Reached ({config.MAX_RUN_TIME:.0f}s/5m)! Please Wait."}), 429

    hardware.all_off()

    skip = hardware.ignore_sensors or bypass_limits
    if action == 'all_up':
        hardware.set_relays(
            comp=True,
            left=True if skip else not hardware.is_left_at_max(),
            right=True if skip else not hardware.is_right_at_max(),
            bypass_limits=bypass_limits
        )
    elif action == 'left_up':
        hardware.set_relays(comp=True, left=True if skip else not hardware.is_left_at_max(), bypass_limits=bypass_limits)
    elif action == 'right_up':
        hardware.set_relays(comp=True, right=True if skip else not hardware.is_right_at_max(), bypass_limits=bypass_limits)
    elif action == 'left_down':
        hardware.set_relays(left=True, main=True)
    elif action == 'right_down':
        hardware.set_relays(right=True, main=True)
    elif action == 'all_down':
        hardware.set_relays(left=True, right=True, main=True)

    return jsonify({"status": "ok", "action": action})


@app.route('/api/auto-balance', methods=['POST'])
def auto_balance():
    """Dumps the higher side in pulses until Left and Right percentages match."""
    if hardware.ignore_sensors:
        return jsonify({"status": "error", "message": "Presets disabled while ignoring sensors."}), 400

    stop_event.clear()
    hardware.all_off()
    if not safety.can_activate():
        return jsonify({"status": "error", "message": "Thermal limit reached! Please wait."}), 429

    for _ in range(10):
        if stop_event.is_set():
            hardware.all_off()
            return jsonify({"status": "aborted", "message": "L/R Balance Aborted (E-Stop)"})

        v_left, v_right = hardware.read_height_sensors()
        pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
        diff = pct_l - pct_r

        if abs(diff) <= config.BALANCE_TOLERANCE_PCT:
            hardware.all_off()
            return jsonify({"status": "ok", "message": f"Sides Balanced ({pct_l:.0f}% / {pct_r:.0f}%)"})

        if diff > config.BALANCE_TOLERANCE_PCT:
            hardware.set_relays(left=True, main=True)
        elif diff < -config.BALANCE_TOLERANCE_PCT:
            hardware.set_relays(right=True, main=True)

        if stop_event.wait(config.PULSE_DURATION_SEC):
            hardware.all_off()
            return jsonify({"status": "aborted", "message": "L/R Balance Aborted (E-Stop)"})
        hardware.all_off()

    v_left, v_right = hardware.read_height_sensors()
    pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
    return jsonify({"status": "ok", "message": f"L/R Balance Complete ({pct_l:.0f}% / {pct_r:.0f}%)"})


@app.route('/api/preset-top', methods=['POST'])
def preset_top():
    """Inflates in pulses until both sensors reach their maximum voltage thresholds (100%)."""
    if hardware.ignore_sensors:
        return jsonify({"status": "error", "message": "Presets disabled while ignoring sensors."}), 400

    stop_event.clear()
    hardware.all_off()
    if not safety.can_activate():
        return jsonify({"status": "error", "message": "Thermal limit reached! Please wait."}), 429

    for _ in range(20):
        if stop_event.is_set():
            hardware.all_off()
            return jsonify({"status": "aborted", "message": "Max Lift Aborted (E-Stop)"})

        left_at_top = hardware.is_left_at_max()
        right_at_top = hardware.is_right_at_max()

        if left_at_top and right_at_top:
            hardware.all_off()
            v_left, v_right = hardware.read_height_sensors()
            pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
            return jsonify({"status": "ok", "message": f"Max Height Reached! ({pct_l:.0f}%, {pct_r:.0f}%)"})

        hardware.set_relays(comp=True, left=not left_at_top, right=not right_at_top)
        if stop_event.wait(config.PULSE_DURATION_SEC):
            hardware.all_off()
            return jsonify({"status": "aborted", "message": "Max Lift Aborted (E-Stop)"})
        hardware.all_off()

    v_left, v_right = hardware.read_height_sensors()
    pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
    return jsonify({"status": "ok", "message": f"Max Height Complete ({pct_l:.0f}%, {pct_r:.0f}%)"})


@app.route('/api/preset-middle', methods=['POST'])
def preset_middle():
    """Adjusts both sides step-by-step to reach TARGET_MID_VOLTAGE (~50%)."""
    if hardware.ignore_sensors:
        return jsonify({"status": "error", "message": "Presets disabled while ignoring sensors."}), 400

    stop_event.clear()
    hardware.all_off()
    if not safety.can_activate():
        return jsonify({"status": "error", "message": "Thermal limit reached! Please wait."}), 429

    for _ in range(15):
        if stop_event.is_set():
            hardware.all_off()
            return jsonify({"status": "aborted", "message": "Level Out Aborted (E-Stop)"})

        v_left, v_right = hardware.read_height_sensors()
        left_ok = abs(v_left - config.TARGET_MID_VOLTAGE_L) <= config.TOLERANCE_VOLTS
        right_ok = abs(v_right - config.TARGET_MID_VOLTAGE_R) <= config.TOLERANCE_VOLTS

        if left_ok and right_ok:
            hardware.all_off()
            pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
            return jsonify({"status": "ok", "message": f"Full Balance Reached! ({pct_l:.0f}%, {pct_r:.0f}%)"})

        if not left_ok:
            if v_left < (config.TARGET_MID_VOLTAGE_L - config.TOLERANCE_VOLTS) and not hardware.is_left_at_max():
                hardware.set_relays(comp=True, left=True)
            elif v_left > (config.TARGET_MID_VOLTAGE_L + config.TOLERANCE_VOLTS):
                hardware.set_relays(left=True, main=True)
            if stop_event.wait(config.PULSE_DURATION_SEC):
                hardware.all_off()
                return jsonify({"status": "aborted", "message": "Level Out Aborted (E-Stop)"})
            hardware.all_off()

        if not right_ok:
            if v_right < (config.TARGET_MID_VOLTAGE_R - config.TOLERANCE_VOLTS) and not hardware.is_right_at_max():
                hardware.set_relays(comp=True, right=True)
            elif v_right > (config.TARGET_MID_VOLTAGE_R + config.TOLERANCE_VOLTS):
                hardware.set_relays(right=True, main=True)
            if stop_event.wait(config.PULSE_DURATION_SEC):
                hardware.all_off()
                return jsonify({"status": "aborted", "message": "Level Out Aborted (E-Stop)"})
            hardware.all_off()

    v_left, v_right = hardware.read_height_sensors()
    pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
    return jsonify({"status": "ok", "message": f"Target Adjustment Complete ({pct_l:.0f}%, {pct_r:.0f}%)"})


@app.route('/api/preset-bottom', methods=['POST'])
def preset_bottom():
    """Dumps air in pulses until both sensors reach their minimum voltage thresholds (0%)."""
    if hardware.ignore_sensors:
        return jsonify({"status": "error", "message": "Presets disabled while ignoring sensors."}), 400

    stop_event.clear()
    hardware.all_off()
    if not safety.can_activate():
        return jsonify({"status": "error", "message": "Thermal limit reached! Please wait."}), 429

    for _ in range(20):
        if stop_event.is_set():
            hardware.all_off()
            return jsonify({"status": "aborted", "message": "Full Dump Aborted (E-Stop)"})

        v_left, v_right = hardware.read_height_sensors()
        left_at_bottom = v_left <= (config.MIN_HEIGHT_VOLTAGE_L + config.TOLERANCE_VOLTS)
        right_at_bottom = v_right <= (config.MIN_HEIGHT_VOLTAGE_R + config.TOLERANCE_VOLTS)

        if left_at_bottom and right_at_bottom:
            hardware.all_off()
            pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
            return jsonify({"status": "ok", "message": f"Full Dump Reached! ({pct_l:.0f}%, {pct_r:.0f}%)"})

        hardware.set_relays(left=not left_at_bottom, right=not right_at_bottom, main=True)
        if stop_event.wait(config.PULSE_DURATION_SEC):
            hardware.all_off()
            return jsonify({"status": "aborted", "message": "Full Dump Aborted (E-Stop)"})
        hardware.all_off()

    v_left, v_right = hardware.read_height_sensors()
    pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
    return jsonify({"status": "ok", "message": f"Full Dump Complete ({pct_l:.0f}%, {pct_r:.0f}%)"})


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=80, debug=False)