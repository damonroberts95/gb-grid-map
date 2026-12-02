"""SSEN NeRDA in the server: GET /api/nerda/{nrn_or_line_uuid} (live readings on demand) and the background sweep
that keeps data/derived/nerda_latest.parquet (latest LV feeder current per secondary) fresh for the nerda_sites layer.

Wired from app.py with one line: `nerda.install(app, st)`. The sweep goes through
extra.nerda_client's shared rate limiter (<= 6 req/s, NERDA_RPS to change; a cycle is ~36 min). An on-demand request runs its reads in
parallel on the burst budget (NERDA_BURST_RPS, default 20) and pauses the sweep while it runs, so a panel fills in
about one API round trip (~2-6 s) instead of ~30-50 s. A click also writes that secondary's fresh LV current into
nerda_latest.parquet and rebuilds the live layer, so the clicked point recolours straight away. Never logs credentials.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..extra import nerda_client as nc

log = logging.getLogger("gridmap.nerda")

CACHE_S = 30            # on-demand: a click reads fresh data; this only absorbs double-clicks
AFTER_ONDEMAND = timedelta(minutes=15)
AFTER_SWEEP = timedelta(minutes=20)
WANT_TYPES = {"LineCurrent", "PhaseVoltage", "SinglePhaseActivePower", "SinglePhaseReactivePower",
              "SinglePhaseApparentPower", "ThreePhaseActivePower", "ThreePhaseReactivePower", "PowerFactor",
              "LineCurrentTHD", "PhaseVoltageTHD", "LineCurrentFrequency"}
MAX_LINES = 12          # per request: a primary can have 30 lines x 9 measurements
FETCH_WORKERS = 32      # on-demand concurrency: all of a typical secondary's ~30 reads in flight at once
SWEEP_WORKERS = 40      # sweep concurrency: latency is ~2-6 s, so 6 req/s needs ~36 in flight
SAVE_EVERY_S = 600      # sweep: persist + only_live build at least this often within a cycle
LATEST_COLS = {"nrn": str, "i_max": float, "t": str, "nf": int, "fetched": str}

# channel prefix -> (family, unit, how to summarise across phases)
FAMILIES = [
    (re.compile(r"^i[123n](_max|_min)?$"), "LineCurrent", "A"),
    (re.compile(r"^v[123](_max|_min)?$"), "PhaseVoltage", "V"),
    (re.compile(r"^p[123]?(_max|_min)?$"), "ActivePower", "kW"),
    (re.compile(r"^q[123]?(_max|_min)?$"), "ReactivePower", "kVAr"),
    (re.compile(r"^s[123]?(_max|_min)?$"), "ApparentPower", "kVA"),
    (re.compile(r"^pf[123]?$"), "PowerFactor", ""),
    (re.compile(r"^[iv][123]_thd$"), "THD", "%"),
    (re.compile(r"^f[123]$"), "Frequency", "Hz"),
]


def family(channel: str) -> tuple[str, str] | None:
    for rx, fam, unit in FAMILIES:
        if rx.match(channel):
            return fam, unit
    return None


def summarise(channels: dict[str, dict]) -> dict[str, dict]:
    """{channel: {v, ts}} -> {family: {"v": headline, "unit", "ts", "ch": {channel: value}}}. Headline = max phase
    current (neutral excluded), mean voltage/PF/frequency, sum of per-phase powers, max THD. Plain channels are
    preferred over _max/_min aggregates; those are the fallback."""
    out: dict[str, dict] = {}
    by_fam: dict[str, dict[str, dict]] = {}
    for ch, rec in channels.items():
        f = family(ch)
        if f:
            by_fam.setdefault(f[0], {})[ch] = {**rec, "unit": f[1]}
    for fam, chs in by_fam.items():
        plain = {c: r for c, r in chs.items() if not c.endswith(("_max", "_min"))}
        use = plain or chs
        if fam == "LineCurrent":
            use = {c: r for c, r in use.items() if not c.startswith("in")} or use
        vals = [r["v"] for r in use.values()]
        if fam in ("LineCurrent", "THD"):
            head = max(vals)
        elif fam in ("ActivePower", "ReactivePower", "ApparentPower"):
            head = sum(vals) if not any(c in use for c in ("p", "q", "s")) else max(vals)
        else:
            head = sum(vals) / len(vals)
        out[fam] = {"v": round(head, 3), "unit": next(iter(use.values()))["unit"],
                    "ts": max(r["ts"] or "" for r in use.values()) or None,
                    "ch": {c: round(r["v"], 3) for c, r in sorted(chs.items())}}
    return out


def resolve(idx: dict, ident: str) -> dict | None:
    """{"site": site dict, "lines": [line dicts]} for an NRN, or a single line for a line uuid / line name."""
    ident = ident.strip()
    for s in idx["sites"]:
        if s["nrn"] == ident and ident:
            return {"site": s, "lines": s["lines"]}
    for s in idx["sites"]:
        for ln in s["lines"]:
            if ident in (ln["uuid"], ln["name"]):
                return {"site": s, "lines": [ln]}
    return None


# ---- on-demand ----------------------------------------------------------------------------------------------------

_cache: dict[str, tuple[float, dict]] = {}
_cache_lock = threading.Lock()
_ondemand = threading.Event()
_ondemand_n = 0
_ondemand_lock = threading.Lock()


def _fetch_channels(mid: str, window: timedelta) -> dict[str, dict]:
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(mid)
        if hit and now - hit[0] < CACHE_S:
            return hit[1]
    ch = nc.parse_after(nc.get_after(mid, datetime.now(UTC) - window, burst=True))
    with _cache_lock:
        _cache[mid] = (now, ch)
        for k in [k for k, v in _cache.items() if now - v[0] > CACHE_S * 4]:
            _cache.pop(k, None)
    return ch


def readings(ident: str) -> dict | None:
    """Latest reading per line and measurement family, or None for an unknown id."""
    global _ondemand_n
    idx = nc.load_index()
    if idx is None:
        return None
    hit = resolve(idx, ident)
    if hit is None:
        return None
    lines = hit["lines"][:MAX_LINES]
    jobs = [(ln["name"], m["id"]) for ln in lines for m in ln["m"] if m["type"] in WANT_TYPES]
    with _ondemand_lock:
        _ondemand_n += 1
        _ondemand.set()
    try:
        ids = sorted({mid for _, mid in jobs})
        with ThreadPoolExecutor(FETCH_WORKERS) as ex:
            results = dict(zip(ids, ex.map(_safe_fetch, ids), strict=True))
    finally:
        with _ondemand_lock:
            _ondemand_n -= 1
            if _ondemand_n == 0:
                _ondemand.clear()
    out_lines = []
    for ln in lines:
        merged: dict[str, dict] = {}
        for m in ln["m"]:
            if m["type"] in WANT_TYPES:
                for c, rec in (results.get(m["id"]) or {}).items():
                    if c not in merged or (rec["ts"] or "") > (merged[c]["ts"] or ""):
                        merged[c] = rec
        out_lines.append({"line": ln["name"], "uuid": ln["uuid"], "feeder": ln["feeder"], "limit": ln["limit"],
                          "readings": summarise(merged)})
    s = hit["site"]
    # whole site only: a single-line request (line uuid/name) would write one feeder's current as the site max
    if s["k"] == "secondary" and len(hit["lines"]) == len(s["lines"]) <= MAX_LINES:
        point = site_current([results.get(i) or {} for ln in nc.lv_feeders(lines) if (i := nc.line_current_id(ln))])
        if point:
            on_point(s["nrn"], point)
    return {"nrn": s["nrn"], "name": s["n"], "kind": s["k"], "window_min": int(AFTER_ONDEMAND.total_seconds() / 60),
            "truncated": len(hit["lines"]) > MAX_LINES, "lines": out_lines,
            "fetched": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}


def _safe_fetch(mid: str) -> dict[str, dict]:
    """One failed read (HTTP error, non-JSON reply) shows as no data for that measurement, never a failed panel."""
    try:
        return _fetch_channels(mid, AFTER_ONDEMAND)
    except Exception as e:  # noqa: BLE001
        log.warning("nerda on-demand fetch failed: %s", e if isinstance(e, nc.NerdaError) else type(e).__name__)
        return {}


# ---- sweep ---------------------------------------------------------------------------------------------------------

def latest_path(data_dir: Path) -> Path:
    return data_dir / "derived" / "nerda_latest.parquet"


def sweep_targets(idx: dict) -> list[tuple[str, list[str]]]:
    """[(nrn, [LineCurrent measurement id per LV feeder])] for LV-monitored secondaries."""
    out = []
    for s in idx["sites"]:
        if s["k"] != "secondary":
            continue
        ids = [i for ln in nc.lv_feeders(s["lines"]) if (i := nc.line_current_id(ln))]
        if ids:
            out.append((s["nrn"], ids))
    return out


def site_current(feeders: list[dict[str, dict]]) -> tuple[float, str, int] | None:
    """Parsed channels per LV feeder -> max feeder current (A), newest timestamp, feeders with data; None if none."""
    vals = [r for ch in feeders if (r := nc.latest_from_channels(ch))]
    if not vals:
        return None
    return max(v for v, _ in vals), max(t for _, t in vals), len(vals)


def sweep_site(ids: list[str]) -> tuple[float, str, int] | None:
    """Max LV feeder current (A), newest timestamp and feeders read; None when nothing came back."""
    chans = []
    for mid in ids:
        while _ondemand.is_set():
            time.sleep(0.5)
        chans.append(nc.parse_after(nc.get_after(mid, datetime.now(UTC) - AFTER_SWEEP)))
    return site_current(chans)


def latest_row(res: tuple[float, str, int]) -> dict:
    i_max, t, nf = res
    return {"i_max": round(i_max, 1), "t": t, "nf": nf, "fetched": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}


def _no_point(nrn: str, res: tuple[float, str, int]) -> None:
    pass


on_point = _no_point  # install() points this at the sweeper: a click's fresh reading updates the map point


_save_lock = threading.Lock()


def save_latest(path: Path, new: dict[str, dict]) -> None:
    """Merge rows into the parquet. Re-reads the file under a lock, so a click's row and the sweep's rows never
    overwrite each other with stale copies."""
    import polars as pl
    with _save_lock:
        old = load_latest(path)
        # never replace a row with an older reading (a click's window can end before the sweep's last sample)
        _write_latest(pl, path, {**old, **{k: v for k, v in new.items()
                                           if k not in old or (v["t"] or "") >= (old[k]["t"] or "")}})


def _write_latest(pl: Any, path: Path, merged: dict[str, dict]) -> None:
    rows = [{"nrn": k, **v} for k, v in merged.items()]
    df = pl.DataFrame(rows, schema={k: pl.Float64 if v is float else pl.Int64 if v is int else pl.Utf8
                                    for k, v in LATEST_COLS.items()})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    df.write_parquet(tmp)
    tmp.replace(path)


def load_latest(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    import polars as pl
    return {r["nrn"]: r for r in pl.read_parquet(path).iter_rows(named=True)}


class Sweeper:
    def __init__(self, st: Any):
        self.st = st
        self.path = latest_path(st.data_dir)
        self._publish_lock = threading.Lock()
        self._click_pending = threading.Event()

    def point(self, nrn: str, res: tuple[float, str, int]) -> None:
        """A click read this secondary: save its row now and rebuild the live layer in the background. Clicks that
        land while a rebuild is queued share it."""
        save_latest(self.path, {nrn: latest_row(res)})
        if self._click_pending.is_set():
            return
        self._click_pending.set()

        def run() -> None:
            with self._publish_lock:
                self._click_pending.clear()
                self._publish()
        threading.Thread(target=run, name="nerda-click-publish", daemon=True).start()

    def publish(self) -> None:
        with self._publish_lock:
            self._publish()

    def _publish(self) -> None:
        """only_live build so the layer picks up the new parquet; skipped while a refresh is building."""
        from .. import build
        for _ in range(120):
            if not self.st.refreshing:
                break
            self.st.stop.wait(5)
        try:
            before = build.read_manifest(self.st.public).get("version")
            out = build.build_all(self.st.data_dir, only_live=True)
            m = self.st.manifest()
            if m.get("version") != before:
                self.st.bus.publish("manifest", m)
            self.st.bus.publish("live", {"feed": "nerda"})
            log.info("nerda sweep: map rebuilt (%s)", ",".join(out["changed"]) or "no change")
        except Exception:
            log.exception("nerda sweep: build failed")

    def cycle(self, idx: dict) -> None:
        targets = sweep_targets(idx)
        t0 = last_save = time.monotonic()
        new: dict[str, dict] = {}
        feeders = errors = reqs = 0
        auth_fail = 0
        with ThreadPoolExecutor(SWEEP_WORKERS) as ex:
            for i in range(0, len(targets), 40):  # chunks, so a stop request does not wait for the whole cycle
                chunk = targets[i:i + 40]
                for (nrn, ids), res in zip(chunk, ex.map(self._site, [t[1] for t in chunk]), strict=True):
                    reqs += len(ids)
                    if isinstance(res, Exception):
                        errors += 1
                        auth_fail = auth_fail + 1 if "HTTP 40" in str(res) else 0
                        if auth_fail >= 10:
                            log.error("nerda sweep: repeated auth failures, aborting cycle (key expired? --rotate)")
                            return
                        continue
                    auth_fail = 0
                    if res:
                        new[nrn] = latest_row(res)
                        feeders += res[2]
                if self.st.stop.is_set():
                    return
                if time.monotonic() - last_save > SAVE_EVERY_S and new:
                    save_latest(self.path, new)
                    new = {}
                    last_save = time.monotonic()
                    self.publish()
        if new:
            save_latest(self.path, new)
        dt = time.monotonic() - t0
        log.info("nerda sweep: cycle done in %.1f min: %d sites, %d requests (%.2f req/s), %d feeders with data, "
                 "%d site errors", dt / 60, len(targets), reqs, reqs / max(dt, 1), feeders, errors)
        self.publish()

    @staticmethod
    def _site(ids: list[str]) -> Any:
        try:
            return sweep_site(ids)
        except Exception as e:  # noqa: BLE001 - returned, counted by the caller
            return e

    def run(self) -> None:
        self.st.stop.wait(20)  # let the server settle first
        while not self.st.stop.is_set():
            try:
                if nc.credentials() is None:
                    log.info("nerda: no credentials, sweep disabled")
                    return
                nc.warn_if_key_old()
                age = nc.static_age_days()
                if age is None or age >= nc.STATIC_MAX_AGE_DAYS:
                    nc.fetch_static(force=True)
                idx = nc.load_index()
                if idx is None:
                    self.st.stop.wait(1800)
                    continue
                self.cycle(idx)
            except Exception:
                log.exception("nerda sweep failed")
                self.st.stop.wait(600)
            self.st.stop.wait(60)


def install(app: Any, st: Any) -> None:
    """Register GET /api/nerda/{ident} and start the sweep thread (daemon; stops with st.stop)."""
    from fastapi.responses import JSONResponse

    @app.get("/api/nerda/{ident}")
    def nerda_readings(ident: str):
        if nc.credentials() is None:
            return JSONResponse({"error": "NeRDA credentials not configured"}, status_code=503)
        try:
            res = readings(ident)
        except nc.NerdaError as e:
            return JSONResponse({"error": str(e)}, status_code=502)
        if res is None:
            return JSONResponse({"error": "unknown NRN / line, or static data not fetched yet"}, status_code=404)
        return res

    if st.scheduler:
        global on_point
        sweeper = Sweeper(st)
        on_point = sweeper.point
        threading.Thread(target=sweeper.run, name="nerda-sweep", daemon=True).start()
