from datetime import date

import pytest

from itops import seed
from itops.db import connect, create_schema

TODAY = date(2026, 6, 15)


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """Seeded demo database in a temp folder; ITOPS_DATABASE points to it."""
    path = tmp_path / "itops.db"
    with connect(path) as connection:
        seed.build(connection, today=TODAY)
    monkeypatch.setenv("ITOPS_DATABASE", str(path))
    return path


@pytest.fixture
def empty_db(tmp_path):
    """Schema only, for tests that insert exactly the rows they need."""
    connection = connect(tmp_path / "empty.db")
    create_schema(connection)
    connection.execute("INSERT INTO owners VALUES ('OWN-01', 'Anna', 'anna@example.com', 'IT', 'Lead')")
    connection.execute("INSERT INTO controls VALUES ('A.8.8', 'Management of technical vulnerabilities', 'Technological')")
    connection.execute("INSERT INTO controls VALUES ('A.5.9', 'Inventory of assets', 'Organizational')")
    yield connection
    connection.close()
