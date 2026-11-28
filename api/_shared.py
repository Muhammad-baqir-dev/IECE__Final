import hmac
import json
import math
import os
import threading
from datetime import datetime, timezone

import psycopg2

MAX_BODY_BYTES = 8192

# Complete field contract matching the Pico telemetry payload & dashboard schema:
#   name -> (allowed_types, min_val, max_val, nullable, default_if_none)
NUMBERS = {
    "level_pct": ((int, float), 0.0, 100.0, True, None),
    "distance_mm": ((int, float), 0.0, 10000.0, True, None),
    "water_depth_cm": ((int, float), 0.0, 1000.0, True, None),
    "motor_amps": ((int, float), 0.0, 200.0, True, None),
    "pipe_raw": ((int,), 0, 65535, True, None),
    "alarm_mode": ((int,), 0, 2, False, 0),
    "uptime_s": ((int,), 0, 10**9, False, 0),
    "dry_timer_s": ((int, float), 0.0, 3600.0, False, 0.0),
    "warn_pct": ((int, float), 0.0, 100.0, True, None),
    "stop_pct": ((int, float), 0.0, 100.0, True, None),
    "restart_pct": ((int, float), 0.0, 100.0, True, None),
}

# name -> default value when key is omitted or null
BOOLS = {
    "sensor_ok": True,
    "motor_on": False,
    "motor_running": None,
    "buzzer_on": None,
    "water_in_pipe": None,
    "fault": False,
    "fault_latched": False,
    "dry_alarm": False,
    "warn_alarm": False,
    "full_alarm": False,
    "tank_hold": False,
}

CHOICES = {
    "fault_code": (
        "NONE",
        "DRY_RUN",
        "NOT_RUNNING",
        "SENSOR_FAIL",
        "ACS_ZERO",
        "OVERCURRENT",
        "RUN_TIMEOUT",
        "CRASH",
    ),
    "motor_state": (
        "STOPPED",
        "RUNNING",
        "STOPPED_FULL",
        "STOPPED_SENSOR",
        "FAULT",
    ),
}

FREE_TEXT = {"fault_detail": 160}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS telemetry_readings (
    id BIGSERIAL PRIMARY KEY,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    level_pct DOUBLE PRECISION,
    distance_mm DOUBLE PRECISION,
    water_depth_cm DOUBLE PRECISION,
    motor_amps DOUBLE PRECISION,
    pipe_raw INTEGER,
    alarm_mode SMALLINT NOT NULL DEFAULT 0,
    uptime_s INTEGER NOT NULL DEFAULT 0,
    dry_timer_s DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    warn_pct DOUBLE PRECISION,
    stop_pct DOUBLE PRECISION,
    restart_pct DOUBLE PRECISION,
    sensor_ok BOOLEAN NOT NULL DEFAULT TRUE,
    motor_on BOOLEAN NOT NULL DEFAULT FALSE,
    motor_running BOOLEAN,
    buzzer_on BOOLEAN,
    water_in_pipe BOOLEAN,
    fault BOOLEAN NOT NULL DEFAULT FALSE,
    fault_latched BOOLEAN NOT NULL DEFAULT FALSE,
    dry_alarm BOOLEAN NOT NULL DEFAULT FALSE,
    warn_alarm BOOLEAN NOT NULL DEFAULT FALSE,
    full_alarm BOOLEAN NOT NULL DEFAULT FALSE,
    tank_hold BOOLEAN NOT NULL DEFAULT FALSE,
    fault_code VARCHAR(32) NOT NULL DEFAULT 'NONE',
    motor_state VARCHAR(32) NOT NULL DEFAULT 'STOPPED',
    fault_detail VARCHAR(160) NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_telemetry_recorded_at
    ON telemetry_readings (recorded_at DESC);
"""

# Ensures older deployments without newer columns (like fault_latched) migrate cleanly.
MIGRATE_COLUMNS_SQL = """
ALTER TABLE telemetry_readings ADD COLUMN IF NOT EXISTS warn_pct DOUBLE PRECISION;
ALTER TABLE telemetry_readings ADD COLUMN IF NOT EXISTS stop_pct DOUBLE PRECISION;
ALTER TABLE telemetry_readings ADD COLUMN IF NOT EXISTS restart_pct DOUBLE PRECISION;
ALTER TABLE telemetry_readings ADD COLUMN IF NOT EXISTS buzzer_on BOOLEAN;
ALTER TABLE telemetry_readings ADD COLUMN IF NOT EXISTS fault_latched BOOLEAN NOT NULL DEFAULT FALSE;
"""

INSERT_SQL = """
INSERT INTO telemetry_readings (
    level_pct,
    distance_mm,
    water_depth_cm,
    motor_amps,
    pipe_raw,
    alarm_mode,
    uptime_s,
    dry_timer_s,
    warn_pct,
    stop_pct,
    restart_pct,
    sensor_ok,
    motor_on,
    motor_running,
    buzzer_on,
    water_in_pipe,
    fault,
    fault_latched,
    dry_alarm,
    warn_alarm,
    full_alarm,
    tank_hold,
    fault_code,
    motor_state,
    fault_detail
) VALUES (
    %(level_pct)s,
    %(distance_mm)s,
    %(water_depth_cm)s,
    %(motor_amps)s,
    %(pipe_raw)s,
    %(alarm_mode)s,
    %(uptime_s)s,
    %(dry_timer_s)s,
    %(warn_pct)s,
    %(stop_pct)s,
    %(restart_pct)s,
    %(sensor_ok)s,
    %(motor_on)s,
    %(motor_running)s,
    %(buzzer_on)s,
    %(water_in_pipe)s,
    %(fault)s,
    %(fault_latched)s,
    %(dry_alarm)s,
    %(warn_alarm)s,
    %(full_alarm)s,
    %(tank_hold)s,
    %(fault_code)s,
    %(motor_state)s,
    %(fault_detail)s
)
RETURNING id, recorded_at;
"""

LATEST_SQL = """
SELECT
    id,
    recorded_at,
    level_pct,
    distance_mm,
    water_depth_cm,
    motor_amps,
    pipe_raw,
    alarm_mode,
    uptime_s,
    dry_timer_s,
    warn_pct,
    stop_pct,
    restart_pct,
    sensor_ok,
    motor_on,
    motor_running,
    buzzer_on,
    water_in_pipe,
    fault,
    fault_latched,
    dry_alarm,
    warn_alarm,
    full_alarm,
    tank_hold,
    fault_code,
    motor_state,
    fault_detail
FROM telemetry_readings
ORDER BY recorded_at DESC
LIMIT 1;
"""

HISTORY_SQL = """
SELECT
    recorded_at,
    level_pct,
    distance_mm,
    water_depth_cm,
    pipe_raw,
    water_in_pipe,
    sensor_ok,
    motor_on,
    motor_running,
    buzzer_on,
    motor_amps,
    fault,
    fault_latched,
    fault_code
FROM telemetry_readings
WHERE recorded_at >= NOW() - (%s * INTERVAL '1 minute')
ORDER BY recorded_at DESC
LIMIT %s;
"""

HEALTH_SQL = "SELECT COUNT(*), MAX(recorded_at) FROM telemetry_readings;"

_schema_lock = threading.Lock()
_schema_ready = False


def get_api_key() -> str:
    return (os.environ.get("API_KEY") or os.environ.get("INGEST_KEY") or "").strip()


def get_offline_after_s() -> float:
    raw = os.environ.get("OFFLINE_AFTER_S", "20")
    try:
        val = float(raw)
        return val if val > 0 else 20.0
    except ValueError:
        return 20.0


def get_allowed_origin() -> str:
    return os.environ.get("ALLOWED_ORIGIN", "*").strip() or "*"


def get_connection():
    dsn = (os.environ.get("DATABASE_URL") or "").strip()
    if not dsn:
        raise RuntimeError("DATABASE_URL environment variable is not configured")
    return psycopg2.connect(dsn, connect_timeout=8)


def ensure_schema(conn) -> None:
    """Create/migrate telemetry_readings once per worker, serialized across workers."""
    global _schema_ready
    if _schema_ready:
        return
    with _schema_lock:
        if _schema_ready:
            return
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(72839104);")
            cur.execute(SCHEMA_SQL)
            cur.execute(MIGRATE_COLUMNS_SQL)
        conn.commit()
        _schema_ready = True


def verify_api_key(provided_key: str) -> tuple[bool, int, str]:
    expected = get_api_key()
    if not expected:
        return False, 503, "server API_KEY is not configured"
    if not provided_key or not hmac.compare_digest(provided_key, expected):
        return False, 401, "unauthorized"
    return True, 200, ""


def clean_payload(payload):
    if not isinstance(payload, dict):
        return None, "body must be a JSON object"

    out = {}

    for key, (types, lo, hi, nullable, default_val) in NUMBERS.items():
        val = payload.get(key)
        if val is None:
            out[key] = None if nullable else default_val
            continue
        if isinstance(val, bool) or not isinstance(val, types):
            return None, f"bad type for {key}"
        if isinstance(val, float) and not math.isfinite(val):
            return None, f"non-finite value for {key}"
        if not (lo <= val <= hi):
            return None, f"{key} out of range"
        out[key] = float(val) if float in types else int(val)

    for key, default_val in BOOLS.items():
        if key not in payload or payload[key] is None:
            out[key] = default_val
            continue
        val = payload[key]
        if not isinstance(val, bool):
            return None, f"bad type for {key}"
        out[key] = val

    for key, allowed in CHOICES.items():
        val = payload.get(key)
        if val is None:
            out[key] = allowed[0]
            continue
        if not isinstance(val, str) or val not in allowed:
            return None, f"bad value for {key}"
        out[key] = val

    for key, maxlen in FREE_TEXT.items():
        val = payload.get(key)
        if val is None:
            out[key] = ""
            continue
        if not isinstance(val, str):
            return None, f"bad type for {key}"
        out[key] = val[:maxlen]

    return out, None


def send_json(handler, status: int, body: dict, cache_control: str = "no-store") -> None:
    raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(raw)))
    handler.send_header("Cache-Control", cache_control)
    handler.send_header("Access-Control-Allow-Origin", get_allowed_origin())
    handler.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type, X-API-Key")
    handler.end_headers()
    handler.wfile.write(raw)


def send_cors_preflight(handler) -> None:
    handler.send_response(204)
    handler.send_header("Access-Control-Allow-Origin", get_allowed_origin())
    handler.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type, X-API-Key")
    handler.send_header("Access-Control-Max-Age", "86400")
    handler.end_headers()


def _parse_ts(recorded_at) -> datetime:
    if isinstance(recorded_at, str):
        recorded_at = datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
    if recorded_at.tzinfo is None:
        recorded_at = recorded_at.replace(tzinfo=timezone.utc)
    return recorded_at


def row_to_status_dict(row: dict, offline_after_s: float) -> dict:
    recorded_at = _parse_ts(row["recorded_at"])
    now = datetime.now(timezone.utc)
    age_s = max(0.0, (now - recorded_at).total_seconds())
    online = age_s <= offline_after_s

    return {
        "has_data": True,
        "device_online": online,
        "stale": not online,
        "age_s": round(age_s, 1),
        "offline_after_s": offline_after_s,
        "timestamp": recorded_at.isoformat(),
        "level_pct": row["level_pct"],
        "distance_mm": row["distance_mm"],
        "water_depth_cm": row["water_depth_cm"],
        "motor_amps": row["motor_amps"],
        "pipe_raw": row["pipe_raw"],
        "alarm_mode": row["alarm_mode"],
        "uptime_s": row["uptime_s"],
        "dry_timer_s": row["dry_timer_s"],
        "warn_pct": row["warn_pct"],
        "stop_pct": row["stop_pct"],
        "restart_pct": row["restart_pct"],
        "sensor_ok": bool(row["sensor_ok"]),
        "motor_on": bool(row["motor_on"]),
        "motor_running": None if row["motor_running"] is None else bool(row["motor_running"]),
        "buzzer_on": None if row["buzzer_on"] is None else bool(row["buzzer_on"]),
        "water_in_pipe": None if row["water_in_pipe"] is None else bool(row["water_in_pipe"]),
        "fault": bool(row["fault"]),
        "fault_latched": bool(row["fault_latched"]),
        "dry_alarm": bool(row["dry_alarm"]),
        "warn_alarm": bool(row["warn_alarm"]),
        "full_alarm": bool(row["full_alarm"]),
        "tank_hold": bool(row["tank_hold"]),
        "fault_code": row["fault_code"],
        "motor_state": row["motor_state"],
        "fault_detail": row["fault_detail"],
    }


def empty_status_payload(offline_after_s: float) -> dict:
    """Return the canonical status response when no telemetry rows exist yet."""
    return {
        "has_data": False,
        "device_online": False,
        "stale": True,
        "age_s": None,
        "offline_after_s": offline_after_s,
        "timestamp": None,
        "message": "No telemetry received from device yet",
    }


def clamp_int(raw_value, default: int, min_val: int, max_val: int) -> int:
    """Parse an integer query parameter and clamp it within [min_val, max_val]."""
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        parsed = default
    return max(min_val, min(max_val, parsed))


def format_history_samples(rows: list) -> list[dict]:
    """Convert descending DB history rows into chronological chart samples."""
    ordered = list(reversed(rows))
    samples = []
    for r in ordered:
        ts = _parse_ts(r["recorded_at"])
        samples.append(
            {
                "t": round(ts.timestamp(), 3),
                "timestamp": ts.isoformat(),
                "level_pct": r["level_pct"],
                "distance_mm": r["distance_mm"],
                "water_depth_cm": r["water_depth_cm"],
                "pipe_raw": r["pipe_raw"],
                "water_in_pipe": None if r["water_in_pipe"] is None else bool(r["water_in_pipe"]),
                "sensor_ok": bool(r["sensor_ok"]),
                "motor_on": bool(r["motor_on"]),
                "motor_running": None if r["motor_running"] is None else bool(r["motor_running"]),
                "buzzer_on": None if r["buzzer_on"] is None else bool(r["buzzer_on"]),
                "motor_amps": r["motor_amps"],
                "fault": bool(r["fault"]),
                "fault_latched": bool(r["fault_latched"]),
                "fault_code": r["fault_code"],
            }
        )
    return samples


def build_health_payload(count: int, latest_ts) -> dict:
    """Return the canonical healthy /health response body."""
    return {
        "ok": True,
        "service": "hydropulse-api",
        "database": "connected",
        "auth_configured": bool(get_api_key()),
        "has_data": count > 0,
        "total_readings": count,
        "latest_timestamp": _parse_ts(latest_ts).isoformat() if latest_ts else None,
    }
