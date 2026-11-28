from http.server import BaseHTTPRequestHandler
import os
import sys
from urllib.parse import parse_qs, urlparse

from psycopg2.extras import RealDictCursor

_API_DIR = os.path.dirname(os.path.abspath(__file__))
if _API_DIR not in sys.path:
    sys.path.insert(0, _API_DIR)

from _shared import _parse_ts, ensure_schema, get_connection, send_cors_preflight, send_json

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


class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        send_cors_preflight(self)

    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        try:
            minutes = int(query.get("minutes", ["60"])[0])
        except ValueError:
            minutes = 60
        minutes = max(1, min(1440, minutes))

        try:
            limit = int(query.get("limit", ["120"])[0])
        except ValueError:
            limit = 120
        limit = max(1, min(500, limit))

        conn = None
        try:
            conn = get_connection()
            ensure_schema(conn)
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(HISTORY_SQL, (minutes, limit))
                rows = cur.fetchall()

            rows.reverse()  # chronological order (oldest -> newest) for graphing
            samples = []
            for r in rows:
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

            send_json(
                self,
                200,
                {
                    "minutes": minutes,
                    "count": len(samples),
                    "samples": samples,
                },
            )
        except Exception:
            send_json(self, 500, {"ok": False, "error": "failed to read history"})
        finally:
            if conn is not None:
                conn.close()
