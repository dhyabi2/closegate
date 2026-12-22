# OrmAI database MCP server + closegate tool-gate example

An offline example pairing an [OrmAI](https://github.com/neul-labs/ormai)-shaped SQLite MCP server (`ormai_server.py` + `ledger_models.py`) with `hooks/closegate_gate_hook.py` and `examples/ormai-ledger/tool-gate.yaml`.

## What each side enforces

- **OrmAI** controls **data access**: field masking, tenant scoping, row limits, and whether writes are enabled on the wrapped SQL models.
- **closegate** controls **write governance**: materiality thresholds (`data.amount`), always-human accounts (`data.account`, e.g. `1030`), mandatory human approval on updates, and default-deny on deletes/bulk updates.
- **Separate audit logs:** OrmAI's own audit log and closegate's append-only `audit_events` log are **separate**; every gated tool decision lands in closegate's `audit_events` with the verbatim policy clause.

## Design notes in `tool-gate.yaml`

- **Single `amount` field on `db.create`:** `tool-gate.yaml` reads one amount path (`data.amount`). A schema with separate `debit` and `credit` columns would let a large credit pass on a zero debit unless `require_approval: true` is set. Any `db.create` on a model without `data.amount` (such as `Vendor`) is denied (`AMOUNT_UNREADABLE`), not waved through.
- **`require_approval: true` on `db.update`:** The gate only sees `tool_input`, and an update's `data` need not repeat the stored row's `account`, so `require_approval: true` prevents an amount change on an existing `1030` row from bypassing the account rule.
- **`?` separator in `mcp__ormai__db?query`:** Harnesses may pass `mcp__ormai__db.query` or rewrite `.` to `_` (`mcp__ormai__db_query`); `?` matches both.

## Run locally

```bash
uv run closegate-engine toolgate check examples/ormai-ledger/tool-gate.yaml
bash examples/ormai-ledger/e2e.sh
```
