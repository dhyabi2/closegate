"""Smoke test for the generic JSON webhook notifier example (no m9m, no network).

Starts a local HTTP receiver, sets CLOSEGATE_NOTIFY_WEBHOOK_URL and
CLOSEGATE_NOTIFY_WEBHOOK_KEY, runs demo.run_demo against the real closegate
MCP server, and verifies both escalation.notify and approval.notify envelopes,
the X-API-Key header, non-2xx retry signaling, and the human-only SoD flow.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from closegate_engine.notifiers.base import ApprovalEnvelope

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "_shared"))

import demo  # noqa: E402
from closegate_local import prepare_demo_db  # noqa: E402
from webhook_notifier import JsonWebhookError, JsonWebhookNotifier  # noqa: E402

received: list[tuple[str | None, dict]] = []
force_status = 200


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        received.append((self.headers.get("X-API-Key"), json.loads(body)))
        self.send_response(force_status)
        self.end_headers()
        self.wfile.write(b'{"ok":true}' if force_status == 200 else b"error")

    def log_message(self, *args):
        pass


def main() -> int:
    global force_status
    server = HTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["CLOSEGATE_NOTIFY_WEBHOOK_URL"] = (
        f"http://127.0.0.1:{server.server_port}/webhook/closegate-notify"
    )
    os.environ["CLOSEGATE_NOTIFY_WEBHOOK_KEY"] = "demo-shared-key"
    try:
        with tempfile.TemporaryDirectory(prefix="closegate-smoke-json-webhook-") as tmp:
            db_path = prepare_demo_db(Path(tmp) / "recon.db")
            r = asyncio.run(demo.run_demo(db_path))

        assert r.agent_refusal.get("requires_human_approval") is True, r.agent_refusal
        assert r.agent_refusal["policy_violation"]["reason"] == "ACCOUNT_FORCED_HUMAN"
        assert r.outbox_counts == {"processed": 1, "failed": 0, "dead_letter": 0}, r.outbox_counts
        assert len(received) == 1, received

        api_key, msg = received[0]
        assert api_key == "demo-shared-key", api_key
        assert msg["event"] == "escalation.notify", msg
        payload = msg["payload"]
        assert payload["match_id"] == r.match_id, payload
        assert payload["escalated_to"] == demo.CONTROLLER, payload
        assert f"/matches/{r.match_id}" in payload["deeplink_url"], payload

        assert "cannot be resolved by llm:recon-agent" in r.agent_resolve_attempt["error"]
        assert r.controller_confirm.get("state") == "CONFIRMED", r.controller_confirm
        assert r.controller_resolve.get("status") == "RESOLVED_CONFIRM", r.controller_resolve
        trail = [(e["actor_id"], e["event_type"]) for e in r.audit]
        for step in [
            (demo.AGENT, "MATCH_ESCALATED"),
            (demo.CONTROLLER, "MATCH_CONFIRMED"),
            (demo.CONTROLLER, "ESCALATION_RESOLVED"),
        ]:
            assert step in trail, (step, trail)

        # Verify approval.notify payload shape and non-2xx error raising.
        notifier = JsonWebhookNotifier()
        assert notifier.health().healthy is True
        notifier.notify(
            ApprovalEnvelope(
                envelope_id="env_01",
                workflow="reconciliation",
                summary="Review match",
                deeplink_url=f"{demo.WEB_BASE_URL}/matches/{r.match_id}",
                rule_text="Always human for 1030",
                rule_source="policy.yaml#always_human",
                tier="T2",
                requested_by=demo.AGENT,
                amount=Decimal("1250.00"),
                currency="USD",
            )
        )
        assert received[1][1]["event"] == "approval.notify"
        assert received[1][1]["payload"]["amount"] == "1250.00"

        force_status = 502
        try:
            notifier.notify_escalation(
                __import__(
                    "closegate_engine.notifiers.base", fromlist=["EscalationEnvelope"]
                ).EscalationEnvelope(
                    escalation_id="esc_01",
                    match_id=r.match_id,
                    workflow="reconciliation",
                    escalated_by=demo.AGENT,
                    escalated_to=demo.CONTROLLER,
                    reason="test retry",
                    deeplink_url=f"{demo.WEB_BASE_URL}/matches/{r.match_id}",
                )
            )
            raise AssertionError("expected JsonWebhookError on HTTP 502")
        except JsonWebhookError:
            pass
    finally:
        server.shutdown()

    print("PASS json-webhook-notifier")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
