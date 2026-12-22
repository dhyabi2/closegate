#!/usr/bin/env bash
# End-to-end check of the closegate PreToolUse hook in front of an OrmAI
# database MCP server (offline, no API key or network required).
#
#   examples/ormai-ledger/e2e.sh
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HERE="$REPO/examples/ormai-ledger"
WORK="$(mktemp -d)"
PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
ENGINE=(uv run --project "$REPO" --frozen closegate-engine)

export CLOSEGATE_DB_PATH="$WORK/recon.db"
export CLOSEGATE_TOOL_GATE_MAP="$HERE/tool-gate.yaml"
export CLOSEGATE_HOOK_TOOLS='^mcp__ormai__'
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
  printf '%-18s exit %s  %s\n' "$1" "$rc" "$(head -c 400 "$WORK/err")"
  [ "$rc" = "$2" ] || { echo "FAIL: expected exit $2"; exit 1; }
}

echo "== gate up at $CLOSEGATE_GATE_URL"
hook read-query 0
hook create-small 0
hook create-large 2
hook create-1030 2
hook create-vendor 2
hook update-line 2
hook delete-line 2

RID="$("${ENGINE[@]}" toolgate pending --json | python3 -c 'import json,sys; print([r["request_id"] for r in json.load(sys.stdin) if r["tool_input"].get("data",{}).get("amount") == 25000.0][0])')"
echo "== human approves $RID"
CLOSEGATE_ACTOR_ID=human:controller "${ENGINE[@]}" toolgate approve "$RID" \
  --rationale "Verified invoice INV-7781 against vendor statement"
hook create-large 0
hook create-large 2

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
hook read-query 2
echo "local hook log: $(wc -l <"$CLOSEGATE_HOOK_LOG") row(s)"
echo "OK"
