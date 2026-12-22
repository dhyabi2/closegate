"""End-to-end HITL demo: agent refused -> JSON webhook notified -> human approves."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from closegate_engine.notifiers import NotifierDispatcher
from closegate_engine.workers.outbox import OutboxWorker
from mcp.client.stdio import stdio_client

from mcp import ClientSession, StdioServerParameters

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "_shared"))

from closegate_local import (  # noqa: E402
    find_forced_human_match,
    prepare_demo_db,
    server_command,
    server_env,
)
from webhook_notifier import JsonWebhookNotifier  # noqa: E402

AGENT = "llm:recon-agent"
CONTROLLER = "human:controller"
WEB_BASE_URL = os.environ.get("CLOSEGATE_WEB_BASE_URL", "http://localhost:3000")


@dataclass
class DemoResult:
    match_id: str
    agent_refusal: dict
    escalation: dict
    outbox_counts: dict
    agent_resolve_attempt: dict
    controller_confirm: dict
    controller_resolve: dict
    audit: list[dict] = field(default_factory=list)


async def call(actor_id: str, db_path: Path, tool: str, args: dict) -> dict:
    """Open an MCP session as `actor_id`, call one tool, return its JSON."""
    command, cmd_args = server_command()
    params = StdioServerParameters(
        command=command, args=cmd_args, env=server_env(actor_id, db_path)
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        result = await session.call_tool(tool, args)
    text = result.content[0].text
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"error": text}


async def run_demo(db_path: Path) -> DemoResult:
    match = find_forced_human_match(db_path)
    match_id = match["id"]

    agent_refusal = await call(
        AGENT,
        db_path,
        "confirm_match",
        {"match_id": match_id, "rationale": "Exact match on amount and date"},
    )
    escalation = await call(
        AGENT,
        db_path,
        "escalate_match",
        {
            "match_id": match_id,
            "escalated_to": CONTROLLER,
            "reason": "Policy requires human controller approval for account 1030.",
        },
    )

    notifier = JsonWebhookNotifier()
    dispatcher = NotifierDispatcher(notifiers=[notifier])
    worker = OutboxWorker(db_path=db_path, dispatcher=dispatcher, max_attempts=3)
    outbox_counts = worker.drain()

    agent_resolve_attempt = await call(
        AGENT,
        db_path,
        "resolve_escalation",
        {
            "escalation_id": escalation["escalation_id"],
            "resolution": "RESOLVED_CONFIRM",
            "rationale": "Agent attempting self-resolution",
        },
    )
    controller_confirm = await call(
        CONTROLLER,
        db_path,
        "confirm_match",
        {"match_id": match_id, "rationale": "Reviewed statement and approved"},
    )
    controller_resolve = await call(
        CONTROLLER,
        db_path,
        "resolve_escalation",
        {
            "escalation_id": escalation["escalation_id"],
            "resolution": "RESOLVED_CONFIRM",
            "rationale": "Confirmed by controller",
        },
    )

    audit = await call(CONTROLLER, db_path, "query_audit", {"match_id": match_id, "limit": 50})
    return DemoResult(
        match_id=match_id,
        agent_refusal=agent_refusal,
        escalation=escalation,
        outbox_counts=outbox_counts,
        agent_resolve_attempt=agent_resolve_attempt,
        controller_confirm=controller_confirm,
        controller_resolve=controller_resolve,
        audit=audit["items"],
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="closegate-json-webhook-") as tmp:
        db_path = prepare_demo_db(Path(tmp) / "recon.db")
        r = asyncio.run(run_demo(db_path))
    print(f"match={r.match_id} outbox={r.outbox_counts} state={r.controller_confirm.get('state')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
