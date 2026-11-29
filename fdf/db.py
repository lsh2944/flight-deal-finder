"""SQLite スキーマと接続。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import ROOT

DEFAULT_DB = ROOT / "data" / "fdf.sqlite"

# 運賃は DB に蓄積しない(実行ごとに search_log/ に保存)。DB はセール履歴・セールページ URL・為替のみ。
# 旧版で作られた fares/runs/rejections/failures テーブルが残っていても使わない。
SCHEMA = """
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
