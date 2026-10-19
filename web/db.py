"""
db.py — SQLite persistence layer for the UAVPayloadTAQ Ground Control Station.

Three tables:
  sensor_readings     -> temperature/pressure/humidity/light/gas snapshots
  target_detections   -> valve / gauge / aruco detection events
  system_log          -> heartbeat + operational events (uptime proof for acceptance test)
"""

import os
import sqlite3
import json
import time
from contextlib import contextmanager
from pathlib import Path

# Stored under <repo>/logs/web/ (logs/ is gitignored) so the path is the same no matter
# which directory the payload is launched from.
DB_DIR = Path(os.environ.get("GCS_DB_DIR") or Path(__file__).resolve().parent.parent / "logs" / "web")
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = str(DB_DIR / "gcs_data.db")


def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def db_cursor():
    conn = get_conn()
    try:
        cur = conn.cursor()
        yield cur
        conn.commit()
    finally:
        conn.close()


def init_db():
    with db_cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS sensor_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                temperature REAL,
                pressure REAL,
                humidity REAL,
                light REAL,
                gas_json TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS target_detections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                target_type TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS system_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp REAL NOT NULL,
                level TEXT NOT NULL,
                message TEXT NOT NULL
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_sensor_ts ON sensor_readings(timestamp)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_detect_ts ON target_detections(timestamp)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_syslog_ts ON system_log(timestamp)")


def insert_sensor_reading(data: dict):
    ts = data.get("timestamp", time.time())
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO sensor_readings (timestamp, temperature, pressure, humidity, light, gas_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (ts, data.get("temperature"), data.get("pressure"), data.get("humidity"),
             data.get("light"), json.dumps(data.get("gas", {})))
        )
    return ts


def insert_detection(target_type: str, payload: dict):
    ts = payload.get("timestamp", time.time())
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO target_detections (timestamp, target_type, payload_json) VALUES (?, ?, ?)",
            (ts, target_type, json.dumps(payload))
        )
    return ts


def insert_system_log(message: str, level: str = "INFO"):
    ts = time.time()
    with db_cursor() as cur:
        cur.execute(
            "INSERT INTO system_log (timestamp, level, message) VALUES (?, ?, ?)",
            (ts, level, message)
        )
    return ts


def query_sensor_readings(start: float, end: float):
    with db_cursor() as cur:
        cur.execute(
            "SELECT * FROM sensor_readings WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp",
            (start, end)
        )
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r["gas"] = json.loads(r.pop("gas_json") or "{}")
    return rows


def query_detections(start: float, end: float, target_type: str = None):
    with db_cursor() as cur:
        if target_type:
            cur.execute(
                "SELECT * FROM target_detections WHERE timestamp BETWEEN ? AND ? "
                "AND target_type = ? ORDER BY timestamp",
                (start, end, target_type)
            )
        else:
            cur.execute(
                "SELECT * FROM target_detections WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp",
                (start, end)
            )
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r["payload"] = json.loads(r.pop("payload_json"))
    return rows


def query_system_log(start: float, end: float):
    with db_cursor() as cur:
        cur.execute(
            "SELECT * FROM system_log WHERE timestamp BETWEEN ? AND ? ORDER BY timestamp",
            (start, end)
        )
        return [dict(r) for r in cur.fetchall()]


def total_logged_seconds():
    """Rough uptime estimate: span between first and last system_log entry (for REQ-M-15)."""
    with db_cursor() as cur:
        cur.execute("SELECT MIN(timestamp) AS a, MAX(timestamp) AS b FROM system_log")
        row = cur.fetchone()
        if row and row["a"] is not None:
            return row["b"] - row["a"]
        return 0
