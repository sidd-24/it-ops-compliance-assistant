"""
MCP server exposing the IT operations and compliance tools.

Every server process works for exactly one role, which the agent passes in the
ITOPS_ROLE environment variable. The server registers only that role's
tools, and every tool checks the role again before touching data, so a
tool the role may not use is neither visible nor callable.
"""
import json
import logging
import os
import sqlite3
import sys
from datetime import date
from typing import Any, Callable

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

from itops import repository
from itops.db import connect
from itops.policy import MAX_ROWS, allowed_tools

load_dotenv()

# stdout carries the MCP protocol, so logs must go to stderr
logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("itops-mcp")

ROLE = os.getenv("ITOPS_ROLE", "viewer")
ALLOWED = allowed_tools(ROLE)

mcp = FastMCP("itops-compliance")


def _compact(value: Any) -> Any:
    """Drops empty fields so results use fewer LLM tokens."""
    if isinstance(value, dict):
        return {k: _compact(v) for k, v in value.items() if v is not None and v != []}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value


def _run(tool: str, query: Callable[[sqlite3.Connection, date], Any], read_only: bool = True) -> str:
    """Runs a tool and returns compact JSON (no indentation) to keep LLM token usage low."""
    today = date.today()
    if tool not in ALLOWED:
        payload = {"success": False, "error": f"Role '{ROLE}' is not permitted to use {tool}."}
    else:
        try:
            with connect(read_only=read_only) as connection:
                result = query(connection, today)
            payload = {"success": True, "count": None, "as_of": today.isoformat()}
            if isinstance(result, list):
                payload["count"] = len(result)
                if len(result) > MAX_ROWS:
                    payload["note"] = f"Only the first {MAX_ROWS} of {len(result)} rows are included."
                    result = result[:MAX_ROWS]
            payload["results"] = _compact(result)
        except Exception as exc:
            logger.warning("tool_failed tool=%s error=%s", tool, exc)
            payload = {"success": False, "error": f"{type(exc).__name__}: {exc}"}
    return json.dumps(payload, separators=(",", ":"), default=str)


# ─── Asset register ────────────────────────────────────────────────────────────

def list_assets(
    category: str | None = None,
    lifecycle: str | None = None,
    compliance_status: str | None = None,
    department: str | None = None,
    criticality: str | None = None,
) -> str:
    """
    List IT assets with their owner and computed lifecycle status.
    Filters (all optional, case-insensitive):
    category (Laptop, Server, Network Device, Printer, OS License, SaaS Subscription, Security Tool),
    lifecycle (Active, Near Expiry, Expired, Retired), compliance_status (Compliant, Non-Compliant, Pending Review),
    department of the owner, criticality (High, Medium, Low).
    """
    return _run("list_assets", lambda c, t: repository.list_assets(
        c, t, category, lifecycle, compliance_status, department, criticality))


def get_asset(asset_id: str) -> str:
    """Full record of one asset (e.g. AST-012), including owner and, if the role may see them, open compliance findings."""
    def query(c, t):
        asset = repository.get_asset(c, t, asset_id) or {"error": f"No asset {asset_id}"}
        if "compliance_issues" not in ALLOWED:
            asset.pop("open_findings", None)
        return asset
    return _run("get_asset", query)


def expiring_assets(within_days: int = 90, include_expired: bool = True) -> str:
    """Active assets whose warranty or license ends within `within_days` days (and already expired ones), soonest first."""
    return _run("expiring_assets", lambda c, t: repository.expiring_assets(c, t, within_days, include_expired))


# ─── ISO 27001 compliance ──────────────────────────────────────────────────────

def compliance_issues(
    status: str | None = None, severity: str | None = None, control_id: str | None = None, open_only: bool = False,
) -> str:
    """
    Compliance findings mapped to ISO/IEC 27001:2022 Annex A controls, with deadline state
    (Overdue, Due soon, On track, Closed on time, Closed late).
    Filters: status (Open, In Progress, Closed), severity (High, Medium, Low), control_id (e.g. A.8.8), open_only.
    """
    return _run("compliance_issues", lambda c, t: repository.compliance_issues(c, t, status, severity, control_id, open_only))


def overdue_remediations() -> str:
    """Open findings past their remediation deadline (High 14, Medium 30, Low 90 days) and those due within 7 days."""
    return _run("overdue_remediations", repository.overdue_remediations)


def control_coverage(control_id: str | None = None) -> str:
    """Per ISO 27001 Annex A control: number of open, overdue and closed findings. Optionally one control_id."""
    return _run("control_coverage", lambda c, t: repository.control_coverage(c, t, control_id))


# ─── Delivery (Jira) ───────────────────────────────────────────────────────────

def delivery_kpis(project: str | None = None, period_days: int = 14) -> str:
    """
    Delivery KPIs per Jira project (CLOUD, PAY, ERP) over the last `period_days`: on-time delivery %,
    SLA met % (resolution time vs priority target), average cycle time, open backlog, overdue open
    tickets, open critical bugs, each with a RAG rating against the targets.
    """
    return _run("delivery_kpis", lambda c, t: repository.delivery_kpis(c, t, project, period_days))


def sla_breaches(project: str | None = None, open_only: bool = False) -> str:
    """Tickets that exceeded the resolution target for their priority (Highest 3, High 7, Medium 14, Low 30 days)."""
    return _run("sla_breaches", lambda c, t: repository.sla_breaches(c, t, project, open_only))


# ─── Actions and ad-hoc analysis ───────────────────────────────────────────────

def draft_remediation_ticket(
    summary: str, description: str, priority: str = "Medium",
    asset_id: str | None = None, control_id: str | None = None,
) -> str:
    """
    Draft a remediation ticket (priority: Highest, High, Medium, Low). The draft is stored for
    human approval and is NOT sent to Jira. Always tell the user it still needs approval.
    """
    return _run(
        "draft_remediation_ticket",
        lambda c, t: repository.draft_remediation_ticket(c, ROLE, summary, description, priority, asset_id, control_id),
        read_only=False,
    )


def remediation_drafts(status: str | None = "pending_approval") -> str:
    """Remediation ticket drafts created by the assistant. status: pending_approval (default), approved, rejected, or null for all."""
    return _run("remediation_drafts", lambda c, t: repository.remediation_drafts(c, t, status))


def query_database(sql: str) -> str:
    """
    Run one read-only SQL query (SQLite) for audit questions the other tools do not cover.
    Writes are rejected by the database. At most 200 rows are returned. Schema and allowed values:
    owners(owner_id, name, email, department, job_role)
    assets(asset_id, name, asset_type 'Hardware'|'Software', category, vendor, owner_id, location,
           criticality 'High'|'Medium'|'Low', purchase_date, expiry_date, retired 0|1,
           compliance_status 'Compliant'|'Non-Compliant'|'Pending Review')
    controls(control_id e.g. 'A.8.8', title, theme)
    compliance_issues(issue_id, asset_id, control_id, title, severity 'High'|'Medium'|'Low',
           status 'Open'|'In Progress'|'Closed', owner_id, opened_date, due_date, closed_date)
    tickets(ticket_key, project 'CLOUD'|'PAY'|'ERP', summary, issue_type, priority 'Highest'|'High'|'Medium'|'Low'|NULL,
           status, created, resolved, due_date, assignee)
    remediation_drafts(draft_id, created_at, requested_by_role, asset_id, control_id, summary, description,
           priority, status 'pending_approval'|'approved'|'rejected')
    audit_log(id, timestamp, session_id, role, tool, arguments, success, result_count, message_sha256)
    Dates are ISO strings (YYYY-MM-DD, tickets use YYYY-MM-DDTHH:MM:SS).
    """
    return _run("query_database", lambda c, t: repository.run_read_only_query(c, sql))


ALL_TOOLS = [list_assets, get_asset, expiring_assets, compliance_issues, overdue_remediations,
             control_coverage, delivery_kpis, sla_breaches, draft_remediation_ticket, remediation_drafts, query_database]

for _tool in ALL_TOOLS:
    if _tool.__name__ in ALLOWED:
        mcp.tool()(_tool)


if __name__ == "__main__":
    logger.info("starting_mcp_server role=%s tools=%s", ROLE, sorted(ALLOWED))
    mcp.run(transport="stdio")
