"""
Domain queries behind the assistant's tools. Each function takes a database
connection and "today", returns plain dicts, and contains the business rules
(lifecycle status, overdue findings, delivery KPIs). No LLM involved, so
every rule here is unit-tested.
"""
import sqlite3
import time
from datetime import date, datetime, timedelta

from itops.policy import (
    DEFAULT_TICKET_PRIORITY,
    DUE_SOON_DAYS,
    KPI_TARGETS,
    MAX_ROWS,
    NEAR_EXPIRY_DAYS,
    QUERY_TIMEOUT_SECONDS,
    TICKET_SLA_DAYS,
)


def _rows(cursor: sqlite3.Cursor) -> list[dict]:
    return [dict(row) for row in cursor.fetchall()]


def lifecycle_status(expiry_date: str | None, retired: bool, today: date) -> str:
    if retired:
        return "Retired"
    if not expiry_date:
        return "Unknown expiry"   # flagged rather than silently "Active"
    expiry = date.fromisoformat(expiry_date)
    if expiry < today:
        return "Expired"
    if expiry <= today + timedelta(days=NEAR_EXPIRY_DAYS):
        return "Near Expiry"
    return "Active"


def _with_status(asset: dict, today: date) -> dict:
    asset["lifecycle_status"] = lifecycle_status(asset["expiry_date"], bool(asset["retired"]), today)
    asset["days_to_expiry"] = (date.fromisoformat(asset["expiry_date"]) - today).days if asset["expiry_date"] else None
    return asset


ASSET_SELECT = """
    SELECT a.asset_id, a.name, a.asset_type, a.category, a.vendor, a.location, a.criticality,
           a.purchase_date, a.expiry_date, a.retired, a.compliance_status,
           a.owner_id, o.name AS owner_name, o.email AS owner_email, o.department
    FROM assets a LEFT JOIN owners o ON o.owner_id = a.owner_id
"""


# ─── Assets ────────────────────────────────────────────────────────────────────

def list_assets(
    connection: sqlite3.Connection,
    today: date,
    category: str | None = None,
    lifecycle: str | None = None,
    compliance_status: str | None = None,
    department: str | None = None,
    criticality: str | None = None,
) -> list[dict]:
    clauses, params = [], []
    for column, value in [("a.category", category), ("a.compliance_status", compliance_status),
                          ("o.department", department), ("a.criticality", criticality)]:
        if value:
            clauses.append(f"LOWER({column}) = LOWER(?)")
            params.append(value)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    assets = [_with_status(a, today) for a in _rows(connection.execute(ASSET_SELECT + where + " ORDER BY a.asset_id", params))]
    if lifecycle:
        assets = [a for a in assets if a["lifecycle_status"].lower() == lifecycle.lower()]
    return assets


def get_asset(connection: sqlite3.Connection, today: date, asset_id: str) -> dict | None:
    rows = _rows(connection.execute(ASSET_SELECT + " WHERE UPPER(a.asset_id) = UPPER(?)", [asset_id]))
    if not rows:
        return None
    asset = _with_status(rows[0], today)
    asset["open_findings"] = _rows(connection.execute(
        "SELECT issue_id, control_id, title, severity, status, due_date FROM compliance_issues "
        "WHERE asset_id = ? AND status != 'Closed' ORDER BY due_date", [asset["asset_id"]],
    ))
    return asset


def expiring_assets(connection: sqlite3.Connection, today: date, within_days: int = 90, include_expired: bool = True) -> list[dict]:
    """Active assets whose warranty or license ends within `within_days`, soonest first."""
    end = today + timedelta(days=within_days)
    assets = [_with_status(a, today) for a in _rows(connection.execute(
        ASSET_SELECT + " WHERE a.retired = 0 AND a.expiry_date IS NOT NULL AND a.expiry_date <= ? ORDER BY a.expiry_date",
        [end.isoformat()],
    ))]
    if not include_expired:
        assets = [a for a in assets if a["days_to_expiry"] >= 0]
    return assets


# ─── Compliance findings ───────────────────────────────────────────────────────

ISSUE_SELECT = """
    SELECT i.issue_id, i.title, i.severity, i.status, i.control_id, c.title AS control_title,
           i.asset_id, a.name AS asset_name, i.owner_id, o.name AS owner_name,
           i.opened_date, i.due_date, i.closed_date
    FROM compliance_issues i
    JOIN controls c ON c.control_id = i.control_id
    LEFT JOIN assets a ON a.asset_id = i.asset_id
    LEFT JOIN owners o ON o.owner_id = i.owner_id
"""


def _deadline_state(issue: dict, today: date) -> dict:
    due = date.fromisoformat(issue["due_date"])
    if issue["status"] == "Closed":
        closed = date.fromisoformat(issue["closed_date"]) if issue["closed_date"] else None
        issue["deadline_state"] = "Closed late" if closed and closed > due else "Closed on time"
        issue["days_overdue"] = 0
    else:
        issue["days_overdue"] = max(0, (today - due).days)
        if due < today:
            issue["deadline_state"] = "Overdue"
        elif due <= today + timedelta(days=DUE_SOON_DAYS):
            issue["deadline_state"] = "Due soon"
        else:
            issue["deadline_state"] = "On track"
    return issue


def compliance_issues(
    connection: sqlite3.Connection,
    today: date,
    status: str | None = None,
    severity: str | None = None,
    control_id: str | None = None,
    open_only: bool = False,
) -> list[dict]:
    clauses, params = [], []
    for column, value in [("i.status", status), ("i.severity", severity), ("i.control_id", control_id)]:
        if value:
            clauses.append(f"LOWER({column}) = LOWER(?)")
            params.append(value)
    if open_only:
        clauses.append("i.status != 'Closed'")
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    issues = _rows(connection.execute(ISSUE_SELECT + where + " ORDER BY i.due_date", params))
    return [_deadline_state(i, today) for i in issues]


def overdue_remediations(connection: sqlite3.Connection, today: date) -> dict:
    """Open findings past their remediation deadline, plus the ones due within a week."""
    issues = compliance_issues(connection, today, open_only=True)
    overdue = sorted([i for i in issues if i["deadline_state"] == "Overdue"], key=lambda i: -i["days_overdue"])
    due_soon = [i for i in issues if i["deadline_state"] == "Due soon"]
    by_severity = {s: sum(1 for i in overdue if i["severity"] == s) for s in ("High", "Medium", "Low")}
    return {"overdue_count": len(overdue), "overdue_by_severity": by_severity,
            "due_soon_count": len(due_soon), "overdue": overdue, "due_soon": due_soon}


def control_coverage(connection: sqlite3.Connection, today: date, control_id: str | None = None) -> list[dict]:
    """Per ISO 27001 Annex A control: open, overdue and closed findings."""
    controls = _rows(connection.execute(
        "SELECT control_id, title, theme FROM controls" + (" WHERE UPPER(control_id) = UPPER(?)" if control_id else ""),
        [control_id] if control_id else [],
    ))
    issues = compliance_issues(connection, today)
    for control in controls:
        mine = [i for i in issues if i["control_id"] == control["control_id"]]
        control["open_findings"] = sum(1 for i in mine if i["status"] != "Closed")
        control["overdue_findings"] = sum(1 for i in mine if i["deadline_state"] == "Overdue")
        control["closed_findings"] = sum(1 for i in mine if i["status"] == "Closed")
        control["status"] = ("Attention: overdue findings" if control["overdue_findings"]
                             else "Open findings" if control["open_findings"] else "No open findings")
    return sorted(controls, key=lambda c: (-c["overdue_findings"], -c["open_findings"], c["control_id"]))


# ─── Delivery KPIs (Jira-style tickets) ────────────────────────────────────────

def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


def _sla_days(priority: str | None) -> int:
    return TICKET_SLA_DAYS.get(priority or DEFAULT_TICKET_PRIORITY, TICKET_SLA_DAYS[DEFAULT_TICKET_PRIORITY])


def _rag(value: float | None, target: float) -> str:
    if value is None:
        return "N/A"
    return "Green" if value >= target else "Amber" if value >= target - 10 else "Red"


def delivery_kpis(connection: sqlite3.Connection, today: date, project: str | None = None, period_days: int = 14) -> list[dict]:
    """
    For each project, over tickets resolved in the last `period_days`:
    - on-time delivery: resolved on or before the due date (tickets with a due date only)
    - SLA met: resolution time within the target for the ticket's priority
    plus open backlog, overdue open tickets and open critical bugs.
    """
    since = today - timedelta(days=period_days)
    projects = [project.upper()] if project else [r["project"] for r in _rows(connection.execute(
        "SELECT DISTINCT project FROM tickets ORDER BY project"))]
    results = []
    for p in projects:
        tickets = _rows(connection.execute("SELECT * FROM tickets WHERE project = ?", [p]))
        resolved = [t for t in tickets if t["resolved"] and _parse_dt(t["resolved"]).date() >= since]
        open_ = [t for t in tickets if not t["resolved"]]

        with_due = [t for t in resolved if t["due_date"]]
        on_time = [t for t in with_due if _parse_dt(t["resolved"]).date() <= date.fromisoformat(t["due_date"])]
        sla_met = [t for t in resolved
                   if (_parse_dt(t["resolved"]) - _parse_dt(t["created"])).total_seconds() / 86400 <= _sla_days(t["priority"])]
        cycle_days = [(_parse_dt(t["resolved"]) - _parse_dt(t["created"])).total_seconds() / 86400 for t in resolved]

        on_time_pct = round(100 * len(on_time) / len(with_due), 1) if with_due else None
        sla_pct = round(100 * len(sla_met) / len(resolved), 1) if resolved else None
        results.append({
            "project": p,
            "period_days": period_days,
            "resolved": len(resolved),
            "on_time_delivery_pct": on_time_pct,
            "on_time_rag": _rag(on_time_pct, KPI_TARGETS["on_time_delivery_pct"]),
            "sla_met_pct": sla_pct,
            "sla_rag": _rag(sla_pct, KPI_TARGETS["sla_met_pct"]),
            "avg_cycle_time_days": round(sum(cycle_days) / len(cycle_days), 1) if cycle_days else None,
            "open_backlog": len(open_),
            "open_overdue": sum(1 for t in open_ if t["due_date"] and date.fromisoformat(t["due_date"]) < today),
            "open_critical_bugs": sum(1 for t in open_ if t["issue_type"] == "Bug" and t["priority"] in ("Highest", "High")),
            "tickets_without_priority": sum(1 for t in tickets if not t["priority"]),
            "targets": KPI_TARGETS,
        })
    return results


def sla_breaches(connection: sqlite3.Connection, today: date, project: str | None = None, open_only: bool = False) -> list[dict]:
    """Tickets that exceeded (or, if still open, have already exceeded) their priority's resolution target."""
    params = [project.upper()] if project else []
    tickets = _rows(connection.execute(
        "SELECT * FROM tickets" + (" WHERE project = ?" if project else ""), params))
    now = datetime.combine(today, datetime.max.time())
    breaches = []
    for t in tickets:
        if open_only and t["resolved"]:
            continue
        end = _parse_dt(t["resolved"]) if t["resolved"] else now
        age_days = (end - _parse_dt(t["created"])).total_seconds() / 86400
        target = _sla_days(t["priority"])
        if age_days > target:
            breaches.append({
                "ticket_key": t["ticket_key"], "project": t["project"], "summary": t["summary"],
                "priority": t["priority"] or f"(none, treated as {DEFAULT_TICKET_PRIORITY})",
                "status": t["status"], "assignee": t["assignee"],
                "target_days": target, "days_taken": round(age_days, 1),
                "days_over": round(age_days - target, 1), "still_open": t["resolved"] is None,
            })
    return sorted(breaches, key=lambda b: -b["days_over"])


# ─── Drafts and ad-hoc queries ─────────────────────────────────────────────────

def draft_remediation_ticket(
    connection: sqlite3.Connection, role: str, summary: str, description: str,
    priority: str = "Medium", asset_id: str | None = None, control_id: str | None = None,
) -> dict:
    """Stores a ticket draft for human approval. Nothing is sent to Jira."""
    if priority not in TICKET_SLA_DAYS:
        raise ValueError(f"priority must be one of {', '.join(TICKET_SLA_DAYS)}")
    cursor = connection.execute(
        "INSERT INTO remediation_drafts (created_at, requested_by_role, asset_id, control_id, summary, description, priority) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [datetime.now().isoformat(timespec="seconds"), role, asset_id, control_id, summary, description, priority],
    )
    connection.commit()
    return {"draft_id": cursor.lastrowid, "status": "pending_approval",
            "note": "Draft saved for human review. It has NOT been sent to Jira."}


def remediation_drafts(connection: sqlite3.Connection, today: date, status: str | None = "pending_approval") -> list[dict]:
    query = "SELECT * FROM remediation_drafts" + (" WHERE status = ?" if status else "") + " ORDER BY draft_id DESC"
    return _rows(connection.execute(query, [status] if status else []))


def run_read_only_query(connection: sqlite3.Connection, sql: str, parameters: list | None = None) -> list[dict]:
    """
    Ad-hoc SQL for auditors. The connection must be opened read-only
    (itops.db.connect(read_only=True)); SQLite then rejects any write,
    whatever the statement looks like.
    """
    if ";" in sql.strip().rstrip(";"):
        raise ValueError("Only a single SQL statement is allowed")
    deadline = time.monotonic() + QUERY_TIMEOUT_SECONDS
    connection.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
    cursor = connection.execute(sql, parameters or [])
    return [dict(row) for row in cursor.fetchmany(MAX_ROWS)]
