"""
HydroPulse Railway/WSGI Backend
===============================
Flask entrypoint serving the HydroPulse dashboard and PostgreSQL-backed API
for the Raspberry Pi Pico telemetry client.

Routes:
  GET  /             Dashboard UI (public/index.html)
  GET  /health       Database-backed health check (alias: /api/health)
  POST /api/ingest   Pico telemetry ingestion (requires X-API-Key header)
  GET  /api/status   Latest reading + device_online status
  GET  /api/history  Recent telemetry samples (?minutes=60&limit=120)
"""
import json
import os
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory
from psycopg2.extras import RealDictCursor
from werkzeug.exceptions import RequestEntityTooLarge

from api._shared import (
    HEALTH_SQL,
    HISTORY_SQL,
    INSERT_SQL,
    LATEST_SQL,
    MAX_BODY_BYTES,
    _parse_ts,
    build_health_payload,
    clamp_int,
    clean_payload,
    empty_status_payload,
    ensure_schema,
    format_history_samples,
    get_api_key,
    get_allowed_origin,
    get_connection,
    get_offline_after_s,
    row_to_status_dict,
    verify_api_key,
)

BASE_DIR = Path(__file__).resolve().parent
PUBLIC_DIR = BASE_DIR / "public"

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES


@app.after_request
def add_headers(resp):
    """Apply CORS and no-store cache headers on API and health responses."""
    resp.headers["Access-Control-Allow-Origin"] = get_allowed_origin()
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-API-Key"
    resp.headers["Access-Control-Max-Age"] = "86400"
    if request.path.startswith("/api/") or request.path == "/health":
        resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


@app.errorhandler(RequestEntityTooLarge)
def handle_payload_too_large(_err):
    return jsonify({"ok": False, "error": "payload too large"}), 413


@app.route("/", methods=["GET"])
def index():
    """Serve the HydroPulse web dashboard."""
    return send_from_directory(PUBLIC_DIR, "index.html")


@app.route("/health", methods=["GET", "OPTIONS"])
@app.route("/api/health", methods=["GET", "OPTIONS"])
def health():
    """Verify PostgreSQL connectivity and report service readiness."""
    if request.method == "OPTIONS":
        return "", 204

    conn = None
    try:
        conn = get_connection()
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(HEALTH_SQL)
            count, latest_ts = cur.fetchone()
        return jsonify(build_health_payload(count, latest_ts)), 200
    except Exception as exc:
        app.logger.warning("Health check failed: %s", exc)
        return (
            jsonify(
                {
                    "ok": False,
                    "service": "hydropulse-api",
                    "database": "unavailable",
                    "auth_configured": bool(get_api_key()),
                }
            ),
            500,
        )
    finally:
        if conn is not None:
            conn.close()


@app.route("/api/ingest", methods=["POST", "OPTIONS"])
def ingest():
    """Authenticate, validate, and store a telemetry reading from the Pico."""
    if request.method == "OPTIONS":
        return "", 204

    provided_key = request.headers.get("X-API-Key", "")
    ok, status_code, err_msg = verify_api_key(provided_key)
    if not ok:
        return jsonify({"ok": False, "error": err_msg}), status_code

    raw_body = request.get_data()
    if not raw_body:
        return jsonify({"ok": False, "error": "empty request body"}), 400
    if len(raw_body) > MAX_BODY_BYTES:
        return jsonify({"ok": False, "error": "payload too large"}), 413

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return jsonify({"ok": False, "error": "invalid JSON"}), 400

    data, err = clean_payload(payload)
    if err:
        return jsonify({"ok": False, "error": err}), 400

    conn = None
    try:
        conn = get_connection()
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(INSERT_SQL, data)
            row_id, recorded_at = cur.fetchone()
        conn.commit()
        return (
            jsonify(
                {
                    "ok": True,
                    "id": row_id,
                    "timestamp": _parse_ts(recorded_at).isoformat(),
                }
            ),
            200,
        )
    except Exception as exc:
        if conn is not None:
            conn.rollback()
        app.logger.exception("Database write failed during /api/ingest: %s", exc)
        return jsonify({"ok": False, "error": "database write failed"}), 500
    finally:
        if conn is not None:
            conn.close()


@app.route("/api/status", methods=["GET", "OPTIONS"])
def status():
    """Return the latest telemetry sample and online/stale status."""
    if request.method == "OPTIONS":
        return "", 204

    offline_after_s = get_offline_after_s()
    conn = None
    try:
        conn = get_connection()
        ensure_schema(conn)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(LATEST_SQL)
            row = cur.fetchone()

        if row is None:
            return jsonify(empty_status_payload(offline_after_s)), 200
        return jsonify(row_to_status_dict(row, offline_after_s)), 200
    except Exception as exc:
        app.logger.exception("Database read failed during /api/status: %s", exc)
        return jsonify({"ok": False, "error": "failed to read status"}), 500
    finally:
        if conn is not None:
            conn.close()


@app.route("/api/history", methods=["GET", "OPTIONS"])
def history():
    """Return recent telemetry samples in chronological order for charts."""
    if request.method == "OPTIONS":
        return "", 204

    minutes = clamp_int(request.args.get("minutes"), 60, 1, 1440)
    limit = clamp_int(request.args.get("limit"), 120, 1, 500)

    conn = None
    try:
        conn = get_connection()
        ensure_schema(conn)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(HISTORY_SQL, (minutes, limit))
            rows = cur.fetchall()

        samples = format_history_samples(rows)
        return (
            jsonify(
                {
                    "minutes": minutes,
                    "count": len(samples),
                    "samples": samples,
                }
            ),
            200,
        )
    except Exception as exc:
        app.logger.exception("Database read failed during /api/history: %s", exc)
        return jsonify({"ok": False, "error": "failed to read history"}), 500
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    if not get_api_key():
        app.logger.warning("API_KEY / INGEST_KEY is not set; /api/ingest will return 503.")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
