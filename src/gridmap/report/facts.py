"""Cited facts registry: gridmap/facts.d/*.yaml. One entry per published number, each with its source link.

Add data by adding an entry (no code). `load_facts()` validates every file and fails loudly on a bad entry.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

FACTS_DIR = Path(__file__).resolve().parent.parent / "facts.d"

TOPICS = {  # order = order on the Stats page and in reports
    "lv_monitoring": "LV monitoring",
    "smart_meters": "Smart meters",
    "network_scale": "Network scale",
    "lct": "Low carbon technology",
    "regulation": "Regulation and funding",
    "performance": "Performance",
    "ltds": "LTDS scope",
}
Unit = Literal["count", "customers", "pct", "pct_rore", "score", "GBP_m", "GBP_bn", "km", "kV", "MW", "GW", "MVA"]
OPERATORS = {"UKPN", "SSEN", "SPEN", "NPG", "ENW", "NGED", "NIE", "ESB", "GB", "UK", "EW", "NI", "ROI"}


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", coerce_numbers_to_str=True)

    id: str
    topic: str
    metric: str
    operator: str
    value: float
    unit: Unit
    period: str
    as_of: str
    source: str
    publisher: str
    url: str
    page: int | None = None
    quote: str
    note: str | None = None

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+)+", v):
            raise ValueError("id must be dotted lowercase, e.g. ofgem.ed2fd.lre.gb")
        return v

    @field_validator("topic")
    @classmethod
    def _topic(cls, v: str) -> str:
        if v not in TOPICS:
            raise ValueError(f"topic must be one of {sorted(TOPICS)}")
        return v

    @field_validator("operator")
    @classmethod
    def _op(cls, v: str) -> str:
        if v not in OPERATORS:
            raise ValueError(f"operator must be one of {sorted(OPERATORS)}")
        return v

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("url must be https")
        return v

    @field_validator("as_of")
    @classmethod
    def _as_of(cls, v: str) -> str:
        if not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", v):
            raise ValueError("as_of must be YYYY, YYYY-MM or YYYY-MM-DD")
        return v

    def cite(self) -> str:
        """Short citation: source title, page."""
        return f"{self.source}{f', p{self.page}' if self.page else ''}"


def load_facts(path: Path = FACTS_DIR) -> list[Fact]:
    facts: list[Fact] = []
    for f in sorted(path.glob("*.yaml")):
        for i, raw in enumerate(yaml.safe_load(f.read_text()) or []):
            try:
                facts.append(Fact(**raw))
            except Exception as e:
                raise ValueError(f"{f.name} entry {i} ({raw.get('id') if isinstance(raw, dict) else raw}): {e}") from e
    dup = {x.id for x in facts if sum(y.id == x.id for y in facts) > 1}
    if dup:
        raise ValueError(f"duplicate fact ids: {sorted(dup)}")
    order = list(TOPICS)
    return sorted(facts, key=lambda x: (order.index(x.topic), x.operator, x.metric))
