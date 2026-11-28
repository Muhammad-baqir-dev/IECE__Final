from http.server import BaseHTTPRequestHandler
import os
import sys

from psycopg2.extras import RealDictCursor

_API_DIR = os.path.dirname(os.path.abspath(__file__))
if _API_DIR not in sys.path:
    sys.path.insert(0, _API_DIR)

from _shared import (
    LATEST_SQL,
    empty_status_payload,
    ensure_schema,
    get_connection,
    get_offline_after_s,
    row_to_status_dict,
    send_cors_preflight,
    send_json,
)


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
                send_json(self, 200, empty_status_payload(offline_after_s))
                return

            send_json(self, 200, row_to_status_dict(row, offline_after_s))
        except Exception:
            send_json(self, 500, {"ok": False, "error": "failed to read status"})
        finally:
            if conn is not None:
                conn.close()
