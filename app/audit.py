"""
Audit trail of every tool call the assistant makes on a user's behalf.
The question itself is stored only as a SHA-256 hash: enough to correlate
entries, without keeping what people typed.
"""
import hashlib
import json
from datetime import datetime, timezone

from itops.db import connect


def record_tool_calls(session_id: str, role: str, message: str, tools_used: list[dict]) -> None:
    if not tools_used:
        return
    message_hash = hashlib.sha256(message.encode("utf-8")).hexdigest()
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with connect() as connection:
        connection.executemany(
            "INSERT INTO audit_log (timestamp, session_id, role, tool, arguments, success, result_count, message_sha256) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(timestamp, session_id, role, t["tool"], json.dumps(t["arguments"], default=str),
              int(t["success"]), t["result_count"], message_hash) for t in tools_used],
        )
        connection.commit()


def recent_entries(limit: int = 100) -> list[dict]:
    with connect(read_only=True) as connection:
        rows = connection.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", [limit]).fetchall()
    return [dict(row) for row in rows]
