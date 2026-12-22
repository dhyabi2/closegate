"""Tool-call gate (closegate_engine.toolgate) and its HTTP route, POST /gate/tool-call."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from closegate_engine.config import EngineSettings
from closegate_engine.mcp_server.transport import build_http_app
from closegate_engine.store import db as dbmod
from closegate_engine.toolgate import (
    APPROVAL_TTL,
    ToolCall,
    ToolGate,
    ToolGateClient,
    ToolGateError,
    extract,
    load_map,
)
from closegate_policy.clock import fake_now
from starlette.testclient import TestClient

REPO = Path(__file__).resolve().parent.parent
EXAMPLE_MAP = REPO / "examples/harness-hook/tool-gate.yaml"
PAYLOADS = REPO / "examples/harness-hook/payloads"
AGENT = "llm:claude-code"


def _payload(name: str) -> dict:
    return json.loads((PAYLOADS / f"{name}.json").read_text())


def _call(name: str, actor: str = AGENT) -> ToolCall:
    p = _payload(name)
    return ToolCall(tool_name=p["tool_name"], tool_input=p["tool_input"], actor_id=actor)


@pytest.fixture
def gate(settings: EngineSettings) -> ToolGate:
    with ToolGate(settings, load_map(EXAMPLE_MAP)) as g:
        yield g


def _audit(settings: EngineSettings) -> list[dict]:
    cx = dbmod.connect(settings.db_path)
    try:
        rows = cx.execute(
            "SELECT id, actor_id, event_type, payload_json FROM audit_events "
            "WHERE event_type LIKE 'TOOL_CALL_%' ORDER BY id"
        ).fetchall()
        return [dict(r) | {"payload": json.loads(r["payload_json"])} for r in rows]
    finally:
        cx.close()


def test_extract_walks_lists_and_skips_missing():
    data = {"lines": [{"account": "1030"}, {"account": "2010"}, {"other": 1}], "amount": 5}
    assert extract(data, "lines[].account") == ["1030", "2010"]
    assert extract(data, "amount") == [5]
    assert extract(data, "missing.path") == []


def test_example_map_loads():
    gate_map = load_map(EXAMPLE_MAP)
    assert gate_map.rule_for("mcp__ledger__list_accounts").effect == "read"
    assert gate_map.rule_for("mcp__ledger__delete_journal").effect == "deny"
    assert gate_map.rule_for("mcp__bank__wire") is None


def test_bad_map_is_rejected(tmp_path: Path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("tools:\n  mcp__x__y:\n    effect: maybe\n")
    with pytest.raises(ToolGateError):
        load_map(bad)
    bad.write_text("tools:\n  mcp__x__y:\n    effect: write\n    amout: total\n")
    with pytest.raises(ToolGateError, match="unknown keys"):
        load_map(bad)


def test_small_journal_is_allowed_and_audited(gate, settings):
    decision = gate.decide(_call("journal-small"))
    assert decision.decision == "allow"
    rows = _audit(settings)
    assert [r["event_type"] for r in rows] == ["TOOL_CALL_ALLOWED"]
    assert rows[0]["id"] == decision.audit_id
    assert rows[0]["actor_id"] == AGENT
    assert rows[0]["payload"]["tool_name"] == "mcp__ledger__post_journal"


def test_journal_above_materiality_needs_a_human_with_the_verbatim_clause(gate, settings):
    decision = gate.decide(_call("journal-large"))
    assert decision.decision == "requires_human_approval"
    assert decision.reason == "MATERIALITY_OVER_THRESHOLD"
    assert decision.rule_text == (
        "Auto-confirm is NEVER permitted for matches above $10,000, "
        "regardless of match type or confidence."
    )
    assert decision.rule_source == "matching_spec.json#/constraint_hard_rules/0"
    assert "25000" in decision.detail
    assert decision.request_id and decision.request_id.startswith("tcr_")
    assert _audit(settings)[-1]["event_type"] == "TOOL_CALL_APPROVAL_REQUIRED"


def test_always_human_account_needs_a_human(gate):
    decision = gate.decide(_call("payment-customer-funds"))
    assert decision.decision == "requires_human_approval"
    assert decision.reason == "ACCOUNT_FORCED_HUMAN"
    assert "1030" in decision.detail


def test_map_require_approval(gate):
    call = ToolCall(
        tool_name="mcp__ledger__create_payment",
        tool_input={"vendor": "Acme", "amount": 50, "currency": "USD", "from_account": "1010"},
        actor_id=AGENT,
    )
    decision = gate.decide(call)
    assert (decision.decision, decision.reason) == (
        "requires_human_approval",
        "MAP_REQUIRES_APPROVAL",
    )


def test_denied_and_unmapped_tools(gate, settings):
    assert gate.decide(_call("delete-journal")).reason == "MAP_DENIES_TOOL"
    unmapped = gate.decide(ToolCall(tool_name="mcp__bank__wire", tool_input={}, actor_id=AGENT))
    assert (unmapped.decision, unmapped.reason) == ("deny", "UNMAPPED_TOOL")
    assert [r["event_type"] for r in _audit(settings)] == ["TOOL_CALL_DENIED"] * 2


def test_unreadable_amount_is_denied(gate):
    call = ToolCall(
        tool_name="mcp__ledger__post_journal",
        tool_input={"lines": [{"account": "6100", "debit": "lots"}]},
        actor_id=AGENT,
    )
    assert gate.decide(call).reason == "AMOUNT_UNREADABLE"


def test_only_llm_actors_and_no_map_means_deny(settings):
    gate = ToolGate(settings, load_map(EXAMPLE_MAP))
    human = gate.decide(_call("journal-small", actor="human:alice"))
    assert (human.decision, human.reason) == ("deny", "ACTOR_NOT_ALLOWED")
    odd = gate.decide(_call("journal-small", actor="root"))
    assert odd.decision == "deny"
    assert _audit(settings)[-1]["payload"]["asserted_actor"] == "root"
    no_map = ToolGate(settings).decide(_call("journal-small"))
    assert (no_map.decision, no_map.reason) == ("deny", "NO_TOOL_GATE_MAP")


def test_actor_in_tool_input_is_ignored(gate, settings):
    call = ToolCall(
        tool_name="mcp__ledger__post_journal",
        tool_input=_payload("journal-large")["tool_input"] | {"actor_id": "human:cfo"},
        actor_id=AGENT,
    )
    assert gate.decide(call).decision == "requires_human_approval"
    assert _audit(settings)[-1]["actor_id"] == AGENT


def test_approval_flow_is_single_use_and_bound_to_the_arguments(gate, settings):
    first = gate.decide(_call("journal-large"))
    again = gate.decide(_call("journal-large"))
    assert again.request_id == first.request_id  # same pending request, new audit row
    assert [r["request_id"] for r in gate.pending()] == [first.request_id]

    with pytest.raises(ToolGateError, match="human"):
        gate.approve(first.request_id, AGENT, "self-approval")
    with pytest.raises(ToolGateError, match="rationale"):
        gate.approve(first.request_id, "human:alice", " ")
    gate.approve(first.request_id, "human:alice", "Matches INV-7781, checked with AP")
    with pytest.raises(ToolGateError, match="already approved"):
        gate.approve(first.request_id, "human:bob", "twice")
    assert gate.pending() == []

    changed = _call("journal-large")
    changed.tool_input["lines"][0]["debit"] = 26000.0
    changed.tool_input["lines"][1]["credit"] = 26000.0
    assert gate.decide(changed).decision == "requires_human_approval"

    retry = gate.decide(_call("journal-large"))
    assert (retry.decision, retry.reason) == ("allow", "APPROVED_BY_HUMAN")
    assert gate.decide(_call("journal-large")).decision == "requires_human_approval"

    types = [r["event_type"] for r in _audit(settings)]
    assert types.count("TOOL_CALL_APPROVED") == 1
    allowed = [r for r in _audit(settings) if r["event_type"] == "TOOL_CALL_ALLOWED"]
    assert allowed[0]["payload"]["approval_request_id"] == first.request_id


def test_approval_expires(gate):
    start = datetime(2026, 4, 30, 12, 0, tzinfo=UTC)
    with fake_now(start):
        rid = gate.decide(_call("journal-large")).request_id
        gate.approve(rid, "human:alice", "ok")
    with fake_now(start + APPROVAL_TTL + timedelta(minutes=1)):
        assert gate.decide(_call("journal-large")).decision == "requires_human_approval"


def test_unknown_request_cannot_be_approved(gate):
    with pytest.raises(ToolGateError, match="No tool-call request"):
        gate.approve("tcr_nope", "human:alice", "ok")


# -- HTTP route -----------------------------------------------------------------


@pytest.fixture
def http(settings: EngineSettings) -> TestClient:
    settings.tool_gate_map = EXAMPLE_MAP
    return TestClient(build_http_app(settings))


def test_route_decides_with_actor_from_header(http):
    body = _payload("journal-large") | {"actor_id": "human:cfo"}
    r = http.post("/gate/tool-call", json=body, headers={"X-Actor-Id": AGENT})
    assert r.status_code == 200
    out = r.json()
    assert out["decision"] == "requires_human_approval"
    assert out["approve_command"].endswith(f'{out["request_id"]} --rationale "<why>"')


def test_route_rejects_missing_actor_and_bad_bodies(http):
    assert http.post("/gate/tool-call", json=_payload("journal-small")).status_code == 400
    headers = {"X-Actor-Id": AGENT}
    assert http.post("/gate/tool-call", json={"x": 1}, headers=headers).status_code == 400
    assert http.post("/gate/tool-call", content=b"{", headers=headers).status_code == 400


def test_route_needs_the_bearer_token_when_configured(settings):
    settings.tool_gate_map = EXAMPLE_MAP
    settings.mcp_auth_token = "s3cret"  # type: ignore[assignment]
    client = TestClient(build_http_app(EngineSettings.model_validate(settings.model_dump())))
    body = _payload("journal-small")
    headers = {"X-Actor-Id": AGENT}
    assert client.post("/gate/tool-call", json=body, headers=headers).status_code == 401
    headers["Authorization"] = "Bearer s3cret"
    assert client.post("/gate/tool-call", json=body, headers=headers).json()["decision"] == "allow"


def test_route_with_a_broken_map_answers_503(settings, tmp_path):
    broken = tmp_path / "broken.yaml"
    broken.write_text("nope")
    settings.tool_gate_map = broken
    client = TestClient(build_http_app(settings))
    r = client.post(
        "/gate/tool-call", json=_payload("journal-small"), headers={"X-Actor-Id": AGENT}
    )
    assert r.status_code == 503


def test_shared_connection_applies_schema_once(settings: EngineSettings, monkeypatch):
    calls = 0
    orig_apply = dbmod.apply_schema

    def counting_apply(cx):
        nonlocal calls
        calls += 1
        return orig_apply(cx)

    monkeypatch.setattr(dbmod, "apply_schema", counting_apply)
    with ToolGate(settings, load_map(EXAMPLE_MAP)) as g:
        for _ in range(5):
            assert g.decide(_call("journal-small")).decision == "allow"
    assert calls == 1


def test_http_and_in_process_decisions_are_identical(tmp_path: Path):
    s_direct = EngineSettings(db_path=tmp_path / "direct.db", tool_gate_map=EXAMPLE_MAP)
    s_http = EngineSettings(db_path=tmp_path / "http.db", tool_gate_map=EXAMPLE_MAP)
    inputs = [
        (_payload("journal-small"), AGENT),
        (_payload("journal-large"), AGENT),
        (_payload("payment-customer-funds"), AGENT),
        (_payload("delete-journal"), AGENT),
        ({"tool_name": "mcp__bank__wire", "tool_input": {"amount": 5}}, AGENT),
        (_payload("journal-small"), "human:alice"),
    ]
    http_client = TestClient(build_http_app(s_http))
    with ToolGate(s_direct, load_map(EXAMPLE_MAP)) as direct_gate:
        for body, actor in inputs:
            direct = direct_gate.decide(
                ToolCall(
                    tool_name=body["tool_name"],
                    tool_input=body["tool_input"],
                    actor_id=actor,
                )
            )
            resp = http_client.post(
                "/gate/tool-call",
                json={"tool_name": body["tool_name"], "tool_input": body["tool_input"]},
                headers={"X-Actor-Id": actor},
            )
            assert resp.status_code == 200
            http_out = resp.json()
            assert http_out["decision"] == direct.decision
            assert http_out["reason"] == direct.reason
            assert http_out["rule_text"] == direct.rule_text
            assert http_out["rule_source"] == direct.rule_source
            assert http_out["detail"] == direct.detail
            assert bool(http_out.get("request_id")) == bool(direct.request_id)


def test_toolgate_client_parses_response_and_errors(monkeypatch):
    import io
    import urllib.error
    from email.message import Message

    seen: dict[str, object] = {}

    class FakeResp:
        def __init__(self, payload: dict) -> None:
            self._data = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

    def fake_urlopen(req, timeout=10.0):
        seen["url"] = req.full_url
        seen["actor"] = req.get_header("X-actor-id")
        seen["auth"] = req.get_header("Authorization")
        return FakeResp(
            {
                "decision": "allow",
                "reason": "WITHIN_POLICY",
                "rule_text": "No rule requires a human for this call.",
                "rule_source": "system",
                "detail": "",
                "audit_id": 7,
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = ToolGateClient("http://127.0.0.1:8001", AGENT, auth_token="tok")
    dec = client.decide("mcp__ledger__post_journal", {"amount": 10})
    assert dec.decision == "allow"
    assert dec.reason == "WITHIN_POLICY"
    assert dec.audit_id == 7
    assert seen["url"] == "http://127.0.0.1:8001/gate/tool-call"
    assert seen["actor"] == AGENT
    assert seen["auth"] == "Bearer tok"

    def fail_urlopen(req, timeout=10.0):
        raise urllib.error.HTTPError(
            req.full_url, 503, "Unavailable", Message(), io.BytesIO(b'{"error":"down"}')
        )

    monkeypatch.setattr("urllib.request.urlopen", fail_urlopen)
    with pytest.raises(ToolGateError, match="HTTP 503"):
        client.decide("mcp__ledger__post_journal", {"amount": 10})


def test_multi_thread_use_and_close(settings: EngineSettings):
    from concurrent.futures import ThreadPoolExecutor

    g = ToolGate(settings, load_map(EXAMPLE_MAP))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: g.decide(_call("journal-small")).decision, range(4)))
    assert results == ["allow"] * 4
    g.close()
    assert g.decide(_call("journal-small")).decision == "allow"
    g.close()


def test_toolgate_client_rejects_non_http_schemes():
    for bad in ("file:///etc/passwd", "ftp://example.com/gate", "not-a-url"):
        with pytest.raises(ToolGateError, match="http:// or https://"):
            ToolGateClient(bad, AGENT)
