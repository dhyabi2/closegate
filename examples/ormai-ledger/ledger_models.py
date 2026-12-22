"""Minimal SQLite ledger schema and seed helper for the OrmAI example."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS journal_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    amount REAL NOT NULL,
    memo TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vendors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL
);
"""


def seed_ledger(db_path: Path) -> Path:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    cx = sqlite3.connect(db_path)
    try:
        cx.executescript(SCHEMA)
        if cx.execute("SELECT COUNT(*) FROM journal_lines").fetchone()[0] == 0:
            cx.executemany(
                "INSERT INTO journal_lines (account, amount, memo) VALUES (?, ?, ?)",
                [
                    ("6100", 420.0, "Office supplies"),
                    ("1030", 1500.0, "Customer funds settlement"),
                ],
            )
        if cx.execute("SELECT COUNT(*) FROM vendors").fetchone()[0] == 0:
            cx.execute("INSERT INTO vendors (name) VALUES (?)", ("Acme Corp",))
        cx.commit()
    finally:
        cx.close()
    return db_path
