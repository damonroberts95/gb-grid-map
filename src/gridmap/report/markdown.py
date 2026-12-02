"""Render facts + metrics as a cited markdown report. Every number links to its source."""

from __future__ import annotations

from datetime import date

from .facts import TOPICS, Fact


def fmt(value: float | None, unit: str) -> str:
    if value is None:
        return "—"
    v = float(value)
    n = f"{v:,.0f}" if v.is_integer() or abs(v) >= 1000 else f"{v:,.2f}".rstrip("0").rstrip(".")
    return {"GBP_m": f"£{n}m", "GBP_bn": f"£{n}bn", "pct": f"{n}%", "pct_rore": f"{n}% RoRE", "kV": f"{n} kV",
            "MW": f"{n} MW", "GW": f"{n} GW", "MVA": f"{n} MVA", "kVA": f"{n} kVA", "km": f"{n} km"}.get(unit, n)


def _cell(s: object) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def facts_table(facts: list[Fact]) -> list[str]:
    out = ["| Metric | Operator | Value | Period | Source |", "|---|---|---|---|---|"]
    for f in facts:
        note = f" ({f.note})" if f.note else ""
        out.append(f"| {_cell(f.metric)} | {f.operator} | {fmt(f.value, f.unit)} | {_cell(f.period)} | "
                   f"[{_cell(f.cite())}]({f.url}){_cell(note)} |")
    return out


def _links(sources: list[dict]) -> str:
    return " · ".join(f"[{s['operator']} {s['source_id']}]({s['url']})" if s.get("url") else s["source_id"]
                      for s in sources)


def metric_block(m: dict, sources: bool = True) -> list[str]:
    out = [f"**{m['title']}** ({m['unit']})" + (f". {m['note']}" if m.get("note") else ""), ""]
    dims = m["dims"]
    out += ["| " + " | ".join([d.replace("_", " ").title() for d in dims] + ["Value"]) + " |",
            "|" + "---|" * (len(dims) + 1)]
    for r in m["rows"]:
        out.append("| " + " | ".join([_cell(r[d]) for d in dims] + [fmt(r["value"], m["unit"])]) + " |")
    if sources and m["sources"]:
        out += ["", f"Sources: {_links(m['sources'])}"]
    return out + [""]


def render(title: str, facts: list[Fact], metrics: list[dict], today: date | None = None) -> str:
    today = today or date.today()
    intro = (f"Generated {today.isoformat()}. Facts: figures published by regulators, government and operators. "
             "Metrics: computed from the open data this app holds.")
    out = [f"# {title}", "", intro, ""]
    for topic, label in TOPICS.items():
        fs = [f for f in facts if f.topic == topic]
        ms = [m for m in metrics if m["topic"] == topic]
        if not fs and not ms:
            continue
        out += [f"## {label}", ""]
        if fs:
            out += facts_table(fs) + [""]
        for m in ms:
            out += metric_block(m, sources=False)
    used = {s["source_id"]: s for m in metrics for s in m["sources"]}
    if used:
        out += ["## Open data sources for metrics", "", _links(sorted(used.values(), key=lambda s: (s["operator"],
                                                                                               s["source_id"]))), ""]
    return "\n".join(out).rstrip() + "\n"
