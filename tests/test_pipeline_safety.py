"""Partial-failure safety: adapters write all tables or none; DuckDB loads swap all tables or none."""

from __future__ import annotations

import duckdb
import polars as pl
import pytest

from gridmap import load
from gridmap.normalise import common as c


def _asset(uid: str) -> pl.DataFrame:
    return pl.DataFrame({"asset_uid": [uid], "operator": ["X"], "kind": ["PRIMARY"]})


def test_failed_adapter_keeps_previous_tables(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "DATA_DIR", tmp_path)
    c.write_table("X", "asset", _asset("X:old"))
    with pytest.raises(RuntimeError), c.all_or_nothing():
        c.write_table("X", "asset", _asset("X:new"))
        raise RuntimeError("queue table failed")
    assert pl.read_parquet(tmp_path / "norm/X/asset.parquet")["asset_uid"].to_list() == ["X:old"]
    assert not list((tmp_path / "norm/X").glob("*.tmp"))
    with c.all_or_nothing():
        c.write_table("X", "asset", _asset("X:new"))
    assert pl.read_parquet(tmp_path / "norm/X/asset.parquet")["asset_uid"].to_list() == ["X:new"]


def test_failed_load_rolls_back_and_connection_stays_usable(tmp_path):
    d = tmp_path / "derived"
    d.mkdir()
    pl.DataFrame({"a": [1]}).write_parquet(d / "site.parquet")
    con = duckdb.connect()
    assert load.load_derived(con, d) == {"site": 1}
    pl.DataFrame({"a": [1, 2]}).write_parquet(d / "site.parquet")
    (d / "zz_broken.parquet").write_bytes(b"not parquet")
    with pytest.raises(duckdb.Error):
        load.load_derived(con, d)
    assert con.execute("SELECT count(*) FROM site").fetchone()[0] == 1  # old table kept, not half-swapped
    (d / "zz_broken.parquet").unlink()
    assert load.load_derived(con, d) == {"site": 2}  # no "already in a transaction"


def test_non_table_files_not_loaded(tmp_path):
    pl.DataFrame({"a": [1]}).write_parquet(tmp_path / "places.parquet")
    pl.DataFrame({"a": [1]}).write_parquet(tmp_path / "site.parquet")
    assert set(load.load_derived(duckdb.connect(), tmp_path)) == {"site"}
