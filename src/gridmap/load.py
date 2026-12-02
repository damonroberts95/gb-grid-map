"""Load data/norm/<OP>/<table>.parquet into DuckDB canonical tables (full replace per table).

Single writer: call only from the server/scheduler process or the refresh CLI, never concurrently.
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from .normalise.common import DATA_DIR
from .normalise.schema import TABLES

# derived files that are not DuckDB tables (read directly by server/places.py and the NeRDA layer)
NOT_TABLES = {"places", "nerda_latest"}


def _swap(con: duckdb.DuckDBPyConnection, tables: dict[str, str]) -> dict[str, int]:
    """{table: SELECT} -> replace every table in ONE transaction: all swap or none. On error, roll back, so the
    shared server connection is never left inside an open transaction and tables never mix old and new."""
    con.execute("BEGIN")
    try:
        for t, sql in tables.items():
            con.execute(f"CREATE OR REPLACE TABLE {t}__stage AS {sql}")
            con.execute(f"DROP TABLE IF EXISTS {t}")
            con.execute(f"ALTER TABLE {t}__stage RENAME TO {t}")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}


def _paths(files: list[Path]) -> str:
    return "[" + ", ".join("'" + str(f).replace("'", "''") + "'" for f in files) + "]"


def load_all(con: duckdb.DuckDBPyConnection, norm_dir: Path | None = None) -> dict[str, int]:
    norm_dir = norm_dir or DATA_DIR / "norm"
    tables = {}
    for table in TABLES:
        files = sorted(norm_dir.glob(f"*/{table}.parquet"))
        if files:
            tables[table] = f"SELECT * FROM read_parquet({_paths(files)}, union_by_name=true)"
    return _swap(con, tables)


def load_derived(con: duckdb.DuckDBPyConnection, derived_dir: Path | None = None) -> dict[str, int]:
    """Load data/derived/*.parquet (match output) as tables named after the file; same atomic swap as load_all."""
    derived_dir = derived_dir or DATA_DIR / "derived"
    return _swap(con, {f.stem: f"SELECT * FROM read_parquet({_paths([f])})"
                       for f in sorted(derived_dir.glob("*.parquet")) if f.stem not in NOT_TABLES})


if __name__ == "__main__":
    c = duckdb.connect(str(DATA_DIR / "grid.duckdb"))
    for t, n in load_all(c).items():
        print(f"{t:14} {n:,}")
