import atexit
import json
import signal
import sys
import threading
import uuid
from flask import Flask, render_template, jsonify, request, send_file
from flask_sock import Sock
from simple_websocket import ConnectionClosed
import config
import safety
import hardware
from logger import get_logger
from http.server import HTTPServer, BaseHTTPRequestHandler

log = get_logger("app")

app = Flask(__name__)
app.config['SOCK_SERVER_OPTIONS'] = {'ping_interval': config.WS_PING_INTERVAL_SEC}
sock = Sock(app)

stop_event = threading.Event()
action_lock = threading.RLock()
clients_lock = threading.Lock()
connected_clients = {}
active_controller_id = None
active_preset_name = None
active_preset_run_id = None

hardware.start_watchdog()
atexit.register(hardware.force_all_off)


def _handle_shutdown_signal(signum, frame):
    log.warning("[SAFETY] Received shutdown signal (%s) — forcing all relays OFF", signum)
    stop_all_actions(f"Signal {signum}")
    hardware.force_all_off()
    sys.exit(0)


if threading.current_thread() is threading.main_thread():
    signal.signal(signal.SIGTERM, _handle_shutdown_signal)
    signal.signal(signal.SIGINT, _handle_shutdown_signal)

def is_client_connected(client_id=None):
    """Returns True if the given WebSocket client (or any client if None) is connected."""
    with clients_lock:
        if client_id is not None:
            return client_id in connected_clients
        return len(connected_clients) > 0


def set_active_controller(client_id):
    """Records which WebSocket client owns the current suspension action."""
    global active_controller_id
    with clients_lock:
        active_controller_id = client_id


def stop_all_actions(reason="Client disconnected"):
    """Immediately aborts any running preset and turns all relays OFF."""
    global active_controller_id, active_preset_name, active_preset_run_id
    with action_lock:
        stop_event.set()
        active_preset_name = None
        active_preset_run_id = None
        hardware.all_off()
        with clients_lock:
            active_controller_id = None
    log.warning("[SAFETY] Suspension actions stopped (%s)", reason)


def run_pulse(comp=False, left=False, right=False, main=False):
    """Activates relays for one preset pulse unless aborted, disconnected, or thermal-limited."""
    with action_lock:
        if stop_event.is_set() or not is_client_connected():
            hardware.all_off()
            return True
        if not safety.can_activate():
            hardware.all_off()
            log.warning("[SAFETY] Preset pulse stopped: thermal limit reached")
            return True
        hardware.set_relays(comp=comp, left=left, right=right, main=main)

    if stop_event.wait(config.PULSE_DURATION_SEC):
        hardware.all_off()
        return True
    hardware.all_off()
    return False


def begin_preset(client_id, preset_name, client_ip="unknown"):
    """Validates connection, mutual exclusion, and thermal state before starting a preset."""
    global active_preset_name, active_preset_run_id
    log.info("[UI] Preset requested: %s (client=%s, ip=%s)",
             preset_name, client_id[:8] if client_id else "none", client_ip)
    with action_lock:
        if hardware.ignore_sensors:
            log.warning("[SAFETY] Preset '%s' blocked: ignore_sensors is enabled", preset_name)
            return jsonify({"status": "error", "message": "Presets disabled while ignoring sensors."}), 400, None
        if not is_client_connected(client_id):
            hardware.all_off()
            log.warning("[SAFETY] Preset '%s' blocked: client not connected (%s)", preset_name, client_id[:8] if client_id else "none")
            return jsonify({"status": "error", "message": "Phone disconnected. Reconnect and try again."}), 409, None
        if active_preset_name is not None:
            log.warning("[SAFETY] Preset '%s' blocked: '%s' is already running", preset_name, active_preset_name)
            return jsonify({"status": "error", "message": f"Preset '{active_preset_name}' is already running."}), 409, None
        if not safety.can_activate():
            hardware.all_off()
            log.warning("[SAFETY] Preset '%s' blocked: thermal limit reached", preset_name)
            return jsonify({"status": "error", "message": "Thermal limit reached! Please wait."}), 429, None
        stop_event.clear()
        hardware.all_off()
        preset_run_id = uuid.uuid4().hex
        active_preset_name = preset_name
        active_preset_run_id = preset_run_id
        set_active_controller(client_id)
    log.info("[PRESET] Started: %s (client=%s)", preset_name, client_id[:8] if client_id else "none")
    return None, None, preset_run_id


def finish_preset(client_id, preset_run_id):
    """Ensures relays are off and releases ownership only for this preset run."""
    global active_controller_id, active_preset_name, active_preset_run_id
    with action_lock:
        if active_preset_run_id == preset_run_id:
            hardware.all_off()
            active_preset_name = None
            active_preset_run_id = None
            with clients_lock:
                if active_controller_id == client_id:
                    active_controller_id = None


def execute_control(action, bypass_limits=False, client_id=None, source="WS"):
    """Executes a manual suspension control action, returning (payload, http_status)."""
    global active_preset_name, active_preset_run_id
    cid_short = client_id[:8] if client_id else "none"
    if action == 'stop':
        log.info("[UI] Button released / stop (source=%s, client=%s)", source, cid_short)
        with action_lock:
            stop_event.set()
            active_preset_name = None
            active_preset_run_id = None
            hardware.all_off()
            set_active_controller(None)
        return {"status": "ok", "action": "stop"}, 200

    valid_actions = {'all_up', 'all_down', 'left_up', 'right_up', 'left_down', 'right_down'}
    if action not in valid_actions:
        log.warning("[UI] Invalid control action '%s' (source=%s, client=%s)", action, source, cid_short)
        return {"status": "error", "message": f"Invalid action: {action}"}, 400

    log.info("[UI] Button pressed: %s (bypass_limits=%s, source=%s, client=%s)",
             action, bypass_limits, source, cid_short)

    with action_lock:
        if not is_client_connected(client_id):
            hardware.all_off()
            log.warning("[SAFETY] Control '%s' blocked: client disconnected (%s)", action, cid_short)
            return {"status": "error", "message": "Phone disconnected. Reconnecting..."}, 409

        if active_preset_name is not None:
            log.info("[SAFETY] Manual control '%s' overriding active preset '%s'", action, active_preset_name)
            stop_event.set()
            active_preset_name = None
            active_preset_run_id = None

        if not hardware.ignore_sensors and not bypass_limits:
            if action == 'all_up' and hardware.is_left_at_max() and hardware.is_right_at_max():
                hardware.all_off()
                log.warning("[SAFETY] Control '%s' blocked: both sides at max height", action)
                return {"status": "error", "message": "Both Sides at Max Height!"}, 400
            if action == 'left_up' and hardware.is_left_at_max():
                hardware.all_off()
                log.warning("[SAFETY] Control '%s' blocked: left side at max height", action)
                return {"status": "error", "message": "Left Side at Max Height!"}, 400
            if action == 'right_up' and hardware.is_right_at_max():
                hardware.all_off()
                log.warning("[SAFETY] Control '%s' blocked: right side at max height", action)
                return {"status": "error", "message": "Right Side at Max Height!"}, 400

        if not safety.can_activate():
            hardware.all_off()
            log.warning("[SAFETY] Control '%s' blocked: thermal limit reached (%.1fs / %.1fs)",
                        action, safety.get_recent_run_time(), config.MAX_RUN_TIME)
            return {"status": "error", "message": f"Thermal Limit Reached ({config.MAX_RUN_TIME:.0f}s/5m)! Please Wait."}, 429

        hardware.all_off()
        set_active_controller(client_id)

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

    return {"status": "ok", "action": action}, 200

@app.route('/download-cert')
def download_cert():
    return send_file(
        '/suspension/src/cert.pem',
        as_attachment=True,
        download_name='air-suspension-ca.crt',
        mimetype='application/x-x509-ca-cert'
    )

@sock.route('/ws')
def websocket_control(ws):
    """Maintains live client connection and stops all suspension actions on disconnect."""
    client_id = uuid.uuid4().hex
    client_ip = request.remote_addr or "unknown"
    user_agent = request.headers.get("User-Agent", "unknown")
    with clients_lock:
        connected_clients[client_id] = {"ws": ws, "ip": client_ip}
        total = len(connected_clients)
    log.info("[WS] Client connected: %s (ip=%s, active=%d, ua=%s)",
             client_id[:8], client_ip, total, user_agent)

    disconnect_reason = "closed"
    try:
        ws.send(json.dumps({"type": "connected", "client_id": client_id}))

        while True:
            raw = ws.receive(timeout=config.WS_HEARTBEAT_TIMEOUT_SEC)
            if raw is None:
                disconnect_reason = "heartbeat timeout"
                log.warning("[WS] Heartbeat timeout: %s (ip=%s, no message for %.1fs)",
                            client_id[:8], client_ip, config.WS_HEARTBEAT_TIMEOUT_SEC)
                break

            try:
                msg = json.loads(raw)
            except (ValueError, TypeError):
                log.warning("[WS] Invalid JSON from %s: %r", client_id[:8], raw)
                continue

            msg_type = msg.get("type")
            if msg_type == "ping":
                ws.send(json.dumps({"type": "pong"}))
            elif msg_type == "control":
                action = msg.get("action")
                bypass_limits = bool(msg.get("bypass_limits", False))
                payload, status_code = execute_control(
                    action, bypass_limits=bypass_limits, client_id=client_id, source="WS"
                )
                ws.send(json.dumps({
                    "type": "control_ack",
                    "ok": status_code == 200,
                    **payload
                }))
            elif msg_type == "estop":
                log.warning("[UI] Emergency Stop button pressed via WebSocket (client=%s, ip=%s)",
                            client_id[:8], client_ip)
                stop_all_actions(f"Emergency Stop via WebSocket {client_id[:8]}")
                ws.send(json.dumps({
                    "type": "estop_ack",
                    "status": "ok",
                    "message": "Emergency Stop Activated - All Relays OFF"
                }))
            elif msg_type == "disconnect":
                disconnect_reason = "client requested disconnect"
                log.info("[WS] Client requested clean disconnect: %s (ip=%s)", client_id[:8], client_ip)
                break
    except ConnectionClosed as e:
        disconnect_reason = f"connection closed (code={getattr(e, 'reason', 'unknown')})"
        log.info("[WS] Client disconnected: %s (ip=%s, %s)", client_id[:8], client_ip, disconnect_reason)
    except Exception as e:
        disconnect_reason = f"error: {e}"
        log.error("[WS] WebSocket error (%s, ip=%s): %s", client_id[:8], client_ip, e)
    finally:
        should_stop = False
        with clients_lock:
            entry = connected_clients.get(client_id)
            if entry and entry.get("ws") is ws:
                del connected_clients[client_id]
            remaining = len(connected_clients)
            if active_controller_id == client_id or remaining == 0:
                should_stop = True

        if should_stop:
            stop_all_actions(f"WebSocket {client_id[:8]} ({client_ip}) {disconnect_reason}; remaining={remaining}")
        else:
            log.info("[WS] Idle client removed: %s (ip=%s, active=%d)", client_id[:8], client_ip, remaining)


@app.route('/')
def index():
    log.info("[UI] Main control page opened (ip=%s)", request.remote_addr or "unknown")
    return render_template('index.html', max_run_time=config.MAX_RUN_TIME)


@app.route('/calibrate')
def calibrate_page():
    log.info("[UI] Calibration page opened (ip=%s)", request.remote_addr or "unknown")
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
    if not hardware.has_valid_sensor_readings():
        log.warning("[CALIBRATION] Low calibration rejected: sensor readings unavailable")
        return jsonify({"status": "error", "message": "Cannot calibrate: valid sensor readings unavailable."}), 400

    v_left, v_right = hardware.read_height_sensors()
    with hardware.relay_lock:
        config.MIN_HEIGHT_VOLTAGE_L = v_left
        config.MIN_HEIGHT_VOLTAGE_R = v_right
        config.update_mid_targets()
        config.save_calibration()
    log.info("[UI] Calibrate Low Position saved by %s (L=%.2fV, R=%.2fV)",
             request.remote_addr or "unknown", v_left, v_right)
    return jsonify({
        "status": "ok",
        "message": f"Low Position Saved (L: {v_left:.2f}V, R: {v_right:.2f}V)"
    })


@app.route('/api/calibrate/high', methods=['POST'])
def calibrate_high():
    """Saves current sensor voltages as the 100% maximum height thresholds."""
    hardware.all_off()
    if not hardware.has_valid_sensor_readings():
        log.warning("[CALIBRATION] High calibration rejected: sensor readings unavailable")
        return jsonify({"status": "error", "message": "Cannot calibrate: valid sensor readings unavailable."}), 400

    v_left, v_right = hardware.read_height_sensors()
    if (
        v_left < config.MIN_HEIGHT_VOLTAGE_L + config.MIN_CALIBRATION_SPAN_VOLTS
        or v_right < config.MIN_HEIGHT_VOLTAGE_R + config.MIN_CALIBRATION_SPAN_VOLTS
    ):
        msg = (
            f"High voltages must be at least {config.MIN_CALIBRATION_SPAN_VOLTS:.2f}V above Low "
            f"(L: {v_left:.2f}V vs {config.MIN_HEIGHT_VOLTAGE_L:.2f}V, "
            f"R: {v_right:.2f}V vs {config.MIN_HEIGHT_VOLTAGE_R:.2f}V)."
        )
        log.warning("[CALIBRATION] High calibration rejected: %s", msg)
        return jsonify({"status": "error", "message": msg}), 400

    with hardware.relay_lock:
        config.MAX_HEIGHT_VOLTAGE_L = v_left
        config.MAX_HEIGHT_VOLTAGE_R = v_right
        config.update_mid_targets()
        config.save_calibration()
    log.info("[UI] Calibrate High Position saved by %s (L=%.2fV, R=%.2fV)",
             request.remote_addr or "unknown", v_left, v_right)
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
    log.warning("[UI] Ignore Sensor Height set to %s (ip=%s)",
                hardware.ignore_sensors, request.remote_addr or "unknown")
    return jsonify({"status": "ok", "ignore_sensors": hardware.ignore_sensors})


@app.route('/api/estop', methods=['POST'])
def estop():
    """Immediately kills all relays and aborts any running preset."""
    log.warning("[UI] Emergency Stop requested via HTTP (ip=%s)", request.remote_addr or "unknown")
    stop_all_actions(f"Emergency Stop via HTTP ({request.remote_addr or 'unknown'})")
    return jsonify({"status": "ok", "message": "Emergency Stop Activated - All Relays OFF"})


@app.route('/api/control', methods=['POST'])
def control():
    data = request.get_json() or {}
    action = data.get('action')
    bypass_limits = bool(data.get('bypass_limits', False))
    client_id = request.headers.get('X-WS-Client-Id') or data.get('client_id')
    payload, status_code = execute_control(action, bypass_limits=bypass_limits, client_id=client_id, source="HTTP")
    return jsonify(payload), status_code


@app.route('/api/auto-balance', methods=['POST'])
def auto_balance():
    """Dumps the higher side in pulses until Left and Right percentages match."""
    client_id = request.headers.get('X-WS-Client-Id')
    error_resp, status_code, preset_run_id = begin_preset(client_id, "auto_balance", request.remote_addr or "unknown")
    if error_resp is not None:
        return error_resp, status_code

    try:
        for _ in range(10):
            if stop_event.is_set():
                log.warning("[PRESET] auto_balance aborted")
                return jsonify({"status": "aborted", "message": "L/R Balance Aborted"})

            v_left, v_right = hardware.read_height_sensors()
            pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
            diff = pct_l - pct_r

            if abs(diff) <= config.BALANCE_TOLERANCE_PCT:
                msg = f"Sides Balanced ({pct_l:.0f}% / {pct_r:.0f}%)"
                log.info("[PRESET] auto_balance completed: %s", msg)
                return jsonify({"status": "ok", "message": msg})

            if diff > config.BALANCE_TOLERANCE_PCT:
                if run_pulse(left=True, main=True):
                    log.warning("[PRESET] auto_balance aborted mid-pulse")
                    return jsonify({"status": "aborted", "message": "L/R Balance Aborted"})
            elif diff < -config.BALANCE_TOLERANCE_PCT:
                if run_pulse(right=True, main=True):
                    log.warning("[PRESET] auto_balance aborted mid-pulse")
                    return jsonify({"status": "aborted", "message": "L/R Balance Aborted"})

        v_left, v_right = hardware.read_height_sensors()
        pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
        msg = f"L/R Balance Complete ({pct_l:.0f}% / {pct_r:.0f}%)"
        log.info("[PRESET] auto_balance completed: %s", msg)
        return jsonify({"status": "ok", "message": msg})
    finally:
        finish_preset(client_id, preset_run_id)


@app.route('/api/preset-top', methods=['POST'])
def preset_top():
    """Inflates in pulses until both sensors reach their maximum voltage thresholds (100%)."""
    client_id = request.headers.get('X-WS-Client-Id')
    error_resp, status_code, preset_run_id = begin_preset(client_id, "preset_top", request.remote_addr or "unknown")
    if error_resp is not None:
        return error_resp, status_code

    try:
        for _ in range(20):
            if stop_event.is_set():
                log.warning("[PRESET] preset_top aborted")
                return jsonify({"status": "aborted", "message": "Max Lift Aborted"})

            left_at_top = hardware.is_left_at_max()
            right_at_top = hardware.is_right_at_max()

            if left_at_top and right_at_top:
                v_left, v_right = hardware.read_height_sensors()
                pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
                msg = f"Max Height Reached! ({pct_l:.0f}%, {pct_r:.0f}%)"
                log.info("[PRESET] preset_top completed: %s", msg)
                return jsonify({"status": "ok", "message": msg})

            if run_pulse(comp=True, left=not left_at_top, right=not right_at_top):
                log.warning("[PRESET] preset_top aborted mid-pulse")
                return jsonify({"status": "aborted", "message": "Max Lift Aborted"})

        v_left, v_right = hardware.read_height_sensors()
        pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
        msg = f"Max Height Complete ({pct_l:.0f}%, {pct_r:.0f}%)"
        log.info("[PRESET] preset_top completed: %s", msg)
        return jsonify({"status": "ok", "message": msg})
    finally:
        finish_preset(client_id, preset_run_id)


@app.route('/api/preset-middle', methods=['POST'])
def preset_middle():
    """Adjusts both sides step-by-step to reach TARGET_MID_VOLTAGE (~50%)."""
    client_id = request.headers.get('X-WS-Client-Id')
    error_resp, status_code, preset_run_id = begin_preset(client_id, "preset_middle", request.remote_addr or "unknown")
    if error_resp is not None:
        return error_resp, status_code

    try:
        for _ in range(15):
            if stop_event.is_set():
                log.warning("[PRESET] preset_middle aborted")
                return jsonify({"status": "aborted", "message": "Level Out Aborted"})

            v_left, v_right = hardware.read_height_sensors()
            left_ok = abs(v_left - config.TARGET_MID_VOLTAGE_L) <= config.TOLERANCE_VOLTS
            right_ok = abs(v_right - config.TARGET_MID_VOLTAGE_R) <= config.TOLERANCE_VOLTS

            if left_ok and right_ok:
                pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
                msg = f"Full Balance Reached! ({pct_l:.0f}%, {pct_r:.0f}%)"
                log.info("[PRESET] preset_middle completed: %s", msg)
                return jsonify({"status": "ok", "message": msg})

            if not left_ok:
                if v_left < (config.TARGET_MID_VOLTAGE_L - config.TOLERANCE_VOLTS) and not hardware.is_left_at_max():
                    if run_pulse(comp=True, left=True):
                        log.warning("[PRESET] preset_middle aborted mid-pulse")
                        return jsonify({"status": "aborted", "message": "Level Out Aborted"})
                elif v_left > (config.TARGET_MID_VOLTAGE_L + config.TOLERANCE_VOLTS):
                    if run_pulse(left=True, main=True):
                        log.warning("[PRESET] preset_middle aborted mid-pulse")
                        return jsonify({"status": "aborted", "message": "Level Out Aborted"})

            if not right_ok:
                if v_right < (config.TARGET_MID_VOLTAGE_R - config.TOLERANCE_VOLTS) and not hardware.is_right_at_max():
                    if run_pulse(comp=True, right=True):
                        log.warning("[PRESET] preset_middle aborted mid-pulse")
                        return jsonify({"status": "aborted", "message": "Level Out Aborted"})
                elif v_right > (config.TARGET_MID_VOLTAGE_R + config.TOLERANCE_VOLTS):
                    if run_pulse(right=True, main=True):
                        log.warning("[PRESET] preset_middle aborted mid-pulse")
                        return jsonify({"status": "aborted", "message": "Level Out Aborted"})

        v_left, v_right = hardware.read_height_sensors()
        pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
        msg = f"Target Adjustment Complete ({pct_l:.0f}%, {pct_r:.0f}%)"
        log.info("[PRESET] preset_middle completed: %s", msg)
        return jsonify({"status": "ok", "message": msg})
    finally:
        finish_preset(client_id, preset_run_id)


@app.route('/api/preset-bottom', methods=['POST'])
def preset_bottom():
    """Dumps air in pulses until both sensors reach their minimum voltage thresholds (0%)."""
    client_id = request.headers.get('X-WS-Client-Id')
    error_resp, status_code, preset_run_id = begin_preset(client_id, "preset_bottom", request.remote_addr or "unknown")
    if error_resp is not None:
        return error_resp, status_code

    try:
        for _ in range(20):
            if stop_event.is_set():
                log.warning("[PRESET] preset_bottom aborted")
                return jsonify({"status": "aborted", "message": "Full Dump Aborted"})

            v_left, v_right = hardware.read_height_sensors()
            left_at_bottom = v_left <= (config.MIN_HEIGHT_VOLTAGE_L + config.TOLERANCE_VOLTS)
            right_at_bottom = v_right <= (config.MIN_HEIGHT_VOLTAGE_R + config.TOLERANCE_VOLTS)

            if left_at_bottom and right_at_bottom:
                pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
                msg = f"Full Dump Reached! ({pct_l:.0f}%, {pct_r:.0f}%)"
                log.info("[PRESET] preset_bottom completed: %s", msg)
                return jsonify({"status": "ok", "message": msg})

            if run_pulse(left=not left_at_bottom, right=not right_at_bottom, main=True):
                log.warning("[PRESET] preset_bottom aborted mid-pulse")
                return jsonify({"status": "aborted", "message": "Full Dump Aborted"})

        v_left, v_right = hardware.read_height_sensors()
        pct_l, pct_r = hardware.volts_to_percent(v_left, v_right)
        msg = f"Full Dump Complete ({pct_l:.0f}%, {pct_r:.0f}%)"
        log.info("[PRESET] preset_bottom completed: %s", msg)
        return jsonify({"status": "ok", "message": msg})
    finally:
        finish_preset(client_id, preset_run_id)

@app.route('/sw.js')
def service_worker():
    return app.send_static_file('sw.js'), 200, {'Content-Type': 'application/javascript'}

class RedirectToHTTPS(BaseHTTPRequestHandler):
    def do_GET(self):
        host = self.headers.get('Host', '').split(':')[0]
        target = f"https://{host}{self.path}"
        self.send_response(301)
        self.send_header('Location', target)
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def log_message(self, format, *args):
        # Suppress console spam from redirect requests
        return

def start_http_redirect():
    server = HTTPServer(('0.0.0.0', 80), RedirectToHTTPS)
    server.serve_forever()

if __name__ == '__main__':
    threading.Thread(target=start_http_redirect, daemon=True).start()
    log.info("[APP] Starting Air Suspension Control server on 0.0.0.0:443")
    app.run(host='0.0.0.0', port=443, debug=False, threaded=True, ssl_context=('/suspension/src/cert.pem', '/suspension/src/key.pem'))