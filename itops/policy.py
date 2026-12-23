"""
Governance rules in one place: remediation deadlines, delivery SLAs, KPI
targets and who may use which tool. Change them here, not in the queries.
"""

# Days to remediate a compliance finding, by severity
REMEDIATION_SLA_DAYS = {"High": 14, "Medium": 30, "Low": 90}

# A finding is "due soon" this many days before its deadline
DUE_SOON_DAYS = 7

# An asset is "near expiry" this many days before warranty or license end
NEAR_EXPIRY_DAYS = 90

# Resolution time target for delivery tickets, by Jira priority (calendar days)
TICKET_SLA_DAYS = {"Highest": 3, "High": 7, "Medium": 14, "Low": 30}
DEFAULT_TICKET_PRIORITY = "Medium"   # used when a Jira ticket has no priority

# Most rows a tool hands to the LLM; the real count is always reported
MAX_ROWS = 200

# An ad-hoc SQL query is stopped after this many seconds
QUERY_TIMEOUT_SECONDS = 5

KPI_TARGETS = {"on_time_delivery_pct": 85, "sla_met_pct": 90}

# ─── Role-based access: the assistant only receives the tools its role allows ──
ASSET_TOOLS = {"list_assets", "get_asset", "expiring_assets"}
COMPLIANCE_TOOLS = {"compliance_issues", "overdue_remediations", "control_coverage"}
DELIVERY_TOOLS = {"delivery_kpis", "sla_breaches"}

ROLE_TOOLS = {
    "viewer": ASSET_TOOLS,
    "it_ops": ASSET_TOOLS | DELIVERY_TOOLS | {"compliance_issues", "overdue_remediations", "draft_remediation_ticket", "remediation_drafts"},
    "compliance_officer": ASSET_TOOLS | COMPLIANCE_TOOLS | {"draft_remediation_ticket", "remediation_drafts"},
    "auditor": ASSET_TOOLS | COMPLIANCE_TOOLS | DELIVERY_TOOLS | {"remediation_drafts", "query_database"},
}

ROLE_DESCRIPTIONS = {
    "viewer": "Read-only view of the asset register",
    "it_ops": "Assets, delivery KPIs and remediation work; can draft tickets",
    "compliance_officer": "Assets and ISO 27001 findings; can draft tickets",
    "auditor": "Read-only access to everything, including ad-hoc SQL",
}


def allowed_tools(role: str) -> set[str]:
    if role not in ROLE_TOOLS:
        raise ValueError(f"Unknown role '{role}'. Valid roles: {', '.join(ROLE_TOOLS)}")
    return ROLE_TOOLS[role]
