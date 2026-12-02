"""DuckDB connection helpers."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

import duckdb

from infohub.config import DB_PATH


def connect(path: Path | str = DB_PATH) -> duckdb.DuckDBPyConnection:
    """Open (creating if needed) the DuckDB database and ensure the schema exists."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    init_schema(con)
    return con


def init_schema(con: duckdb.DuckDBPyConnection) -> None:
    sql = files("infohub").joinpath("schema.sql").read_text(encoding="utf-8")
    con.execute(sql).fetchall()
