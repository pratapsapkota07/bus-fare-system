"""
RFID Bus Fare System - Flask backend (ESP32 edition)

Changes from the serial version:
  * NO pyserial / COM port. The ESP32 talks to this server over WiFi via
    HTTP POST /ingest/tap  (JSON: {"uid": "...", "bus": "NP-2847"}).
  * Recharge is AUTO-CREDIT (mock payment gateway, no admin approval):
    initiate -> verify. ~15% mock decline. Balance credits instantly on success.
  * Adds passenger dashboard routes the front-end needs:
    /api/passenger/<uid>, /deactivate, /profile, /report.csv
  * Keeps users/drivers/trips/transactions/fares schema, master cards,
    operator/admin login, tap-to-enroll (now over HTTP).

Run:
  1. python migrate_db.py         (once, adds recharges/buses/columns)
  2. python app.py
  3. open http://<this-machine-ip>:5000   (ESP32 posts taps to the same IP)
"""
import sqlite3, threading, os, random, string, io, csv
from datetime import datetime
from flask import Flask, request, jsonify, send_from_directory, Response

DB  = "fare_system.db"
BUS = "NP-2847"                      # default bus code for taps without one
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
db_lock = threading.Lock()

# enrollment state (ESP32 posts a UID while in enroll mode)
enroll_mode = {"active": False, "uid": None}
# settlement mode: armed when operator looks up a ride code; next master tap settles it
settle_mode = {"active": False, "ride_code": None, "master_uid": None, "result": None}

MOCK_FAIL_RATE = 0.15               # ~15% of recharge verifications decline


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


# ==================== Core: process a tap (Layer 3: tap-on / tap-off) ====================

def _ride_code():
    return "RIDE-" + "".join(random.choices("ABCDEFGHJKLMNPQRSTUVWXYZ23456789", k=4))


def _norm_ride_code(code):
    """Accept a ride code with or without the 'RIDE-' prefix; return canonical 'RIDE-XXXX'."""
    c = (code or "").strip().upper().replace(" ", "")
    if c.startswith("RIDE-"):
        c = c[5:]
    elif c.startswith("RIDE"):
        c = c[4:]
    return "RIDE-" + c


def _current_bus_seq(conn, bus):
    st = conn.execute("SELECT route_id, current_seq FROM bus_state WHERE bus_no=?", (bus,)).fetchone()
    if not st or st["route_id"] is None:
        return None, None
    return st["route_id"], (st["current_seq"] or 0)


def _stop_name(conn, route_id, seq):
    r = conn.execute("SELECT name FROM stops WHERE route_id=? AND seq=?", (route_id, seq)).fetchone()
    return r["name"] if r else None


def process_tap(uid, bus=BUS):
    """Tap-on/tap-off state machine.
       1st tap = board (record boarding stop, no charge).
       2nd tap = exit (fare = board->current stop; deduct; shortfall -> ride code).
       Master card = cash settlement (only when a settlement is armed). Returns a dict for the LCD."""
    uid = uid.strip().upper()

    # --- quick pre-check for master card (handled outside the main lock to avoid deadlock) ---
    pre = db()
    urow = pre.execute("SELECT name, balance, status, card_type FROM users WHERE uid=?", (uid,)).fetchone()
    pre.close()
    if urow and (urow["card_type"] or "passenger") == "master":
        name, balance = urow["name"], urow["balance"]
        if urow["status"] == "blocked":
            return {"uid": uid, "name": name, "status": "BLOCKED", "balance": balance, "fare": 0}
        if settle_mode["active"] and settle_mode["ride_code"]:
            res = _settle_ride_by_master(settle_mode["ride_code"], uid)
            settle_mode["active"] = False
            settle_mode["master_uid"] = uid
            settle_mode["result"] = res
            if res.get("ok"):
                return {"uid": uid, "name": name, "status": "SETTLED",
                        "balance": balance, "fare": res.get("shortfall", 0),
                        "ride_code": settle_mode["ride_code"]}
            return {"uid": uid, "name": name, "status": "CASH", "balance": balance, "fare": 0}
        # not armed -> no-op, no junk transaction
        return {"uid": uid, "name": name, "status": "MASTER_IDLE", "balance": balance, "fare": 0}

    with db_lock:
        conn = db(); cur = conn.cursor()
        user = cur.execute("SELECT name, balance, status, card_type FROM users WHERE uid=?",
                           (uid,)).fetchone()

        # unknown / blocked handled first
        if user is None:
            conn.close()
            return {"uid": uid, "name": "-", "status": "UNKNOWN", "balance": 0, "fare": 0}
        name, balance, ustatus = user["name"], user["balance"], user["status"]
        ctype = user["card_type"] if "card_type" in user.keys() else "passenger"

        if ustatus == "blocked":
            cur.execute("""INSERT INTO transactions (uid,trip_id,amount,balance_after,status,timestamp,bus_no)
                           VALUES (?,?,?,?,?,?,?)""", (uid, None, 0, balance, "BLOCKED", now_iso(), bus))
            conn.commit(); conn.close()
            return {"uid": uid, "name": name, "status": "BLOCKED", "balance": balance, "fare": 0}

        route_id, cur_seq = _current_bus_seq(conn, bus)
        open_ride = cur.execute("SELECT * FROM active_rides WHERE uid=?", (uid,)).fetchone()

        # ---------- EXIT (second tap) ----------
        if open_ride:
            if route_id is None:
                route_id = open_ride["route_id"]; cur_seq = open_ride["board_seq"]
            exit_seq = cur_seq if cur_seq is not None else open_ride["board_seq"]
            exit_stop = _stop_name(conn, route_id, exit_seq) or "-"
            fare_info = compute_fare(open_ride["route_id"], open_ride["board_seq"], exit_seq, conn)
            fare = int(round(fare_info["total"]))

            paid = min(balance, fare)
            shortfall = fare - paid
            new_bal = balance - paid
            cur.execute("UPDATE users SET balance=? WHERE uid=?", (new_bal, uid))

            code = _ride_code() if shortfall > 0 else None
            settled = 0 if shortfall > 0 else 1
            cur.execute("""INSERT INTO rides
                (uid,bus_no,route_id,board_stop,exit_stop,boarded_at,exited_at,
                 fare,paid_balance,shortfall,ride_code,settled)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uid, bus, open_ride["route_id"], open_ride["board_stop"], exit_stop,
                 open_ride["boarded_at"], now_iso(), fare, paid, shortfall, code, settled))
            cur.execute("""INSERT INTO transactions (uid,trip_id,amount,balance_after,status,timestamp,bus_no)
                           VALUES (?,?,?,?,?,?,?)""",
                        (uid, None, paid, new_bal, "OK" if shortfall == 0 else "PARTIAL", now_iso(), bus))
            cur.execute("DELETE FROM active_rides WHERE uid=?", (uid,))
            conn.commit(); conn.close()

            if shortfall > 0:
                return {"uid": uid, "name": name, "status": "SHORTFALL",
                        "balance": new_bal, "fare": fare, "paid": paid,
                        "shortfall": shortfall, "ride_code": code,
                        "board_stop": open_ride["board_stop"], "exit_stop": exit_stop}
            return {"uid": uid, "name": name, "status": "EXIT", "balance": new_bal,
                    "fare": fare, "paid": paid, "shortfall": 0,
                    "board_stop": open_ride["board_stop"], "exit_stop": exit_stop}

        # ---------- BOARD (first tap) ----------
        if balance <= 0:
            cur.execute("""INSERT INTO transactions (uid,trip_id,amount,balance_after,status,timestamp,bus_no)
                           VALUES (?,?,?,?,?,?,?)""", (uid, None, 0, balance, "LOW", now_iso(), bus))
            conn.commit(); conn.close()
            return {"uid": uid, "name": name, "status": "DENIED", "balance": balance, "fare": 0}

        if route_id is None:
            # no route assigned to the bus -> can't track stops; deny board with a clear signal
            conn.close()
            return {"uid": uid, "name": name, "status": "NOROUTE", "balance": balance, "fare": 0}

        board_stop = _stop_name(conn, route_id, cur_seq) or "-"
        cur.execute("""INSERT INTO active_rides (uid,bus_no,route_id,board_seq,board_stop,boarded_at)
                       VALUES (?,?,?,?,?,?)""", (uid, bus, route_id, cur_seq, board_stop, now_iso()))
        conn.commit(); conn.close()
        return {"uid": uid, "name": name, "status": "BOARD", "balance": balance,
                "fare": 0, "board_stop": board_stop}


def get_fare(conn=None):
    own = conn is None
    if own:
        conn = db()
    row = conn.execute("SELECT amount FROM fares WHERE route='default'").fetchone()
    if own:
        conn.close()
    return row["amount"] if row else 25


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


# ==================== ESP32 endpoints (replaces serial) ====================

@app.route("/ingest/tap", methods=["POST"])
def ingest_tap():
    """ESP32 posts every card tap here over WiFi.
    Body: {"uid": "D097DF5F", "bus": "NP-2847"}  (bus optional)
    If enroll mode is active, the UID is captured instead of charged."""
    d = request.get_json(silent=True) or {}
    uid = (d.get("uid") or "").strip().upper()
    bus = (d.get("bus") or BUS).strip()
    if not uid:
        return jsonify({"error": "missing uid"}), 400

    if enroll_mode["active"]:
        enroll_mode["uid"] = uid
        enroll_mode["active"] = False
        print(f"Enroll captured: {uid}")
        return jsonify({"enroll": True, "uid": uid})

    return jsonify(process_tap(uid, bus))


@app.route("/api/enroll/start", methods=["POST"])
def enroll_start():
    enroll_mode["active"] = True
    enroll_mode["uid"] = None
    return jsonify({"ok": True})


@app.route("/api/enroll/poll")
def enroll_poll():
    if enroll_mode["uid"]:
        return jsonify({"captured": True, "uid": enroll_mode["uid"]})
    return jsonify({"captured": False})


@app.route("/api/enroll/cancel", methods=["POST"])
def enroll_cancel():
    enroll_mode["active"] = False
    enroll_mode["uid"] = None
    return jsonify({"ok": True})


# ==================== Auth ====================

@app.route("/api/login/passenger", methods=["POST"])
def login_passenger_api():
    d = request.json or {}
    ident = (d.get("login_id") or d.get("phone") or "").strip()
    pw = d.get("password", "")
    if not ident:
        return jsonify({"ok": False, "msg": "Enter your phone number or email"}), 400
    conn = db()
    # match by phone or email (case-insensitive email)
    u = conn.execute("""SELECT uid,name FROM users
                        WHERE (phone=? OR email=?) AND pin=?
                          AND card_type='passenger'""",
                     (ident, ident.lower(), pw)).fetchone()
    conn.close()
    if u:
        return jsonify({"ok": True, "uid": u["uid"], "name": u["name"]})
    return jsonify({"ok": False, "msg": "Invalid phone/email or password"}), 401


@app.route("/api/login/admin", methods=["POST"])
def login_admin_api():
    d = request.json or {}
    if d.get("username") == "admin" and d.get("password") == "admin123":
        return jsonify({"ok": True})
    return jsonify({"ok": False}), 401


@app.route("/api/login/operator", methods=["POST"])
def login_operator_api():
    d = request.json or {}
    login_id = d.get("login_id", "").strip().upper()
    pin = d.get("password", "").strip()
    try:
        did = int(login_id.replace("DRV-", ""))
    except ValueError:
        return jsonify({"ok": False, "msg": "Invalid ID format"}), 400
    conn = db()
    drv = conn.execute("SELECT id,name FROM drivers WHERE id=? AND pin=?",
                       (did, pin)).fetchone()
    conn.close()
    if drv:
        return jsonify({"ok": True, "driver_id": drv["id"], "name": drv["name"]})
    return jsonify({"ok": False, "msg": "Invalid ID or password"}), 401


@app.route("/api/signup/passenger", methods=["POST"])
def signup_passenger_api():
    d = request.json or {}
    uid = d.get("uid", "").strip().upper()
    name = d.get("name", "").strip()
    pin = d.get("password", "").strip()
    phone = (d.get("phone") or "").strip()
    email = (d.get("email") or "").strip().lower()
    if not uid or not name or not pin or not phone:
        return jsonify({"ok": False, "msg": "Name, phone, card and password are required"}), 400
    conn = db()
    # card already registered?
    existing = conn.execute("SELECT uid,name FROM users WHERE uid=?", (uid,)).fetchone()
    if existing and existing["name"] not in ("-", "", None):
        conn.close()
        return jsonify({"ok": False, "msg": "Card already registered"}), 409
    # phone must be unique
    if conn.execute("SELECT 1 FROM users WHERE phone=? AND uid<>?", (phone, uid)).fetchone():
        conn.close()
        return jsonify({"ok": False, "msg": "Phone number already in use"}), 409
    # email unique if provided
    if email and conn.execute("SELECT 1 FROM users WHERE email=? AND uid<>?", (email, uid)).fetchone():
        conn.close()
        return jsonify({"ok": False, "msg": "Email already in use"}), 409
    conn.execute("""INSERT OR REPLACE INTO users (uid,name,pin,phone,email,balance,status,card_type)
                    VALUES (?,?,?,?,?,
                            COALESCE((SELECT balance FROM users WHERE uid=?),0),
                            'active','passenger')""",
                 (uid, name, pin, phone, email or None, uid))
    conn.commit(); conn.close()
    return jsonify({"ok": True, "uid": uid})


@app.route("/api/signup/operator", methods=["POST"])
def signup_operator_api():
    d = request.json or {}
    name = d.get("name", "").strip()
    pin = d.get("password", "").strip()
    master_uid = d.get("master_uid", "").strip().upper()
    if not name or not pin:
        return jsonify({"ok": False, "msg": "Name and password required"}), 400
    conn = db(); cur = conn.cursor()
    cur.execute("INSERT INTO drivers (name, pin) VALUES (?,?)", (name, pin))
    driver_id = cur.lastrowid
    if master_uid:
        cur.execute("""INSERT OR REPLACE INTO users (uid,name,pin,balance,status,card_type,driver_id)
                       VALUES (?,?,?,0,'active','master',?)""",
                    (master_uid, f"Master-{name}", "0000", driver_id))
    conn.commit(); conn.close()
    return jsonify({"ok": True, "driver_id": driver_id,
                    "login_id": f"DRV-{driver_id:03d}",
                    "master_registered": bool(master_uid)})


@app.route("/api/reset-password", methods=["POST"])
def api_reset_password():
    d = request.json or {}
    uid = d.get("uid", "").strip().upper()
    name = d.get("name", "").strip()
    new_pin = d.get("new_password", "").strip()
    if not uid or not name or not new_pin:
        return jsonify({"ok": False, "msg": "All fields required"}), 400
    conn = db()
    user = conn.execute("SELECT uid FROM users WHERE uid=? AND name=?",
                        (uid, name)).fetchone()
    if not user:
        conn.close()
        return jsonify({"ok": False, "msg": "Card and name do not match"}), 401
    conn.execute("UPDATE users SET pin=? WHERE uid=?", (new_pin, uid))
    conn.commit(); conn.close()
    return jsonify({"ok": True})


# ==================== Passenger dashboard ====================

def _tx_status_public(s):
    """Translate fare-side status codes to the dashboard's success/rejected."""
    if s in ("OK", "CASH", "PARTIAL"):
        return "success"
    return "rejected"      # LOW / UNKNOWN / BLOCKED / DENIED


@app.route("/api/passenger/<uid>")
def api_passenger(uid):
    """Single consolidated payload the passenger dashboard consumes:
    { passenger:{...}, transactions:[...], recharges:[...] }"""
    uid = uid.upper()
    conn = db()
    u = conn.execute("SELECT uid,name,balance,status FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return jsonify({"error": "card not found"}), 404

    txns = conn.execute("""SELECT id, amount AS fare_amt, balance_after, status,
                                  timestamp, bus_no AS bus_code
                           FROM transactions WHERE uid=?
                           ORDER BY id DESC LIMIT 100""", (uid,)).fetchall()
    rechs = conn.execute("""SELECT txn_ref, amount, status, initiated_at, verified_at
                            FROM recharges WHERE uid=?
                            ORDER BY id DESC LIMIT 100""", (uid,)).fetchall()
    rides = conn.execute("""SELECT board_stop, exit_stop, boarded_at, exited_at, fare,
                                   paid_balance, shortfall, ride_code, settled
                            FROM rides WHERE uid=? ORDER BY id DESC LIMIT 100""", (uid,)).fetchall()

    tx_out = []
    for t in txns:
        row = dict(t)
        # attach the real journey stops from the matching ride (was showing the bus code)
        ride = conn.execute("""SELECT board_stop, exit_stop FROM rides
                               WHERE uid=? AND exited_at<=?
                               ORDER BY id DESC LIMIT 1""",
                            (uid, row["timestamp"])).fetchone()
        row["board_stop"] = (ride["board_stop"] if ride and ride["board_stop"] else None) \
                            or (row.get("bus_code") or "—")
        row["dest_stop"] = (ride["exit_stop"] if ride and ride["exit_stop"] else None) or "—"
        row["status"] = _tx_status_public(row["status"])
        tx_out.append(row)
    conn.close()

    return jsonify(
        passenger=dict(u),
        transactions=tx_out,
        recharges=[dict(r) for r in rechs],
        rides=[dict(r) for r in rides],
    )


@app.route("/api/passenger/<uid>/deactivate", methods=["POST"])
def api_passenger_deactivate(uid):
    uid = uid.upper()
    conn = db()
    if not conn.execute("SELECT 1 FROM users WHERE uid=?", (uid,)).fetchone():
        conn.close()
        return jsonify({"error": "card not found"}), 404
    conn.execute("UPDATE users SET status='blocked' WHERE uid=?", (uid,))
    conn.commit(); conn.close()
    return jsonify({"ok": True, "status": "blocked"})


@app.route("/api/passenger/<uid>/profile", methods=["POST"])
def api_passenger_profile(uid):
    uid = uid.upper()
    d = request.json or {}
    name = (d.get("name") or "").strip()
    new_pin = (d.get("new_pin") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "Name required"}), 400
    conn = db()
    if not conn.execute("SELECT 1 FROM users WHERE uid=?", (uid,)).fetchone():
        conn.close()
        return jsonify({"ok": False, "error": "Card not found"}), 404
    if new_pin:
        conn.execute("UPDATE users SET name=?, pin=? WHERE uid=?", (name, new_pin, uid))
    else:
        conn.execute("UPDATE users SET name=? WHERE uid=?", (name, uid))
    conn.commit(); conn.close()
    return jsonify({"ok": True})


@app.route("/api/passenger/<uid>/report.csv")
def api_passenger_report(uid):
    uid = uid.upper()
    conn = db()
    rows = conn.execute("""SELECT timestamp, amount, balance_after, status, bus_no
                           FROM transactions WHERE uid=?
                           ORDER BY id DESC""", (uid,)).fetchall()
    conn.close()
    out = io.StringIO(); w = csv.writer(out)
    w.writerow(["Timestamp", "Amount", "Balance After", "Status", "Bus"])
    for r in rows:
        w.writerow([r["timestamp"], r["amount"], r["balance_after"], r["status"], r["bus_no"] or "-"])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=history_{uid}.csv"})


# ==================== Recharge: auto-credit (mock gateway) ====================

def _make_ref():
    return "NPX-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=6))


@app.route("/api/passenger/<uid>/recharge/initiate", methods=["POST"])
def api_recharge_initiate(uid):
    uid = uid.upper()
    d = request.json or {}
    try:
        amount = int(d.get("amount", 0))
    except (TypeError, ValueError):
        amount = 0
    if amount < 1:
        return jsonify({"error": "invalid amount"}), 400

    conn = db()
    if not conn.execute("SELECT 1 FROM users WHERE uid=?", (uid,)).fetchone():
        conn.close()
        return jsonify({"error": "card not found"}), 404

    # unique ref
    for _ in range(5):
        ref = _make_ref()
        if not conn.execute("SELECT 1 FROM recharges WHERE txn_ref=?", (ref,)).fetchone():
            break
    conn.execute("""INSERT INTO recharges (uid, txn_ref, amount, status, initiated_at)
                    VALUES (?,?,?, 'initiated', ?)""", (uid, ref, amount, now_iso()))
    conn.commit(); conn.close()
    return jsonify({"txn_ref": ref, "amount": amount, "status": "initiated"})


@app.route("/api/passenger/<uid>/recharge/verify", methods=["POST"])
def api_recharge_verify(uid):
    uid = uid.upper()
    d = request.json or {}
    ref = (d.get("txn_ref") or "").strip()
    with db_lock:
        conn = db(); cur = conn.cursor()
        r = cur.execute("SELECT id, amount, status FROM recharges WHERE txn_ref=? AND uid=?",
                        (ref, uid)).fetchone()
        if not r:
            conn.close()
            return jsonify({"error": "unknown transaction"}), 404
        if r["status"] != "initiated":
            conn.close()
            return jsonify({"error": "already processed", "status": r["status"]}), 409

        # mock gateway decision
        if random.random() <= MOCK_FAIL_RATE:
            cur.execute("UPDATE recharges SET status='failed', verified_at=? WHERE id=?",
                        (now_iso(), r["id"]))
            conn.commit(); conn.close()
            return jsonify({"status": "failed",
                            "reason": "Payment declined by gateway. Please try again."})

        cur.execute("UPDATE users SET balance=balance+? WHERE uid=?", (r["amount"], uid))
        cur.execute("UPDATE recharges SET status='success', verified_at=? WHERE id=?",
                    (now_iso(), r["id"]))
        bal = cur.execute("SELECT balance FROM users WHERE uid=?", (uid,)).fetchone()["balance"]
        conn.commit(); conn.close()
    return jsonify({"status": "success", "amount": r["amount"], "balance": bal, "txn_ref": ref})


@app.route("/api/passenger/<uid>/travel.pdf")
def api_passenger_travel_pdf(uid):
    """Passenger travel statement (respects the dashboard's date filter)."""
    uid = uid.upper()
    date = request.args.get("date", "").strip()
    conn = db()
    u = conn.execute("SELECT name, balance FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return jsonify({"error": "card not found"}), 404
    q = """SELECT timestamp, amount, balance_after, status, bus_no
           FROM transactions WHERE uid=?"""
    args = [uid]
    if date:
        q += " AND timestamp LIKE ?"; args.append(date + "%")
    q += " ORDER BY id DESC"
    txns = conn.execute(q, args).fetchall()

    label = {"OK": "Card fare", "CASH": "Cash", "PARTIAL": "Partial",
             "LOW": "Low balance", "DENIED": "Denied", "BLOCKED": "Blocked"}
    rows, total = [], 0
    for t in txns:
        ride = conn.execute("""SELECT board_stop, exit_stop FROM rides
                               WHERE uid=? AND exited_at<=?
                               ORDER BY id DESC LIMIT 1""", (uid, t["timestamp"])).fetchone()
        route = f"{ride['board_stop']} -> {ride['exit_stop']}" if ride and ride["board_stop"] else "-"
        amt = t["amount"] if t["status"] in ("OK", "CASH", "PARTIAL") else 0
        total += amt
        rows.append([_fmt_ts(t["timestamp"]), route, t["bus_no"] or "-",
                     label.get(t["status"], t["status"]), f"Rs {amt}",
                     f"Rs {t['balance_after']}"])
    conn.close()
    subtitle = (f"{u['name']} · Card {uid} · "
                f"{'Date: ' + date if date else 'All records'} · {len(rows)} trips")
    pdf = _build_report_pdf("Travel Statement", subtitle,
                            ["Date & Time", "Journey (board -> exit)", "Bus", "Type",
                             "Amount", "Balance after"],
                            rows, f"Total spent: Rs {total}   ·   Current balance: Rs {u['balance']}")
    fname = f"travel_{uid}_{date or 'all'}.pdf"
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.route("/api/passenger/<uid>/recharges.pdf")
def api_passenger_recharges_pdf(uid):
    """Passenger recharge statement (respects the dashboard's date filter)."""
    uid = uid.upper()
    date = request.args.get("date", "").strip()
    conn = db()
    u = conn.execute("SELECT name, balance FROM users WHERE uid=?", (uid,)).fetchone()
    if not u:
        conn.close()
        return jsonify({"error": "card not found"}), 404
    q = """SELECT txn_ref, amount, status, initiated_at, verified_at
           FROM recharges WHERE uid=?"""
    args = [uid]
    if date:
        q += " AND initiated_at LIKE ?"; args.append(date + "%")
    q += " ORDER BY id DESC"
    rows_db = conn.execute(q, args).fetchall()
    conn.close()

    rows, total = [], 0
    for r in rows_db:
        if r["status"] == "success":
            total += r["amount"]
        rows.append([_fmt_ts(r["initiated_at"]), r["txn_ref"], f"Rs {r['amount']}",
                     r["status"].capitalize(),
                     _fmt_ts(r["verified_at"]) if r["verified_at"] else "-"])
    subtitle = (f"{u['name']} · Card {uid} · "
                f"{'Date: ' + date if date else 'All records'} · {len(rows)} recharges")
    pdf = _build_report_pdf("Recharge Statement", subtitle,
                            ["Initiated", "Reference", "Amount", "Status", "Verified"],
                            rows, f"Total recharged (successful): Rs {total}   ·   Current balance: Rs {u['balance']}")
    fname = f"recharges_{uid}_{date or 'all'}.pdf"
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.route("/api/passenger/<uid>/transactions/recharge")
def api_recharge_history(uid):
    uid = uid.upper()
    conn = db()
    rows = conn.execute("""SELECT txn_ref, amount, status, initiated_at, verified_at
                           FROM recharges WHERE uid=? ORDER BY id DESC""", (uid,)).fetchall()
    conn.close()
    return jsonify({"recharges": [dict(r) for r in rows]})


# ==================== Operator / bus dashboard ====================

@app.route("/api/recent-taps")
def api_recent_taps():
    conn = db()
    rows = conn.execute("""SELECT t.id, t.timestamp, t.uid, COALESCE(u.name,'-') name,
                                  t.amount, t.balance_after, t.status
                           FROM transactions t LEFT JOIN users u ON t.uid=u.uid
                           WHERE t.bus_no=? ORDER BY t.id DESC LIMIT 200""", (BUS,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        # attach the board->exit stops from the closest ride for this uid at that time
        ride = conn.execute("""SELECT board_stop, exit_stop FROM rides
                               WHERE uid=? AND bus_no=? AND exited_at<=?
                               ORDER BY id DESC LIMIT 1""",
                            (d["uid"], BUS, d["timestamp"])).fetchone()
        d["board_stop"] = ride["board_stop"] if ride else None
        d["exit_stop"]  = ride["exit_stop"] if ride else None
        out.append(d)
    conn.close()
    return jsonify(out)


@app.route("/api/bus-stats")
def api_bus_stats():
    today = datetime.now().date().isoformat()
    conn = db()
    row = conn.execute("""SELECT COUNT(*) taps, COALESCE(SUM(amount),0) revenue
                          FROM transactions
                          WHERE bus_no=? AND status IN ('OK','CASH') AND timestamp LIKE ?""",
                       (BUS, today + "%")).fetchone()
    split = conn.execute("""SELECT status, COALESCE(SUM(amount),0) amt
                            FROM transactions
                            WHERE bus_no=? AND status IN ('OK','CASH') AND timestamp LIKE ?
                            GROUP BY status""", (BUS, today + "%")).fetchall()
    conn.close()
    card_rev = next((r["amt"] for r in split if r["status"] == "OK"), 0)
    cash_rev = next((r["amt"] for r in split if r["status"] == "CASH"), 0)
    return jsonify({"bus": BUS, "passengers_today": row["taps"],
                    "revenue_today": row["revenue"],
                    "card_revenue": card_rev, "cash_revenue": cash_rev})


# ==================== Main admin (TransitOS console) ====================

@app.route("/api/admin/data")
def api_admin_data():
    conn = db()
    cards = conn.execute("""SELECT u.uid, u.uid AS card_id, u.name, u.balance, u.status,
                                   COALESCE(u.card_type,'passenger') AS card_type,
                                   u.driver_id, u.phone, u.email
                            FROM users u ORDER BY u.name""").fetchall()
    txns = conn.execute("""SELECT t.id AS transaction_id, t.uid, COALESCE(u.name,'-') name,
                                  t.amount, t.balance_after, t.status, t.timestamp,
                                  t.bus_no AS bus_no
                           FROM transactions t LEFT JOIN users u ON t.uid=u.uid
                           ORDER BY t.id DESC LIMIT 200""").fetchall()
    rechs = conn.execute("""SELECT r.id, r.txn_ref, r.uid, COALESCE(u.name,'-') name,
                                   r.amount, r.status, r.initiated_at, r.verified_at
                            FROM recharges r LEFT JOIN users u ON r.uid=u.uid
                            ORDER BY r.id DESC LIMIT 200""").fetchall()
    conn.close()

    # split master cards (operators) from passenger cards
    passengers, operators = [], []
    for c in cards:
        row = dict(c)
        if row["card_type"] == "master":
            row["login_id"] = f"DRV-{row['driver_id']:03d}" if row.get("driver_id") else "—"
            operators.append(row)
        else:
            passengers.append(row)

    tx_out = []
    for t in txns:
        row = dict(t)
        row["amount"] = row["amount"] if row["status"] in ("OK", "CASH") else 0
        row["status"] = _tx_status_public(row["status"])
        row["board_stop"] = row.get("bus_no") or "—"
        row["dest_stop"] = "—"
        tx_out.append(row)

    return jsonify(cards=passengers,          # passengers only (back-compat name)
                   operators=operators,        # master-card holders
                   transactions=tx_out,
                   recharges=[dict(r) for r in rechs])


@app.route("/api/admin/card/<uid>/block", methods=["POST"])
def api_admin_block(uid):
    conn = db(); conn.execute("UPDATE users SET status='blocked' WHERE uid=?", (uid.upper(),))
    conn.commit(); conn.close()
    return jsonify({"uid": uid.upper(), "status": "blocked"})


@app.route("/api/admin/card/<uid>/unblock", methods=["POST"])
def api_admin_unblock(uid):
    conn = db(); conn.execute("UPDATE users SET status='active' WHERE uid=?", (uid.upper(),))
    conn.commit(); conn.close()
    return jsonify({"uid": uid.upper(), "status": "active"})


@app.route("/api/admin/passenger", methods=["POST"])
def api_admin_add_passenger():
    d = request.json or {}
    name = (d.get("name") or "").strip()
    uid = (d.get("uid") or "").strip().upper()
    phone = (d.get("phone") or "").strip()
    email = (d.get("email") or "").strip().lower()
    try:
        balance = int(d.get("balance", 0))
    except (TypeError, ValueError):
        balance = 0
    if not name or not uid:
        return jsonify({"error": "name_and_uid_required"}), 400
    conn = db()
    if conn.execute("SELECT 1 FROM users WHERE uid=?", (uid,)).fetchone():
        conn.close()
        return jsonify({"error": "uid_exists"}), 409
    if phone and conn.execute("SELECT 1 FROM users WHERE phone=?", (phone,)).fetchone():
        conn.close()
        return jsonify({"error": "phone_exists"}), 409
    conn.execute("""INSERT INTO users (uid,name,pin,phone,email,balance,status,card_type)
                    VALUES (?,?, '0000', ?, ?, ?, 'active','passenger')""",
                 (uid, name, phone or None, email or None, balance))
    conn.commit(); conn.close()
    return jsonify({"uid": uid, "name": name, "balance": balance})


@app.route("/api/admin/passenger/<uid>", methods=["POST"])
def api_admin_edit_passenger(uid):
    """Admin updates an existing passenger's name / phone / email."""
    uid = uid.strip().upper()
    d = request.json or {}
    name = (d.get("name") or "").strip()
    phone = (d.get("phone") or "").strip()
    email = (d.get("email") or "").strip().lower()
    conn = db()
    row = conn.execute("SELECT uid FROM users WHERE uid=?", (uid,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "not_found"}), 404
    if not name:
        conn.close()
        return jsonify({"error": "name_required"}), 400
    if phone and conn.execute("SELECT 1 FROM users WHERE phone=? AND uid<>?", (phone, uid)).fetchone():
        conn.close()
        return jsonify({"error": "phone_exists"}), 409
    if email and conn.execute("SELECT 1 FROM users WHERE email=? AND uid<>?", (email, uid)).fetchone():
        conn.close()
        return jsonify({"error": "email_exists"}), 409
    conn.execute("UPDATE users SET name=?, phone=?, email=? WHERE uid=?",
                 (name, phone or None, email or None, uid))
    conn.commit(); conn.close()
    return jsonify({"ok": True, "uid": uid, "name": name, "phone": phone, "email": email})


@app.route("/api/admin/export.csv")
def api_admin_export():
    conn = db()
    rows = conn.execute("""SELECT t.id, t.timestamp, COALESCE(u.name,'-') name, t.uid,
                                  t.bus_no, t.amount, t.status
                           FROM transactions t LEFT JOIN users u ON t.uid=u.uid
                           ORDER BY t.id DESC""").fetchall()
    conn.close()
    out = io.StringIO(); w = csv.writer(out)
    w.writerow(["Txn ID", "Time", "Passenger", "UID", "Bus", "Amount", "Status"])
    for r in rows:
        w.writerow([r["id"], r["timestamp"], r["name"], r["uid"],
                    r["bus_no"] or "-", r["amount"], r["status"]])
    return Response(out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=transactions.csv"})


# ==================== Layer 1: Routes & Fares admin API ====================

@app.route("/api/admin/fare-settings", methods=["GET", "POST"])
def api_fare_settings():
    conn = db()
    if request.method == "POST":
        d = request.json or {}
        fields = ["fuel_price", "efficiency", "margin", "avg_passengers", "base_fare", "min_segment"]
        cur = get_settings(conn)
        vals = []
        for f in fields:
            try:
                vals.append(float(d.get(f, cur[f])))
            except (TypeError, ValueError):
                vals.append(cur[f])
        conn.execute("""UPDATE fare_settings SET fuel_price=?, efficiency=?, margin=?,
                        avg_passengers=?, base_fare=?, min_segment=? WHERE id=1""", vals)
        conn.commit()
    s = dict(get_settings(conn))
    s["rate_per_km"] = rate_per_km(s)
    conn.close()
    return jsonify(s)


@app.route("/api/admin/routes")
def api_list_routes():
    conn = db()
    routes = conn.execute("SELECT route_id, name, bus_no FROM routes ORDER BY route_id").fetchall()
    out = []
    for r in routes:
        stops = conn.execute(
            "SELECT stop_id, seq, name, dist_to_next FROM stops WHERE route_id=? ORDER BY seq",
            (r["route_id"],)).fetchall()
        out.append({**dict(r), "stops": [dict(s) for s in stops]})
    conn.close()
    return jsonify(routes=out)


@app.route("/api/admin/routes", methods=["POST"])
def api_create_route():
    d = request.json or {}
    name = (d.get("name") or "").strip()
    bus_no = (d.get("bus_no") or "").strip()
    if not name:
        return jsonify({"error": "name required"}), 400
    conn = db(); cur = conn.cursor()
    cur.execute("INSERT INTO routes (name, bus_no) VALUES (?,?)", (name, bus_no))
    rid = cur.lastrowid
    conn.commit(); conn.close()
    return jsonify({"route_id": rid, "name": name, "bus_no": bus_no})


@app.route("/api/admin/routes/<int:rid>", methods=["DELETE"])
def api_delete_route(rid):
    conn = db()
    conn.execute("DELETE FROM stops WHERE route_id=?", (rid,))
    conn.execute("DELETE FROM routes WHERE route_id=?", (rid,))
    conn.commit(); conn.close()
    return jsonify({"deleted": rid})


@app.route("/api/admin/routes/<int:rid>/stops", methods=["POST"])
def api_set_stops(rid):
    """Replace the whole ordered stop list for a route.
       Body: {"stops":[{"name":"Koteshwor","dist_to_next":2.5}, ...]}"""
    d = request.json or {}
    stops = d.get("stops") or []
    conn = db(); cur = conn.cursor()
    if not cur.execute("SELECT 1 FROM routes WHERE route_id=?", (rid,)).fetchone():
        conn.close()
        return jsonify({"error": "route not found"}), 404
    cur.execute("DELETE FROM stops WHERE route_id=?", (rid,))
    for i, st in enumerate(stops):
        name = (st.get("name") or "").strip()
        if not name:
            continue
        try:
            dist = float(st.get("dist_to_next", 0))
        except (TypeError, ValueError):
            dist = 0
        # last stop has no "next" -> distance 0
        if i == len(stops) - 1:
            dist = 0
        cur.execute("INSERT INTO stops (route_id, seq, name, dist_to_next) VALUES (?,?,?,?)",
                    (rid, i, name, dist))
    conn.commit(); conn.close()
    return jsonify({"route_id": rid, "count": len(stops)})


@app.route("/api/admin/routes/<int:rid>/fare-matrix")
def api_fare_matrix(rid):
    """Full stop-to-stop fare table for previewing/verifying a route."""
    conn = db()
    stops = conn.execute(
        "SELECT seq, name FROM stops WHERE route_id=? ORDER BY seq", (rid,)).fetchall()
    names = [s["name"] for s in stops]
    matrix = []
    for a in range(len(stops)):
        row = []
        for b in range(len(stops)):
            if a == b:
                row.append(0)
            else:
                row.append(compute_fare(rid, stops[a]["seq"], stops[b]["seq"], conn)["total"])
        matrix.append(row)
    s = dict(get_settings(conn)); conn.close()
    return jsonify(stops=names, matrix=matrix, rate_per_km=rate_per_km(s))


@app.route("/api/admin/fare-preview")
def api_fare_preview():
    """Quick single fare preview: ?route=1&from=0&to=3"""
    rid = request.args.get("route", type=int)
    frm = request.args.get("from", type=int)
    to  = request.args.get("to", type=int)
    if rid is None or frm is None or to is None:
        return jsonify({"error": "route, from, to required"}), 400
    return jsonify(compute_fare(rid, frm, to))


# ==================== Layer 2: live bus stop tracking ====================

def _bus_state_payload(conn, bus_no):
    """Assemble the live state for a bus: route, stops, current stop, onboard count."""
    onboard = conn.execute("SELECT COUNT(*) c FROM active_rides WHERE bus_no=?", (bus_no,)).fetchone()["c"]
    st = conn.execute("SELECT route_id, current_seq, updated_at FROM bus_state WHERE bus_no=?",
                      (bus_no,)).fetchone()
    if not st or st["route_id"] is None:
        return {"bus_no": bus_no, "route_id": None, "route_name": None,
                "current_seq": 0, "current_stop": None, "stops": [], "updated_at": None,
                "onboard": onboard}
    route = conn.execute("SELECT name FROM routes WHERE route_id=?", (st["route_id"],)).fetchone()
    stops = conn.execute("SELECT seq, name FROM stops WHERE route_id=? ORDER BY seq",
                         (st["route_id"],)).fetchall()
    cur_seq = st["current_seq"] or 0
    cur_name = next((s["name"] for s in stops if s["seq"] == cur_seq), None)
    return {
        "bus_no": bus_no,
        "route_id": st["route_id"],
        "route_name": route["name"] if route else None,
        "current_seq": cur_seq,
        "current_stop": cur_name,
        "updated_at": st["updated_at"],
        "stops": [dict(s) for s in stops],
        "onboard": onboard,
    }


@app.route("/api/operator/bus-state")
def api_operator_bus_state():
    bus_no = request.args.get("bus", BUS)
    conn = db()
    payload = _bus_state_payload(conn, bus_no)
    conn.close()
    return jsonify(payload)


@app.route("/api/operator/set-route", methods=["POST"])
def api_operator_set_route():
    """Operator assigns a route to their bus at the start of a shift."""
    d = request.json or {}
    bus_no = (d.get("bus") or BUS).strip()
    route_id = d.get("route_id")
    conn = db()
    if route_id is not None and not conn.execute("SELECT 1 FROM routes WHERE route_id=?", (route_id,)).fetchone():
        conn.close()
        return jsonify({"error": "route not found"}), 404
    conn.execute("""INSERT INTO bus_state (bus_no, route_id, current_seq, updated_at)
                    VALUES (?,?,0,?)
                    ON CONFLICT(bus_no) DO UPDATE SET route_id=excluded.route_id,
                        current_seq=0, updated_at=excluded.updated_at""",
                 (bus_no, route_id, now_iso()))
    conn.commit()
    payload = _bus_state_payload(conn, bus_no)
    conn.close()
    return jsonify(payload)


@app.route("/api/operator/set-stop", methods=["POST"])
def api_operator_set_stop():
    """Operator advances or jumps to a stop.
       Body: {"bus":"NP-2847", "seq": 2}  OR  {"bus":"NP-2847", "advance": true}"""
    d = request.json or {}
    bus_no = (d.get("bus") or BUS).strip()
    conn = db()
    st = conn.execute("SELECT route_id, current_seq FROM bus_state WHERE bus_no=?", (bus_no,)).fetchone()
    if not st or st["route_id"] is None:
        conn.close()
        return jsonify({"error": "no route assigned"}), 400

    stops = conn.execute("SELECT seq FROM stops WHERE route_id=? ORDER BY seq", (st["route_id"],)).fetchall()
    max_seq = stops[-1]["seq"] if stops else 0

    if d.get("advance"):
        new_seq = min((st["current_seq"] or 0) + 1, max_seq)
    else:
        try:
            new_seq = int(d.get("seq", st["current_seq"] or 0))
        except (TypeError, ValueError):
            new_seq = st["current_seq"] or 0
        new_seq = max(0, min(new_seq, max_seq))

    conn.execute("UPDATE bus_state SET current_seq=?, updated_at=? WHERE bus_no=?",
                 (new_seq, now_iso(), bus_no))
    conn.commit()
    payload = _bus_state_payload(conn, bus_no)
    conn.close()
    return jsonify(payload)


@app.route("/api/operator/end-route", methods=["POST"])
def api_operator_end_route():
    """Operator ends the current route at any time -> clears the assignment."""
    d = request.json or {}
    bus_no = (d.get("bus") or BUS).strip()
    conn = db()
    conn.execute("UPDATE bus_state SET route_id=NULL, current_seq=0, updated_at=? WHERE bus_no=?",
                 (now_iso(), bus_no))
    conn.commit()
    payload = _bus_state_payload(conn, bus_no)
    conn.close()
    return jsonify(payload)


@app.route("/api/operator/<int:driver_id>/profile", methods=["GET", "POST"])
def api_operator_profile(driver_id):
    conn = db()
    if request.method == "POST":
        d = request.json or {}
        name = (d.get("name") or "").strip()
        new_pin = (d.get("new_pin") or "").strip()
        if not name:
            conn.close()
            return jsonify({"ok": False, "error": "Name required"}), 400
        if not conn.execute("SELECT 1 FROM drivers WHERE id=?", (driver_id,)).fetchone():
            conn.close()
            return jsonify({"ok": False, "error": "Operator not found"}), 404
        if new_pin:
            conn.execute("UPDATE drivers SET name=?, pin=? WHERE id=?", (name, new_pin, driver_id))
        else:
            conn.execute("UPDATE drivers SET name=? WHERE id=?", (name, driver_id))
        conn.commit()
        conn.close()
        return jsonify({"ok": True, "name": name})
    drv = conn.execute("SELECT id, name FROM drivers WHERE id=?", (driver_id,)).fetchone()
    conn.close()
    if not drv:
        return jsonify({"error": "not found"}), 404
    return jsonify(dict(drv))


@app.route("/api/operator/ride-code/<code>")
def api_lookup_ride_code(code):
    """Operator enters a ride code -> see the unsettled ride's details."""
    conn = db()
    r = conn.execute("""SELECT r.*, u.name FROM rides r LEFT JOIN users u ON r.uid=u.uid
                        WHERE r.ride_code=?""", (_norm_ride_code(code),)).fetchone()
    conn.close()
    if not r:
        return jsonify({"error": "code not found"}), 404
    d = dict(r)
    return jsonify({
        "ride_code": d["ride_code"], "passenger": d["name"], "uid": d["uid"],
        "board_stop": d["board_stop"], "exit_stop": d["exit_stop"],
        "fare": d["fare"], "paid_balance": d["paid_balance"], "shortfall": d["shortfall"],
        "settled": bool(d["settled"]), "exited_at": d["exited_at"],
    })


def _settle_ride_by_master(code, master_uid):
    """Core settlement: mark a shortfall ride paid via the operator's master card.
       Returns a dict. Used by both the manual endpoint and the master-tap flow."""
    code = _norm_ride_code(code)
    master_uid = (master_uid or "").strip().upper()
    with db_lock:
        conn = db(); cur = conn.cursor()
        ride = cur.execute("SELECT * FROM rides WHERE ride_code=?", (code,)).fetchone()
        if not ride:
            conn.close(); return {"ok": False, "error": "code not found"}
        if ride["settled"]:
            conn.close(); return {"ok": False, "error": "already settled", "settled": True}
        master = cur.execute("SELECT driver_id FROM users WHERE uid=? AND card_type='master'",
                             (master_uid,)).fetchone()
        if not master:
            conn.close(); return {"ok": False, "error": "not a master card"}
        driver_id = master["driver_id"]
        cur.execute("UPDATE rides SET settled=1, settled_by=?, settled_at=? WHERE ride_code=?",
                    (driver_id, now_iso(), code))
        # record the cash collection ONLY now (real transaction, the shortfall amount)
        cur.execute("""INSERT INTO transactions (uid,trip_id,amount,balance_after,status,timestamp,bus_no)
                       VALUES (?,?,?,?,?,?,?)""",
                    (ride["uid"], None, ride["shortfall"], 0, "CASH", now_iso(), ride["bus_no"]))
        conn.commit(); conn.close()
    return {"ok": True, "ride_code": code, "shortfall": ride["shortfall"],
            "passenger": ride["uid"], "settled_by": driver_id}


@app.route("/api/operator/settle-arm", methods=["POST"])
def api_settle_arm():
    """Operator looked up a code -> arm settlement so the next master tap settles it."""
    d = request.json or {}
    code = _norm_ride_code(d.get("ride_code") or "")
    settle_mode["active"] = True
    settle_mode["ride_code"] = code
    settle_mode["master_uid"] = None
    settle_mode["result"] = None
    return jsonify({"armed": True, "ride_code": code})


@app.route("/api/operator/settle-cancel", methods=["POST"])
def api_settle_cancel():
    settle_mode["active"] = False
    settle_mode["ride_code"] = None
    settle_mode["result"] = None
    return jsonify({"armed": False})


@app.route("/api/operator/settle-poll")
def api_settle_poll():
    """Dashboard polls: did a master tap settle the armed code yet?"""
    if settle_mode["result"]:
        res = settle_mode["result"]
        settle_mode["result"] = None
        return jsonify({"done": True, "master_uid": settle_mode["master_uid"], **res})
    return jsonify({"done": False, "armed": settle_mode["active"]})


@app.route("/api/operator/settle-ride", methods=["POST"])
def api_settle_ride():
    """Manual settlement (typed master UID) — fallback if not tapping."""
    d = request.json or {}
    res = _settle_ride_by_master(d.get("ride_code") or "", d.get("master_uid") or "")
    if res.get("ok"):
        return jsonify(res)
    err = res.get("error", "failed")
    code = 409 if res.get("settled") else (404 if err == "code not found" else 400)
    return jsonify({"error": err}), code


@app.route("/api/operator/settlements")
def api_operator_settlements():
    """Recent unsettled + settled shortfall rides for the operator dashboard."""
    conn = db()
    rows = conn.execute("""SELECT r.ride_code, r.uid, u.name, r.board_stop, r.exit_stop,
                                  r.fare, r.paid_balance, r.shortfall, r.settled, r.exited_at
                           FROM rides r LEFT JOIN users u ON r.uid=u.uid
                           WHERE r.shortfall > 0
                           ORDER BY r.id DESC LIMIT 200""").fetchall()
    conn.close()
    return jsonify(settlements=[dict(x) for x in rows])


def _build_report_pdf(title, subtitle, columns, rows, totals_line=None):
    """Generate a clean tabular PDF report; returns bytes."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=18*mm, bottomMargin=16*mm,
                            leftMargin=15*mm, rightMargin=15*mm)
    styles = getSampleStyleSheet()
    accent = colors.HexColor("#4F7DF3")
    h = ParagraphStyle("h", parent=styles["Title"], fontSize=18, textColor=colors.HexColor("#1F2A44"), spaceAfter=2)
    sub = ParagraphStyle("sub", parent=styles["Normal"], fontSize=10, textColor=colors.HexColor("#62708A"), spaceAfter=12)
    story = [Paragraph(title, h), Paragraph(subtitle, sub), Spacer(1, 4)]

    data = [columns] + rows
    tbl = Table(data, repeatRows=1)
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,0), accent),
        ("TEXTCOLOR", (0,0), (-1,0), colors.white),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE", (0,0), (-1,0), 9),
        ("FONTSIZE", (0,1), (-1,-1), 8.5),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#EEF3FB")]),
        ("TEXTCOLOR", (0,1), (-1,-1), colors.HexColor("#1F2A44")),
        ("GRID", (0,0), (-1,-1), 0.4, colors.HexColor("#D3DEEE")),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("TOPPADDING", (0,0), (-1,-1), 6),
        ("BOTTOMPADDING", (0,0), (-1,-1), 6),
        ("LEFTPADDING", (0,0), (-1,-1), 7),
    ]))
    story.append(tbl)
    if totals_line:
        story.append(Spacer(1, 10))
        tot = ParagraphStyle("tot", parent=styles["Normal"], fontSize=11,
                             textColor=colors.HexColor("#1F2A44"), fontName="Helvetica-Bold")
        story.append(Paragraph(totals_line, tot))
    story.append(Spacer(1, 16))
    ft = ParagraphStyle("ft", parent=styles["Normal"], fontSize=8, textColor=colors.HexColor("#93A1B8"))
    story.append(Paragraph(f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')} · TransitOS · Bus {BUS}", ft))
    doc.build(story)
    buf.seek(0)
    return buf.read()


def _fmt_ts(ts):
    try:
        return datetime.fromisoformat(str(ts).replace(" ", "T")).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(ts or "-")


@app.route("/api/operator/taps.pdf")
def api_taps_pdf():
    date = request.args.get("date", "").strip()
    conn = db()
    q = """SELECT t.timestamp, COALESCE(u.name,'-') name, t.amount, t.status, t.uid
           FROM transactions t LEFT JOIN users u ON t.uid=u.uid WHERE t.bus_no=?"""
    args = [BUS]
    if date:
        q += " AND t.timestamp LIKE ?"; args.append(date + "%")
    q += " ORDER BY t.id DESC"
    taps = conn.execute(q, args).fetchall()
    label = {"OK": "Card fare", "CASH": "Cash", "PARTIAL": "Partial",
             "LOW": "Low balance", "DENIED": "Denied", "BLOCKED": "Blocked"}
    rows, total = [], 0
    for t in taps:
        ride = conn.execute("""SELECT board_stop, exit_stop FROM rides
                               WHERE uid=? AND bus_no=? AND exited_at<=?
                               ORDER BY id DESC LIMIT 1""", (t["uid"], BUS, t["timestamp"])).fetchone()
        route = f"{ride['board_stop']} -> {ride['exit_stop']}" if ride and ride["board_stop"] else "-"
        amt = t["amount"] if t["status"] in ("OK", "CASH", "PARTIAL") else 0
        total += amt
        rows.append([_fmt_ts(t["timestamp"]), t["name"], route,
                     label.get(t["status"], t["status"]), f"Rs {amt}"])
    conn.close()
    subtitle = f"Bus {BUS} · {'Date: ' + date if date else 'All records'} · {len(rows)} taps"
    pdf = _build_report_pdf("Travel History Report", subtitle,
                            ["Date & Time", "Passenger", "Route (board -> exit)", "Type", "Amount"],
                            rows, f"Total collected: Rs {total}")
    fname = f"taps_{date or 'all'}.pdf"
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.route("/api/operator/settlements.pdf")
def api_settlements_pdf():
    date = request.args.get("date", "").strip()
    conn = db()
    q = """SELECT r.exited_at, r.ride_code, COALESCE(u.name,'-') name, r.board_stop, r.exit_stop,
                  r.fare, r.paid_balance, r.shortfall, r.settled
           FROM rides r LEFT JOIN users u ON r.uid=u.uid WHERE r.shortfall>0"""
    args = []
    if date:
        q += " AND r.exited_at LIKE ?"; args.append(date + "%")
    q += " ORDER BY r.id DESC"
    rs = conn.execute(q, args).fetchall()
    conn.close()
    rows, total = [], 0
    for s in rs:
        total += s["shortfall"] if s["settled"] else 0
        rows.append([_fmt_ts(s["exited_at"]), s["ride_code"], s["name"],
                     f"{s['board_stop']} -> {s['exit_stop']}",
                     f"Rs {s['fare']}", f"Rs {s['shortfall']}",
                     "Settled" if s["settled"] else "Pending"])
    subtitle = f"Bus {BUS} · {'Date: ' + date if date else 'All records'} · {len(rows)} settlements"
    pdf = _build_report_pdf("Cash Settlements Report", subtitle,
                            ["Date & Time", "Ride Code", "Passenger", "Route", "Fare", "Cash", "Status"],
                            rows, f"Total cash settled: Rs {total}")
    fname = f"settlements_{date or 'all'}.pdf"
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.route("/api/passenger/<uid>/bus-state")
def api_passenger_bus_state(uid):
    """Passenger reads the live position of the bus they're on (default bus for demo)."""
    bus_no = request.args.get("bus", BUS)
    conn = db()
    payload = _bus_state_payload(conn, bus_no)
    conn.close()
    return jsonify(payload)


@app.route("/api/passenger/<uid>/live-view")
def api_passenger_live_view(uid):
    """One section, two states:
       - on_board: passenger has an active ride -> focused tracker of THEIR bus,
         with their boarding stop marked.
       - off_board: no active ride -> list of ALL routes, each showing whether a
         bus is live on it and where."""
    uid = uid.strip().upper()
    conn = db()
    ride = conn.execute("SELECT bus_no, route_id, board_seq, board_stop FROM active_rides WHERE uid=?",
                        (uid,)).fetchone()

    if ride:
        # ON BOARD -> focused tracker of their bus
        payload = _bus_state_payload(conn, ride["bus_no"])
        payload["on_board"] = True
        payload["board_seq"] = ride["board_seq"]
        payload["board_stop"] = ride["board_stop"]
        conn.close()
        return jsonify(payload)

    # OFF BOARD -> all routes, each with live/empty status
    routes = conn.execute("SELECT route_id, name, bus_no FROM routes ORDER BY route_id").fetchall()
    out = []
    for r in routes:
        # a route is "live" if a bus_state row references it with a position
        st = conn.execute("""SELECT bus_no, current_seq, updated_at FROM bus_state
                             WHERE route_id=?""", (r["route_id"],)).fetchone()
        stops = conn.execute("SELECT seq, name FROM stops WHERE route_id=? ORDER BY seq",
                             (r["route_id"],)).fetchall()
        entry = {
            "route_id": r["route_id"], "route_name": r["name"],
            "assigned_bus": r["bus_no"],
            "stops": [dict(s) for s in stops],
            "live": bool(st),
        }
        if st:
            cur_name = next((s["name"] for s in stops if s["seq"] == (st["current_seq"] or 0)), None)
            onboard = conn.execute("SELECT COUNT(*) c FROM active_rides WHERE bus_no=?",
                                   (st["bus_no"],)).fetchone()["c"]
            entry.update({"bus_no": st["bus_no"], "current_seq": st["current_seq"] or 0,
                          "current_stop": cur_name, "updated_at": st["updated_at"],
                          "onboard": onboard})
        out.append(entry)
    conn.close()
    return jsonify({"on_board": False, "routes": out})


# ==================== PAGE ROUTES ====================

@app.route("/")
def landing():
    return send_from_directory("login", "index.html")


@app.route("/login/passenger")
def login_passenger_page():
    return send_from_directory("login", "passenger_login.html")


@app.route("/login/admin")
def login_admin_page():
    return send_from_directory("login", "admin_login.html")


@app.route("/login/operator")
def login_operator_page():
    return send_from_directory("login", "operator_login.html")


@app.route("/signup/passenger")
def signup_passenger_page():
    return send_from_directory("login", "passenger_signup.html")


@app.route("/signup/operator")
def signup_operator_page():
    return send_from_directory("login", "operator_signup.html")


@app.route("/reset-password")
def reset_password_page():
    return send_from_directory("login", "reset_password.html")


@app.route("/login/<path:filename>")
def login_asset(filename):
    return send_from_directory("login", filename)


@app.route("/passenger")
def passenger_page():
    return send_from_directory("passenger", "index.html")


@app.route("/operator")
def operator_page():
    return send_from_directory("admin", "index.html")


@app.route("/operator/<path:filename>")
def operator_asset(filename):
    return send_from_directory("admin", filename)


@app.route("/sys-admin")
def sysadmin_page():
    return send_from_directory("sys-admin", "index.html")


@app.route("/recharge")
def recharge_page():
    return send_from_directory("recharge", "index.html")


# ==================== STATIC ASSETS (catch-all, MUST be last) ====================

@app.route("/<folder>/<path:filename>")
def folder_assets(folder, filename):
    allowed = {"login", "passenger", "admin", "sys-admin", "recharge"}
    if folder in allowed:
        return send_from_directory(folder, filename)
    return "Not found", 404


# ==================== Start ====================

if __name__ == "__main__":
    init_db()
    print("RFID fare server (ESP32/WiFi). ESP32 posts taps to POST /ingest/tap")
    app.run(host="0.0.0.0", port=5000, debug=False)