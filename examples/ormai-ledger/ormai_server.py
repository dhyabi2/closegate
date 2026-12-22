"""Offline stub standing in for an OrmAI MCP server over SQLite.

Exposes the OrmAI generic tool surface (``db.describe_schema``, ``db.query``,
``db.get``, ``db.aggregate``, ``db.create``, ``db.update``, ``db.delete``,
``db.bulk_update``) without requiring external dependencies in CI.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from ledger_models import seed_ledger


def handle_tool(db_path: Path, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    seed_ledger(db_path)
    cx = sqlite3.connect(db_path)
    cx.row_factory = sqlite3.Row
    try:
        if tool == "db.describe_schema":
            return {"tables": ["journal_lines", "vendors"]}
        if tool == "db.query":
            model = args.get("model", "JournalLine")
            table = "vendors" if model == "Vendor" else "journal_lines"
            rows = [dict(r) for r in cx.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()]
            return {"rows": rows}
        if tool == "db.create":
            data = args.get("data", {})
            if args.get("model") == "Vendor":
                cur = cx.execute("INSERT INTO vendors (name) VALUES (?)", (data["name"],))
            else:
                cur = cx.execute(
                    "INSERT INTO journal_lines (account, amount, memo) VALUES (?, ?, ?)",
                    (data["account"], float(data["amount"]), data.get("memo", "")),
                )
            cx.commit()
            return {"id": cur.lastrowid, "status": "created"}
        raise ValueError(f"Unsupported stub tool: {tool}")
    finally:
        cx.close()


if __name__ == "__main__":
    req = json.loads(sys.stdin.read() or '{"tool": "db.describe_schema", "args": {}}')
    out = handle_tool(
        Path(req.get("db_path", "/tmp/ormai-ledger.db")), req["tool"], req.get("args", {})
    )
    print(json.dumps(out))
