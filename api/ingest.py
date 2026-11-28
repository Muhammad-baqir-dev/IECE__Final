from http.server import BaseHTTPRequestHandler
import json
import os
import sys

_API_DIR = os.path.dirname(os.path.abspath(__file__))
if _API_DIR not in sys.path:
    sys.path.insert(0, _API_DIR)

from _shared import (
    MAX_BODY_BYTES,
    _parse_ts,
    clean_payload,
    ensure_schema,
    get_connection,
    send_cors_preflight,
    send_json,
    verify_api_key,
)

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


class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        send_cors_preflight(self)

    def do_POST(self):
        provided_key = self.headers.get("X-API-Key", "")
        ok, status_code, err_msg = verify_api_key(provided_key)
        if not ok:
            send_json(self, status_code, {"ok": False, "error": err_msg})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            send_json(self, 400, {"ok": False, "error": "invalid Content-Length"})
            return

        if content_length <= 0:
            send_json(self, 400, {"ok": False, "error": "empty request body"})
            return
        if content_length > MAX_BODY_BYTES:
            send_json(self, 413, {"ok": False, "error": "payload too large"})
            return

        raw_body = self.rfile.read(content_length)
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            send_json(self, 400, {"ok": False, "error": "invalid JSON"})
            return

        data, err = clean_payload(payload)
        if err:
            send_json(self, 400, {"ok": False, "error": err})
            return

        conn = None
        try:
            conn = get_connection()
            ensure_schema(conn)
            with conn.cursor() as cur:
                cur.execute(INSERT_SQL, data)
                row_id, recorded_at = cur.fetchone()
            conn.commit()
            send_json(
                self,
                200,
                {
                    "ok": True,
                    "id": row_id,
                    "timestamp": _parse_ts(recorded_at).isoformat(),
                },
            )
        except Exception:
            if conn is not None:
                conn.rollback()
            send_json(self, 500, {"ok": False, "error": "database write failed"})
        finally:
            if conn is not None:
                conn.close()
