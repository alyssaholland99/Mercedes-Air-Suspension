import json
import os
from logger import get_logger

log = get_logger("config")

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

# Control & Preset Tolerances
TOLERANCE_VOLTS = 0.08       # Allowed voltage variance (+/- 0.08V)
BALANCE_TOLERANCE_PCT = 3.0  # Allowed L/R percentage difference for auto-balance
PULSE_DURATION_SEC = 4.0     # Duration of each step in automated presets (< MAX_CONTINUOUS_INFLATE_SEC)
WATCHDOG_INTERVAL_SEC = 0.1  # How often the over-inflation watchdog checks sensors
MAX_CONTINUOUS_INFLATE_SEC = 5.2  # Max seconds a side valve + compressor may run continuously (>5s safety cutoff)
MIN_CALIBRATION_SPAN_VOLTS = 0.20 # Minimum valid voltage span between low and high calibration points

# Sensor Filtering & Averaging
SENSOR_SAMPLE_INTERVAL_SEC = 0.1  # Background ADC sampling interval (seconds)
SENSOR_AVG_WINDOW_SEC = 1.0       # Rolling window for voltage averaging (seconds)
SENSOR_ANOMALY_THRESHOLD_V = 0.15 # Min deviation from median (V) to reject as anomaly
SENSOR_LOSS_RESTART_SEC = 30.0    # Restart service if sensors lose readings for 30s (unless bypassed)

# Thermal Duty Cycle Safety Tracker
MAX_RUN_TIME = 150.0         # Max allowed active seconds within the rolling window
WINDOW_SIZE = 300.0          # Rolling window duration in seconds (5 minutes)

# WebSocket Connection & Disconnect Safety
WS_PING_INTERVAL_SEC = 0.5       # Protocol ping interval for dead-connection detection
WS_HEARTBEAT_TIMEOUT_SEC = 2.0   # Max seconds without client message/heartbeat before safety stop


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
            log.info(
                "[CALIBRATION] Loaded thresholds (L: %.2fV-%.2fV, R: %.2fV-%.2fV)",
                MIN_HEIGHT_VOLTAGE_L, MAX_HEIGHT_VOLTAGE_L,
                MIN_HEIGHT_VOLTAGE_R, MAX_HEIGHT_VOLTAGE_R,
            )
        except Exception as e:
            log.warning("[CALIBRATION] Failed to load calibration.json: %s", e)


def save_calibration():
    tmp_file = f"{CALIBRATION_FILE}.tmp"
    try:
        with open(tmp_file, "w") as f:
            json.dump({
                "min_l": MIN_HEIGHT_VOLTAGE_L,
                "min_r": MIN_HEIGHT_VOLTAGE_R,
                "max_l": MAX_HEIGHT_VOLTAGE_L,
                "max_r": MAX_HEIGHT_VOLTAGE_R,
            }, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_file, CALIBRATION_FILE)
        log.info(
            "[CALIBRATION] Saved thresholds (L: %.2fV-%.2fV, R: %.2fV-%.2fV)",
            MIN_HEIGHT_VOLTAGE_L, MAX_HEIGHT_VOLTAGE_L,
            MIN_HEIGHT_VOLTAGE_R, MAX_HEIGHT_VOLTAGE_R,
        )
    except Exception as e:
        log.warning("[CALIBRATION] Failed to save calibration.json: %s", e)


load_calibration()