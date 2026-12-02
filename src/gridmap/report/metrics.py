"""Metrics registry: gridmap/metrics.d/*.yaml. Each metric is one SQL query over the report views.

Add a metric by adding an entry (no code):
    - id: lv.substations            # dotted, unique
      title: LV substations held
      topic: network_scale          # same topics as facts
      unit: count
      cite: v_lv                    # view whose source_id rows are cited (optional)
      sql: SELECT operator, count(*) AS value FROM v_lv GROUP BY ALL ORDER BY 1
Rule: the query returns a `value` column; every other column is a dimension (operator, level, band...).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from .facts import TOPICS
from .views import VIEW_NAMES

METRICS_DIR = Path(__file__).resolve().parent.parent / "metrics.d"
MAX_ROWS = 5000


class Metric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    topic: str
    unit: str
    sql: str
    cite: str | None = None
    note: str | None = None


def load_metrics(path: Path = METRICS_DIR) -> list[Metric]:
    out: list[Metric] = []
    for f in sorted(path.glob("*.yaml")):
        for i, raw in enumerate(yaml.safe_load(f.read_text()) or []):
            try:
                m = Metric(**raw)
            except Exception as e:
                raise ValueError(f"{f.name} entry {i}: {e}") from e
            if m.topic not in TOPICS:
                raise ValueError(f"{f.name} {m.id}: topic must be one of {sorted(TOPICS)}")
            if m.cite and m.cite not in VIEW_NAMES:
                raise ValueError(f"{f.name} {m.id}: cite must be one of {VIEW_NAMES}")
            out.append(m)
    ids = [m.id for m in out]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate metric ids")
    return out


def _rows(cur, sql: str, params: list | None = None) -> list[dict]:
    cur.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchmany(MAX_ROWS)]


def sources_for(cur, view: str, operators: list[str] | None = None) -> list[dict]:
    """Sources behind a view's rows, newest fetch each: what to cite for numbers computed from it."""
    where = "WHERE list_contains(?, v.operator)" if operators else ""
    return _rows(cur, f"""SELECT s.source_id, s.operator, s.url, s.licence, s.attribution, s.as_of, s.fetched_at
                          FROM (SELECT DISTINCT source_id, operator FROM {view}) v
                          JOIN v_source s USING (source_id) {where} ORDER BY 2, 1""",
                 [operators] if operators else None)


def run(cur, m: Metric, operators: list[str] | None = None) -> dict:
    rows = _rows(cur, m.sql)
    if operators:
        rows = [r for r in rows if r.get("operator") in operators]
    dims = [c for c in (rows[0] if rows else {}) if c != "value"]
    return {"id": m.id, "title": m.title, "topic": m.topic, "unit": m.unit, "note": m.note, "dims": dims,
            "rows": rows, "sources": sources_for(cur, m.cite, operators) if m.cite else []}


# ---- ad-hoc read-only SQL ----

_BLOCK = re.compile(r"\b(read_\w+|\w*_scan|glob|sniff_csv|query|query_table|getenv|duckdb_secrets|"
                    r"duckdb_settings)\s*\(", re.IGNORECASE)


def safe_query(con, sql: str, limit: int = 1000) -> dict:
    """Run SELECT statements only, on loaded tables/views, capped at `limit` rows. Raises ValueError if refused."""
    stmts = con.extract_statements(sql)
    if len(stmts) != 1:
        raise ValueError("send exactly one statement")
    import duckdb
    if stmts[0].type != duckdb.StatementType.SELECT:
        raise ValueError("only SELECT is allowed")
    if _BLOCK.search(sql):
        raise ValueError("file and system functions are not allowed")
    cur = con.cursor()
    cur.execute(sql)
    cols = [d[0] for d in cur.description]
    limit = max(1, min(limit, MAX_ROWS))
    data = cur.fetchmany(limit + 1)
    return {"columns": cols, "rows": [list(r) for r in data[:limit]], "truncated": len(data) > limit}


def catalog(cur) -> dict:
    """Tables and views with their columns: what a report query can use."""
    rows = _rows(cur, """SELECT table_name, column_name, data_type FROM information_schema.columns
                         WHERE table_schema = 'main' ORDER BY table_name, ordinal_position""")
    out: dict[str, list[str]] = {}
    for r in rows:
        out.setdefault(r["table_name"], []).append(f"{r['column_name']} {r['data_type']}")
    return out
