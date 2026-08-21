
# MCP Tool Agent

A Python agent application that connects a LangGraph tool-calling agent to a custom Model Context Protocol (MCP) server.

The agent uses a Groq-hosted LLM to decide which MCP tools to call, execute multi-step tasks, and return a concise answer through a FastAPI endpoint.

## Features

- Custom MCP server built with the Python MCP SDK
- Four MCP tools:
	- Safe mathematical expression calculator
	- Read-only SQLite database queries
	- DuckDuckGo web search with retries and failure handling
	- Sandboxed text and JSON file lookup
- LangGraph ReAct-style agent orchestration
- Groq LLM integration through LangChain
- Multi-tool chaining for questions requiring several steps
- Retry handling for transient web-search failures
- Structured JSON logging
- FastAPI `/chat` and `/health` endpoints
- Pytest test suite
- File-system and database access restrictions

## Architecture

```mermaid
flowchart LR
		Client[HTTP client] --> API[FastAPI /chat]
		API --> Agent[LangGraph agent]
		Agent --> Groq[Groq LLM]
		Agent --> MCP[Local MCP server over stdio]
		MCP --> Calculator[Calculator]
		MCP --> Database[SQLite query tool]
		MCP --> Search[Web search]
		MCP --> Files[File lookup]
```

The FastAPI process starts the MCP server as a child process using the `stdio` transport. The MCP client discovers the available tools and gives them to the LangGraph agent. The LLM then chooses whether to answer directly or call one or more tools.

## Project Structure

```text
mcp-tool-agent/
├── app/
│   ├── __init__.py
│   ├── agent.py              # LangGraph agent and MCP client setup
│   ├── api.py                # FastAPI application and endpoints
│   └── logging_config.py      # JSON logging configuration
├── data/
│   ├── example.db            # Local SQLite database
│   └── example.txt           # Sample file for lookup testing
├── mcp_server/
│   ├── __init__.py
│   └── server.py              # MCP tools and safety checks
├── tests/
│   ├── __init__.py
│   └── test_api.py            # API tests
├── .env.example               # Environment variable template
├── .gitignore
├── requirements.txt
└── README.md
```

## Requirements

- Python 3.11 or newer
- A Groq API key
- Bash, Git Bash, or another Unix-compatible shell on Windows

## Installation

From the repository directory:

```bash
python -m venv .venv
source .venv/Scripts/activate
```

On Linux or macOS, activate the environment with:

```bash
source .venv/bin/activate
```

Install the dependencies:

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## Environment Configuration

Copy the template:

```bash
cp .env.example .env
```

Edit `.env`:

```env
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-20b
MCP_ALLOWED_ROOT=./data
SQLITE_DATABASE=./data/example.db
```

`GROQ_MODEL` must be an active model available to your Groq API key. You can list the models accessible to your account without printing the key:

```bash
set -a
source .env
set +a

curl -fsS https://api.groq.com/openai/v1/models \
	-H "Authorization: Bearer $GROQ_API_KEY" \
	| python -c 'import json,sys; print("\\n".join(model["id"] for model in json.load(sys.stdin)["data"]))'
```

Never commit `.env` or print the value of `GROQ_API_KEY` in logs.

## Sample Database

Create the sample database if it does not exist:

```bash
python -c "import sqlite3; c=sqlite3.connect('data/example.db'); c.execute('CREATE TABLE IF NOT EXISTS products (id INTEGER PRIMARY KEY, name TEXT, price REAL)'); c.executemany('INSERT INTO products (name, price) VALUES (?, ?)', [('Keyboard', 89.99), ('Monitor', 299.99), ('Mouse', 39.99)]); c.commit(); c.close()"
```

Create the sample lookup file:

```bash
printf '%s\n' 'The MCP Tool Agent supports calculator, database, web search, and file lookup tools.' > data/example.txt
```

The database tool is intentionally read-only. It permits `SELECT` and `WITH` queries and rejects write operations.

## Running the API

Start the development server from the project root:

```bash
source .venv/Scripts/activate
python -m uvicorn app.api:app --reload
```

The API is available at:

```text
http://127.0.0.1:8000
```

Interactive Swagger documentation is available at:

```text
http://127.0.0.1:8000/docs
```

Stop the server with `Ctrl+C`.

## API Endpoints

### Health check

```bash
curl http://127.0.0.1:8000/health
```

Response:

```json
{"status":"ok"}
```

### Chat

Request:

```bash
curl -X POST http://127.0.0.1:8000/chat \
	-H "Content-Type: application/json" \
	-d '{"message":"Calculate 25 * 18"}'
```

Response:

```json
{
	"answer": "25 × 18 = 450.",
	"message_count": 4
}
```

The `message_count` value includes the user message, tool calls, tool results, and final assistant message returned by the LangGraph execution.

## Example Requests

### Calculator

```bash
curl -X POST http://127.0.0.1:8000/chat \
	-H "Content-Type: application/json" \
	-d '{"message":"Calculate (1250 / 5) + 18"}'
```

### File lookup

File names are relative to `MCP_ALLOWED_ROOT`. Since the configured root is `./data`, use `example.txt`, not `data/example.txt`:

```bash
curl -X POST http://127.0.0.1:8000/chat \
	-H "Content-Type: application/json" \
	-d '{"message":"Read example.txt and summarize it"}'
```

### Database query

```bash
curl -X POST http://127.0.0.1:8000/chat \
	-H "Content-Type: application/json" \
	-d '{"message":"List all products and calculate the average price"}'
```

### Historical information

Questions about completed, dated events can be answered from the model's known information:

```bash
curl -X POST http://127.0.0.1:8000/chat \
	-H "Content-Type: application/json" \
	-d '{"message":"Who won the 2022 FIFA World Cup?"}'
```

### Current information

Questions containing terms such as `current`, `latest`, `today`, `now`, or `most recent` should invoke `web_search`:

```bash
curl -X POST http://127.0.0.1:8000/chat \
	-H "Content-Type: application/json" \
	-d '{"message":"Who is the current president of Germany?"}'
```

If the search service returns no reliable results, the agent should say that current information could not be retrieved instead of presenting an outdated answer as current.

## MCP Tools

### `calculate`

Evaluates basic arithmetic using Python's AST parser. It supports numeric constants, addition, subtraction, multiplication, division, powers, modulo, and unary plus or minus. It does not execute arbitrary Python code.

### `query_database`

Runs parameterized read-only queries against the configured SQLite database. Only SQL statements beginning with `SELECT` or `WITH` are accepted.

### `web_search`

Queries DuckDuckGo's Instant Answer API. The request is retried up to three times with exponential backoff. Empty results are returned as an explicit failure so the agent does not treat missing live data as evidence.

DuckDuckGo Instant Answers are limited and may not provide a result for every query. For production use, replace this implementation with a search provider that offers reliable result coverage and source citations.

### `lookup_file`

Reads text and JSON files below `MCP_ALLOWED_ROOT`. Directory traversal outside the configured root is rejected, and files larger than 1 MB are not read.

## Logging

The application writes structured JSON logs to standard output. Log events include:

- MCP tool loading
- Agent requests and responses
- Tool names and arguments
- Tool failures
- Web-search retry failures

Run with more detailed Uvicorn output during development:

```bash
python -m uvicorn app.api:app --log-level debug
```

Do not place API keys or other secrets in log messages.

## Testing

Run the test suite:

```bash
pytest -q
```

Run a syntax check for the main modules:

```bash
python -m py_compile app/agent.py app/api.py mcp_server/server.py
```

Unit tests should mock Groq, the MCP client, and external web requests. Tests should not depend on live model responses or internet availability.

## Troubleshooting

### Pylance cannot resolve imports

Select the project virtual environment in VS Code:

```text
E:\GitProjects\mcp-tool-agent\.venv\Scripts\python.exe
```

Use `Ctrl+Shift+P`, choose `Python: Select Interpreter`, select the path above, and reload the VS Code window.

### Model not found

The configured model may be retired or unavailable to the current key. List accessible models using the command in the Environment Configuration section, update `GROQ_MODEL`, stop Uvicorn, and start it again.

### `/chat` returns `Agent request failed`

Check the Uvicorn terminal for the structured traceback. Common causes are:

- Missing or invalid `GROQ_API_KEY`
- An unavailable `GROQ_MODEL`
- Uvicorn running from a directory other than the project root
- A dependency installed outside the active virtual environment

Confirm the environment without exposing the key:

```bash
python -c "import os; from dotenv import load_dotenv; load_dotenv(); print('key loaded:', bool(os.getenv('GROQ_API_KEY'))); print('model:', os.getenv('GROQ_MODEL'))"
```

### File not found

File lookup paths are relative to `MCP_ALLOWED_ROOT`. With `MCP_ALLOWED_ROOT=./data`, request `example.txt`, not `data/example.txt`.

### Web search returns no results

This is a supported failure mode. The agent should report that current information was unavailable. Verify internet connectivity and consider replacing DuckDuckGo Instant Answers with a production search API.

## Security Notes

- Rotate any API key that has been exposed in a terminal, screenshot, chat, commit, or log.
- Keep `.env` out of version control.
- Keep the MCP server's allowed file root narrow.
- Do not permit arbitrary SQL write statements through the database tool.
- Keep the SQLite database on a trusted local path.
- Add authentication, request limits, and HTTPS before exposing the FastAPI service beyond localhost.
- Add an allowlist of permitted web domains if the application will be used in a controlled enterprise environment.

## Git Hygiene

Before committing, verify that secrets and local runtime files are ignored:

```bash
git status
git check-ignore .env .venv
```

Commit the source and documentation only:

```bash
git add app mcp_server tests requirements.txt README.md .env.example .gitignore
git commit -m "Build MCP tool calling agent"
```

## Known Limitations

- The web-search implementation uses DuckDuckGo Instant Answers rather than a full search index.
- Historical answers are generated by the LLM and are not automatically sourced.
- The current API has no authentication or rate limiting.
- The MCP server is launched as a local subprocess and is not yet deployed as an independent remote MCP service.
- The sample test suite is intentionally small and should be expanded with mocked tool and agent tests.

## License

This project does not currently declare a license. Add an appropriate license file before distributing it.
