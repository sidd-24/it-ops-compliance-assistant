"""Business rules behind the tools, checked on exact handcrafted data."""
import sqlite3
from datetime import timedelta

import pytest

from itops import repository as r
from itops.db import connect
from tests.conftest import TODAY


def add_asset(db, asset_id, expiry, retired=0, owner="OWN-01"):
    db.execute(
        "INSERT INTO assets VALUES (?, ?, 'Hardware', 'Server', 'Dell', ?, 'HQ', 'High', '2023-01-01', ?, ?, 'Compliant')",
        [asset_id, f"Server {asset_id}", owner, expiry, retired],
    )


def add_issue(db, issue_id, severity, status, opened, due, closed=None, control="A.8.8"):
    db.execute(
        "INSERT INTO compliance_issues VALUES (?, NULL, ?, 'Finding', ?, ?, 'OWN-01', ?, ?, ?)",
        [issue_id, control, severity, status, opened, due, closed],
    )


def add_ticket(db, key, priority, created, resolved=None, due=None, issue_type="Task", project="CLOUD"):
    db.execute(
        "INSERT INTO tickets VALUES (?, ?, 'Work', ?, ?, ?, ?, ?, ?, 'Anna')",
        [key, project, issue_type, priority, "Done" if resolved else "In Progress", created, resolved, due],
    )


def d(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


# ─── Lifecycle (computed, never stored) ────────────────────────────────────────

@pytest.mark.parametrize("expiry, retired, expected", [
    (d(-1), False, "Expired"),
    (d(0), False, "Near Expiry"),
    (d(90), False, "Near Expiry"),
    (d(91), False, "Active"),
    (d(-30), True, "Retired"),
    (None, False, "Unknown expiry"),   # the old tracker silently called this "Active"
])
def test_lifecycle_status(expiry, retired, expected):
    assert r.lifecycle_status(expiry, retired, TODAY) == expected


def test_expiring_assets_sorted_and_excludes_retired(empty_db):
    add_asset(empty_db, "A1", d(40))
    add_asset(empty_db, "A2", d(-5))
    add_asset(empty_db, "A3", d(200))
    add_asset(empty_db, "A4", d(10), retired=1)
    result = r.expiring_assets(empty_db, TODAY, within_days=60)
    assert [a["asset_id"] for a in result] == ["A2", "A1"]
    assert result[0]["lifecycle_status"] == "Expired" and result[0]["days_to_expiry"] == -5
    assert [a["asset_id"] for a in r.expiring_assets(empty_db, TODAY, 60, include_expired=False)] == ["A1"]


def test_get_asset_includes_open_findings(empty_db):
    add_asset(empty_db, "A1", d(40))
    empty_db.execute("INSERT INTO compliance_issues VALUES ('I1', 'A1', 'A.8.8', 'CVE', 'High', 'Open', 'OWN-01', ?, ?, NULL)", [d(-3), d(11)])
    asset = r.get_asset(empty_db, TODAY, "a1")
    assert asset["owner_name"] == "Anna"
    assert [f["issue_id"] for f in asset["open_findings"]] == ["I1"]
    assert r.get_asset(empty_db, TODAY, "missing") is None


# ─── Overdue remediation (the old tracker never computed this) ─────────────────

def test_deadline_states(empty_db):
    add_issue(empty_db, "OVER", "High", "Open", d(-20), d(-6))
    add_issue(empty_db, "SOON", "Medium", "In Progress", d(-25), d(5))
    add_issue(empty_db, "OK", "Low", "Open", d(-5), d(85))
    add_issue(empty_db, "LATE", "High", "Closed", d(-40), d(-26), closed=d(-20))
    add_issue(empty_db, "ONTIME", "High", "Closed", d(-40), d(-26), closed=d(-30))
    states = {i["issue_id"]: i["deadline_state"] for i in r.compliance_issues(empty_db, TODAY)}
    assert states == {"OVER": "Overdue", "SOON": "Due soon", "OK": "On track",
                      "LATE": "Closed late", "ONTIME": "Closed on time"}

    overdue = r.overdue_remediations(empty_db, TODAY)
    assert overdue["overdue_count"] == 1 and overdue["overdue"][0]["days_overdue"] == 6
    assert overdue["overdue_by_severity"] == {"High": 1, "Medium": 0, "Low": 0}
    assert overdue["due_soon_count"] == 1


def test_control_coverage_puts_overdue_first(empty_db):
    add_issue(empty_db, "I1", "High", "Open", d(-20), d(-6), control="A.5.9")
    add_issue(empty_db, "I2", "Low", "Closed", d(-20), d(70), closed=d(-1), control="A.8.8")
    coverage = r.control_coverage(empty_db, TODAY)
    assert coverage[0]["control_id"] == "A.5.9" and coverage[0]["overdue_findings"] == 1
    assert coverage[1]["status"] == "No open findings"


# ─── Delivery KPIs (fixes the always-100% on-time bug) ─────────────────────────

def test_delivery_kpis_on_time_and_sla(empty_db):
    # resolved before due date, within the High SLA (7 days)
    add_ticket(empty_db, "C-1", "High", f"{d(-10)}T09:00:00", f"{d(-5)}T09:00:00", due=d(-4))
    # resolved after its due date and outside SLA
    add_ticket(empty_db, "C-2", "High", f"{d(-12)}T09:00:00", f"{d(-2)}T09:00:00", due=d(-6))
    # no due date: counts for SLA but not for on-time; no priority -> Medium (14 days)
    add_ticket(empty_db, "C-3", None, f"{d(-12)}T09:00:00", f"{d(-1)}T09:00:00")
    # open, overdue, critical bug
    add_ticket(empty_db, "C-4", "Highest", f"{d(-9)}T09:00:00", due=d(-3), issue_type="Bug")

    kpi = r.delivery_kpis(empty_db, TODAY, "cloud", period_days=14)[0]
    assert kpi["resolved"] == 3
    assert kpi["on_time_delivery_pct"] == 50.0      # C-1 on time, C-2 late
    assert kpi["sla_met_pct"] == round(200 / 3, 1)  # C-1 and C-3 within target
    assert kpi["open_backlog"] == 1 and kpi["open_overdue"] == 1 and kpi["open_critical_bugs"] == 1
    assert kpi["tickets_without_priority"] == 1
    assert kpi["on_time_rag"] == "Red"


def test_sla_breaches_include_open_tickets(empty_db):
    add_ticket(empty_db, "C-1", "Highest", f"{d(-10)}T09:00:00")                      # open, 10 days > 3
    add_ticket(empty_db, "C-2", "Low", f"{d(-10)}T09:00:00", f"{d(-2)}T09:00:00")     # 8 days < 30
    breaches = r.sla_breaches(empty_db, TODAY)
    assert [b["ticket_key"] for b in breaches] == ["C-1"]
    assert breaches[0]["still_open"] and breaches[0]["target_days"] == 3


# ─── Writes and read-only enforcement ──────────────────────────────────────────

def test_draft_is_stored_pending_approval(empty_db):
    result = r.draft_remediation_ticket(empty_db, "it_ops", "Renew license", "Expired", "High", control_id="A.8.8")
    assert result["status"] == "pending_approval"
    row = empty_db.execute("SELECT * FROM remediation_drafts").fetchone()
    assert row["requested_by_role"] == "it_ops" and row["status"] == "pending_approval"
    with pytest.raises(ValueError):
        r.draft_remediation_ticket(empty_db, "it_ops", "x", "y", "Urgent")


@pytest.mark.parametrize("sql", [
    "WITH x AS (SELECT 1) DELETE FROM assets",   # passed the old prefix check
    "DELETE FROM assets",
    "UPDATE assets SET retired = 1",
    "DROP TABLE assets",
])
def test_read_only_query_rejects_writes(db_path, sql):
    with connect(db_path, read_only=True) as connection:
        with pytest.raises((sqlite3.OperationalError, sqlite3.DatabaseError, ValueError)):
            r.run_read_only_query(connection, sql)
    with connect(db_path, read_only=True) as connection:
        assert connection.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 60


def test_read_only_query_rejects_multiple_statements(db_path):
    with connect(db_path, read_only=True) as connection:
        with pytest.raises(ValueError):
            r.run_read_only_query(connection, "SELECT 1; SELECT 2")


def test_endless_query_is_stopped(db_path, monkeypatch):
    monkeypatch.setattr(r, "QUERY_TIMEOUT_SECONDS", 0.1)
    with connect(db_path, read_only=True) as connection:
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            r.run_read_only_query(
                connection, "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT COUNT(*) FROM n")


def test_seed_is_deterministic_and_relative_to_today(db_path):
    with connect(db_path, read_only=True) as connection:
        assert len(r.list_assets(connection, TODAY)) == 60
        assert r.expiring_assets(connection, TODAY, 90)
        assert r.overdue_remediations(connection, TODAY)["overdue_count"] > 0
        assert {k["project"] for k in r.delivery_kpis(connection, TODAY)} == {"CLOUD", "PAY", "ERP"}
