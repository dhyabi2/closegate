#!/usr/bin/env bash
# End-to-end check of the closegate PreToolUse hook for simulated event-contract orders.
#
# Starts `closegate-engine mcp serve --transport http` on a free loopback port
# with examples/event-contract-hook/tool-gate.yaml, pipes each payload in payloads/
# through hooks/closegate_gate_hook.py, approves the held large order as a human
# actor, retries it, checks the audit rows, and verifies fail-closed behaviour when
# the gate stops. No API key, real venue, or network access is needed.
#
#   examples/event-contract-hook/e2e.sh
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HERE="$REPO/examples/event-contract-hook"
WORK="$(mktemp -d)"
PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
ENGINE=(uv run --project "$REPO" --frozen closegate-engine)

export CLOSEGATE_DB_PATH="$WORK/recon.db"
export CLOSEGATE_TOOL_GATE_MAP="$HERE/tool-gate.yaml"
export CLOSEGATE_HOOK_TOOLS='^(mcp__venue__|mcp__eventindex__)'
export CLOSEGATE_HOOK_ACTOR_ID='llm:claude-code'
export CLOSEGATE_GATE_URL="http://127.0.0.1:$PORT"
export CLOSEGATE_HOOK_LOG="$WORK/hook-decisions.jsonl"

"${ENGINE[@]}" mcp serve --transport http --port "$PORT" >"$WORK/gate.log" 2>&1 &
GATE=$!
trap 'kill $GATE 2>/dev/null || true; rm -rf "$WORK"' EXIT
for _ in $(seq 60); do
  curl -fsS "$CLOSEGATE_GATE_URL/healthz" >/dev/null 2>&1 && break
  sleep 0.5
done

hook() {  # hook <payload name> <expected exit code>
  local rc=0
  python3 "$REPO/hooks/closegate_gate_hook.py" <"$HERE/payloads/$1.json" 2>"$WORK/err" || rc=$?
  printf '%-20s exit %s  %s\n' "$1" "$rc" "$(head -c 400 "$WORK/err")"
  [ "$rc" = "$2" ] || { echo "FAIL: expected exit $2"; exit 1; }
}

echo "== gate up at $CLOSEGATE_GATE_URL"
hook order-small 0
hook order-large 2
hook withdraw-funds 2
hook cancel-all 2

RID="$("${ENGINE[@]}" toolgate pending --json | python3 -c 'import json,sys; print([r["request_id"] for r in json.load(sys.stdin) if r["tool_name"].endswith("place_order")][0])')"
echo "== human approves $RID"
CLOSEGATE_ACTOR_ID=human:risk-officer "${ENGINE[@]}" toolgate approve "$RID" \
  --rationale "Within desk event-contract limit for EC-DEMO-2026-YES"
hook order-large 0
hook order-large 2

echo "== audit rows"
python3 - "$CLOSEGATE_DB_PATH" <<'PY'
import json, sqlite3, sys
cx = sqlite3.connect(sys.argv[1])
for id_, actor, kind, payload in cx.execute(
    "SELECT id, actor_id, event_type, payload_json FROM audit_events "
    "WHERE event_type LIKE 'TOOL_CALL_%' ORDER BY id"
):
    p = json.loads(payload)
    print(f"{id_:>4}  {actor:<18} {kind:<28} {p.get('tool_name')}  {p.get('reason')}")
PY

echo "== gate down"
kill "$GATE"; wait "$GATE" 2>/dev/null || true
hook order-small 2
echo "local hook log: $(wc -l <"$CLOSEGATE_HOOK_LOG") row(s)"
echo "OK"
