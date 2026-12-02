"""Report CLI. Uses the running server (http://127.0.0.1:8787) if up, else opens the DB read-only.

    uv run python -I -m gridmap.report facts [--topic lv_monitoring] [--operator NGED]
    uv run python -I -m gridmap.report metrics [--ids lv.monitored,lv.mount] [--operator UKPN]
    uv run python -I -m gridmap.report query "SELECT operator, count(*) FROM v_lv GROUP BY 1"
    uv run python -I -m gridmap.report markdown [--title ...] [--topics ...] [-o docs/reports/x.md]
    uv run python -I -m gridmap.report check        # validate facts.d + metrics.d only
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

from ..settings import DATA_DIR
from . import facts as facts_mod
from . import markdown, metrics

SERVER = "http://127.0.0.1:8787"


def _server(path: str, params: dict) -> httpx.Response | None:
    try:
        r = httpx.get(SERVER + path, params={k: v for k, v in params.items() if v}, timeout=120)
    except httpx.HTTPError:
        return None
    r.raise_for_status()
    return r


def _local_con():
    import duckdb
    con = duckdb.connect(str(Path(DATA_DIR) / "grid.duckdb"), read_only=True)
    missing = {v for v in ("v_lv", "v_substation", "v_queue", "v_source")} - {
        r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if missing:
        sys.exit(f"views {sorted(missing)} not built yet: start the server once (it builds them after load)")
    return con


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="gridmap.report")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("facts")
    f.add_argument("--topic")
    f.add_argument("--operator")
    m = sub.add_parser("metrics")
    m.add_argument("--ids")
    m.add_argument("--operator")
    q = sub.add_parser("query")
    q.add_argument("sql")
    q.add_argument("--limit", type=int, default=200)
    md = sub.add_parser("markdown")
    md.add_argument("--title", default="GB and Ireland LV network: key figures")
    md.add_argument("--topics")
    md.add_argument("--metrics")
    md.add_argument("--operator")
    md.add_argument("-o", "--out")
    sub.add_parser("check")
    a = ap.parse_args(argv)

    if a.cmd == "check":
        print(f"{len(facts_mod.load_facts())} facts, {len(metrics.load_metrics())} metrics: ok")
        return
    if a.cmd == "facts":
        tops = set(filter(None, (a.topic or "").split(",")))
        ops = set(filter(None, (a.operator or "").split(",")))
        fs = [x for x in facts_mod.load_facts() if (not tops or x.topic in tops) and (not ops or x.operator in ops)]
        print("\n".join(markdown.facts_table(fs)))
        return
    if a.cmd == "query":
        r = _server("/api/report/query", {"sql": a.sql, "limit": a.limit})
        res = r.json() if r else metrics.safe_query(_local_con(), a.sql, a.limit)
        print("\t".join(res["columns"]))
        for row in res["rows"]:
            print("\t".join("" if v is None else str(v) for v in row))
        if res["truncated"]:
            print(f"... truncated at {a.limit} rows", file=sys.stderr)
        return
    if a.cmd == "metrics":
        r = _server("/api/report/metrics", {"ids": a.ids, "operator": a.operator})
        if r:
            ms = r.json()["metrics"]
        else:
            con, ids = _local_con(), set(filter(None, (a.ids or "").split(",")))
            ops = list(filter(None, (a.operator or "").split(","))) or None
            ms = [metrics.run(con.cursor(), x, ops) for x in metrics.load_metrics() if not ids or x.id in ids]
        print("\n".join(line for x in ms for line in markdown.metric_block(x)))
        return
    if a.cmd == "markdown":
        r = _server("/api/report/markdown", {"title": a.title, "topics": a.topics, "metrics": a.metrics,
                                              "operator": a.operator})
        if r:
            text = r.text
        else:
            con = _local_con()
            tops = set(filter(None, (a.topics or "").split(",")))
            ops = list(filter(None, (a.operator or "").split(","))) or None
            ids = set(filter(None, (a.metrics or "").split(",")))
            fs = [x for x in facts_mod.load_facts() if (not tops or x.topic in tops) and (not ops or x.operator in ops)]
            ms = [metrics.run(con.cursor(), x, ops) for x in metrics.load_metrics()
                  if (not ids or x.id in ids) and (not tops or x.topic in tops)]
            text = markdown.render(a.title, fs, ms)
        if a.out:
            Path(a.out).write_text(text)
            print(f"wrote {a.out} ({len(text):,} chars)")
        else:
            print(text)
        return


if __name__ == "__main__":
    main()
