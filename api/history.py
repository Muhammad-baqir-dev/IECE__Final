from http.server import BaseHTTPRequestHandler
import os
import sys
from urllib.parse import parse_qs, urlparse

from psycopg2.extras import RealDictCursor

_API_DIR = os.path.dirname(os.path.abspath(__file__))
if _API_DIR not in sys.path:
    sys.path.insert(0, _API_DIR)

from _shared import (
    HISTORY_SQL,
    clamp_int,
    ensure_schema,
    format_history_samples,
    get_connection,
    send_cors_preflight,
    send_json,
)


class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        send_cors_preflight(self)

    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        minutes = clamp_int(query.get("minutes", ["60"])[0], 60, 1, 1440)
        limit = clamp_int(query.get("limit", ["120"])[0], 120, 1, 500)

        conn = None
        try:
            conn = get_connection()
            ensure_schema(conn)
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(HISTORY_SQL, (minutes, limit))
                rows = cur.fetchall()

            samples = format_history_samples(rows)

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
