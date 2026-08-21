import ast
import json
import logging
import operator
import os
import sqlite3
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from tenacity import retry, stop_after_attempt, wait_exponential

load_dotenv()

logger = logging.getLogger("mcp-server")

mcp = FastMCP("mcp-tool-agent")

ALLOWED_ROOT = Path(
    os.getenv("MCP_ALLOWED_ROOT", "./data")
).resolve()

DATABASE_PATH = Path(
    os.getenv("SQLITE_DATABASE", "./data/example.db")
).resolve()


def _safe_path(filename: str) -> Path:
    """Prevent file lookup outside the configured directory."""
    candidate = (ALLOWED_ROOT / filename).resolve()

    if candidate != ALLOWED_ROOT and ALLOWED_ROOT not in candidate.parents:
        raise ValueError("File access outside the allowed directory is forbidden")

    return candidate


class SafeCalculator(ast.NodeVisitor):
    OPERATORS = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.Pow: operator.pow,
        ast.Mod: operator.mod,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }

    def visit_Expression(self, node: ast.Expression) -> float:
        return self.visit(node.body)

    def visit_Constant(self, node: ast.Constant) -> float:
        if not isinstance(node.value, (int, float)):
            raise ValueError("Only numeric values are supported")

        return node.value

    def visit_BinOp(self, node: ast.BinOp) -> float:
        operation = self.OPERATORS.get(type(node.op))

        if operation is None:
            raise ValueError("Unsupported operator")

        left = self.visit(node.left)
        right = self.visit(node.right)

        if isinstance(node.op, ast.Pow) and abs(right) > 10:
            raise ValueError("Exponent is too large")

        return operation(left, right)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> float:
        operation = self.OPERATORS.get(type(node.op))

        if operation is None:
            raise ValueError("Unsupported unary operator")

        return operation(self.visit(node.operand))

    def generic_visit(self, node: ast.AST) -> Any:
        raise ValueError("Invalid mathematical expression")


@mcp.tool()
def calculate(expression: str) -> dict[str, Any]:
    """
    Safely evaluate a mathematical expression.

    Example: calculate("25 * 4 + 10")
    """
    logger.info(
        "tool_call",
        extra={
            "tool_name": "calculate",
            "arguments": {"expression": expression},
        },
    )

    try:
        tree = ast.parse(expression, mode="eval")
        result = SafeCalculator().visit(tree)

        return {
            "success": True,
            "expression": expression,
            "result": result,
        }
    except Exception as exc:
        logger.exception("calculator_failed")

        return {
            "success": False,
            "error": str(exc),
        }


@mcp.tool()
def query_database(
    sql: str,
    parameters: list[Any] | None = None,
) -> dict[str, Any]:
    """
    Execute a read-only SQL query against the configured SQLite database.

    Only SELECT and WITH queries are allowed.
    """
    logger.info(
        "tool_call",
        extra={
            "tool_name": "query_database",
            "arguments": {"sql": sql, "parameters": parameters},
        },
    )

    normalized_sql = sql.strip().lower()

    if not (
        normalized_sql.startswith("select")
        or normalized_sql.startswith("with")
    ):
        return {
            "success": False,
            "error": "Only SELECT and WITH queries are allowed",
        }

    try:
        with sqlite3.connect(DATABASE_PATH) as connection:
            connection.row_factory = sqlite3.Row

            cursor = connection.execute(
                sql,
                parameters or [],
            )

            rows = [dict(row) for row in cursor.fetchall()]

        return {
            "success": True,
            "row_count": len(rows),
            "rows": rows,
        }
    except Exception as exc:
        logger.exception("database_query_failed")

        return {
            "success": False,
            "error": str(exc),
        }


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=5),
    reraise=True,
)
def _search_duckduckgo(query: str) -> list[dict[str, str]]:
    response = httpx.get(
        "https://api.duckduckgo.com/",
        params={
            "q": query,
            "format": "json",
            "no_html": 1,
            "skip_disambig": 1,
        },
        timeout=10,
    )

    response.raise_for_status()
    payload = response.json()

    results: list[dict[str, str]] = []

    if payload.get("AbstractText"):
        results.append(
            {
                "title": payload.get("Heading", query),
                "url": payload.get("AbstractURL", ""),
                "snippet": payload["AbstractText"],
            }
        )

    for topic in payload.get("RelatedTopics", []):
        if "Text" in topic:
            results.append(
                {
                    "title": topic["Text"],
                    "url": topic.get("FirstURL", ""),
                    "snippet": topic["Text"],
                }
            )

        if len(results) >= 5:
            break

    return results


@mcp.tool()
def web_search(query: str) -> dict[str, Any]:
    """
    Search the public web using DuckDuckGo.

    Returns a fallback response when the search service is unavailable.
    """
    logger.info(
        "tool_call",
        extra={
            "tool_name": "web_search",
            "arguments": {"query": query},
        },
    )

    try:
        results = _search_duckduckgo(query)

        if not results:
            return {
                "success": False,
                "query": query,
                "results": [],
                "error": (
                    "No reliable web results were returned. "
                    "The requested current information is unavailable."
                ),
            }

        return {
            "success": True,
            "query": query,
            "results": results,
        }
    except Exception as exc:
        logger.exception("web_search_failed")

        return {
            "success": False,
            "query": query,
            "results": [],
            "fallback": (
                "No reliable web results were returned. "
                "Do not answer latest/current questions from memory."
            ),
            "error": str(exc),
        }


@mcp.tool()
def lookup_file(filename: str) -> dict[str, Any]:
    """
    Read a text or JSON file from the configured data directory.
    """
    logger.info(
        "tool_call",
        extra={
            "tool_name": "lookup_file",
            "arguments": {"filename": filename},
        },
    )

    try:
        file_path = _safe_path(filename)

        if not file_path.exists():
            return {
                "success": False,
                "error": "File does not exist",
            }

        if not file_path.is_file():
            return {
                "success": False,
                "error": "Path is not a file",
            }

        if file_path.stat().st_size > 1_000_000:
            return {
                "success": False,
                "error": "File is larger than the 1 MB limit",
            }

        content = file_path.read_text(encoding="utf-8")

        if file_path.suffix.lower() == ".json":
            content = json.dumps(
                json.loads(content),
                indent=2,
            )

        return {
            "success": True,
            "filename": filename,
            "content": content,
        }
    except Exception as exc:
        logger.exception("file_lookup_failed")

        return {
            "success": False,
            "error": str(exc),
        }


if __name__ == "__main__":
    logger.info("starting_mcp_server")
    mcp.run(transport="stdio")