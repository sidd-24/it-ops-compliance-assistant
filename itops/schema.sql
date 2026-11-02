-- IT asset register, ISO 27001 compliance findings and Jira-style delivery tickets.
-- Lifecycle status ("Expired", "Near Expiry") and "overdue" are never stored:
-- they are computed from dates at query time, so they cannot go stale.

CREATE TABLE IF NOT EXISTS owners (
    owner_id    TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    email       TEXT NOT NULL,
    department  TEXT NOT NULL,
    job_role    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assets (
    asset_id           TEXT PRIMARY KEY,
    name               TEXT NOT NULL,
    asset_type         TEXT NOT NULL CHECK (asset_type IN ('Hardware', 'Software')),
    category           TEXT NOT NULL,
    vendor             TEXT NOT NULL,
    owner_id           TEXT REFERENCES owners(owner_id),
    location           TEXT,
    criticality        TEXT NOT NULL CHECK (criticality IN ('High', 'Medium', 'Low')),
    purchase_date      TEXT NOT NULL,
    expiry_date        TEXT,              -- warranty end or license renewal
    retired            INTEGER NOT NULL DEFAULT 0,
    compliance_status  TEXT NOT NULL CHECK (compliance_status IN ('Compliant', 'Non-Compliant', 'Pending Review'))
);

-- Subset of ISO/IEC 27001:2022 Annex A controls relevant to IT asset management
CREATE TABLE IF NOT EXISTS controls (
    control_id  TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    theme       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS compliance_issues (
    issue_id     TEXT PRIMARY KEY,
    asset_id     TEXT REFERENCES assets(asset_id),
    control_id   TEXT NOT NULL REFERENCES controls(control_id),
    title        TEXT NOT NULL,
    severity     TEXT NOT NULL CHECK (severity IN ('High', 'Medium', 'Low')),
    status       TEXT NOT NULL CHECK (status IN ('Open', 'In Progress', 'Closed')),
    owner_id     TEXT REFERENCES owners(owner_id),
    opened_date  TEXT NOT NULL,
    due_date     TEXT NOT NULL,           -- opened_date + remediation SLA for the severity
    closed_date  TEXT
);

-- Jira-style delivery tickets (seeded for the demo, or synced from Jira Cloud)
CREATE TABLE IF NOT EXISTS tickets (
    ticket_key   TEXT PRIMARY KEY,
    project      TEXT NOT NULL,
    summary      TEXT NOT NULL,
    issue_type   TEXT NOT NULL,
    priority     TEXT,                    -- may be missing in Jira
    status       TEXT NOT NULL,
    created      TEXT NOT NULL,
    resolved     TEXT,
    due_date     TEXT,
    assignee     TEXT
);

-- Tickets the assistant drafted; nothing is sent to Jira until a human approves
CREATE TABLE IF NOT EXISTS remediation_drafts (
    draft_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,
    requested_by_role TEXT NOT NULL,
    asset_id     TEXT,
    control_id   TEXT,
    summary      TEXT NOT NULL,
    description  TEXT NOT NULL,
    priority     TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending_approval'
);

-- Every tool call the assistant makes
CREATE TABLE IF NOT EXISTS audit_log (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp        TEXT NOT NULL,
    session_id       TEXT NOT NULL,
    role             TEXT NOT NULL,
    tool             TEXT NOT NULL,
    arguments        TEXT NOT NULL,
    success          INTEGER NOT NULL,
    result_count     INTEGER,
    message_sha256   TEXT NOT NULL      -- hash of the user's question, not the text itself
);
