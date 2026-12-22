# Generic JSON webhook notifier (with m9m example)

`JsonWebhookNotifier` implements `closegate_engine.notifiers.ApprovalNotifier` and POSTs plain JSON envelopes (`{"event": "approval.notify" | "escalation.notify", "payload": {...}}`) to any HTTPS/HTTP URL configured in `CLOSEGATE_NOTIFY_WEBHOOK_URL`.

## Security boundary (notification only)

- **The receiver only forwards notifications.** It renders the message and deeplink back to closegate so a human can review and act in closegate under their own identity (where the distinct-actor SoD check runs).
- **The m9m workflow has no closegate credentials and no node that calls closegate.** It cannot call MCP tools, the agent API, or `toolgate approve`, and it cannot approve anything.

## Payload fields exposed to the receiver

The JSON `payload` includes the envelope fields from `envelope_to_payload()` / `escalation_to_payload()`, including `amount`, `currency`, `rule_text` (or `reason`), `requested_by` (or `escalated_by`), `tier`, `summary`, and `deeplink_url`. Whatever endpoint receives the webhook receives those fields.

## Running with m9m locally

1. Install and start [m9m](https://github.com/neul-labs/m9m) (optional external binary; never imported by closegate), and import `examples/json-webhook-notifier/m9m/closegate-notify.json`.
2. Register the webhook in m9m with `authType: "apiKey"` (m9m validates the `X-API-Key` header in constant time):

```bash
curl -X POST http://127.0.0.1:8080/api/v1/webhooks \
  -H 'Content-Type: application/json' \
  -d '{
    "path": "closegate-notify",
    "method": "POST",
    "workflowId": "closegate-notify-forwarder",
    "authType": "apiKey",
    "authData": { "apiKey": "replace-with-shared-secret" }
  }'
```

3. Run the closegate demo against m9m:

```bash
export CLOSEGATE_NOTIFY_WEBHOOK_URL="http://127.0.0.1:8080/webhook/closegate-notify"
export CLOSEGATE_NOTIFY_WEBHOOK_KEY="replace-with-shared-secret"
uv run python examples/json-webhook-notifier/demo.py
```

## Smoke test (no m9m or network required)

```bash
uv run python examples/json-webhook-notifier/smoke_test.py
```
