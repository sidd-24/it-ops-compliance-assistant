# 🛡️ IT Operations & Compliance Assistant

![tests](https://github.com/sidd-24/it-ops-compliance-assistant/actions/workflows/tests.yml/badge.svg)

An AI assistant for IT managers, compliance officers and auditors. Ask in plain language about the **IT asset register**, **ISO/IEC 27001:2022 findings** and **Jira delivery KPIs**. For example:

- *"Which assets expire in the next 30 days, and who owns them?"*
- *"Which ISO 27001 findings are overdue? Group them by severity."*
- *"What were the delivery KPIs for all projects over the last 30 days?"*
- *"Draft a ticket to renew the licenses that already expired."*

The point of the design is **AI with governance built in**. The LLM never touches the data directly. It can only call specific, typed tools on an MCP server. **Each role only gets the tools it is allowed to use**, and **every tool call is written to an audit log**. Write actions only create **drafts that a human must approve**.

![The chat page for the role Compliance Officer, with the eight tools this role may use](docs/roles.png)

## How it works

```mermaid
flowchart LR
    UI[Streamlit chat<br/>role selector] -->|X-Role| API[FastAPI /chat]
    API --> Agent[LangChain agent<br/>memory per session + role]
    Agent --> LLM[Groq LLM]
    Agent -->|stdio, ITOPS_ROLE=role| MCP[MCP server<br/>registers only the role's tools]
    MCP --> Rules[itops domain rules<br/>lifecycle · SLA · KPIs]
    Rules --> DB[(SQLite: assets, owners,<br/>ISO 27001 controls & findings,<br/>tickets, drafts, audit log)]
    Jira[Jira Cloud] -.optional sync.-> DB
    Agent --> Audit[(audit_log)]
```

1. The API takes the user's role (from the `X-Role` header in this demo; from SSO in production).
2. **Every MCP server process works for one role only.** The agent starts one for each tool call, which takes about a second. The server registers only that role's tools and checks the role again inside every tool. A tool outside the role is neither visible to the LLM nor callable.
3. Business rules (what counts as expired, overdue or within SLA) live in plain Python in [`itops/`](itops) and are unit-tested. The LLM only chooses tools and writes the answer.
4. Every tool call (role, tool, arguments, success, row count) goes to the `audit_log` table, even if the LLM fails before it can answer. The user's question is stored only as a SHA-256 hash.

## Roles and tools

| Tool | Viewer | IT Ops | Compliance Officer | Auditor |
|---|:-:|:-:|:-:|:-:|
| `list_assets`, `get_asset` (findings hidden from viewers), `expiring_assets` | ✅ | ✅ | ✅ | ✅ |
| `compliance_issues`, `overdue_remediations` | | ✅ | ✅ | ✅ |
| `control_coverage` (ISO 27001 Annex A) | | | ✅ | ✅ |
| `delivery_kpis`, `sla_breaches` (Jira) | | ✅ | | ✅ |
| `draft_remediation_ticket` (draft only, needs approval) | | ✅ | ✅ | |
| `remediation_drafts` | | ✅ | ✅ | ✅ |
| `query_database` (read-only SQL) | | | | ✅ |
| `GET /audit` | | | | ✅ |

The auditor can see everything but change nothing, in line with segregation of duties. Switching role in the UI starts a separate conversation, so answers a higher role saw never carry over to a lower one.

## Governance rules (in [`itops/policy.py`](itops/policy.py))

| Rule | Value |
|---|---|
| Remediation deadline by finding severity | High 14 days · Medium 30 · Low 90 |
| Asset "near expiry" | warranty or license ends within 90 days |
| Ticket resolution SLA by Jira priority | Highest 3 days · High 7 · Medium 14 · Low 30 (missing priority counts as Medium) |
| KPI targets (RAG) | on-time delivery ≥ 85 %, SLA met ≥ 90 % (Amber within 10 points) |

**KPI definitions:**
- **On-time delivery:** share of tickets resolved in the period that were resolved on or before their due date. Only tickets with a due date count.
- **SLA met:** share of resolved tickets whose resolution time was within their priority's target.
- **Lifecycle and overdue states** are computed from dates whenever a tool runs and are never stored, so they can't go stale.

## What changed from the original projects

This repo combines and fixes three earlier projects of mine:

| From | Problem | Now |
|---|---|---|
| mcp-tool-agent | "Read-only" SQL was a prefix check: `WITH x AS (SELECT 1) DELETE FROM …` passed | Read-only enforced by SQLite (`mode=ro` + `query_only`); auditor-only |
| mcp-tool-agent | Raw user messages logged; internal errors returned to clients; test needed an API key | Questions hashed; generic error messages; tests run without a key |
| [IT-asset-compliance-tracker](https://github.com/sidd-24/IT-asset-compliance-tracker) | "Overdue remediation" was promised but never computed; statuses went stale | Deadline state computed from SLA and dates on every call |
| [IT-governance-status-reporter](https://github.com/sidd-24/IT-governance-status-reporter) | On-time rate was always 100 %; the "SLA" figure was done/total; it used the removed Jira `/search` endpoint; it crashed on tickets without a priority | Correct KPI formulas; Jira Cloud `/search/jql` with `nextPageToken`; missing priority handled |

## Project structure

```
├── itops/
│   ├── policy.py        # SLAs, KPI targets, role → tools
│   ├── repository.py    # Domain queries and business rules (unit-tested)
│   ├── schema.sql       # Tables incl. ISO 27001 controls, drafts, audit log
│   ├── seed.py          # Realistic demo data, dates relative to today
│   ├── jira.py          # Optional Jira Cloud connector
│   └── db.py            # Connections, enforced read-only mode
├── mcp_server/server.py # MCP tools, filtered and enforced per role
├── app/
│   ├── agent.py         # LangChain agent per role, memory, tool trace
│   ├── api.py           # FastAPI: /chat, /roles, /audit, /health
│   └── audit.py         # Audit log writer
├── streamlit_app.py     # Chat UI with role selector and tool trace
└── tests/               # 49 tests, no API key or network needed
```

## Running it

Use Python 3.11 (the version CI tests).

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows (source .venv/bin/activate on Mac/Linux)
pip install -r requirements.txt
copy .env.example .env            # then add your GROQ_API_KEY (free at console.groq.com)

python -m itops.seed              # demo database (also created automatically on first start)
uvicorn app.api:app --reload      # API on http://localhost:8000 (docs at /docs)
streamlit run streamlit_app.py    # UI on http://localhost:8501
```

API example:

```bash
curl -X POST http://localhost:8000/chat -H "Content-Type: application/json" -H "X-Role: compliance_officer" \
  -d '{"message": "Which ISO 27001 findings are overdue?", "session_id": "demo"}'
```

### Using real Jira data

Set `JIRA_BASE_URL`, `JIRA_EMAIL` and `JIRA_API_TOKEN` in `.env`, then:

```bash
python -m itops.jira --projects CLOUD PAY --days 90
```

This replaces the demo tickets of those projects with real ones. Open tickets are loaded whatever their age. The KPI tools then report on your Jira data.

## Tests

```bash
pytest -v
```

The tests cover the following, with a stub in place of the LLM:
- The business rules on exact handcrafted data: lifecycle status, overdue findings, KPI formulas and SLA breaches.
- That writes are rejected on the read-only connection, including the `WITH … DELETE` bypass.
- That each role's server registers and enforces exactly its tools, including a real MCP subprocess.
- The Jira connector against recorded responses.
- The audit log: tool calls are recorded even if the LLM fails halfway.
- The API: role handling, audit entries without question text, and error mapping without leaking internals.

## Limitations

- In this demo the role is taken from a request header. Production use needs real authentication (e.g. SSO/OIDC) to set it.
- Groq's free tier allows about 8,000 tokens per minute, so several long questions in quick succession can hit the limit. The API then returns a 429 with a clear message. Tool results are compacted to reduce this.
- Draft approval (and pushing approved drafts to Jira) is out of scope; drafts stay in the database.
- The asset and compliance data is generated demo data. The Jira connector is real but was tested against recorded responses, not a live site.
