"""
Creates a realistic demo database. All dates are relative to today, so
"expires next month" or "overdue" are always meaningful when you run it.

    python -m itops.seed            # writes ./data/itops.db (or $ITOPS_DATABASE)
"""
import random
import sqlite3
from datetime import date, datetime, time, timedelta
from pathlib import Path

from dotenv import load_dotenv

from itops.db import connect, create_schema, database_path
from itops.policy import REMEDIATION_SLA_DAYS, TICKET_SLA_DAYS

SEED = 7

OWNERS = [
    ("OWN-01", "Anna Becker", "anna.becker@example.com", "IT Operations", "IT Operations Lead"),
    ("OWN-02", "Jonas Weber", "jonas.weber@example.com", "IT Operations", "System Administrator"),
    ("OWN-03", "Leonie Fischer", "leonie.fischer@example.com", "Information Security", "ISMS Manager"),
    ("OWN-04", "Mehmet Yilmaz", "mehmet.yilmaz@example.com", "Network", "Network Engineer"),
    ("OWN-05", "Sofia Rossi", "sofia.rossi@example.com", "Finance", "Finance Controller"),
    ("OWN-06", "Lukas Schmidt", "lukas.schmidt@example.com", "Cloud Platform", "Cloud Engineer"),
    ("OWN-07", "Priya Nair", "priya.nair@example.com", "ERP", "SAP Basis Consultant"),
    ("OWN-08", "Tobias Wagner", "tobias.wagner@example.com", "Workplace", "Workplace Services Lead"),
]

# (category, asset_type, vendors, name template, criticality weights H/M/L)
ASSET_KINDS = [
    ("Laptop", "Hardware", ["Lenovo", "Dell", "HP"], "{vendor} Laptop {n:03d}", (1, 3, 6)),
    ("Server", "Hardware", ["Dell", "HPE"], "{vendor} Server SRV-{n:02d}", (6, 3, 1)),
    ("Network Device", "Hardware", ["Cisco", "Fortinet", "Juniper"], "{vendor} Firewall/Switch NET-{n:02d}", (6, 3, 1)),
    ("Printer", "Hardware", ["Canon", "Brother"], "{vendor} Printer PRN-{n:02d}", (0, 2, 8)),
    ("OS License", "Software", ["Microsoft", "Red Hat"], "{vendor} OS License Pack {n}", (3, 5, 2)),
    ("SaaS Subscription", "Software", ["Atlassian", "Salesforce", "Microsoft 365", "Slack"], "{vendor} Subscription", (4, 4, 2)),
    ("Security Tool", "Software", ["CrowdStrike", "Splunk", "Tenable"], "{vendor} Security License", (8, 2, 0)),
]
LOCATIONS = ["Nuremberg HQ", "Erlangen Office", "Munich DC", "Remote"]

# ISO/IEC 27001:2022 Annex A controls relevant to IT asset and operations management
CONTROLS = [
    ("A.5.9", "Inventory of information and other associated assets", "Organizational"),
    ("A.5.10", "Acceptable use of information and other associated assets", "Organizational"),
    ("A.5.11", "Return of assets", "Organizational"),
    ("A.5.15", "Access control", "Organizational"),
    ("A.5.23", "Information security for use of cloud services", "Organizational"),
    ("A.5.30", "ICT readiness for business continuity", "Organizational"),
    ("A.7.10", "Storage media", "Physical"),
    ("A.7.14", "Secure disposal or re-use of equipment", "Physical"),
    ("A.8.1", "User endpoint devices", "Technological"),
    ("A.8.7", "Protection against malware", "Technological"),
    ("A.8.8", "Management of technical vulnerabilities", "Technological"),
    ("A.8.9", "Configuration management", "Technological"),
    ("A.8.13", "Information backup", "Technological"),
    ("A.8.15", "Logging", "Technological"),
    ("A.8.19", "Installation of software on operational systems", "Technological"),
]

FINDINGS = [
    ("A.8.8", "Unpatched critical CVE on {asset}"),
    ("A.8.1", "Disk encryption not enabled on {asset}"),
    ("A.8.7", "Endpoint protection agent missing on {asset}"),
    ("A.5.9", "{asset} missing from CMDB / owner not recorded"),
    ("A.8.9", "Configuration baseline drift on {asset}"),
    ("A.8.13", "Backup job failing for {asset}"),
    ("A.8.15", "Security logging not forwarded to SIEM for {asset}"),
    ("A.5.23", "Cloud service {asset} lacks security review"),
    ("A.7.14", "{asset} disposed without wipe certificate"),
    ("A.5.11", "{asset} not returned after employee exit"),
    ("A.8.19", "Unapproved software installed on {asset}"),
]

PROJECTS = {
    "CLOUD": ["Migrate {x} to Kubernetes", "Set up monitoring for {x}", "Terraform module for {x}", "Fix autoscaling on {x}"],
    "PAY": ["Payment API timeout in {x}", "PCI log review for {x}", "Refund flow bug in {x}", "Upgrade TLS for {x}"],
    "ERP": ["SAP transport for {x}", "Fix posting error in {x}", "Authorization role change in {x}", "Month-end job failure in {x}"],
}
COMPONENTS = ["checkout", "billing", "reporting", "identity", "gateway", "warehouse", "finance", "intranet"]
PRIORITIES = list(TICKET_SLA_DAYS)


def _iso(d: date) -> str:
    return d.isoformat()


def _dt(d: date, rng: random.Random) -> str:
    return datetime.combine(d, time(rng.randint(8, 17), rng.choice([0, 15, 30, 45]))).isoformat()


def build(connection: sqlite3.Connection, today: date | None = None) -> None:
    today = today or date.today()
    rng = random.Random(SEED)
    create_schema(connection)
    for table in ("audit_log", "remediation_drafts", "tickets", "compliance_issues", "controls", "assets", "owners"):
        connection.execute(f"DELETE FROM {table}")

    connection.executemany("INSERT INTO owners VALUES (?, ?, ?, ?, ?)", OWNERS)
    connection.executemany("INSERT INTO controls VALUES (?, ?, ?)", CONTROLS)

    # ─── Assets ────────────────────────────────────────────────────────────────
    assets = []
    counters: dict[str, int] = {}
    for i in range(1, 61):
        category, asset_type, vendors, template, weights = rng.choice(ASSET_KINDS)
        counters[category] = counters.get(category, 0) + 1
        vendor = rng.choice(vendors)
        purchase = today - timedelta(days=rng.randint(120, 1600))
        # Spread expiry dates: some expired, some due soon, most later
        expiry_offset = rng.choice([-120, -40, -10, 12, 25, 45, 70, 85] + list(range(120, 900, 60)))
        expiry = today + timedelta(days=expiry_offset + rng.randint(-5, 5))
        assets.append((
            f"AST-{i:03d}",
            template.format(vendor=vendor, n=counters[category]),
            asset_type,
            category,
            vendor,
            rng.choice(OWNERS)[0] if rng.random() > 0.05 else None,  # a few unowned assets (A.5.9 finding)
            rng.choice(LOCATIONS),
            rng.choices(["High", "Medium", "Low"], weights=weights)[0],
            _iso(purchase),
            _iso(expiry),
            1 if rng.random() < 0.05 else 0,
            rng.choices(["Compliant", "Non-Compliant", "Pending Review"], weights=(7, 2, 1))[0],
        ))
    connection.executemany("INSERT INTO assets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", assets)

    # ─── Compliance findings with remediation SLA by severity ─────────────────
    for i in range(1, 29):
        asset = rng.choice(assets)
        control_id, title = rng.choice(FINDINGS)
        severity = rng.choices(["High", "Medium", "Low"], weights=(3, 4, 3))[0]
        opened = today - timedelta(days=rng.randint(1, 120))
        due = opened + timedelta(days=REMEDIATION_SLA_DAYS[severity])
        status = rng.choices(["Open", "In Progress", "Closed"], weights=(4, 3, 3))[0]
        closed = None
        if status == "Closed":
            closed = min(today, opened + timedelta(days=rng.randint(2, REMEDIATION_SLA_DAYS[severity] + 20)))
        connection.execute(
            "INSERT INTO compliance_issues VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"ISS-{i:03d}", asset[0], control_id, title.format(asset=asset[1]), severity, status,
             asset[5] or "OWN-03", _iso(opened), _iso(due), _iso(closed) if closed else None),
        )

    # ─── Delivery tickets over the last 90 days ────────────────────────────────
    assignees = [o[1] for o in OWNERS]
    n = 0
    for project, templates in PROJECTS.items():
        for _ in range(55):
            n += 1
            priority = rng.choices(PRIORITIES, weights=(1, 3, 5, 3))[0] if rng.random() > 0.04 else None
            created = today - timedelta(days=rng.randint(0, 90))
            target = TICKET_SLA_DAYS[priority or "Medium"]
            due = created + timedelta(days=target + rng.randint(0, 5)) if rng.random() > 0.15 else None
            duration = max(0, int(rng.gauss(target * 0.9, target * 0.6)))
            resolved_on = created + timedelta(days=duration)
            if resolved_on <= today and rng.random() > 0.12:
                status, resolved = "Done", _dt(resolved_on, rng)
            else:
                status, resolved = rng.choice(["To Do", "In Progress", "In Review"]), None
            connection.execute(
                "INSERT INTO tickets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"{project}-{100 + n}", project, rng.choice(templates).format(x=rng.choice(COMPONENTS)),
                 rng.choices(["Task", "Bug", "Story"], weights=(4, 3, 3))[0], priority, status,
                 _dt(created, rng), resolved, _iso(due) if due else None, rng.choice(assignees)),
            )

    connection.commit()


def main(path: Path | None = None) -> Path:
    path = path or database_path()
    with connect(path) as connection:
        build(connection)
    print(f"Demo database written to {path}")
    return path


if __name__ == "__main__":
    load_dotenv()
    main()
