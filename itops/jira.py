"""
Optional connector that loads real tickets from Jira Cloud into the tickets
table, replacing the seeded demo tickets for those projects.

Uses the current search endpoint (GET /rest/api/3/search/jql with
nextPageToken paging); the old /rest/api/3/search endpoint has been removed
by Atlassian.

    export JIRA_BASE_URL=https://your-site.atlassian.net
    export JIRA_EMAIL=you@example.com
    export JIRA_API_TOKEN=...            # id.atlassian.com/manage-profile/security/api-tokens
    python -m itops.jira --projects CLOUD PAY --days 90
"""
import argparse
import os
import sqlite3

import httpx
from dotenv import load_dotenv
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from itops.db import connect

FIELDS = ["summary", "issuetype", "priority", "status", "created", "resolutiondate", "duedate", "assignee", "project"]


def _retryable(exc: BaseException) -> bool:
    return isinstance(exc, httpx.TransportError) or (
        isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (429, 502, 503, 504)
    )


class JiraCloudClient:
    def __init__(self, base_url: str, email: str, api_token: str, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(
            base_url=base_url.rstrip("/"), auth=(email, api_token), timeout=30,
            headers={"Accept": "application/json"}, transport=transport,
        )

    @classmethod
    def from_env(cls) -> "JiraCloudClient":
        missing = [v for v in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN") if not os.getenv(v)]
        if missing:
            raise RuntimeError(f"Set {', '.join(missing)} to use the Jira connector")
        return cls(os.environ["JIRA_BASE_URL"], os.environ["JIRA_EMAIL"], os.environ["JIRA_API_TOKEN"])

    @retry(retry=retry_if_exception(_retryable), stop=stop_after_attempt(4),
           wait=wait_exponential(multiplier=1, min=1, max=10), reraise=True)
    def _get(self, params: dict) -> dict:
        response = self.client.get("/rest/api/3/search/jql", params=params)
        response.raise_for_status()
        return response.json()

    def search(self, jql: str, page_size: int = 100) -> list[dict]:
        issues, token = [], None
        while True:
            params = {"jql": jql, "fields": ",".join(FIELDS), "maxResults": page_size}
            if token:
                params["nextPageToken"] = token
            page = self._get(params)
            issues.extend(page.get("issues", []))
            token = page.get("nextPageToken")
            if page.get("isLast") or not token:
                return issues


def to_ticket_row(issue: dict) -> tuple:
    """Maps a Jira issue to a tickets row. Missing priority, assignee or dates stay None."""
    f = issue["fields"]

    def name(field: str) -> str | None:
        value = f.get(field)
        return (value or {}).get("name") if isinstance(value, dict) else None

    return (
        issue["key"],
        (f.get("project") or {}).get("key") or issue["key"].split("-")[0],
        f.get("summary") or "",
        name("issuetype") or "Task",
        name("priority"),
        name("status") or "Unknown",
        f["created"],
        f.get("resolutiondate"),
        f.get("duedate"),
        (f.get("assignee") or {}).get("displayName"),
    )


def sync(connection: sqlite3.Connection, client: JiraCloudClient, projects: list[str], days: int = 90) -> int:
    keys = ", ".join(f'"{p.upper()}"' for p in projects)
    # Open tickets count whatever their age: old untouched ones are the overdue backlog
    issues = client.search(f"project in ({keys}) AND (updated >= -{days}d OR resolution IS EMPTY) ORDER BY created ASC")
    rows = [to_ticket_row(i) for i in issues]
    connection.executemany("DELETE FROM tickets WHERE project = ?", [(p.upper(),) for p in projects])
    connection.executemany("INSERT OR REPLACE INTO tickets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    connection.commit()
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Load Jira Cloud tickets into the assistant's database")
    parser.add_argument("--projects", nargs="+", required=True, help="Jira project keys, e.g. CLOUD PAY")
    parser.add_argument("--days", type=int, default=90, help="Resolved tickets updated in the last N days (open tickets are always loaded)")
    args = parser.parse_args()
    load_dotenv()
    with connect() as connection:
        count = sync(connection, JiraCloudClient.from_env(), args.projects, args.days)
    print(f"Loaded {count} tickets from Jira for {', '.join(args.projects)}")


if __name__ == "__main__":
    main()
