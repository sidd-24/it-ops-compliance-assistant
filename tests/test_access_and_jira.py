"""Role-based access, the MCP server, the tool trace and the Jira connector."""
import asyncio
import importlib
import json

import httpx
import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent import ComplianceAssistant, extract_tool_trace
from app.audit import recent_entries
from itops import jira
from itops.db import connect
from itops.policy import ROLE_TOOLS, allowed_tools

# ─── Policy ────────────────────────────────────────────────────────────────────


def test_only_auditor_can_run_sql():
    assert [role for role, tools in ROLE_TOOLS.items() if "query_database" in tools] == ["auditor"]


def test_auditor_cannot_create_drafts_and_viewer_is_assets_only():
    assert "draft_remediation_ticket" not in allowed_tools("auditor")
    assert allowed_tools("viewer") == {"list_assets", "get_asset", "expiring_assets"}


def test_unknown_role_rejected():
    with pytest.raises(ValueError):
        allowed_tools("admin")


# ─── MCP server registers and enforces only the role's tools ───────────────────

def load_server(monkeypatch, role):
    monkeypatch.setenv("ITOPS_ROLE", role)
    import mcp_server.server as server
    return importlib.reload(server)


@pytest.mark.parametrize("role", list(ROLE_TOOLS))
def test_server_registers_exactly_the_role_tools(monkeypatch, db_path, role):
    server = load_server(monkeypatch, role)
    registered = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert registered == ROLE_TOOLS[role]


def test_server_refuses_tool_outside_role_even_if_called_directly(monkeypatch, db_path):
    server = load_server(monkeypatch, "viewer")
    result = json.loads(server.query_database("SELECT * FROM owners"))
    assert result["success"] is False and "not permitted" in result["error"]


def test_server_tool_returns_data(monkeypatch, db_path):
    server = load_server(monkeypatch, "compliance_officer")
    result = json.loads(server.control_coverage("A.8.8"))
    assert result["success"] and result["count"] == 1 and "as_of" in result


@pytest.mark.parametrize("role, sees_findings", [("viewer", False), ("it_ops", True)])
def test_get_asset_hides_findings_from_roles_without_access_to_them(monkeypatch, db_path, role, sees_findings):
    with connect(db_path) as connection:
        asset_id = connection.execute("SELECT asset_id FROM compliance_issues WHERE status != 'Closed'").fetchone()[0]
    result = json.loads(load_server(monkeypatch, role).get_asset(asset_id))["results"]
    assert result["asset_id"] == asset_id and ("open_findings" in result) == sees_findings


def test_long_results_are_cut_but_the_count_is_right(monkeypatch, db_path):
    server = load_server(monkeypatch, "viewer")
    monkeypatch.setattr(server, "MAX_ROWS", 10)
    result = json.loads(server.list_assets())
    assert result["count"] == 60 and len(result["results"]) == 10 and "first 10 of 60" in result["note"]


def test_real_mcp_subprocess_exposes_viewer_tools(db_path):
    """Starts the actual stdio server process the agent uses."""
    tools = asyncio.run(ComplianceAssistant()._client_for("viewer").get_tools())
    assert {t.name for t in tools} == ROLE_TOOLS["viewer"]


# ─── Tool trace shown in the UI and written to the audit log ───────────────────

def test_extract_tool_trace_only_covers_latest_question():
    messages = [
        HumanMessage("old question"),
        AIMessage("", tool_calls=[{"name": "list_assets", "args": {}, "id": "old"}]),
        ToolMessage(json.dumps({"success": True, "count": 60}), tool_call_id="old"),
        HumanMessage("which findings are overdue?"),
        AIMessage("", tool_calls=[{"name": "overdue_remediations", "args": {}, "id": "a"},
                                  {"name": "query_database", "args": {"sql": "x"}, "id": "b"}]),
        ToolMessage([{"type": "text", "text": json.dumps({"success": True, "count": None})}], tool_call_id="a"),
        ToolMessage(json.dumps({"success": False, "error": "not permitted"}), tool_call_id="b"),
        AIMessage("Nine findings are overdue."),
    ]
    trace = extract_tool_trace(messages)
    assert [t["tool"] for t in trace] == ["overdue_remediations", "query_database"]
    assert trace[0]["success"] and not trace[1]["success"] and trace[1]["error"] == "not permitted"


class ScriptedLLM(GenericFakeChatModel):
    """Asks for one tool call, then fails like a rate-limited provider."""

    def bind_tools(self, tools, **kwargs):
        return self


def test_tool_calls_are_audited_even_if_the_llm_fails_afterwards(db_path):
    def replies():
        yield AIMessage("", tool_calls=[{"name": "expiring_assets", "args": {"within_days": 30}, "id": "a"}])
        raise RuntimeError("rate limit")

    with pytest.raises(RuntimeError):
        asyncio.run(ComplianceAssistant(model=ScriptedLLM(messages=replies())).run("What expires?", "viewer", "s1"))
    entries = recent_entries()
    assert [(e["tool"], e["role"], e["success"]) for e in entries] == [("expiring_assets", "viewer", 1)]
    assert entries[0]["result_count"] > 0


# ─── Jira Cloud connector (recorded responses, no network) ─────────────────────

PAGE_1 = {"issues": [{"key": "CLOUD-1", "fields": {
    "summary": "Fix autoscaling", "issuetype": {"name": "Bug"}, "priority": {"name": "High"},
    "status": {"name": "Done"}, "created": "2026-06-01T09:00:00.000+0200",
    "resolutiondate": "2026-06-03T10:00:00.000+0200", "duedate": "2026-06-05",
    "assignee": {"displayName": "Anna Becker"}, "project": {"key": "CLOUD"}}}],
    "nextPageToken": "abc"}   # isLast is optional
PAGE_2 = {"issues": [{"key": "CLOUD-2", "fields": {
    "summary": "No priority set", "issuetype": {"name": "Task"}, "priority": None,
    "status": {"name": "To Do"}, "created": "2026-06-10T09:00:00.000+0200",
    "resolutiondate": None, "duedate": None, "assignee": None, "project": {"key": "CLOUD"}}}],
    "isLast": True}


def mock_jira():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path == "/rest/api/3/search/jql"   # the current endpoint, not the removed /search
        return httpx.Response(200, json=PAGE_2 if request.url.params.get("nextPageToken") == "abc" else PAGE_1)

    client = jira.JiraCloudClient("https://example.atlassian.net", "me@example.com", "token",
                                  transport=httpx.MockTransport(handler))
    return client, calls


def test_jira_search_follows_next_page_token():
    client, calls = mock_jira()
    issues = client.search('project in ("CLOUD")')
    assert [i["key"] for i in issues] == ["CLOUD-1", "CLOUD-2"]
    assert len(calls) == 2


def test_jira_sync_asks_for_old_open_tickets_too(empty_db):
    client, calls = mock_jira()
    jira.sync(empty_db, client, ["cloud"], days=30)
    assert "(updated >= -30d OR resolution IS EMPTY)" in calls[0].url.params["jql"]


def test_jira_issue_without_priority_does_not_crash():
    row = jira.to_ticket_row(PAGE_2["issues"][0])
    assert row[0] == "CLOUD-2" and row[4] is None and row[9] is None


def test_jira_sync_replaces_project_tickets(empty_db):
    empty_db.execute("INSERT INTO tickets VALUES ('CLOUD-99', 'CLOUD', 'old demo', 'Task', 'Low', 'Done', '2026-01-01', NULL, NULL, NULL)")
    client, _ = mock_jira()
    assert jira.sync(empty_db, client, ["cloud"]) == 2
    keys = [r[0] for r in empty_db.execute("SELECT ticket_key FROM tickets ORDER BY ticket_key")]
    assert keys == ["CLOUD-1", "CLOUD-2"]
