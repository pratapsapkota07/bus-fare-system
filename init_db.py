"""Creates fare_system.db from schema.sql and seeds starter data. Run once."""
import sqlite3

conn = sqlite3.connect("fare_system.db")
with open("schema.sql") as f:
    conn.executescript(f.read())

# Seed your test card
conn.execute("INSERT OR IGNORE INTO users (uid, name, pin, balance) VALUES (?,?,?,?)",
             ("D097DF5F", "Murga", "1234", 200))
# Seed default fare
conn.execute("INSERT OR IGNORE INTO fares (route, amount) VALUES (?,?)",
             ("default", 25))
# Seed a driver
conn.execute("INSERT OR IGNORE INTO drivers (name, pin) VALUES (?,?)",
             ("Ram Bahadur", "1111"))

conn.commit()
conn.close()
print("Database created: fare_system.db")
print("Seeded card D097DF5F = Rs 200, fare = Rs 25")