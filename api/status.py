from http.server import BaseHTTPRequestHandler
import os
import sys

from psycopg2.extras import RealDictCursor

_API_DIR = os.path.dirname(os.path.abspath(__file__))
if _API_DIR not in sys.path:
    sys.path.insert(0, _API_DIR)

from _shared import (
    ensure_schema,
    get_connection,
    get_offline_after_s,
    row_to_status_dict,
    send_cors_preflight,
    send_json,
)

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


class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        send_cors_preflight(self)

    def do_GET(self):
        offline_after_s = get_offline_after_s()
        conn = None
        try:
            conn = get_connection()
            ensure_schema(conn)
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(LATEST_SQL)
                row = cur.fetchone()

            if row is None:
                send_json(
                    self,
                    200,
                    {
                        "has_data": False,
                        "device_online": False,
                        "stale": True,
                        "age_s": None,
                        "offline_after_s": offline_after_s,
                        "timestamp": None,
                        "message": "No telemetry received from device yet",
                    },
                )
                return

            send_json(self, 200, row_to_status_dict(row, offline_after_s))
        except Exception:
            send_json(self, 500, {"ok": False, "error": "failed to read status"})
        finally:
            if conn is not None:
                conn.close()
