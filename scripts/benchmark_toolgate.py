"""Benchmark ToolGate.decide() in-process and POST /gate/tool-call at 1k and 100k audit rows.

Usage:
    python scripts/benchmark_toolgate.py
    python scripts/benchmark_toolgate.py --rows 1000 100000 --iterations 100
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import tempfile
import time
from pathlib import Path

from closegate_engine.config import EngineSettings
from closegate_engine.mcp_server.transport import build_http_app
from closegate_engine.store import db as dbmod
from closegate_engine.toolgate import ToolCall, ToolGate, load_map
from starlette.testclient import TestClient

REPO = Path(__file__).resolve().parent.parent
EXAMPLE_MAP = REPO / "examples" / "harness-hook" / "tool-gate.yaml"


def _percentile(sorted_ms: list[float], pct: float) -> float:
    idx = min(len(sorted_ms) - 1, max(0, int(round((pct / 100.0) * (len(sorted_ms) - 1)))))
    return sorted_ms[idx]


def _seed_audit_rows(db_path: Path, count: int) -> None:
    cx = dbmod.connect(db_path)
    try:
        dbmod.apply_schema(cx)
        cx.execute(
            "INSERT OR IGNORE INTO actors(id, kind, display_name) VALUES (?, ?, ?)",
            ("llm:bench", "llm", "llm:bench"),
        )
        rows = [
            (
                "2026-01-01T00:00:00+00:00",
                "llm:bench",
                None,
                "TOOL_CALL_APPROVAL_REQUIRED" if i % 5 == 0 else "TOOL_CALL_ALLOWED",
                None,
                json.dumps(
                    {
                        "tool_name": "mcp__ledger__post_journal"
                        if i % 5 == 0
                        else "mcp__ledger__list_accounts",
                        "fingerprint": f"fp_{i}",
                        "request_id": f"tcr_{i:012x}" if i % 5 == 0 else None,
                        "reason": "MATERIALITY_OVER_THRESHOLD" if i % 5 == 0 else "READ_ONLY_TOOL",
                    }
                ),
            )
            for i in range(count)
        ]
        with dbmod.tx(cx):
            cx.executemany(
                "INSERT INTO audit_events(ts, actor_id, session_id, event_type, rationale, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
    finally:
        cx.close()


def _bench_in_process(
    db_path: Path, iterations: int, tool_name: str, tool_input: dict
) -> tuple[float, float]:
    settings = EngineSettings(db_path=db_path, tool_gate_map=EXAMPLE_MAP)
    call = ToolCall(tool_name=tool_name, tool_input=tool_input, actor_id="llm:bench")
    samples: list[float] = []
    with ToolGate(settings, load_map(EXAMPLE_MAP)) as gate:
        gate.decide(call)  # warm up shared connection & schema
        for _ in range(iterations):
            t0 = time.perf_counter()
            gate.decide(call)
            samples.append((time.perf_counter() - t0) * 1000.0)
    samples.sort()
    return _percentile(samples, 50), _percentile(samples, 99)


def _bench_http(
    db_path: Path, iterations: int, tool_name: str, tool_input: dict
) -> tuple[float, float]:
    settings = EngineSettings(db_path=db_path, tool_gate_map=EXAMPLE_MAP)
    client = TestClient(build_http_app(settings))
    body = {"tool_name": tool_name, "tool_input": tool_input}
    headers = {"X-Actor-Id": "llm:bench"}
    samples: list[float] = []
    client.post("/gate/tool-call", json=body, headers=headers)  # warm up
    for _ in range(iterations):
        t0 = time.perf_counter()
        resp = client.post("/gate/tool-call", json=body, headers=headers)
        assert resp.status_code == 200
        samples.append((time.perf_counter() - t0) * 1000.0)
    samples.sort()
    return _percentile(samples, 50), _percentile(samples, 99)


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(
        description="Benchmark ToolGate.decide() and POST /gate/tool-call."
    )
    parser.add_argument("--rows", type=int, nargs="+", default=[1000, 100_000])
    parser.add_argument("--iterations", type=int, default=100)
    args = parser.parse_args()

    print(
        f"System: {platform.system()} {platform.release()} | Python {platform.python_version()} | CPUs: {os.cpu_count()}"
    )
    print("| Audit rows | Path | Case | p50 (ms) | p99 (ms) |")
    print("|---:|---|---|---:|---:|")

    cases = [
        ("allow", "mcp__ledger__list_accounts", {}),
        (
            "approval_check",
            "mcp__ledger__post_journal",
            {"lines": [{"account": "2010", "debit": 25000.0}], "memo": "bench"},
        ),
    ]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for row_count in args.rows:
            for case_name, tool_name, tool_input in cases:
                db_in = Path(tmp) / f"in_{row_count}_{case_name}.db"
                _seed_audit_rows(db_in, row_count)
                p50, p99 = _bench_in_process(db_in, args.iterations, tool_name, tool_input)
                print(
                    f"| {row_count:,} | `ToolGate.decide()` | {case_name} | {p50:.2f} | {p99:.2f} |"
                )

                db_http = Path(tmp) / f"http_{row_count}_{case_name}.db"
                _seed_audit_rows(db_http, row_count)
                p50_h, p99_h = _bench_http(db_http, args.iterations, tool_name, tool_input)
                print(
                    f"| {row_count:,} | `POST /gate/tool-call` | {case_name} | {p50_h:.2f} | {p99_h:.2f} |"
                )


if __name__ == "__main__":
    main()
