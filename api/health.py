from http.server import BaseHTTPRequestHandler
import os
import sys

_API_DIR = os.path.dirname(os.path.abspath(__file__))
if _API_DIR not in sys.path:
    sys.path.insert(0, _API_DIR)

from _shared import _parse_ts, ensure_schema, get_api_key, get_connection, send_cors_preflight, send_json


class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        send_cors_preflight(self)

    def do_GET(self):
        conn = None
        try:
            conn = get_connection()
            ensure_schema(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*), MAX(recorded_at) FROM telemetry_readings;")
                count, latest_ts = cur.fetchone()
            send_json(
                self,
                200,
                {
                    "ok": True,
                    "service": "hydropulse-api",
                    "database": "connected",
                    "auth_configured": bool(get_api_key()),
                    "has_data": count > 0,
                    "total_readings": count,
                    "latest_timestamp": _parse_ts(latest_ts).isoformat() if latest_ts else None,
                },
            )
        except Exception:
            send_json(
                self,
                500,
                {
                    "ok": False,
                    "service": "hydropulse-api",
                    "database": "unavailable",
                    "auth_configured": bool(get_api_key()),
                },
            )
        finally:
            if conn is not None:
                conn.close()
