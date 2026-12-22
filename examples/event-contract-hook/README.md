# Event-contract order tool-gate example

An offline, deterministic example that puts `hooks/closegate_gate_hook.py` in front of a simulated event-contract MCP server (`venue`) and a read-only `eventindex` pre-trade check, with no real venue, API key, or network access.

## What this example shows

- **Read-only discovery & compliance checks pass (`effect: read`):** `mcp__venue__list_markets`, `mcp__venue__get_orderbook`, and `mcp__eventindex__check_order_compliance`.
- **Materiality gating on orders (`effect: write`, `amount: notional_usd`):** `order-small.json` (`notional_usd: 250.0`) is allowed (`exit 0`), while `order-large.json` (`notional_usd: 25000.0`) exceeds the policy materiality threshold and is held for human approval (`exit 2`).
- **Always-held transfers (`require_approval: true`):** `withdraw-funds.json` is held for a human regardless of amount (`exit 2`).
- **Default-deny wildcard (`mcp__venue__*`):** `cancel-all.json` is denied (`exit 2`).
- **Human approval & audit trail:** A `human:` actor approves the held order once, the retry succeeds (`exit 0`), a second retry is held again (`exit 2`), and every decision + reason code is recorded in `audit_events`.

## What this example does NOT catch

- **Self-reported notional:** Gating on `notional_usd` trusts the agent to report `notional_usd` accurately in `tool_input` rather than recomputing `quantity * limit_price` or fetching live market prices.
- **Order splitting (smurfing):** Splitting one large order into multiple small orders below the materiality threshold is not caught today because each tool call is evaluated independently without rolling-window sums (tracked in [closegate #113](https://github.com/esploro-group/closegate/issues/113)).

## Run locally

```bash
uv run closegate-engine toolgate check examples/event-contract-hook/tool-gate.yaml
bash examples/event-contract-hook/e2e.sh
```
