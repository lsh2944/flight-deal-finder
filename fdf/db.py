"""SQLite スキーマと接続。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import ROOT

DEFAULT_DB = ROOT / "data" / "fdf.sqlite"

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    route_id TEXT NOT NULL,
    started_at TEXT,
    ingested_at TEXT NOT NULL,
    file TEXT,
    accepted_fares INTEGER DEFAULT 0,
    accepted_sales INTEGER DEFAULT 0,
    rejected INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS fares (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    route_id TEXT NOT NULL,
    market TEXT NOT NULL,
    site TEXT NOT NULL,
    site_type TEXT NOT NULL,
    source_url TEXT NOT NULL,
    source_date TEXT,
    observed_at TEXT NOT NULL,
    confidence TEXT NOT NULL,
    trip TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT 'out',
    depart_date TEXT NOT NULL,
    return_date TEXT,
    itinerary_key TEXT,
    carriers TEXT NOT NULL,
    flight_nos TEXT,
    stops INTEGER NOT NULL,
    via TEXT,
    self_transfer INTEGER NOT NULL,
    segments_json TEXT NOT NULL,
    price REAL NOT NULL,
    currency TEXT NOT NULL,
    price_jpy REAL,
    baggage_included INTEGER,
    baggage_fee REAL,
    baggage_fee_jpy REAL,
    total_jpy REAL,
    fx_date TEXT,
    sale_id TEXT,
    warnings TEXT
);
CREATE INDEX IF NOT EXISTS idx_fares_route ON fares(route_id, observed_at);
CREATE TABLE IF NOT EXISTS sales (
    sale_id TEXT PRIMARY KEY,
    route_id TEXT NOT NULL,
    airline TEXT NOT NULL,
    name TEXT NOT NULL,
    market TEXT NOT NULL,
    sale_start TEXT,
    sale_end TEXT,
    travel_start TEXT,
    travel_end TEXT,
    covers_route INTEGER,
    from_price REAL,
    currency TEXT,
    from_price_jpy REAL,
    source_url TEXT NOT NULL,
    official INTEGER NOT NULL,
    status TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    verified_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    url TEXT PRIMARY KEY,
    airline TEXT NOT NULL,
    market TEXT NOT NULL,
    kind TEXT NOT NULL,
    last_ok_at TEXT,
    fail_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS fx_rates (
    date TEXT NOT NULL,
    currency TEXT NOT NULL,
    jpy_per_unit REAL NOT NULL,
    PRIMARY KEY (date, currency)
);
CREATE TABLE IF NOT EXISTS rejections (
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    ref TEXT,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS failures (
    run_id TEXT NOT NULL,
    target TEXT NOT NULL,
    reason TEXT NOT NULL
);
"""


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    if str(path) == ":memory:":
        target = ":memory:"
    else:
        p = Path(path) if path else DEFAULT_DB
        p.parent.mkdir(parents=True, exist_ok=True)
        target = str(p)
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn
