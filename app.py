"""
RFID Bus Fare System - Flask backend.

Run:
  1. python init_db.py     (once, creates fare_system.db)
  2. python app.py
  3. open http://localhost:5000
"""
import sqlite3, threading, os
from datetime import datetime
from flask import Flask, request, jsonify

DB  = "fare_system.db"
BUS = "NP-2847"                      # default bus code for taps without one
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
db_lock = threading.Lock()


# ==================== DB helpers ====================

def db():
    conn = sqlite3.connect(DB, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Create base tables + additive migrations if the DB is fresh.
    Mirrors schema.sql + migrate_db.py so a brand-new DB works out of the box."""
    conn = db(); cur = conn.cursor()
    if os.path.exists(os.path.join(BASE_DIR, "schema.sql")):
        with open(os.path.join(BASE_DIR, "schema.sql")) as f:
            cur.executescript(f.read())

    # --- migrations (safe to run repeatedly) ---
    cur.execute("""CREATE TABLE IF NOT EXISTS recharges (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        uid          TEXT,
        txn_ref      TEXT UNIQUE,
        amount       INTEGER,
        status       TEXT DEFAULT 'initiated',   -- initiated / success / failed
        initiated_at TEXT,
        verified_at  TEXT
    )""")
    cur.execute("""CREATE TABLE IF NOT EXISTS buses (
        bus_no        TEXT PRIMARY KEY,
        route         TEXT,
        bus_admin_pin TEXT DEFAULT '0000'
    )""")
    tcols = [r[1] for r in cur.execute("PRAGMA table_info(transactions)")]
    if "bus_no" not in tcols:
        cur.execute("ALTER TABLE transactions ADD COLUMN bus_no TEXT")
    ucols = [r[1] for r in cur.execute("PRAGMA table_info(users)")]
    if "card_type" not in ucols:
        cur.execute("ALTER TABLE users ADD COLUMN card_type TEXT DEFAULT 'passenger'")
    if "driver_id" not in ucols:
        cur.execute("ALTER TABLE users ADD COLUMN driver_id INTEGER")
    if "phone" not in ucols:
        cur.execute("ALTER TABLE users ADD COLUMN phone TEXT")
    if "email" not in ucols:
        cur.execute("ALTER TABLE users ADD COLUMN email TEXT")

    # ---- Layer 1: variable fare (routes / stops / fare settings) ----
    cur.execute("""CREATE TABLE IF NOT EXISTS routes (
        route_id   INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT NOT NULL,
        bus_no     TEXT
    )""")
    cur.execute("""CREATE TABLE IF NOT EXISTS stops (
        stop_id       INTEGER PRIMARY KEY AUTOINCREMENT,
        route_id      INTEGER NOT NULL,
        seq           INTEGER NOT NULL,       -- order along the route (0,1,2,..)
        name          TEXT NOT NULL,
        dist_to_next  REAL DEFAULT 0,         -- km from THIS stop to the NEXT (last = 0)
        FOREIGN KEY (route_id) REFERENCES routes(route_id)
    )""")
    # single-row settings table holding the fare-engine parameters
    cur.execute("""CREATE TABLE IF NOT EXISTS fare_settings (
        id             INTEGER PRIMARY KEY CHECK (id = 1),
        fuel_price     REAL DEFAULT 180,      -- Rs per litre
        efficiency     REAL DEFAULT 4,        -- km per litre (public bus)
        margin         REAL DEFAULT 3,        -- fuel-cost -> fare multiplier
        avg_passengers REAL DEFAULT 30,       -- riders sharing the trip cost
        base_fare      REAL DEFAULT 15,       -- boarding minimum (Rs)
        min_segment    REAL DEFAULT 5         -- floor per travelled segment (Rs)
    )""")
    cur.execute("""INSERT OR IGNORE INTO fare_settings
        (id, fuel_price, efficiency, margin, avg_passengers, base_fare, min_segment)
        VALUES (1, 180, 4, 3, 30, 15, 5)""")

    # ---- Layer 2: live bus state (which route + current stop per bus) ----
    cur.execute("""CREATE TABLE IF NOT EXISTS bus_state (
        bus_no       TEXT PRIMARY KEY,
        route_id     INTEGER,
        current_seq  INTEGER DEFAULT 0,
        updated_at   TEXT
    )""")

    # ---- Layer 3: tap-on/tap-off rides + cash settlement ----
    cur.execute("""CREATE TABLE IF NOT EXISTS active_rides (
        uid          TEXT PRIMARY KEY,          -- one open ride per card
        bus_no       TEXT,
        route_id     INTEGER,
        board_seq    INTEGER,
        board_stop   TEXT,
        boarded_at   TEXT
    )""")
    cur.execute("""CREATE TABLE IF NOT EXISTS rides (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        uid          TEXT,
        bus_no       TEXT,
        route_id     INTEGER,
        board_stop   TEXT,
        exit_stop    TEXT,
        boarded_at   TEXT,
        exited_at    TEXT,
        fare         INTEGER,          -- full computed fare
        paid_balance INTEGER,          -- amount taken from card balance
        shortfall    INTEGER,          -- amount still owed (cash)
        ride_code    TEXT,             -- set only if shortfall > 0
        settled      INTEGER DEFAULT 1,-- 1 = fully paid, 0 = awaiting cash
        settled_by   INTEGER,          -- driver_id who took the cash
        settled_at   TEXT
    )""")

    # seed a default fare + bus if empty
    cur.execute("INSERT OR IGNORE INTO fares (route, amount) VALUES ('default', 25)")
    cur.execute("INSERT OR IGNORE INTO buses (bus_no, route, bus_admin_pin) VALUES (?,?,?)",
                (BUS, "Kathmandu-Bhaktapur", "1111"))
    conn.commit(); conn.close()


# ==================== Layer 1: fare engine ====================

def rate_per_km(s):
    """Fuel-derived per-km, per-passenger rate.
       fuel_price / efficiency = Rs fuel per km for the bus.
       * margin  -> full cost (fuel is a fraction of real cost).
       / avg_passengers -> cost shared across riders."""
    try:
        r = (s["fuel_price"] / s["efficiency"]) * s["margin"] / s["avg_passengers"]
    except (ZeroDivisionError, TypeError):
        r = 0
    return round(r, 2)


def get_settings(conn=None):
    own = conn is None
    if own:
        conn = db()
    s = conn.execute("SELECT * FROM fare_settings WHERE id=1").fetchone()
    if own:
        conn.close()
    return s


def compute_fare(route_id, from_seq, to_seq, conn=None):
    """Fare for travelling from stop seq `from_seq` to `to_seq` on a route.
       = base_fare + sum(segment_distance * rate_per_km) over travelled segments,
       each segment floored at min_segment. Direction-agnostic (abs)."""
    own = conn is None
    if own:
        conn = db()
    s = get_settings(conn)
    rate = rate_per_km(s)
    lo, hi = sorted((int(from_seq), int(to_seq)))
    seg_rows = conn.execute(
        "SELECT seq, dist_to_next FROM stops WHERE route_id=? AND seq>=? AND seq<? ORDER BY seq",
        (route_id, lo, hi)).fetchall()
    total = float(s["base_fare"])
    breakdown = []
    for row in seg_rows:
        seg_fare = max(float(s["min_segment"]), round(row["dist_to_next"] * rate, 2))
        total += seg_fare
        breakdown.append({"seq": row["seq"], "dist": row["dist_to_next"], "fare": round(seg_fare, 2)})
    if own:
        conn.close()
    return {"total": round(total, 2), "rate_per_km": rate,
            "base_fare": float(s["base_fare"]), "segments": breakdown}


# ==================== Start ====================

if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=5000, debug=True)
