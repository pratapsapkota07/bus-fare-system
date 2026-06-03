CREATE TABLE IF NOT EXISTS users (
    uid       TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    pin       TEXT DEFAULT '0000',
    balance   INTEGER DEFAULT 0,
    status    TEXT DEFAULT 'active'      -- active / blocked
);

CREATE TABLE IF NOT EXISTS drivers (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL,
    pin       TEXT DEFAULT '0000'
);

CREATE TABLE IF NOT EXISTS trips (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    driver_id   INTEGER,
    bus_no      TEXT,
    start_time  TEXT,
    end_time    TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    uid           TEXT,
    trip_id       INTEGER,
    amount        INTEGER,
    balance_after INTEGER,
    status        TEXT,                  -- OK / LOW / UNKNOWN / CASH
    timestamp     TEXT
);

CREATE TABLE IF NOT EXISTS fares (
    route   TEXT PRIMARY KEY,
    amount  INTEGER
);