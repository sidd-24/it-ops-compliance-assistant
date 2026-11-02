import os
import sqlite3
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql")


def database_path() -> Path:
    return Path(os.getenv("ITOPS_DATABASE", "./data/itops.db")).resolve()


def connect(path: Path | None = None, read_only: bool = False) -> sqlite3.Connection:
    """
    Opens the database. A read-only connection is enforced by SQLite itself
    (URI mode=ro plus PRAGMA query_only), not by inspecting the SQL text, so
    statements like "WITH x AS (SELECT 1) DELETE FROM assets" are refused.
    """
    path = path or database_path()
    if read_only:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only = ON")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def create_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    connection.commit()
