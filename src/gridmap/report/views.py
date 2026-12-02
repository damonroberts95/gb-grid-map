"""Normalised report views over the loaded DuckDB tables. One shape for every operator and level.

    v_substation  GSP / BSP / PRIMARY sites and LV substations in one table (level column).
                  Headroom kept in its published unit: MW columns and MVA columns, never mixed.
    v_lv          LV substations with derived bands: kVA band, utilisation band, mount (ground/pole), monitored.
    v_queue       ECR / queue projects: status, technology, MW, connection points.
    v_source      latest fetch per source: url, licence, attribution, as_of. Join on source_id to cite rows.

Built by `ensure(con, monitored)` after each data load. `lv_attr` is a real table (mount + monitor flags are
computed in Python from the same rules as the map tiles).
"""

from __future__ import annotations

import logging

import duckdb
import polars as pl

log = logging.getLogger("gridmap.report")

# (operator, upper bound, label); first match wins, else the top label
KVA_BANDS = [("<=", 50, "<=50"), ("<=", 100, "51-100"), ("<=", 200, "101-200"), ("<=", 500, "201-500"),
             ("<=", 1000, "501-1000")]
UTIL_BANDS = [("<", 60, "<60%"), ("<", 85, "60-85%"), ("<=", 100, "85-100%")]  # map: <60 green, <85 amber


def _band(col: str, bands: list[tuple[str, float, str]], top: str) -> str:
    cases = " ".join(f"WHEN {col} {op} {hi} THEN '{lab}'" for op, hi, lab in bands)
    return f"CASE WHEN {col} IS NULL THEN NULL {cases} ELSE '{top}' END"


VIEWS = f"""
CREATE OR REPLACE VIEW v_source AS
SELECT source_id, operator, category, url, licence, attribution, as_of, fetched_at, status, rows FROM (
  SELECT *, row_number() OVER (PARTITION BY source_id ORDER BY fetched_at DESC) rn
  FROM source_run WHERE status IN ('ok', 'unchanged')) WHERE rn = 1;

CREATE OR REPLACE VIEW v_lv AS
SELECT l.asset_uid AS id, l.operator, l.name, l.lat, l.lon, l.kv_hv, l.transformer_kva,
       {_band('l.transformer_kva', KVA_BANDS, '>1000')} AS kva_band,
       l.utilisation_pct, {_band('l.utilisation_pct', UTIL_BANDS, '>100%')} AS util_band,
       l.customers, a.mount, a.mount_inferred, coalesce(a.monitored, false) AS monitored, a.monitor_source,
       l.upstream_primary, l.source_id, l.as_of
FROM lv_site l LEFT JOIN lv_attr a USING (asset_uid);

CREATE OR REPLACE VIEW v_substation AS
SELECT s.site_id AS id, s.operator, s.kind AS level, s.name, s.lat, s.lon, s.kv_max AS kv,
       NULL::DOUBLE AS transformer_kva, NULL::BIGINT AS customers, NULL::DOUBLE AS utilisation_pct,
       c.gen_headroom_mw, c.demand_headroom_mw, c.demand_headroom_mva, c.firm_capacity_mva,
       q.queued_mw, q.connected_mw, NULL::BOOLEAN AS monitored, s.parent_site_id AS parent_id,
       c.basis AS headroom_basis, c.source_id, c.as_of
FROM site s LEFT JOIN site_capacity c USING (site_id) LEFT JOIN site_queue q USING (site_id)
UNION ALL BY NAME
SELECT id, operator, 'LV' AS level, name, lat, lon, kv_hv AS kv, transformer_kva, customers, utilisation_pct,
       monitored, upstream_primary AS parent_id, source_id, as_of
FROM v_lv;

CREATE OR REPLACE VIEW v_queue AS
SELECT project_uid AS id, operator, status, technology, export_mw, import_mw, storage_mw, kv,
       connection_point, primary_name, bsp_name, gsp_name, connection_date, lat, lon, source_id, as_of
FROM queue_project;
"""

VIEW_NAMES = ("v_source", "v_lv", "v_substation", "v_queue")


def lv_attr(con: duckdb.DuckDBPyConnection, monitored: dict[str, tuple[str, str | None]]) -> pl.DataFrame:
    """asset_uid, mount ('ground'|'pole'|null), mount_inferred, monitored, monitor_source. Same rules as lv tiles."""
    from ..extra.lv_common import with_mount
    df = pl.from_arrow(con.sql("SELECT asset_uid, native_ids, transformer_kva FROM lv_site").to_arrow_table())
    df = with_mount(df).select(
        "asset_uid",
        pl.col("mt").replace_strict({"g": "ground", "p": "pole"}, default=None, return_dtype=pl.Utf8).alias("mount"),
        (pl.col("mti") == 1).fill_null(False).alias("mount_inferred"))
    mon = pl.DataFrame({"asset_uid": list(monitored), "monitor_source": [v[0] for v in monitored.values()]},
                       schema={"asset_uid": pl.Utf8, "monitor_source": pl.Utf8})
    return (df.join(mon, on="asset_uid", how="left")
            .with_columns(pl.col("monitor_source").is_not_null().alias("monitored")))


def ensure(con: duckdb.DuckDBPyConnection, monitored: dict[str, tuple[str, str | None]]) -> None:
    """(Re)build lv_attr and the views. Call after each load; cheap enough (~1 s for 700k LV rows)."""
    con.register("lv_attr_new", lv_attr(con, monitored).to_arrow())
    try:
        con.execute("CREATE OR REPLACE TABLE lv_attr AS SELECT * FROM lv_attr_new")
    finally:
        con.unregister("lv_attr_new")
    for stmt in filter(str.strip, VIEWS.split(";")):
        try:
            con.execute(stmt)
        except duckdb.Error as e:  # a source table not loaded yet: that view only is missing
            log.warning("report view skipped: %s", str(e).splitlines()[0])
