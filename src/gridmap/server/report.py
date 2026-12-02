"""/api/report/*: cited facts, normalised metrics, read-only SQL and markdown reports. Wired from app.py.

    GET  /api/report/facts?topic=&operator=      cited facts (facts.d)
    GET  /api/report/metrics?ids=&operator=      metric results with their data sources (metrics.d)
    GET  /api/report/catalog                     tables + views and their columns
    GET  /api/report/query?sql=&limit=           one SELECT, capped; POST with {"sql", "limit"} also works
    GET  /api/report/markdown?title=&topics=&metrics=&operator=   cited markdown document
"""

from __future__ import annotations

import logging
import threading

import duckdb
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from .. import build
from ..report import facts as facts_mod
from ..report import markdown, metrics, views

log = logging.getLogger("gridmap.report")


class QueryBody(BaseModel):
    sql: str
    limit: int = 1000


def _split(s: str | None) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def install(app: FastAPI, st) -> None:
    built = {"ver": None}
    guard = threading.Lock()

    def ready() -> None:
        """Views are rebuilt once per manifest version (after each data load)."""
        ver = build.read_manifest(st.public).get("version")
        with guard:
            if built["ver"] == ver and ver is not None:
                return
            with st.lock:
                views.ensure(st.cur(), st.lv_mon)
            built["ver"] = ver

    def select_facts(topic: str | None, operator: str | None) -> list[facts_mod.Fact]:
        fs = facts_mod.load_facts()
        tops, ops = _split(topic), _split(operator)
        return [f for f in fs if (not tops or f.topic in tops) and (not ops or f.operator in ops)]

    def run_metrics(ids: str | None, operator: str | None, topic: str | None = None) -> list[dict]:
        ready()
        want, tops = _split(ids), _split(topic)
        ms = [m for m in metrics.load_metrics() if (not want or m.id in want) and (not tops or m.topic in tops)]
        cur = st.cur()
        return [metrics.run(cur, m, _split(operator) or None) for m in ms]

    @app.get("/api/report/facts")
    def get_facts(topic: str | None = None, operator: str | None = None):
        return {"topics": facts_mod.TOPICS,
                "facts": [f.model_dump() for f in select_facts(topic, operator)]}

    @app.get("/api/report/metrics")
    def get_metrics(ids: str | None = None, operator: str | None = None, topic: str | None = None):
        return {"metrics": run_metrics(ids, operator, topic)}

    @app.get("/api/report/catalog")
    def get_catalog():
        ready()
        return {"tables": metrics.catalog(st.cur()), "views": list(views.VIEW_NAMES),
                "metrics": [m.model_dump(exclude={"sql"}) for m in metrics.load_metrics()]}

    def query(sql: str, limit: int) -> dict:
        ready()
        try:
            return metrics.safe_query(st.con, sql, limit)
        except (ValueError, duckdb.Error) as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/report/query")
    def get_query(sql: str, limit: int = 1000):
        return query(sql, limit)

    @app.post("/api/report/query")
    def post_query(body: QueryBody):
        return query(body.sql, body.limit)

    @app.get("/api/report/markdown", response_class=PlainTextResponse)
    def get_markdown(title: str = "GB and Ireland LV network: key figures", topics: str | None = None,
                     metrics_ids: str | None = Query(None, alias="metrics"), operator: str | None = None):
        fs = select_facts(topics, operator)
        ms = run_metrics(metrics_ids, operator, topics)
        return PlainTextResponse(markdown.render(title, fs, ms), media_type="text/markdown; charset=utf-8")
