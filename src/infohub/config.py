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
