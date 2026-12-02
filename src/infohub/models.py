"""Core data model.

Raw source records (e.g. GDELT rows) are stored as-is in source-specific tables.
Phase 1 clusters those raw records into `Event` nodes; `Edge` connects events.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class Domain(StrEnum):
    GEOPOLITICS = "geopolitics"
    FINANCE = "finance"
    TECH = "tech"
    DISASTER = "disaster"  # weather, earthquakes, other natural hazards
    OTHER = "other"


class EdgeType(StrEnum):
    # Pass A (cheap, symmetric)
    RELATED = "related"            # shared entities + close in time + similar text
    # Pass B (LLM-labelled, directed: source -> target)
    INFLUENCES = "influences"
    RESPONDS_TO = "responds_to"
    ESCALATES = "escalates"
    DEESCALATES = "deescalates"


class EdgeMethod(StrEnum):
    ENTITY_OVERLAP = "entity_overlap"
    EMBEDDING = "embedding"
    LLM = "llm"
    MANUAL = "manual"


class Entity(BaseModel):
    entity_id: str                     # Wikidata QID when linked (e.g. "Q30"), else "local:<slug>"
    name: str
    kind: str                          # country | person | org | place | topic
    country_iso3: str | None = None


class Event(BaseModel):
    """A node in the graph: one real-world happening, possibly reported many times."""

    event_id: str
    event_date: date
    title: str
    summary: str | None = None
    domain: Domain = Domain.OTHER
    countries: list[str] = Field(default_factory=list)   # ISO3 codes
    entity_ids: list[str] = Field(default_factory=list)
    importance: float = 0.0
    num_sources: int = 0
    source_urls: list[str] = Field(default_factory=list)
    lat: float | None = None
    lon: float | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Edge(BaseModel):
    source_event_id: str
    target_event_id: str
    edge_type: EdgeType
    method: EdgeMethod
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str | None = None          # one-line human-readable explanation (required for LLM edges)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
