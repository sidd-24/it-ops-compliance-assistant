"""API tests with a stub in place of the LLM agent, so no API key is needed."""
import groq
import httpx
import pytest
from fastapi.testclient import TestClient

import app.api as api
from app.audit import recent_entries, record_tool_calls


class StubAssistant:
    def __init__(self, error: Exception | None = None):
        self.error = error
        self.calls = []

    async def run(self, message, role, session_id):
        self.calls.append((message, role, session_id))
        if self.error:
            raise self.error
        return {
            "answer": "Two assets expire this month.",
            "tools_used": [{"tool": "expiring_assets", "arguments": {"within_days": 30},
                            "success": True, "result_count": 2, "error": None}],
        }


@pytest.fixture
def client(db_path, monkeypatch):
    stub = StubAssistant()
    monkeypatch.setattr(api, "assistant", stub)
    with TestClient(api.app) as c:
        c.stub = stub
        yield c


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_roles_lists_tools(client):
    roles = client.get("/roles").json()
    assert "query_database" in roles["auditor"]["tools"]
    assert "query_database" not in roles["viewer"]["tools"]


def test_chat_uses_header_role_and_returns_trace(client):
    response = client.post("/chat", json={"message": "What expires soon?", "session_id": "s1"},
                           headers={"X-Role": "it_ops"})
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "it_ops" and body["tools_used"][0]["tool"] == "expiring_assets"
    assert client.stub.calls == [("What expires soon?", "it_ops", "s1")]


def test_chat_defaults_to_least_privileged_role(client):
    assert client.post("/chat", json={"message": "hi"}).json()["role"] == "viewer"


def test_unknown_role_rejected(client):
    assert client.post("/chat", json={"message": "hi"}, headers={"X-Role": "admin"}).status_code == 422


TOOL_CALL = {"tool": "expiring_assets", "arguments": {}, "success": True, "result_count": 2}


def test_audit_entries_do_not_contain_the_question_text(db_path):
    record_tool_calls("s2", "compliance_officer", "Secret question about Anna", [TOOL_CALL])
    entry = recent_entries(1)[0]
    assert entry["session_id"] == "s2" and entry["role"] == "compliance_officer"
    assert entry["tool"] == "expiring_assets" and entry["result_count"] == 2
    assert "Secret" not in str(entry) and len(entry["message_sha256"]) == 64


def test_audit_log_only_for_auditor(client):
    record_tool_calls("s1", "viewer", "q", [TOOL_CALL])
    assert client.get("/audit", headers={"X-Role": "it_ops"}).status_code == 403
    entries = client.get("/audit", headers={"X-Role": "auditor"}).json()
    assert entries and entries[0]["tool"] == "expiring_assets"


def _groq_error(cls, status):
    request = httpx.Request("POST", "https://api.groq.com")
    return cls("error", response=httpx.Response(status, request=request), body=None)


@pytest.mark.parametrize("error, status", [
    (_groq_error(groq.AuthenticationError, 401), 502),
    (_groq_error(groq.RateLimitError, 429), 429),
    (RuntimeError("database password is hunter2"), 500),
])
def test_errors_are_mapped_and_not_leaked(client, error, status):
    client.stub.error = error
    response = client.post("/chat", json={"message": "hi"})
    assert response.status_code == status
    assert "hunter2" not in response.text
