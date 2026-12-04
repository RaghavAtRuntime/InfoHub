"""Project-wide configuration: which countries are in scope, paths, thresholds.

Scaling up later (G20, regional powers, ...) should only require editing
COUNTRIES below.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Country:
    name: str
    iso3: str  # ISO 3166-1 alpha-3; also what GDELT/CAMEO uses for actor country codes
    fips: str  # FIPS 10-4; what GDELT uses for *geographic* country codes


# Phase 0-1 scope: G7 + Russia, China, India.
COUNTRIES: tuple[Country, ...] = (
    Country("United States", "USA", "US"),
    Country("Canada", "CAN", "CA"),
    Country("United Kingdom", "GBR", "UK"),
    Country("France", "FRA", "FR"),
    Country("Germany", "DEU", "GM"),
    Country("Italy", "ITA", "IT"),
    Country("Japan", "JPN", "JA"),
    Country("Russia", "RUS", "RS"),
    Country("China", "CHN", "CH"),
    Country("India", "IND", "IN"),
)

ISO3_CODES: frozenset[str] = frozenset(c.iso3 for c in COUNTRIES)
FIPS_CODES: frozenset[str] = frozenset(c.fips for c in COUNTRIES)
FIPS_TO_ISO3: dict[str, str] = {c.fips: c.iso3 for c in COUNTRIES}

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("INFOHUB_DATA_DIR", PROJECT_ROOT / "data"))
DB_PATH = Path(os.environ.get("INFOHUB_DB", DATA_DIR / "infohub.duckdb"))
CACHE_DIR = DATA_DIR / "cache"

# GDELT raw records with fewer sources than this are dropped at ingest time.
# Kept deliberately low in Phase 0 so we can study the distribution before tuning.
GDELT_MIN_SOURCES = int(os.environ.get("INFOHUB_GDELT_MIN_SOURCES", "2"))

# A record whose event date is more than this many days before GDELT added it
# is old news resurfacing (anniversaries, retrospectives) and is dropped.
GDELT_MAX_STALE_DAYS = int(os.environ.get("INFOHUB_GDELT_MAX_STALE_DAYS", "3"))

# ---- Graph building (Phase 1)
NODES_PER_DAY = int(os.environ.get("INFOHUB_NODES_PER_DAY", "150"))
EDGE_WINDOW_DAYS = 2          # events up to this many days apart can be linked
EDGE_MIN_CONFIDENCE = 0.25
EDGES_PER_NODE = 5            # keep only each node's strongest links
CLUSTER_SIMILARITY = 0.45     # TF-IDF cosine needed to merge two articles into one event
EXPORT_DAYS = 14
FETCH_TITLES = os.environ.get("INFOHUB_FETCH_TITLES", "1") == "1"

# ---- Structured feeds (Phase 2)
FEED_NODES_PER_DAY = int(os.environ.get("INFOHUB_FEED_NODES_PER_DAY", "40"))
QUAKE_MIN_MAG_SCOPE = 6.0      # in-scope countries
QUAKE_MIN_MAG_GLOBAL = 7.0     # anywhere
MARKET_MOVE_Z = 2.0            # daily move must be this many std devs from normal
HN_MIN_POINTS = 300
HN_MAX_PER_DAY = 8

# ---- Influence layer (Phase 3): judged by a local model on the user's machine
SITE_URL = os.environ.get("INFOHUB_SITE_URL", "https://raghavatruntime.github.io/InfoHub")
INFLUENCE_FILE = Path(os.environ.get("INFOHUB_INFLUENCE_FILE", PROJECT_ROOT / "influence" / "judgements.jsonl"))
CANDIDATES_PER_DAY = 60         # pairs offered to the model per day (by the later event's date)
CANDIDATE_MAX_GAP_DAYS = 3      # A may precede B by at most this many days
INFLUENCE_MIN_CONFIDENCE = 0.6  # judgements below this are kept on file but not drawn
