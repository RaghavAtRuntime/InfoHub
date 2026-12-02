"""GDELT 2.0 Events ingester.

GDELT publishes a new events "export" file every 15 minutes:
    http://data.gdeltproject.org/gdeltv2/YYYYMMDDHHMMSS.export.CSV.zip
Each file is tab-separated, has no header and 61 columns (see GDELT_COLUMNS).

Pipeline for one day:
    urls -> download (cached) -> parse -> filter to in-scope countries
         -> score importance -> load into DuckDB `gdelt_events`

All transform steps are pure functions on DataFrames so they can be tested
offline against tests/fixtures/.
"""

from __future__ import annotations

import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import requests

if TYPE_CHECKING:
    import duckdb

from infohub.config import (
    CACHE_DIR,
    FIPS_CODES,
    FIPS_TO_ISO3,
    GDELT_MAX_STALE_DAYS,
    GDELT_MIN_SOURCES,
    ISO3_CODES,
)
from infohub.text import story_key

log = logging.getLogger(__name__)


def _utcnow() -> datetime:
    """Naive UTC timestamp (DuckDB TIMESTAMP has no zone)."""
    return datetime.now(UTC).replace(tzinfo=None)

BASE_URL = "http://data.gdeltproject.org/gdeltv2"

# Official GDELT 2.0 Event Database column order (61 columns).
_ACTOR_COLS = [
    "Code", "Name", "CountryCode", "KnownGroupCode", "EthnicCode",
    "Religion1Code", "Religion2Code", "Type1Code", "Type2Code", "Type3Code",
]
_GEO_COLS = [
    "Geo_Type", "Geo_FullName", "Geo_CountryCode", "Geo_ADM1Code",
    "Geo_ADM2Code", "Geo_Lat", "Geo_Long", "Geo_FeatureID",
]
GDELT_COLUMNS: list[str] = (
    ["GLOBALEVENTID", "SQLDATE", "MonthYear", "Year", "FractionDate"]
    + [f"Actor1{c}" for c in _ACTOR_COLS]
    + [f"Actor2{c}" for c in _ACTOR_COLS]
    + ["IsRootEvent", "EventCode", "EventBaseCode", "EventRootCode", "QuadClass",
       "GoldsteinScale", "NumMentions", "NumSources", "NumArticles", "AvgTone"]
    + [f"Actor1{c}" for c in _GEO_COLS]
    + [f"Actor2{c}" for c in _GEO_COLS]
    + [f"Action{c}" for c in _GEO_COLS]
    + ["DATEADDED", "SOURCEURL"]
)
assert len(GDELT_COLUMNS) == 61

# Column order of the DuckDB `gdelt_events` table.
TABLE_COLUMNS: list[str] = [
    "global_event_id", "event_date", "date_added",
    "actor1_code", "actor1_name", "actor1_country", "actor1_type",
    "actor2_code", "actor2_name", "actor2_country", "actor2_type",
    "is_root_event", "event_code", "event_root_code", "quad_class", "goldstein",
    "num_mentions", "num_sources", "num_articles", "avg_tone",
    "action_geo_name", "action_geo_country", "action_geo_lat", "action_geo_lon",
    "countries", "importance", "source_url", "run_id",
]

# Extra weight by QuadClass: material actions matter more than statements.
_QUAD_BONUS = {1: 0.0, 2: 0.3, 3: 0.3, 4: 0.6}


# --------------------------------------------------------------------------- URLs / download

def export_urls_for_date(day: date, kind: str = "export") -> list[str]:
    """The 96 fifteen-minute file URLs published on `day` (UTC). kind: 'export' or 'mentions'."""
    start = datetime(day.year, day.month, day.day)
    return [
        f"{BASE_URL}/{(start + timedelta(minutes=15 * i)):%Y%m%d%H%M%S}.{kind}.CSV.zip"
        for i in range(96)
    ]


def download(url: str, cache_dir: Path = CACHE_DIR, session: requests.Session | None = None) -> Path | None:
    """Download one export zip into the cache. Returns None if GDELT has no file for that slot."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    dest = cache_dir / url.rsplit("/", 1)[-1]
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    http = session or requests
    resp = http.get(url, timeout=60)
    if resp.status_code == 404:  # GDELT occasionally skips a 15-minute slot
        log.warning("missing GDELT file: %s", url)
        return None
    resp.raise_for_status()
    tmp = dest.with_suffix(".part")
    tmp.write_bytes(resp.content)
    tmp.rename(dest)
    return dest


def download_day(
    day: date, cache_dir: Path = CACHE_DIR, workers: int = 8, kind: str = "export"
) -> tuple[list[Path], int]:
    """Download all export (or mentions) files for a day. Returns (paths, n_failed)."""
    urls = export_urls_for_date(day, kind)
    paths: list[Path] = []
    failed = 0
    with requests.Session() as session, ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(download, u, cache_dir, session) for u in urls]
        for url, fut in zip(urls, futures):
            try:
                p = fut.result()
            except Exception as exc:  # network errors shouldn't kill the whole day
                log.error("failed %s: %s", url, exc)
                failed += 1
                continue
            if p is None:
                failed += 1
            else:
                paths.append(p)
    return paths, failed


# --------------------------------------------------------------------------- parse / transform

def read_export(path: Path | str) -> pd.DataFrame:
    """Parse one GDELT export file (.CSV or .CSV.zip) into a raw string DataFrame."""
    df = pd.read_csv(
        path,
        sep="\t",
        header=None,
        names=GDELT_COLUMNS,
        dtype=str,
        keep_default_na=False,
        quoting=3,  # csv.QUOTE_NONE: GDELT does not quote fields
        on_bad_lines="warn",
        compression="infer",
    )
    return df.replace("", None)


def _in_scope_countries(a1: str | None, a2: str | None, geo_fips: str | None) -> list[str]:
    found = {c for c in (a1, a2) if c in ISO3_CODES}
    if geo_fips in FIPS_CODES:
        found.add(FIPS_TO_ISO3[geo_fips])
    return sorted(found)


def filter_in_scope(
    raw: pd.DataFrame,
    min_sources: int = GDELT_MIN_SOURCES,
    max_stale_days: int = GDELT_MAX_STALE_DAYS,
) -> pd.DataFrame:
    """Keep fresh records that involve an in-scope country (as actor or location) and enough sources."""
    num_sources = pd.to_numeric(raw["NumSources"], errors="coerce").fillna(0)
    event_day = pd.to_datetime(raw["SQLDATE"], format="%Y%m%d", errors="coerce")
    added_day = pd.to_datetime(raw["DATEADDED"].str[:8], format="%Y%m%d", errors="coerce")
    fresh = ((added_day - event_day).dt.days <= max_stale_days).fillna(False)
    countries = [
        _in_scope_countries(a1, a2, g)
        for a1, a2, g in zip(raw["Actor1CountryCode"], raw["Actor2CountryCode"], raw["ActionGeo_CountryCode"])
    ]
    out = raw.copy()
    out["countries"] = countries
    mask = (out["countries"].map(len) > 0) & (num_sources >= min_sources) & fresh
    return out[mask].reset_index(drop=True)


def importance_score(
    num_sources: pd.Series,
    num_articles: pd.Series,
    goldstein: pd.Series,
    quad_class: pd.Series,
    is_root: pd.Series,
    n_countries: pd.Series,
) -> pd.Series:
    """Heuristic importance. Higher = more widely reported / more consequential.

    Components (tune in Phase 1 once we can look at real distributions):
      - breadth of coverage: log(1+sources) + 0.5*log(1+articles)
      - intensity: 0.15 * |Goldstein|           (|-10..10| -> 0..1.5)
      - material action bonus by QuadClass
      - root event bonus (the main event of an article, not a side mention)
      - bilateral bonus when two in-scope powers are involved
    """
    score = (
        np.log1p(num_sources.fillna(0))
        + 0.5 * np.log1p(num_articles.fillna(0))
        + 0.15 * goldstein.abs().fillna(0)
        + quad_class.map(_QUAD_BONUS).fillna(0)
        + 0.2 * is_root.fillna(False).astype(float)
        + 0.3 * (n_countries >= 2).astype(float)
    )
    return score.round(4)


def to_table_frame(scoped: pd.DataFrame, run_id: str) -> pd.DataFrame:
    """Convert filtered raw rows into the `gdelt_events` table shape."""
    num = lambda col: pd.to_numeric(scoped[col], errors="coerce")  # noqa: E731

    out = pd.DataFrame({
        "global_event_id": num("GLOBALEVENTID").astype("Int64"),
        "event_date": pd.to_datetime(scoped["SQLDATE"], format="%Y%m%d", errors="coerce").dt.date,
        "date_added": pd.to_datetime(scoped["DATEADDED"], format="%Y%m%d%H%M%S", errors="coerce"),
        "actor1_code": scoped["Actor1Code"],
        "actor1_name": scoped["Actor1Name"],
        "actor1_country": scoped["Actor1CountryCode"],
        "actor1_type": scoped["Actor1Type1Code"],
        "actor2_code": scoped["Actor2Code"],
        "actor2_name": scoped["Actor2Name"],
        "actor2_country": scoped["Actor2CountryCode"],
        "actor2_type": scoped["Actor2Type1Code"],
        "is_root_event": scoped["IsRootEvent"].map({"1": True, "0": False}),
        "event_code": scoped["EventCode"],
        "event_root_code": scoped["EventRootCode"],
        "quad_class": num("QuadClass").astype("Int8"),
        "goldstein": num("GoldsteinScale"),
        "num_mentions": num("NumMentions").astype("Int32"),
        "num_sources": num("NumSources").astype("Int32"),
        "num_articles": num("NumArticles").astype("Int32"),
        "avg_tone": num("AvgTone"),
        "action_geo_name": scoped["ActionGeo_FullName"],
        "action_geo_country": scoped["ActionGeo_CountryCode"],
        "action_geo_lat": num("ActionGeo_Lat"),
        "action_geo_lon": num("ActionGeo_Long"),
        "countries": scoped["countries"],
        "source_url": scoped["SOURCEURL"],
        "run_id": run_id,
    })
    out["importance"] = importance_score(
        out["num_sources"].astype(float),
        out["num_articles"].astype(float),
        out["goldstein"],
        out["quad_class"].astype(float),
        out["is_root_event"],
        out["countries"].map(len),
    )
    out = out.dropna(subset=["global_event_id", "event_date"])
    out = out.drop_duplicates(subset="global_event_id", keep="last")
    return out[TABLE_COLUMNS].reset_index(drop=True)


# --------------------------------------------------------------------------- load

def load(con: duckdb.DuckDBPyConnection, frame: pd.DataFrame) -> int:
    """Insert rows, ignoring ones already present. Returns number of new rows.

    Every execute() is followed by fetchall(): DuckDB 2.x refuses new work on a
    connection while a previous result is still unread.
    """
    if frame.empty:
        return 0
    before = con.execute("SELECT count(*) FROM gdelt_events").fetchall()[0][0]
    cols = ", ".join(TABLE_COLUMNS)
    con.register("gdelt_batch", frame)
    try:
        con.execute(
            f"""
            INSERT OR IGNORE INTO gdelt_events ({cols})
            SELECT
                global_event_id, CAST(event_date AS DATE), date_added,
                actor1_code, actor1_name, actor1_country, actor1_type,
                actor2_code, actor2_name, actor2_country, actor2_type,
                is_root_event, event_code, event_root_code, quad_class, goldstein,
                num_mentions, num_sources, num_articles, avg_tone,
                action_geo_name, action_geo_country, action_geo_lat, action_geo_lon,
                CAST(countries AS VARCHAR[]), importance, source_url, run_id
            FROM gdelt_batch
            """
        ).fetchall()
    finally:
        con.unregister("gdelt_batch")
    after = con.execute("SELECT count(*) FROM gdelt_events").fetchall()[0][0]
    return after - before


# --------------------------------------------------------------------------- mentions

# GDELT 2.0 Mentions table (16 columns): one row per article mentioning an event.
MENTION_COLUMNS: list[str] = [
    "GLOBALEVENTID", "EventTimeDate", "MentionTimeDate", "MentionType", "MentionSourceName",
    "MentionIdentifier", "SentenceID", "Actor1CharOffset", "Actor2CharOffset",
    "ActionCharOffset", "InRawText", "Confidence", "MentionDocLen", "MentionDocTone",
    "MentionDocTranslationInfo", "Extras",
]


def read_mentions(path: Path | str) -> pd.DataFrame:
    df = pd.read_csv(
        path, sep="\t", header=None, names=MENTION_COLUMNS, dtype=str,
        keep_default_na=False, quoting=3, on_bad_lines="warn", compression="infer",
        usecols=["GLOBALEVENTID", "MentionTimeDate", "MentionType", "MentionSourceName",
                 "MentionIdentifier", "Confidence"],
    )
    return df


def mentions_frame(raw: pd.DataFrame, keep_ids: set[int]) -> pd.DataFrame:
    """Web mentions (MentionType 1) of the given events, with a story key per article."""
    ids = pd.to_numeric(raw["GLOBALEVENTID"], errors="coerce")
    m = raw[ids.isin(keep_ids) & (raw["MentionType"] == "1")].copy()
    out = pd.DataFrame({
        "global_event_id": pd.to_numeric(m["GLOBALEVENTID"]).astype("int64"),
        "mention_time": pd.to_datetime(m["MentionTimeDate"], format="%Y%m%d%H%M%S", errors="coerce"),
        "source_name": m["MentionSourceName"],
        "url": m["MentionIdentifier"],
        "story_key": m["MentionIdentifier"].map(story_key),
        "confidence": pd.to_numeric(m["Confidence"], errors="coerce").astype("Int32"),
    })
    return out.dropna(subset=["url"]).drop_duplicates(subset=["global_event_id", "url"]).reset_index(drop=True)


def load_mentions(con: duckdb.DuckDBPyConnection, frame: pd.DataFrame) -> int:
    if frame.empty:
        return 0
    before = con.execute("SELECT count(*) FROM gdelt_mentions").fetchall()[0][0]
    con.register("mention_batch", frame)
    try:
        con.execute(
            """INSERT OR IGNORE INTO gdelt_mentions
               (global_event_id, mention_time, source_name, url, story_key, confidence)
               SELECT global_event_id, mention_time, source_name, url, story_key, confidence
               FROM mention_batch"""
        ).fetchall()
    finally:
        con.unregister("mention_batch")
    return con.execute("SELECT count(*) FROM gdelt_mentions").fetchall()[0][0] - before


def ingest_mention_files(con: duckdb.DuckDBPyConnection, paths: list[Path]) -> int:
    """Load mentions for events already in `gdelt_events`."""
    keep_ids = {r[0] for r in con.execute("SELECT global_event_id FROM gdelt_events").fetchall()}
    added = 0
    for path in paths:
        try:
            added += load_mentions(con, mentions_frame(read_mentions(path), keep_ids))
        except Exception as exc:
            log.error("could not load mentions %s: %s", path, exc)
    log.info("loaded %s mentions", added)
    return added


# --------------------------------------------------------------------------- orchestration

def ingest_files(
    con: duckdb.DuckDBPyConnection,
    paths: list[Path],
    target_date: date | None = None,
    files_failed: int = 0,
    min_sources: int = GDELT_MIN_SOURCES,
) -> dict:
    """Parse, filter, score and load a set of already-downloaded export files."""
    run_id = f"gdelt-{_utcnow():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
    con.execute(
        "INSERT INTO ingest_runs (run_id, source, target_date, started_at, status) VALUES (?, 'gdelt', ?, ?, 'running')",
        [run_id, target_date, _utcnow()],
    ).fetchall()
    rows_read = rows_kept = files_ok = 0
    for path in paths:
        try:
            raw = read_export(path)
        except Exception as exc:
            log.error("could not parse %s: %s", path, exc)
            files_failed += 1
            continue
        files_ok += 1
        rows_read += len(raw)
        frame = to_table_frame(filter_in_scope(raw, min_sources), run_id)
        rows_kept += load(con, frame)

    status = "ok" if files_failed == 0 else ("failed" if files_ok == 0 else "partial")
    con.execute(
        """UPDATE ingest_runs SET finished_at = ?, files_ok = ?, files_failed = ?,
               rows_read = ?, rows_kept = ?, status = ? WHERE run_id = ?""",
        [_utcnow(), files_ok, files_failed, rows_read, rows_kept, status, run_id],
    ).fetchall()
    summary = dict(run_id=run_id, files_ok=files_ok, files_failed=files_failed,
                   rows_read=rows_read, rows_kept=rows_kept, status=status)
    log.info("GDELT ingest finished: %s", summary)
    return summary


def ingest_date(
    con: duckdb.DuckDBPyConnection, day: date, cache_dir: Path = CACHE_DIR, mentions: bool = True
) -> dict:
    """Download and ingest every export (and mentions) file GDELT published on `day` (UTC)."""
    paths, failed = download_day(day, cache_dir)
    summary = ingest_files(con, paths, target_date=day, files_failed=failed)
    if mentions:
        mpaths, _ = download_day(day, cache_dir, kind="mentions")
        summary["mentions_added"] = ingest_mention_files(con, mpaths)
        for p in mpaths:  # mentions files are large and not needed again
            p.unlink(missing_ok=True)
    return summary


def yesterday_utc() -> date:
    return (_utcnow() - timedelta(days=1)).date()


__all__ = [
    "GDELT_COLUMNS", "TABLE_COLUMNS", "export_urls_for_date", "download", "download_day",
    "read_export", "filter_in_scope", "importance_score", "to_table_frame", "load",
    "ingest_files", "ingest_date", "yesterday_utc", "MENTION_COLUMNS", "read_mentions",
    "mentions_frame", "load_mentions", "ingest_mention_files",
]
