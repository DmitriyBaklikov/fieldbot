import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    id INTEGER PRIMARY KEY, full_name TEXT NOT NULL, phone TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('worker','foreman','chief')),
    vinolog_id TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS accounts (
    platform TEXT, remote_id TEXT, profile_id INTEGER REFERENCES profiles(id),
    client INTEGER NOT NULL DEFAULT 0, private_chat INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(platform,remote_id)
);
CREATE TABLE IF NOT EXISTS codes (
    digest TEXT PRIMARY KEY, purpose TEXT NOT NULL, value TEXT NOT NULL,
    expiry INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS registration_resets (
    platform TEXT NOT NULL, remote_id TEXT NOT NULL,
    profile_id INTEGER NOT NULL UNIQUE REFERENCES profiles(id),
    PRIMARY KEY(platform,remote_id)
);
CREATE TABLE IF NOT EXISTS registration_claims (
    code_digest TEXT PRIMARY KEY, platform TEXT NOT NULL, remote_id TEXT NOT NULL,
    UNIQUE(platform,remote_id)
);
CREATE TABLE IF NOT EXISTS shifts (
    day TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'pending'
        CHECK(state IN ('pending','open','closed')),
    foreman_id INTEGER REFERENCES profiles(id),
    forecast TEXT, forecast_at TEXT, checked_at TEXT
);
CREATE TABLE IF NOT EXISTS reservations (
    day TEXT REFERENCES shifts(day), profile_id INTEGER REFERENCES profiles(id),
    state TEXT NOT NULL CHECK(state IN ('booked','queued')),
    queue_order INTEGER NOT NULL, PRIMARY KEY(day,profile_id)
);
CREATE TABLE IF NOT EXISTS reports (
    day TEXT, revision INTEGER, snapshot TEXT NOT NULL, fingerprint TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('draft','approved','superseded')),
    approved_at TEXT, PRIMARY KEY(day,revision)
);
CREATE TABLE IF NOT EXISTS shift_details (
    day TEXT PRIMARY KEY REFERENCES shifts(day), meeting_place TEXT NOT NULL DEFAULT '',
    meeting_time TEXT NOT NULL DEFAULT '', work_comment TEXT NOT NULL DEFAULT '',
    updated_by INTEGER REFERENCES profiles(id)
);
CREATE TABLE IF NOT EXISTS phone_links (
    id INTEGER PRIMARY KEY, platform TEXT NOT NULL, remote_id TEXT NOT NULL,
    profile_id INTEGER NOT NULL REFERENCES profiles(id), expiry INTEGER NOT NULL,
    UNIQUE(platform,remote_id)
);
CREATE TABLE IF NOT EXISTS dw_tenant_person_links (
    profile_id INTEGER NOT NULL REFERENCES profiles(id), tenant_id TEXT NOT NULL,
    dw_person_id TEXT NOT NULL, PRIMARY KEY(profile_id,tenant_id), UNIQUE(tenant_id,dw_person_id)
);
CREATE TABLE IF NOT EXISTS dw_person_links (
    profile_id INTEGER PRIMARY KEY REFERENCES profiles(id), dw_person_id TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outbox (
    key TEXT PRIMARY KEY, platform TEXT NOT NULL, remote_id TEXT NOT NULL,
    body TEXT NOT NULL, secret INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER DEFAULT 0, retry_at INTEGER DEFAULT 0,
    report_day TEXT, report_view TEXT
);
CREATE INDEX IF NOT EXISTS by_day_state ON reservations(day,state,queue_order);
CREATE INDEX IF NOT EXISTS report_delivery ON outbox(report_day,platform,remote_id);
"""

def connect(path):
    if path != ':memory:':
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    return db

def initialize(path):
    with open_db(path) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(SCHEMA)

@contextmanager
def open_db(path):
    db = connect(path)
    try:
        yield db
    finally:
        db.close()

@contextmanager
def atomic(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise

def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))

def setting(db, key, default=None):
    row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return row['value'] if row else default

def save_setting(db, key, value):
    db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
               (key, str(value)))
