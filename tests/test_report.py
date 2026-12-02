"""Report layer: facts + metrics registries, views, /api/report/* on a tiny DB. No network."""

import duckdb
import pytest
from fastapi.testclient import TestClient
from test_stats_queue import _setup

from gridmap.normalise.schema import LV_SITE
from gridmap.report import facts, markdown, metrics
from gridmap.server.app import create_app


def test_registries_are_valid():
    fs = facts.load_facts()
    assert len(fs) > 50 and all(f.url.startswith("https://") and f.quote for f in fs)
    assert {f.topic for f in fs} <= set(facts.TOPICS)
    ms = metrics.load_metrics()
    assert {"lv.substations", "lv.monitored"} <= {m.id for m in ms}


def test_bad_fact_is_refused(tmp_path):
    (tmp_path / "x.yaml").write_text("- {id: a.b, topic: nope, metric: m, operator: GB, value: 1, unit: count, "
                                     "period: '2024', as_of: '2024', source: s, publisher: p, url: 'https://x', quote: q}")
    with pytest.raises(ValueError, match="topic"):
        facts.load_facts(tmp_path)


def test_fmt_units():
    assert markdown.fmt(21.1, "GBP_m") == "£21.1m" and markdown.fmt(8571, "count") == "8,571"
    assert markdown.fmt(73.3, "pct") == "73.3%" and markdown.fmt(None, "count") == "—"


def test_safe_query_refuses_writes_and_files():
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT 1 a UNION ALL SELECT 2")
    assert metrics.safe_query(con, "SELECT a FROM t ORDER BY a", limit=1) == {
        "columns": ["a"], "rows": [[1]], "truncated": True}
    for bad in ("DROP TABLE t", "COPY t TO 'x.csv'", "SELECT 1; SELECT 2", "SELECT * FROM read_csv('/etc/hosts')",
                "SELECT * FROM glob('*')"):
        with pytest.raises(ValueError):
            metrics.safe_query(con, bad)


def test_report_endpoints_on_tiny_db(tmp_path):
    root = _setup(tmp_path)
    con = duckdb.connect(str(root / "grid.duckdb"))
    for col in LV_SITE:  # the loader always conforms lv_site to the schema; the shared fixture is partial
        con.execute(f"ALTER TABLE lv_site ADD COLUMN IF NOT EXISTS {col} VARCHAR")
    con.execute("CREATE TABLE queue_project AS SELECT 'UKPN:p1' project_uid, 'UKPN' operator, 'accepted' status, "
                "'solar' technology, 5.0 export_mw, NULL::DOUBLE import_mw, NULL::DOUBLE storage_mw, 11.0 kv, "
                "'c' connection_point, NULL primary_name, NULL bsp_name, NULL gsp_name, NULL connection_date, "
                "NULL::DOUBLE lat, NULL::DOUBLE lon, 'ukpn_ecr' source_id, NULL as_of")
    con.close()
    with TestClient(create_app(root, scheduler=False)) as c:
        f = c.get("/api/report/facts?topic=lv_monitoring&operator=NGED").json()
        assert f["facts"] and all(x["operator"] == "NGED" and x["topic"] == "lv_monitoring" for x in f["facts"])

        m = c.get("/api/report/metrics?ids=lv.substations,queue.mw").json()["metrics"]
        by = {x["id"]: x for x in m}
        assert by["lv.substations"]["rows"] == [{"operator": "UKPN", "value": 3}]
        assert by["queue.mw"]["rows"] == [{"operator": "UKPN", "status": "accepted", "value": 5.0}]

        q = c.get("/api/report/query", params={"sql": "SELECT level, count(*) n FROM v_substation GROUP BY 1 ORDER BY 1"})
        assert q.status_code == 200 and ["LV", 3] in q.json()["rows"]
        assert c.post("/api/report/query", json={"sql": "DELETE FROM site"}).status_code == 400
        assert "v_lv" in c.get("/api/report/catalog").json()["tables"]

        md = c.get("/api/report/markdown?topics=lv_monitoring").text
        assert md.startswith("# ") and "## LV monitoring" in md and "](https://" in md
