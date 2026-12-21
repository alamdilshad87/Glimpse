"""SQLite schema and helpers. One file: data/photofinder.db (WAL mode)."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import numpy as np

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS drives (
    id INTEGER PRIMARY KEY,
    volume_serial TEXT NOT NULL UNIQUE,
    volume_label TEXT,
    last_letter TEXT,
    added_at REAL, last_seen_at REAL
);
-- a photo folder on a drive that gets scanned (a drive can have several)
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    drive_id INTEGER NOT NULL REFERENCES drives(id),
    root_rel TEXT NOT NULL,
    added_at REAL,
    UNIQUE(drive_id, root_rel)
);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY,
    drive_id INTEGER NOT NULL REFERENCES drives(id),
    rel_path TEXT NOT NULL,              -- relative to the drive root
    size_bytes INTEGER, mtime REAL,
    quick_hash TEXT,
    width INTEGER, height INTEGER,
    taken_at TEXT, gps_lat REAL, gps_lon REAL, camera TEXT,
    status TEXT NOT NULL DEFAULT 'pending', -- pending/done/skipped/error/missing
    skip_reason TEXT,
    faces_done INTEGER DEFAULT 0, place_done INTEGER DEFAULT 0, text_done INTEGER DEFAULT 0,
    n_faces INTEGER DEFAULT 0,
    thumb_path TEXT,
    UNIQUE(drive_id, rel_path)
);
CREATE INDEX IF NOT EXISTS photos_status ON photos(status);
CREATE TABLE IF NOT EXISTS faces (
    id INTEGER PRIMARY KEY,
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    x1 REAL, y1 REAL, x2 REAL, y2 REAL,
    landmarks BLOB,
    det_score REAL,
    face_size REAL,
    emb BLOB NOT NULL,                   -- 512 x float32, L2-normalised
    person_id INTEGER
);
CREATE INDEX IF NOT EXISTS faces_photo ON faces(photo_id);
-- whole-photo fingerprints: kind = 'place' (DINOv2) or 'text' (CLIP)
CREATE TABLE IF NOT EXISTS image_embeddings (
    photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    model_version TEXT NOT NULL,
    emb BLOB NOT NULL,                   -- float32, L2-normalised
    PRIMARY KEY (photo_id, kind)
);
CREATE TABLE IF NOT EXISTS index_runs (
    id INTEGER PRIMARY KEY,
    started_at REAL, finished_at REAL,
    source_id INTEGER,
    files_seen INTEGER, new INTEGER, changed INTEGER, missing INTEGER,
    processed INTEGER, errors INTEGER, skipped INTEGER,
    seconds_ai REAL,
    settings TEXT
);
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS person_refs (
    id INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    emb BLOB NOT NULL,
    crop TEXT,                           -- small face picture (data URL) for display
    added_at REAL
);
-- v5: automatic face groups ("People" page); faces.person_id points here
CREATE TABLE IF NOT EXISTS clusters (
    id INTEGER PRIMARY KEY,
    name TEXT,
    size INTEGER,
    n_photos INTEGER,
    cover_face_id INTEGER,
    created_at REAL
);
CREATE INDEX IF NOT EXISTS faces_person ON faces(person_id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = Path(path or config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    # changes whenever the database is created anew (e.g. after forget-everything),
    # so the browser never shows a cached thumbnail of a reused photo id
    con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('generation', ?)", (f"{time.time_ns():x}",))
    con.commit()
    return con


def emb_to_blob(v: np.ndarray) -> bytes:
    return np.asarray(v, dtype=np.float32).tobytes()


def blob_to_emb(b: bytes) -> np.ndarray:
    return np.frombuffer(b, dtype=np.float32)


# ---------- drives & sources ----------

def upsert_drive(con, serial: str, label: str, letter: str) -> int:
    now = time.time()
    row = con.execute("SELECT id FROM drives WHERE volume_serial=?", (serial,)).fetchone()
    if row:
        con.execute(
            "UPDATE drives SET volume_label=?, last_letter=?, last_seen_at=? WHERE id=?",
            (label, letter, now, row["id"]),
        )
        return row["id"]
    cur = con.execute(
        "INSERT INTO drives(volume_serial, volume_label, last_letter, added_at, last_seen_at)"
        " VALUES (?,?,?,?,?)",
        (serial, label, letter, now, now),
    )
    return cur.lastrowid


def add_source(con, drive_id: int, root_rel: str) -> int:
    con.execute(
        "INSERT OR IGNORE INTO sources(drive_id, root_rel, added_at) VALUES (?,?,?)",
        (drive_id, root_rel, time.time()),
    )
    return con.execute(
        "SELECT id FROM sources WHERE drive_id=? AND root_rel=?", (drive_id, root_rel)
    ).fetchone()["id"]


def list_sources(con):
    return con.execute(
        "SELECT s.id, s.root_rel, d.id AS drive_id, d.volume_serial, d.volume_label, d.last_letter"
        " FROM sources s JOIN drives d ON d.id=s.drive_id ORDER BY s.id"
    ).fetchall()


def get_setting(con, key: str, default=None):
    r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(con, key: str, value) -> None:
    con.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", (key, str(value)))
