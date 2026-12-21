"""SQLite storage. The whole database is one file inside DATA_DIR."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "car-maintenance.db"
PHOTOS_DIR = DATA_DIR / "photos"

SCHEMA = """
CREATE TABLE IF NOT EXISTS cars (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    name                   TEXT    NOT NULL,
    make                   TEXT,
    model                  TEXT,
    license_plate          TEXT,
    odometer               INTEGER,
    last_maintenance       TEXT,
    insurance_valid_until  TEXT,
    has_vignette           INTEGER NOT NULL DEFAULT 0,
    vignette_valid_until   TEXT,
    photo                  TEXT,
    created_at             TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {
    "theme": "light",                    # light | dark
    "maintenance_interval_months": "12", # used to compute the next maintenance date
}

CAR_COLUMNS = [
    "id",
    "name",
    "make",
    "model",
    "license_plate",
    "odometer",
    "last_maintenance",
    "insurance_valid_until",
    "has_vignette",
    "vignette_valid_until",
    "photo",
    "created_at",
]


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        # Add columns introduced after the first release to existing databases.
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(cars)")}
        if "photo" not in existing:
            conn.execute("ALTER TABLE cars ADD COLUMN photo TEXT")
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# ---------- cars ----------

def list_cars() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM cars ORDER BY name COLLATE NOCASE").fetchall()
    return [dict(r) for r in rows]


def get_car(car_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM cars WHERE id = ?", (car_id,)).fetchone()
    return dict(row) if row else None


def create_car(name: str, make: str | None, model: str | None, license_plate: str | None) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO cars (name, make, model, license_plate) VALUES (?, ?, ?, ?)",
            (name, make, model, license_plate),
        )
        return cur.lastrowid


def update_car(car_id: int, **fields) -> None:
    allowed = set(CAR_COLUMNS) - {"id", "created_at"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return
    assignments = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE cars SET {assignments} WHERE id = ?", (*fields.values(), car_id))


def delete_car(car_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM cars WHERE id = ?", (car_id,))


# ---------- settings ----------

def get_settings() -> dict:
    with connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    settings = dict(DEFAULT_SETTINGS)
    settings.update({r["key"]: r["value"] for r in rows})
    return settings


def set_setting(key: str, value: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
