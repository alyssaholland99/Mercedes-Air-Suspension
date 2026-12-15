import json
import os
import time
import threading
from collections import deque
from flask import Flask, render_template_string, jsonify, request

# ==============================================================================
# 1. HARDWARE LIBRARY IMPORTS (WITH SIMULATION FALLBACKS)
# ==============================================================================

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

app = Flask(__name__)

# ==============================================================================
# 2. CONFIGURATION & CALIBRATION
# ==============================================================================

# GPIO Pin Assignments (BCM numbering)
PIN_COMPRESSOR = 22
PIN_LEFT_VALVE = 24
PIN_RIGHT_VALVE = 25
PIN_MAIN_VALVE = 23  # Main exhaust/dump valve

CALIBRATION_FILE = "calibration.json"

# Default Sensor Calibration Thresholds (Volts)
MAX_HEIGHT_VOLTAGE_L = 2.60
MAX_HEIGHT_VOLTAGE_R = 2.20
MIN_HEIGHT_VOLTAGE_L = 1.40
MIN_HEIGHT_VOLTAGE_R = 0.90

TARGET_MID_VOLTAGE_L = (MAX_HEIGHT_VOLTAGE_L + MIN_HEIGHT_VOLTAGE_L) / 2
TARGET_MID_VOLTAGE_R = (MAX_HEIGHT_VOLTAGE_R + MIN_HEIGHT_VOLTAGE_R) / 2

def update_mid_targets():
    global TARGET_MID_VOLTAGE_L, TARGET_MID_VOLTAGE_R
    TARGET_MID_VOLTAGE_L = (MAX_HEIGHT_VOLTAGE_L + MIN_HEIGHT_VOLTAGE_L) / 2
    TARGET_MID_VOLTAGE_R = (MAX_HEIGHT_VOLTAGE_R + MIN_HEIGHT_VOLTAGE_R) / 2

def load_calibration():
    global MAX_HEIGHT_VOLTAGE_L, MAX_HEIGHT_VOLTAGE_R, MIN_HEIGHT_VOLTAGE_L, MIN_HEIGHT_VOLTAGE_R
    if os.path.exists(CALIBRATION_FILE):
        try:
            with open(CALIBRATION_FILE, "r") as f:
                data = json.load(f)
            MAX_HEIGHT_VOLTAGE_L = float(data.get("max_l", MAX_HEIGHT_VOLTAGE_L))
            MAX_HEIGHT_VOLTAGE_R = float(data.get("max_r", MAX_HEIGHT_VOLTAGE_R))
            MIN_HEIGHT_VOLTAGE_L = float(data.get("min_l", MIN_HEIGHT_VOLTAGE_L))
            MIN_HEIGHT_VOLTAGE_R = float(data.get("min_r", MIN_HEIGHT_VOLTAGE_R))
            update_mid_targets()
            print("[CALIBRATION] Loaded saved thresholds from calibration.json")
        except Exception as e:
            print(f"[WARNING] Failed to load calibration.json: {e}")

def save_calibration():
    try:
        with open(CALIBRATION_FILE, "w") as f:
            json.dump({
                "min_l": MIN_HEIGHT_VOLTAGE_L,
                "min_r": MIN_HEIGHT_VOLTAGE_R,
                "max_l": MAX_HEIGHT_VOLTAGE_L,
                "max_r": MAX_HEIGHT_VOLTAGE_R,
            }, f, indent=2)
        print("[CALIBRATION] Saved thresholds to calibration.json")
    except Exception as e:
        print(f"[WARNING] Failed to save calibration.json: {e}")

load_calibration()

# Control & Preset Tolerances
TOLERANCE_VOLTS = 0.08       # Allowed voltage variance (+/- 0.08V)
BALANCE_TOLERANCE_PCT = 3.0  # Allowed L/R percentage difference for auto-balance
PULSE_DURATION_SEC = 5.0     # Duration of each step in automated presets
WATCHDOG_INTERVAL_SEC = 0.1  # How often the over-inflation watchdog checks sensors

# Thermal Duty Cycle Safety Tracker
MAX_RUN_TIME = 150.0         # Max allowed active seconds within the rolling window
WINDOW_SIZE = 300.0          # Rolling window duration in seconds (5 minutes)

# ==============================================================================
# 3. HARDWARE INITIALIZATION
# ==============================================================================

if ON_PI:
    # Relays initialized as active_high=True, starting OFF (False)
    compressor = OutputDevice(PIN_COMPRESSOR, active_high=True, initial_value=False)
    left_valve = OutputDevice(PIN_LEFT_VALVE, active_high=True, initial_value=False)
    right_valve = OutputDevice(PIN_RIGHT_VALVE, active_high=True, initial_value=False)
    main_valve = OutputDevice(PIN_MAIN_VALVE, active_high=True, initial_value=False)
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

# ==============================================================================
# 4. DUTY CYCLE SAFETY TRACKER & THREADING STATE
# ==============================================================================

usage_history = deque()  # Stores (start_time, end_time) tuples
active_start_time = None
stop_event = threading.Event()  # Signals running presets to abort immediately
relay_lock = threading.RLock()  # Prevents race conditions between routes & watchdog
relay_state = {"comp": False, "left": False, "right": False, "main": False}

# Sensor override flag (OFF by default so height protection is active)
ignore_sensors = False

def get_recent_run_time():
    """Calculates total active relay seconds within the rolling window."""
    now = time.time()
    cutoff = now - WINDOW_SIZE
    total_seconds = 0.0

    while usage_history and usage_history[0][1] < cutoff:
        usage_history.popleft()

    for start, end in usage_history:
        effective_start = max(start, cutoff)
        total_seconds += (end - effective_start)

    if active_start_time is not None:
        effective_start = max(active_start_time, cutoff)
        total_seconds += (now - effective_start)

    return total_seconds

def can_activate():
    """Returns True if unused runtime remains within the rolling window."""
    return get_recent_run_time() < MAX_RUN_TIME

def record_stop():
    """Logs active duration upon relay de-activation."""
    global active_start_time
    if active_start_time is not None:
        usage_history.append((active_start_time, time.time()))
        active_start_time = None

# ==============================================================================
# 5. SENSOR, RELAY & WATCHDOG HELPERS
# ==============================================================================

def read_height_sensors():
    """Returns (left_volts, right_volts) from ADS1115, or mid-height mock values.
    On I2C read failure, returns MAX_HEIGHT_VOLTAGE as a fail-safe to block inflation.
    """
    if HAS_ADC and sensor_left is not None and sensor_right is not None:
        try:
            return round(sensor_left.voltage, 2), round(sensor_right.voltage, 2)
        except Exception as e:
            print(f"[ERROR] Failed reading I2C sensor voltage: {e}")
            return MAX_HEIGHT_VOLTAGE_L, MAX_HEIGHT_VOLTAGE_R

    return round(TARGET_MID_VOLTAGE_L, 2), round(TARGET_MID_VOLTAGE_R, 2)

def volts_to_percent(v_left, v_right):
    """Converts raw sensor voltages to clamped 0.0% - 100.0% suspension height."""
    span_l = MAX_HEIGHT_VOLTAGE_L - MIN_HEIGHT_VOLTAGE_L
    span_r = MAX_HEIGHT_VOLTAGE_R - MIN_HEIGHT_VOLTAGE_R
    pct_l = ((v_left - MIN_HEIGHT_VOLTAGE_L) / span_l) * 100 if span_l > 0 else 0.0
    pct_r = ((v_right - MIN_HEIGHT_VOLTAGE_R) / span_r) * 100 if span_r > 0 else 0.0

    pct_l = max(0.0, min(100.0, pct_l))
    pct_r = max(0.0, min(100.0, pct_r))
    return round(pct_l, 1), round(pct_r, 1)

def is_left_at_max():
    v_left, _ = read_height_sensors()
    return v_left >= MAX_HEIGHT_VOLTAGE_L

def is_right_at_max():
    _, v_right = read_height_sensors()
    return v_right >= MAX_HEIGHT_VOLTAGE_R

def all_off():
    """Turns off all relays immediately and logs stop time."""
    with relay_lock:
        record_stop()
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
    global active_start_time
    with relay_lock:
        if comp and not ignore_sensors and not bypass_limits:
            if left and is_left_at_max():
                left = False
            if right and is_right_at_max():
                right = False
            if not left and not right:
                all_off()
                return

        active_start_time = time.time()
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
        time.sleep(WATCHDOG_INTERVAL_SEC)
        with relay_lock:
            if not relay_state["comp"] or ignore_sensors:
                continue

            v_left, v_right = read_height_sensors()

            if relay_state["left"] and v_left >= MAX_HEIGHT_VOLTAGE_L:
                relay_state["left"] = False
                if ON_PI:
                    left_valve.off()
                print("[SAFETY] Left reached 100% - left valve closed.")

            if relay_state["right"] and v_right >= MAX_HEIGHT_VOLTAGE_R:
                relay_state["right"] = False
                if ON_PI:
                    right_valve.off()
                print("[SAFETY] Right reached 100% - right valve closed.")

            if not relay_state["left"] and not relay_state["right"]:
                all_off()
                print("[SAFETY] Max height reached - compressor stopped.")

# Start the over-inflation watchdog daemon
threading.Thread(target=over_inflation_watchdog, daemon=True).start()

# ==============================================================================
# 6. WEB UI TEMPLATES
# ==============================================================================

HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <title>Air Suspension Control</title>
    <style>
        * { box-sizing: border-box; touch-action: manipulation; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background-color: #121212;
            color: #ffffff;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            min-height: 100vh;
            margin: 0;
            padding: 15px;
        }
        h1 { margin-bottom: 15px; font-size: 1.4rem; text-align: center; text-transform: uppercase; color: #888; }
        
        .sensor-panel {
            display: flex;
            justify-content: space-between;
            width: 100%;
            max-width: 400px;
            background: #1e1e1e;
            padding: 15px;
            border-radius: 12px;
            margin-bottom: 15px;
            border: 1px solid #333;
        }
        .sensor-card { text-align: center; flex: 1; cursor: pointer; user-select: none; -webkit-user-select: none; }
        .sensor-card:first-child { border-right: 1px solid #333; }
        .sensor-label { font-size: 0.8rem; color: #aaa; text-transform: uppercase; }
        .sensor-val { font-size: 1.6rem; font-weight: bold; color: #4caf50; margin-top: 5px; }
        .sensor-volts { font-size: 0.85rem; color: #aaa; margin-top: 4px; display: none; }

        .duty-panel {
            width: 100%;
            max-width: 400px;
            background: #1e1e1e;
            padding: 10px 15px;
            border-radius: 12px;
            margin-bottom: 15px;
            border: 1px solid #333;
            text-align: center;
        }
        .duty-label { font-size: 0.75rem; color: #aaa; text-transform: uppercase; margin-bottom: 5px; }
        .duty-bar-bg { background: #333; height: 8px; border-radius: 4px; overflow: hidden; }
        .duty-bar-fill { background: #4caf50; height: 100%; width: 100%; transition: width 0.3s ease, background 0.3s ease; }

        .grid {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 12px;
            width: 100%;
            max-width: 400px;
        }
        .full-width { grid-column: span 2; }

        button {
            background: #2a2a2a;
            border: 2px solid #333;
            color: #fff;
            padding: 20px 10px;
            font-size: 1rem;
            font-weight: bold;
            border-radius: 12px;
            cursor: pointer;
            transition: background 0.05s ease, transform 0.05s ease, border-color 0.05s ease, opacity 0.2s ease;
            user-select: none;
            -webkit-user-select: none;
            -webkit-tap-highlight-color: transparent;
            -webkit-touch-callout: none;
            touch-action: none;
        }
        button:active, button.active { transform: scale(0.95); filter: brightness(1.3); }
        button:disabled {
            opacity: 0.3;
            pointer-events: none;
            cursor: not-allowed;
            filter: grayscale(80%);
        }

        .btn-estop {
            background: #d32f2f;
            border-color: #ff5252;
            color: #ffffff;
            font-size: 1.15rem;
            letter-spacing: 1px;
            text-transform: uppercase;
            padding: 18px 10px;
            box-shadow: 0 0 12px rgba(211, 47, 47, 0.4);
        }
        .btn-estop:active { background: #b71c1c; border-color: #ff8a80; }

        .btn-up { border-color: #2e7d32; }
        .btn-up:active, .btn-up.active { background-color: #4caf50; border-color: #81c784; color: #000; }

        .btn-down { border-color: #c62828; }
        .btn-down:active, .btn-down.active { background-color: #f44336; border-color: #e57373; color: #fff; }

        .btn-auto-side { border-color: #0288d1; background: #01579b; }
        .btn-auto-side:active, .btn-auto-side.active { background-color: #0288d1; border-color: #4fc3f7; }

        .btn-max-all { border-color: #4caf50; background: #1b5e20; color: #fff; }
        .btn-max-all:active, .btn-max-all.active { background-color: #4caf50; border-color: #81c784; color: #000; }

        .btn-balance-all { border-color: #ff9800; background: #e65100; color: #fff; }
        .btn-balance-all:active, .btn-balance-all.active { background-color: #ff9800; border-color: #ffb74d; color: #000; }

        .btn-dump-all { border-color: #b71c1c; background: #880e4f; color: #fff; }
        .btn-dump-all:active, .btn-dump-all.active { background-color: #d32f2f; border-color: #ef5350; color: #fff; }

        .status-box {
            margin-top: 20px;
            padding: 10px;
            background: #1e1e1e;
            border-radius: 8px;
            width: 100%;
            max-width: 400px;
            text-align: center;
            font-size: 0.85rem;
            color: #aaa;
        }

        /* Sensor Override Switch Panel */
        .override-panel {
            margin-top: 15px;
            padding: 12px 15px;
            background: #1e1e1e;
            border: 1px solid #333;
            border-radius: 12px;
            width: 100%;
            max-width: 400px;
        }
        .override-panel.active-warning {
            border-color: #f44336;
            background: #2b1414;
        }
        .override-row {
            display: flex;
            justify-content: space-between;
            align-items: center;
        }
        .override-title { font-size: 0.9rem; font-weight: bold; color: #ddd; }
        .override-sub { font-size: 0.75rem; color: #999; margin-top: 3px; }
        .override-warning-text {
            display: none;
            margin-top: 10px;
            padding: 8px;
            background: #b71c1c;
            color: #fff;
            border-radius: 6px;
            font-size: 0.8rem;
            font-weight: bold;
            text-align: center;
        }
        .override-panel.active-warning .override-warning-text { display: block; }

        .btn-calibrate-link {
            margin-top: 12px;
            width: 100%;
            max-width: 400px;
            background: #1e1e1e;
            border: 2px solid #444;
            color: #ddd;
            padding: 14px 10px;
            font-size: 0.95rem;
            border-radius: 12px;
        }
        .btn-calibrate-link:active { background: #333; }

        /* Toggle Switch */
        .switch { position: relative; display: inline-block; width: 52px; height: 28px; flex-shrink: 0; margin-left: 10px; }
        .switch input { opacity: 0; width: 0; height: 0; }
        .slider {
            position: absolute; cursor: pointer; top: 0; left: 0; right: 0; bottom: 0;
            background-color: #444; transition: .2s; border-radius: 28px;
        }
        .slider:before {
            position: absolute; content: ""; height: 22px; width: 22px; left: 3px; bottom: 3px;
            background-color: white; transition: .2s; border-radius: 50%;
        }
        input:checked + .slider { background-color: #f44336; }
        input:checked + .slider:before { transform: translateX(24px); }
    </style>
</head>
<body>
    <h1>Air Suspension Control</h1>

    <div class="sensor-panel">
        <div class="sensor-card" onclick="toggleVolts()">
            <div class="sensor-label">Left Height</div>
            <div class="sensor-val" id="val-left">-- %</div>
            <div class="sensor-volts" id="volts-left">-- V</div>
        </div>
        <div class="sensor-card" onclick="toggleVolts()">
            <div class="sensor-label">Right Height</div>
            <div class="sensor-val" id="val-right">-- %</div>
            <div class="sensor-volts" id="volts-right">-- V</div>
        </div>
    </div>

    <div class="duty-panel">
        <div class="duty-label" id="duty-text">Safety Runtime Available: {{ max_run_time }}s / {{ max_run_time }}s</div>
        <div class="duty-bar-bg">
            <div class="duty-bar-fill" id="duty-bar"></div>
        </div>
    </div>

    <div class="grid">
        <button id="btn-estop" class="full-width btn-estop" onclick="emergencyStop()">Emergency Stop</button>

        <button class="full-width btn-up ctrl-btn" ontouchstart="handleTouchStart(event, 'all_up')" ontouchend="handleTouchEnd(event)" onmousedown="start('all_up')" onmouseup="stop()">Up</button>
        <button class="full-width btn-down ctrl-btn" ontouchstart="handleTouchStart(event, 'all_down')" ontouchend="handleTouchEnd(event)" onmousedown="start('all_down')" onmouseup="stop()">Down</button>
        <button class="btn-up ctrl-btn" ontouchstart="handleTouchStart(event, 'left_up')" ontouchend="handleTouchEnd(event)" onmousedown="start('left_up')" onmouseup="stop()">Left Up</button>
        <button class="btn-up ctrl-btn" ontouchstart="handleTouchStart(event, 'right_up')" ontouchend="handleTouchEnd(event)" onmousedown="start('right_up')" onmouseup="stop()">Right Up</button>
        <button class="btn-down ctrl-btn" ontouchstart="handleTouchStart(event, 'left_down')" ontouchend="handleTouchEnd(event)" onmousedown="start('left_down')" onmouseup="stop()">Left Down</button>
        <button class="btn-down ctrl-btn" ontouchstart="handleTouchStart(event, 'right_down')" ontouchend="handleTouchEnd(event)" onmousedown="start('right_down')" onmouseup="stop()">Right Down</button>

        <button class="full-width btn-balance-all ctrl-btn preset-btn" onclick="triggerAction('/api/preset-middle')">Auto Level Out</button>
        <button class="full-width btn-auto-side ctrl-btn preset-btn" onclick="triggerAction('/api/auto-balance')">L + R Balance</button>
        <button class="btn-dump-all ctrl-btn preset-btn" onclick="triggerAction('/api/preset-bottom')">Lowest Position</button>
        <button class="btn-max-all ctrl-btn preset-btn" onclick="triggerAction('/api/preset-top')">Highest Position</button>
    </div>

    <div class="status-box" id="status">Status: Idle</div>

    <!-- SENSOR OVERRIDE SWITCH -->
    <div class="override-panel" id="override-panel">
        <div class="override-row">
            <div>
                <div class="override-title">Ignore Sensor Height</div>
                <div class="override-sub">Emergency bypass if a height sensor is faulty</div>
            </div>
            <label class="switch">
                <input type="checkbox" id="toggle-ignore-sensors" onchange="toggleIgnoreSensors(this)">
                <span class="slider"></span>
            </label>
        </div>
        <div class="override-warning-text">
            WARNING: Over-inflation protection is DISABLED! Watch the car visually so you do not burst the bags.
        </div>
    </div>

    <button class="btn-calibrate-link ctrl-btn" onclick="startCalibration()">Calibrate Sensors</button>

    <script>
        const MAX_RUN_TIME = {{ max_run_time }};
        let activeAction = null;
        let isPresetRunning = false;
        let showVolts = false;
        let lastSensorData = null;

        // Prevent long-press context menus & text selection on mobile
        document.querySelectorAll('button').forEach(btn => {
            btn.addEventListener('contextmenu', e => e.preventDefault());
            btn.addEventListener('selectstart', e => e.preventDefault());
        });
        window.oncontextmenu = e => { e.preventDefault(); e.stopPropagation(); return false; };

        function toggleVolts() {
            showVolts = !showVolts;
            const display = showVolts ? 'block' : 'none';
            document.getElementById('volts-left').style.display = display;
            document.getElementById('volts-right').style.display = display;
            if (lastSensorData) {
                renderSensors(lastSensorData);
            }
        }

        function renderSensors(data) {
            document.getElementById('val-left').innerText = data.left.toFixed(0) + '%';
            document.getElementById('val-right').innerText = data.right.toFixed(0) + '%';
            document.getElementById('volts-left').innerText = data.left_volts.toFixed(2) + ' V';
            document.getElementById('volts-right').innerText = data.right_volts.toFixed(2) + ' V';
        }

        function setControlsDisabled(disabled) {
            isPresetRunning = disabled;
            document.querySelectorAll('.ctrl-btn').forEach(btn => {
                btn.disabled = disabled;
                if (disabled) btn.classList.remove('active');
            });
            if (!disabled) {
                syncPresetButtons();
            }
        }

        function syncPresetButtons() {
            const ignoreOn = document.getElementById('toggle-ignore-sensors').checked;
            document.querySelectorAll('.preset-btn').forEach(btn => {
                btn.disabled = isPresetRunning || ignoreOn;
            });
        }

        function applyOverrideUI(enabled) {
            const panel = document.getElementById('override-panel');
            const checkbox = document.getElementById('toggle-ignore-sensors');
            checkbox.checked = enabled;
            if (enabled) {
                panel.classList.add('active-warning');
            } else {
                panel.classList.remove('active-warning');
            }
            syncPresetButtons();
        }

        function toggleIgnoreSensors(checkbox) {
            if (checkbox.checked) {
                const confirmed = confirm(
                    "WARNING: Ignoring sensor heights disables over-inflation protection!\\n\\n" +
                    "Only use this if a sensor is faulty. You must watch the car manually to avoid bursting the air bags.\\n\\n" +
                    "Enable sensor bypass?"
                );
                if (!confirmed) {
                    checkbox.checked = false;
                    return;
                }
            }

            fetch('/api/ignore-sensors', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ignore: checkbox.checked })
            })
            .then(r => r.json())
            .then(data => {
                applyOverrideUI(data.ignore_sensors);
            })
            .catch(() => {
                checkbox.checked = !checkbox.checked;
            });
        }

        function startCalibration() {
            const confirmed = confirm(
                "Are you ready to calibrate the height sensors now?\\n\\n" +
                "Make sure the car is in neutral on flat ground before continuing."
            );
            if (confirmed) {
                window.location.href = '/calibrate';
            }
        }

        function handleTouchStart(e, action) {
            if (e.currentTarget.disabled) return;
            if (e.cancelable) e.preventDefault();
            e.currentTarget.classList.add('active');
            start(action);
        }

        function handleTouchEnd(e) {
            if (e.cancelable) e.preventDefault();
            document.querySelectorAll('button').forEach(btn => btn.classList.remove('active'));
            stop();
        }

        window.addEventListener('touchcancel', handleTouchEnd);

        function updateSensors() {
            fetch('/api/sensors')
                .then(r => r.json())
                .then(data => {
                    lastSensorData = data;
                    renderSensors(data);
                    
                    let remaining = data.remaining_time;
                    let pct = (remaining / MAX_RUN_TIME) * 100;
                    let bar = document.getElementById('duty-bar');
                    
                    bar.style.width = pct + '%';
                    document.getElementById('duty-text').innerText = `Safety Runtime Available: ${remaining.toFixed(1)}s / ${MAX_RUN_TIME}s`;
                    
                    if (pct < 20) bar.style.backgroundColor = '#f44336';
                    else if (pct < 50) bar.style.backgroundColor = '#ff9800';
                    else bar.style.backgroundColor = '#4caf50';

                    applyOverrideUI(data.ignore_sensors);
                }).catch(() => {});
        }

        setInterval(updateSensors, 500);
        updateSensors();

        function start(action) {
            if (activeAction === action) return;
            activeAction = action;
            document.getElementById('status').innerText = "Active: " + action.replace('_', ' ').toUpperCase();
            fetch('/api/control', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: action })
            }).then(r => {
                if (!r.ok) {
                    r.json().then(err => {
                        document.getElementById('status').innerText = "LIMIT REACHED: " + err.message;
                    });
                }
            });
        }

        function stop() {
            if (!activeAction) return;
            activeAction = null;
            document.getElementById('status').innerText = "Status: Idle";
            fetch('/api/control', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'stop' })
            });
        }

        function triggerAction(endpoint) {
            setControlsDisabled(true);
            document.getElementById('status').innerText = "Status: Processing Preset...";
            fetch(endpoint, { method: 'POST' })
                .then(r => r.json())
                .then(res => {
                    document.getElementById('status').innerText = "Status: " + res.message;
                })
                .catch(() => {
                    document.getElementById('status').innerText = "Status: Request failed";
                })
                .finally(() => {
                    setControlsDisabled(false);
                });
        }

        function emergencyStop() {
            activeAction = null;
            document.querySelectorAll('button').forEach(btn => btn.classList.remove('active'));
            document.getElementById('status').innerText = "EMERGENCY STOP TRIGGERED";
            fetch('/api/estop', { method: 'POST' })
                .then(r => r.json())
                .then(res => {
                    document.getElementById('status').innerText = "Status: " + res.message;
                })
                .finally(() => {
                    setControlsDisabled(false);
                });
        }
    </script>
</body>
</html>
"""

CALIBRATE_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <title>Sensor Calibration</title>
    <style>
        * { box-sizing: border-box; touch-action: manipulation; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background-color: #121212;
            color: #ffffff;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            min-height: 100vh;
            margin: 0;
            padding: 15px;
        }
        h1 { margin-bottom: 10px; font-size: 1.4rem; text-align: center; text-transform: uppercase; color: #888; }
        .step-badge {
            background: #01579b;
            color: #4fc3f7;
            padding: 6px 14px;
            border-radius: 20px;
            font-size: 0.85rem;
            font-weight: bold;
            margin-bottom: 12px;
            text-transform: uppercase;
        }
        .instructions {
            width: 100%;
            max-width: 400px;
            background: #1e1e1e;
            border: 1px solid #333;
            border-radius: 12px;
            padding: 14px;
            margin-bottom: 15px;
            font-size: 0.95rem;
            line-height: 1.4;
            color: #ddd;
            text-align: center;
        }
        .sensor-panel {
            display: flex;
            justify-content: space-between;
            width: 100%;
            max-width: 400px;
            background: #1e1e1e;
            padding: 15px;
            border-radius: 12px;
            margin-bottom: 15px;
            border: 1px solid #333;
        }
        .sensor-card { text-align: center; flex: 1; }
        .sensor-card:first-child { border-right: 1px solid #333; }
        .sensor-label { font-size: 0.8rem; color: #aaa; text-transform: uppercase; }
        .sensor-val { font-size: 1.6rem; font-weight: bold; color: #4caf50; margin-top: 5px; }

        .grid {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 12px;
            width: 100%;
            max-width: 400px;
        }
        .full-width { grid-column: span 2; }

        button {
            background: #2a2a2a;
            border: 2px solid #333;
            color: #fff;
            padding: 18px 10px;
            font-size: 1rem;
            font-weight: bold;
            border-radius: 12px;
            cursor: pointer;
            transition: background 0.05s ease, transform 0.05s ease, border-color 0.05s ease;
            user-select: none;
            -webkit-user-select: none;
            -webkit-tap-highlight-color: transparent;
            -webkit-touch-callout: none;
            touch-action: none;
        }
        button:active, button.active { transform: scale(0.95); filter: brightness(1.3); }

        .btn-estop {
            background: #d32f2f;
            border-color: #ff5252;
            color: #ffffff;
            font-size: 1.1rem;
            letter-spacing: 1px;
            text-transform: uppercase;
            box-shadow: 0 0 12px rgba(211, 47, 47, 0.4);
        }
        .btn-up { border-color: #2e7d32; }
        .btn-up:active, .btn-up.active { background-color: #4caf50; border-color: #81c784; color: #000; }
        .btn-down { border-color: #c62828; }
        .btn-down:active, .btn-down.active { background-color: #f44336; border-color: #e57373; color: #fff; }

        .btn-calibrate {
            background: #ff9800;
            border-color: #ffb74d;
            color: #000;
            font-size: 1.05rem;
            margin-top: 6px;
        }
        .btn-calibrate.high {
            background: #4caf50;
            border-color: #81c784;
            color: #000;
        }
        .btn-back {
            margin-top: 15px;
            width: 100%;
            max-width: 400px;
            background: #1e1e1e;
            border: 1px solid #444;
            color: #aaa;
            padding: 14px;
            font-size: 0.9rem;
        }
        .status-box {
            margin-top: 15px;
            padding: 10px;
            background: #1e1e1e;
            border-radius: 8px;
            width: 100%;
            max-width: 400px;
            text-align: center;
            font-size: 0.85rem;
            color: #aaa;
        }
    </style>
</head>
<body>
    <h1>Sensor Calibration</h1>
    <div class="step-badge" id="step-badge">Step 1 of 2: Low Position</div>

    <div class="instructions" id="instructions">
        Park on level ground, get out of the car, and use the manual controls below to lower the suspension as low as it can go. Then tap <strong>Calibrate Low Position</strong>.
    </div>

    <div class="sensor-panel">
        <div class="sensor-card">
            <div class="sensor-label">Left Voltage</div>
            <div class="sensor-val" id="volts-left">-- V</div>
        </div>
        <div class="sensor-card">
            <div class="sensor-label">Right Voltage</div>
            <div class="sensor-val" id="volts-right">-- V</div>
        </div>
    </div>

    <div class="grid">
        <button class="full-width btn-estop" onclick="emergencyStop()">Emergency Stop</button>

        <button class="full-width btn-up" ontouchstart="handleTouchStart(event, 'all_up')" ontouchend="handleTouchEnd(event)" onmousedown="start('all_up')" onmouseup="stop()">Up</button>
        <button class="full-width btn-down" ontouchstart="handleTouchStart(event, 'all_down')" ontouchend="handleTouchEnd(event)" onmousedown="start('all_down')" onmouseup="stop()">Down</button>
        <button class="btn-up" ontouchstart="handleTouchStart(event, 'left_up')" ontouchend="handleTouchEnd(event)" onmousedown="start('left_up')" onmouseup="stop()">Left Up</button>
        <button class="btn-up" ontouchstart="handleTouchStart(event, 'right_up')" ontouchend="handleTouchEnd(event)" onmousedown="start('right_up')" onmouseup="stop()">Right Up</button>
        <button class="btn-down" ontouchstart="handleTouchStart(event, 'left_down')" ontouchend="handleTouchEnd(event)" onmousedown="start('left_down')" onmouseup="stop()">Left Down</button>
        <button class="btn-down" ontouchstart="handleTouchStart(event, 'right_down')" ontouchend="handleTouchEnd(event)" onmousedown="start('right_down')" onmouseup="stop()">Right Down</button>

        <button id="btn-calibrate" class="full-width btn-calibrate" onclick="saveStep()">Calibrate Low Position</button>
    </div>

    <div class="status-box" id="status">Status: Ready</div>
    <button class="btn-back" onclick="window.location.href='/'">Back to Main Control</button>

    <script>
        let currentStep = 1;
        let activeAction = null;

        document.querySelectorAll('button').forEach(btn => {
            btn.addEventListener('contextmenu', e => e.preventDefault());
            btn.addEventListener('selectstart', e => e.preventDefault());
        });
        window.oncontextmenu = e => { e.preventDefault(); e.stopPropagation(); return false; };

        function handleTouchStart(e, action) {
            if (e.cancelable) e.preventDefault();
            e.currentTarget.classList.add('active');
            start(action);
        }

        function handleTouchEnd(e) {
            if (e.cancelable) e.preventDefault();
            document.querySelectorAll('button').forEach(btn => btn.classList.remove('active'));
            stop();
        }

        window.addEventListener('touchcancel', handleTouchEnd);

        function updateSensors() {
            fetch('/api/sensors')
                .then(r => r.json())
                .then(data => {
                    document.getElementById('volts-left').innerText = data.left_volts.toFixed(2) + ' V';
                    document.getElementById('volts-right').innerText = data.right_volts.toFixed(2) + ' V';
                }).catch(() => {});
        }

        setInterval(updateSensors, 300);
        updateSensors();

        function start(action) {
            if (activeAction === action) return;
            activeAction = action;
            document.getElementById('status').innerText = "Active: " + action.replace('_', ' ').toUpperCase();
            fetch('/api/control', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: action, bypass_limits: true })
            }).then(r => {
                if (!r.ok) {
                    r.json().then(err => {
                        document.getElementById('status').innerText = "ERROR: " + err.message;
                    });
                }
            });
        }

        function stop() {
            if (!activeAction) return;
            activeAction = null;
            document.getElementById('status').innerText = "Status: Idle";
            fetch('/api/control', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'stop' })
            });
        }

        function emergencyStop() {
            activeAction = null;
            document.querySelectorAll('button').forEach(btn => btn.classList.remove('active'));
            document.getElementById('status').innerText = "EMERGENCY STOP TRIGGERED";
            fetch('/api/estop', { method: 'POST' })
                .then(r => r.json())
                .then(res => {
                    document.getElementById('status').innerText = "Status: " + res.message;
                });
        }

        function saveStep() {
            const endpoint = currentStep === 1 ? '/api/calibrate/low' : '/api/calibrate/high';
            fetch(endpoint, { method: 'POST' })
                .then(r => r.json())
                .then(res => {
                    if (res.status !== 'ok') {
                        document.getElementById('status').innerText = "Error: " + res.message;
                        return;
                    }
                    document.getElementById('status').innerText = res.message;

                    if (currentStep === 1) {
                        currentStep = 2;
                        document.getElementById('step-badge').innerText = "Step 2 of 2: High Position";
                        document.getElementById('instructions').innerHTML =
                            "Now use the manual controls to raise the suspension to its maximum safe height. Then tap <strong>Calibrate High Position</strong>.";
                        const btn = document.getElementById('btn-calibrate');
                        btn.innerText = "Calibrate High Position";
                        btn.classList.add('high');
                    } else {
                        alert("Calibration complete! Returning to main control.");
                        window.location.href = '/';
                    }
                })
                .catch(() => {
                    document.getElementById('status').innerText = "Error: Calibration request failed";
                });
        }
    </script>
</body>
</html>
"""

# ==============================================================================
# 7. FLASK ROUTES
# ==============================================================================

@app.route('/')
def index():
    return render_template_string(HTML_TEMPLATE, max_run_time=MAX_RUN_TIME)

@app.route('/calibrate')
def calibrate_page():
    return render_template_string(CALIBRATE_TEMPLATE)

@app.route('/api/sensors', methods=['GET'])
def get_sensors():
    v_left, v_right = read_height_sensors()
    pct_l, pct_r = volts_to_percent(v_left, v_right)
    remaining = max(0.0, round(MAX_RUN_TIME - get_recent_run_time(), 1))
    return jsonify({
        "left": pct_l,
        "right": pct_r,
        "left_volts": v_left,
        "right_volts": v_right,
        "remaining_time": remaining,
        "ignore_sensors": ignore_sensors
    })

@app.route('/api/calibrate/low', methods=['POST'])
def calibrate_low():
    """Saves current sensor voltages as the 0% minimum height thresholds."""
    global MIN_HEIGHT_VOLTAGE_L, MIN_HEIGHT_VOLTAGE_R
    all_off()
    v_left, v_right = read_height_sensors()
    with relay_lock:
        MIN_HEIGHT_VOLTAGE_L = v_left
        MIN_HEIGHT_VOLTAGE_R = v_right
        update_mid_targets()
        save_calibration()
    return jsonify({
        "status": "ok",
        "message": f"Low Position Saved (L: {v_left:.2f}V, R: {v_right:.2f}V)"
    })

@app.route('/api/calibrate/high', methods=['POST'])
def calibrate_high():
    """Saves current sensor voltages as the 100% maximum height thresholds."""
    global MAX_HEIGHT_VOLTAGE_L, MAX_HEIGHT_VOLTAGE_R
    all_off()
    v_left, v_right = read_height_sensors()
    with relay_lock:
        MAX_HEIGHT_VOLTAGE_L = v_left
        MAX_HEIGHT_VOLTAGE_R = v_right
        update_mid_targets()
        save_calibration()
    return jsonify({
        "status": "ok",
        "message": f"High Position Saved (L: {v_left:.2f}V, R: {v_right:.2f}V)"
    })

@app.route('/api/ignore-sensors', methods=['POST'])
def set_ignore_sensors():
    """Toggles the sensor height bypass on or off."""
    global ignore_sensors
    data = request.get_json() or {}
    with relay_lock:
        ignore_sensors = bool(data.get('ignore', False))
    print(f"[SAFETY] Ignore Sensor Height set to: {ignore_sensors}")
    return jsonify({"status": "ok", "ignore_sensors": ignore_sensors})

@app.route('/api/estop', methods=['POST'])
def estop():
    """Immediately kills all relays and aborts any running preset."""
    stop_event.set()
    all_off()
    return jsonify({"status": "ok", "message": "Emergency Stop Activated - All Relays OFF"})

@app.route('/api/control', methods=['POST'])
def control():
    data = request.get_json() or {}
    action = data.get('action')
    bypass_limits = bool(data.get('bypass_limits', False))

    if action == 'stop':
        all_off()
        return jsonify({"status": "ok", "action": "stop"})

    # Safety Check 1: Over-inflation protection (skipped if ignore_sensors or calibrating)
    if not ignore_sensors and not bypass_limits:
        if action == 'all_up' and is_left_at_max() and is_right_at_max():
            all_off()
            return jsonify({"status": "error", "message": "Both Sides at Max Height!"}), 400
        if action == 'left_up' and is_left_at_max():
            all_off()
            return jsonify({"status": "error", "message": "Left Side at Max Height!"}), 400
        if action == 'right_up' and is_right_at_max():
            all_off()
            return jsonify({"status": "error", "message": "Right Side at Max Height!"}), 400

    # Safety Check 2: Thermal duty cycle limit
    if not can_activate():
        all_off()
        return jsonify({"status": "error", "message": f"Thermal Limit Reached ({MAX_RUN_TIME:.0f}s/5m)! Please Wait."}), 429

    all_off()

    skip = ignore_sensors or bypass_limits
    if action == 'all_up':
        set_relays(
            comp=True,
            left=True if skip else not is_left_at_max(),
            right=True if skip else not is_right_at_max(),
            bypass_limits=bypass_limits
        )
    elif action == 'left_up':
        set_relays(comp=True, left=True if skip else not is_left_at_max(), bypass_limits=bypass_limits)
    elif action == 'right_up':
        set_relays(comp=True, right=True if skip else not is_right_at_max(), bypass_limits=bypass_limits)
    elif action == 'left_down':
        set_relays(left=True, main=True)
    elif action == 'right_down':
        set_relays(right=True, main=True)
    elif action == 'all_down':
        set_relays(left=True, right=True, main=True)

    return jsonify({"status": "ok", "action": action})

@app.route('/api/auto-balance', methods=['POST'])
def auto_balance():
    """Dumps the higher side in pulses until Left and Right percentages match."""
    if ignore_sensors:
        return jsonify({"status": "error", "message": "Presets disabled while ignoring sensors."}), 400

    stop_event.clear()
    all_off()
    if not can_activate():
        return jsonify({"status": "error", "message": "Thermal limit reached! Please wait."}), 429

    for _ in range(10):
        if stop_event.is_set():
            all_off()
            return jsonify({"status": "aborted", "message": "L/R Balance Aborted (E-Stop)"})

        v_left, v_right = read_height_sensors()
        pct_l, pct_r = volts_to_percent(v_left, v_right)
        diff = pct_l - pct_r

        if abs(diff) <= BALANCE_TOLERANCE_PCT:
            all_off()
            return jsonify({"status": "ok", "message": f"Sides Balanced ({pct_l:.0f}% / {pct_r:.0f}%)"})

        if diff > BALANCE_TOLERANCE_PCT:
            set_relays(left=True, main=True)
        elif diff < -BALANCE_TOLERANCE_PCT:
            set_relays(right=True, main=True)

        if stop_event.wait(PULSE_DURATION_SEC):
            all_off()
            return jsonify({"status": "aborted", "message": "L/R Balance Aborted (E-Stop)"})
        all_off()

    v_left, v_right = read_height_sensors()
    pct_l, pct_r = volts_to_percent(v_left, v_right)
    return jsonify({"status": "ok", "message": f"L/R Balance Complete ({pct_l:.0f}% / {pct_r:.0f}%)"})

@app.route('/api/preset-top', methods=['POST'])
def preset_top():
    """Inflates in pulses until both sensors reach their maximum voltage thresholds (100%)."""
    if ignore_sensors:
        return jsonify({"status": "error", "message": "Presets disabled while ignoring sensors."}), 400

    stop_event.clear()
    all_off()
    if not can_activate():
        return jsonify({"status": "error", "message": "Thermal limit reached! Please wait."}), 429

    for _ in range(20):
        if stop_event.is_set():
            all_off()
            return jsonify({"status": "aborted", "message": "Max Lift Aborted (E-Stop)"})

        left_at_top = is_left_at_max()
        right_at_top = is_right_at_max()

        if left_at_top and right_at_top:
            all_off()
            v_left, v_right = read_height_sensors()
            pct_l, pct_r = volts_to_percent(v_left, v_right)
            return jsonify({"status": "ok", "message": f"Max Height Reached! ({pct_l:.0f}%, {pct_r:.0f}%)"})

        set_relays(comp=True, left=not left_at_top, right=not right_at_top)
        if stop_event.wait(PULSE_DURATION_SEC):
            all_off()
            return jsonify({"status": "aborted", "message": "Max Lift Aborted (E-Stop)"})
        all_off()

    v_left, v_right = read_height_sensors()
    pct_l, pct_r = volts_to_percent(v_left, v_right)
    return jsonify({"status": "ok", "message": f"Max Height Complete ({pct_l:.0f}%, {pct_r:.0f}%)"})

@app.route('/api/preset-middle', methods=['POST'])
def preset_middle():
    """Adjusts both sides step-by-step to reach TARGET_MID_VOLTAGE (~50%)."""
    if ignore_sensors:
        return jsonify({"status": "error", "message": "Presets disabled while ignoring sensors."}), 400

    stop_event.clear()
    all_off()
    if not can_activate():
        return jsonify({"status": "error", "message": "Thermal limit reached! Please wait."}), 429

    for _ in range(15):
        if stop_event.is_set():
            all_off()
            return jsonify({"status": "aborted", "message": "Level Out Aborted (E-Stop)"})

        v_left, v_right = read_height_sensors()
        left_ok = abs(v_left - TARGET_MID_VOLTAGE_L) <= TOLERANCE_VOLTS
        right_ok = abs(v_right - TARGET_MID_VOLTAGE_R) <= TOLERANCE_VOLTS

        if left_ok and right_ok:
            all_off()
            pct_l, pct_r = volts_to_percent(v_left, v_right)
            return jsonify({"status": "ok", "message": f"Full Balance Reached! ({pct_l:.0f}%, {pct_r:.0f}%)"})

        if not left_ok:
            if v_left < (TARGET_MID_VOLTAGE_L - TOLERANCE_VOLTS) and not is_left_at_max():
                set_relays(comp=True, left=True)
            elif v_left > (TARGET_MID_VOLTAGE_L + TOLERANCE_VOLTS):
                set_relays(left=True, main=True)
            if stop_event.wait(PULSE_DURATION_SEC):
                all_off()
                return jsonify({"status": "aborted", "message": "Level Out Aborted (E-Stop)"})
            all_off()

        if not right_ok:
            if v_right < (TARGET_MID_VOLTAGE_R - TOLERANCE_VOLTS) and not is_right_at_max():
                set_relays(comp=True, right=True)
            elif v_right > (TARGET_MID_VOLTAGE_R + TOLERANCE_VOLTS):
                set_relays(right=True, main=True)
            if stop_event.wait(PULSE_DURATION_SEC):
                all_off()
                return jsonify({"status": "aborted", "message": "Level Out Aborted (E-Stop)"})
            all_off()

    v_left, v_right = read_height_sensors()
    pct_l, pct_r = volts_to_percent(v_left, v_right)
    return jsonify({"status": "ok", "message": f"Target Adjustment Complete ({pct_l:.0f}%, {pct_r:.0f}%)"})

@app.route('/api/preset-bottom', methods=['POST'])
def preset_bottom():
    """Dumps air in pulses until both sensors reach their minimum voltage thresholds (0%)."""
    if ignore_sensors:
        return jsonify({"status": "error", "message": "Presets disabled while ignoring sensors."}), 400

    stop_event.clear()
    all_off()
    if not can_activate():
        return jsonify({"status": "error", "message": "Thermal limit reached! Please wait."}), 429

    for _ in range(20):
        if stop_event.is_set():
            all_off()
            return jsonify({"status": "aborted", "message": "Full Dump Aborted (E-Stop)"})

        v_left, v_right = read_height_sensors()
        left_at_bottom = v_left <= (MIN_HEIGHT_VOLTAGE_L + TOLERANCE_VOLTS)
        right_at_bottom = v_right <= (MIN_HEIGHT_VOLTAGE_R + TOLERANCE_VOLTS)

        if left_at_bottom and right_at_bottom:
            all_off()
            pct_l, pct_r = volts_to_percent(v_left, v_right)
            return jsonify({"status": "ok", "message": f"Full Dump Reached! ({pct_l:.0f}%, {pct_r:.0f}%)"})

        set_relays(left=not left_at_bottom, right=not right_at_bottom, main=True)
        if stop_event.wait(PULSE_DURATION_SEC):
            all_off()
            return jsonify({"status": "aborted", "message": "Full Dump Aborted (E-Stop)"})
        all_off()

    v_left, v_right = read_height_sensors()
    pct_l, pct_r = volts_to_percent(v_left, v_right)
    return jsonify({"status": "ok", "message": f"Full Dump Complete ({pct_l:.0f}%, {pct_r:.0f}%)"})

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=80, debug=False)