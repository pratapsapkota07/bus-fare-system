"""
Migration for the current RFID fare system (ESP32 + auto-credit recharge + Layer 1 routes/fares).
Safe to run multiple times on an existing fare_system.db.
Run once:  python migrate_db.py

NOTE: app.py also self-migrates on startup via init_db(), so running this is optional.
It exists for clarity / running migrations separately from the server.
"""
import sqlite3

conn = sqlite3.connect("fare_system.db")
cur = conn.cursor()

# ---- base tables (created if a fresh DB) ----
cur.execute("""CREATE TABLE IF NOT EXISTS users (
    uid       TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    pin       TEXT DEFAULT '0000',
    balance   INTEGER DEFAULT 0,
    status    TEXT DEFAULT 'active',
    card_type TEXT DEFAULT 'passenger'
)""")

cur.execute("""CREATE TABLE IF NOT EXISTS drivers (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    pin  TEXT DEFAULT '0000'
)""")

cur.execute("""CREATE TABLE IF NOT EXISTS trips (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    driver_id  INTEGER,
    bus_no     TEXT,
    start_time TEXT,
    end_time   TEXT
)""")

cur.execute("""CREATE TABLE IF NOT EXISTS transactions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    uid           TEXT,
    trip_id       INTEGER,
    amount        INTEGER,
    balance_after INTEGER,
    status        TEXT,
    timestamp     TEXT,
    bus_no        TEXT
)""")

cur.execute("""CREATE TABLE IF NOT EXISTS fares (
    route  TEXT PRIMARY KEY,
    amount INTEGER
)""")

# ---- auto-credit recharge (replaces old recharge_requests approve/reject model) ----
cur.execute("""CREATE TABLE IF NOT EXISTS recharges (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    uid          TEXT,
    txn_ref      TEXT UNIQUE,
    amount       INTEGER,
    status       TEXT DEFAULT 'initiated',   -- initiated / success / failed
    initiated_at TEXT,
    verified_at  TEXT
)""")

# ---- buses ----
cur.execute("""CREATE TABLE IF NOT EXISTS buses (
    bus_no        TEXT PRIMARY KEY,
    route         TEXT,
    bus_admin_pin TEXT DEFAULT '0000'
)""")

# ---- Layer 1: variable fare (routes / stops / fare engine settings) ----
cur.execute("""CREATE TABLE IF NOT EXISTS routes (
    route_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL,
    bus_no   TEXT
)""")

cur.execute("""CREATE TABLE IF NOT EXISTS stops (
    stop_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    route_id     INTEGER NOT NULL,
    seq          INTEGER NOT NULL,
    name         TEXT NOT NULL,
    dist_to_next REAL DEFAULT 0,
    FOREIGN KEY (route_id) REFERENCES routes(route_id)
)""")

cur.execute("""CREATE TABLE IF NOT EXISTS fare_settings (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    fuel_price     REAL DEFAULT 180,
    efficiency     REAL DEFAULT 4,
    margin         REAL DEFAULT 3,
    avg_passengers REAL DEFAULT 30,
    base_fare      REAL DEFAULT 15,
    min_segment    REAL DEFAULT 5
)""")
cur.execute("""INSERT OR IGNORE INTO fare_settings
    (id, fuel_price, efficiency, margin, avg_passengers, base_fare, min_segment)
    VALUES (1, 180, 4, 3, 30, 15, 5)""")

# ---- additive column migrations for EXISTING databases ----
tcols = [r[1] for r in cur.execute("PRAGMA table_info(transactions)")]
if "bus_no" not in tcols:
    cur.execute("ALTER TABLE transactions ADD COLUMN bus_no TEXT")

ucols = [r[1] for r in cur.execute("PRAGMA table_info(users)")]
if "card_type" not in ucols:
    cur.execute("ALTER TABLE users ADD COLUMN card_type TEXT DEFAULT 'passenger'")

# ---- seed defaults ----
cur.execute("INSERT OR IGNORE INTO fares (route, amount) VALUES ('default', 25)")
cur.execute("INSERT OR IGNORE INTO buses (bus_no, route, bus_admin_pin) VALUES (?,?,?)",
            ("NP-2847", "Kathmandu-Bhaktapur", "1111"))

conn.commit()
conn.close()
print("Migration done: users, drivers, trips, transactions(+bus_no), fares,")
print("  recharges, buses, routes, stops, fare_settings — all current tables ready.")