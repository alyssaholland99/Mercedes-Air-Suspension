import json
import os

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
PULSE_DURATION_SEC = 5.0     # Duration of each step in automated presets
WATCHDOG_INTERVAL_SEC = 0.1  # How often the over-inflation watchdog checks sensors

# Thermal Duty Cycle Safety Tracker
MAX_RUN_TIME = 150.0         # Max allowed active seconds within the rolling window
WINDOW_SIZE = 300.0          # Rolling window duration in seconds (5 minutes)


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