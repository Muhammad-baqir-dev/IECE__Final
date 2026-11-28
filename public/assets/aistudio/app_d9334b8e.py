"""
HydroLab backend
================
Pico 2 W  --POST /api/ingest-->  this server  <--GET /api/status--  dashboard (browser)

Endpoints
  POST /api/ingest   Pico sends its readings (needs header  X-API-Key: <INGEST_KEY>)
  GET  /api/status   latest reading + device_online flag (used by the dashboard)
  GET  /api/history  recent samples for charts  (?minutes=5)
  GET  /health       simple uptime check
  GET  /             the dashboard (static/index.html)

Environment variables
  INGEST_KEY       secret the Pico must send (REQUIRED in production)
  ALLOWED_ORIGIN   CORS origin for a separately hosted website (default "*")
  OFFLINE_AFTER_S  seconds without data before the device counts as offline (default 15)

NOTE: data is kept in memory (latest + last 2 hours of history). It is lost when the
server restarts. Run with ONE worker (see Procfile / render.yaml).
"""
import os
import time
import threading
from collections import deque

from flask import Flask, jsonify, request, send_from_directory

INGEST_KEY = os.environ.get("INGEST_KEY", "change-me")
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "*")
OFFLINE_AFTER_S = float(os.environ.get("OFFLINE_AFTER_S", "15"))
HISTORY_SECONDS = 2 * 3600

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 4096  # a reading is ~300 bytes; refuse big bodies

lock = threading.Lock()
latest = None            # dict with the last accepted reading
latest_at = 0.0          # server time when it arrived
history = deque(maxlen=4000)

# Fields the Pico may send. Anything else is dropped.
#   numbers : name -> (allowed types, min, max, nullable)
NUMBERS = {
    "level_pct": ((int, float), 0, 100, True),
    "distance_mm": ((int, float), 0, 10000, True),
    "water_depth_cm": ((int, float), 0, 1000, True),
    "motor_amps": ((int, float), 0, 200, True),
    "pipe_raw": ((int,), 0, 65535, False),
    "alarm_mode": ((int,), 0, 2, False),
    "uptime_s": ((int,), 0, 10**9, False),
    "dry_timer_s": ((int, float), 0, 600, False),
    "warn_pct": ((int, float), 0, 100, True),
    "stop_pct": ((int, float), 0, 100, True),
    "restart_pct": ((int, float), 0, 100, True),
}
BOOLS = ["sensor_ok", "motor_on", "motor_running", "water_in_pipe", "fault", "fault_latched",
         "dry_alarm", "warn_alarm", "full_alarm", "tank_hold"]
CHOICES = {   # strings limited to known values
    "fault_code": ["NONE", "DRY_RUN", "NOT_RUNNING", "SENSOR_FAIL", "ACS_ZERO",
                   "OVERCURRENT", "RUN_TIMEOUT", "CRASH"],
    "motor_state": ["RUNNING", "STOPPED", "STOPPED_FULL", "STOPPED_SENSOR", "FAULT"],
}
FREE_TEXT = {"fault_detail": 160}   # name -> max length


def clean(payload):
    """Validate and whitelist the Pico's JSON. Returns (dict, error)."""
    if not isinstance(payload, dict):
        return None, "body must be a JSON object"
    out = {}
    for key, (types, lo, hi, nullable) in NUMBERS.items():
        val = payload.get(key)
        if val is None:
            out[key] = None if nullable else 0
            continue
        if isinstance(val, bool) or not isinstance(val, types):
            return None, "bad type for " + key
        if not (lo <= val <= hi):
            return None, key + " out of range"
        out[key] = val
    for key in BOOLS:
        val = payload.get(key, False)
        if val is None:
            val = False
        if not isinstance(val, bool):
            return None, "bad type for " + key
        out[key] = val
    for key, allowed in CHOICES.items():
        val = payload.get(key, allowed[0] if key == "fault_code" else "STOPPED")
        if val not in allowed:
            return None, "bad value for " + key
        out[key] = val
    for key, maxlen in FREE_TEXT.items():
        val = payload.get(key, "")
        if val is None:
            val = ""
        if not isinstance(val, str):
            return None, "bad type for " + key
        out[key] = val[:maxlen]
    return out, None


@app.after_request
def add_headers(resp):
    resp.headers["Access-Control-Allow-Origin"] = ALLOWED_ORIGIN
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-API-Key"
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/ingest", methods=["POST", "OPTIONS"])
def ingest():
    global latest, latest_at
    if request.method == "OPTIONS":
        return "", 204
    if request.headers.get("X-API-Key", "") != INGEST_KEY:
        return jsonify(error="unauthorized"), 401
    data, err = clean(request.get_json(silent=True))
    if err:
        return jsonify(error=err), 400
    now = time.time()
    with lock:
        latest, latest_at = data, now
        history.append({
            "t": round(now, 1), "level_pct": data["level_pct"],
            "motor_amps": data["motor_amps"], "motor_on": data["motor_on"],
            "fault": data["fault"], "fault_code": data["fault_code"],
            "dry_alarm": data["dry_alarm"], "full_alarm": data["full_alarm"],
        })
        while history and now - history[0]["t"] > HISTORY_SECONDS:
            history.popleft()
    return jsonify(ok=True)


@app.route("/api/status")
def status():
    with lock:
        snap = dict(latest) if latest else None
        age = time.time() - latest_at if latest else None
    if snap is None:
        return jsonify(device_online=False, age_s=None, message="no data received yet")
    snap["device_online"] = age <= OFFLINE_AFTER_S
    snap["age_s"] = round(age, 1)
    return jsonify(snap)


@app.route("/api/history")
def get_history():
    try:
        minutes = max(1, min(120, int(request.args.get("minutes", 5))))
    except ValueError:
        minutes = 5
    cutoff = time.time() - minutes * 60
    with lock:
        rows = [r for r in history if r["t"] >= cutoff]
    return jsonify(samples=rows)


@app.route("/health")
def health():
    return jsonify(ok=True, has_data=latest is not None)


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


if __name__ == "__main__":
    if INGEST_KEY == "change-me":
        print("WARNING: using the default INGEST_KEY. Set a secret before deploying.")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
