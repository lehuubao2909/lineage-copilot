"""Thin wrapper over the embedded Relate database (relate-db).

Relate is single-process: one connection owns a store at a time. Open with
`open_store()` as a context manager so the connection always closes and the
`.rl` file can then be read by the `relate` CLI or another process.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import relate

DEFAULT_STORE = Path("data/lineage.rl")

# Indexes are created after the bulk load (faster load, index built once).
INDEX_DDL = [
    "CREATE INDEX column_id FOR (c:Column) ON (c.id)",
    "CREATE INDEX table_name FOR (t:Table) ON (t.name)",
    "CREATE VECTOR INDEX column_embedding FOR (c:Column) ON c.embedding WITH [c.table]",
    "CREATE FULLTEXT INDEX column_text FOR (c:Column) ON EACH [c.name, c.description]",
]


@contextmanager
def open_store(path: Path | str = DEFAULT_STORE) -> Iterator["relate.Connection"]:
    conn = relate.connect(str(path))
    try:
        yield conn
    finally:
        conn.close()


def query(conn, cypher: str, params: dict | None = None) -> list[dict]:
    """Run a statement and return rows as plain dicts."""
    return [dict(row) for row in conn.execute(cypher, params or {}).fetchall()]


def create_indexes(conn) -> None:
    for ddl in INDEX_DDL:
        conn.execute(ddl)
