"""Build the graph for one day.

GDELT records:  cluster -> over-select -> titles -> merge -> top N
Feed events:    already one row per event -> top M by importance
Both:           headline entities -> persist nodes -> edges (2-day window)
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pandas as pd

from infohub.config import EDGE_WINDOW_DAYS, FEED_NODES_PER_DAY, FETCH_TITLES, NODES_PER_DAY
from infohub.graph.cluster import cluster_day, merge_similar
from infohub.graph.edges import related_edges
from infohub.graph.entities import extract as extract_entities
from infohub.text import words

if TYPE_CHECKING:
    import duckdb

log = logging.getLogger(__name__)

EVENT_COLS = ["event_id", "event_date", "title", "summary", "domain", "countries", "entity_ids",
              "importance", "num_sources", "source_urls", "lat", "lon", "actors",
              "effective_sources", "rep_url", "event_root_code", "topic"]
_LIST_COLS = {"countries", "entity_ids", "source_urls", "actors"}


def _insert(con: duckdb.DuckDBPyConnection, table: str, frame: pd.DataFrame, cols: list[str]) -> None:
    if frame.empty:
        return
    con.register("batch_df", frame[cols])
    select = ", ".join(f"CAST({c} AS VARCHAR[])" if c in _LIST_COLS else c for c in cols)
    try:
        con.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) "
                    f"SELECT {select} FROM batch_df").fetchall()
    finally:
        con.unregister("batch_df")


def _gdelt_nodes(con, day: date, nodes_per_day: int, fetch_titles: bool) -> tuple[pd.DataFrame, dict]:
    rows = con.execute(
        "SELECT * FROM gdelt_events WHERE CAST(date_added AS DATE) = ?", [day]).df()
    mentions = con.execute(
        """SELECT m.global_event_id, m.story_key, m.source_name
           FROM gdelt_mentions m JOIN gdelt_events e USING (global_event_id)
           WHERE CAST(e.date_added AS DATE) = ?""", [day]).df()
    nodes, _ = cluster_day(rows, mentions, day)
    stats = {"records": len(rows), "clusters": len(nodes), "titles_found": 0}
    if nodes.empty:
        return nodes, stats

    # Over-select, fetch titles, merge near-duplicates by title, re-score, then cut.
    nodes = nodes.head(int(nodes_per_day * 1.7)).copy()
    if fetch_titles:
        from infohub.graph.titles import fetch_titles as _fetch
        titles = _fetch(con, nodes["rep_url"].tolist())
        titles = {u: t for u, t in titles.items() if len(words(t)) >= 3}   # skip junk like "News"
        nodes["title"] = [titles.get(u, t) for u, t in zip(nodes["rep_url"], nodes["title"])]
        stats["titles_found"] = sum(u in titles for u in nodes["rep_url"])
    nodes = merge_similar(nodes)
    # an event we can't name is no use to a reader (title fell back to a bare domain)
    nodes = nodes[nodes["title"].str.contains(" ", regex=False)].head(nodes_per_day).copy()
    nodes["summary"] = None
    return nodes, stats


def _feed_nodes(con, day: date, limit: int) -> pd.DataFrame:
    feed = con.execute(
        """SELECT event_id, event_date, title, url, domain, topic, countries, lat, lon, importance
           FROM feed_events WHERE event_date = ? ORDER BY importance DESC LIMIT ?""", [day, limit]).df()
    if feed.empty:
        return feed
    feed["summary"] = None
    feed["actors"] = [[] for _ in range(len(feed))]
    feed["source_urls"] = [[u] if isinstance(u, str) else [] for u in feed["url"]]
    feed["rep_url"] = feed["url"]
    feed["num_sources"] = 1
    feed["effective_sources"] = 1
    feed["event_root_code"] = None
    feed["countries"] = [list(c) if c is not None else [] for c in feed["countries"]]
    return feed


def build_day(con: duckdb.DuckDBPyConnection, day: date, nodes_per_day: int = NODES_PER_DAY,
              fetch_titles: bool = FETCH_TITLES, feed_nodes_per_day: int = FEED_NODES_PER_DAY) -> dict:
    gd, stats = _gdelt_nodes(con, day, nodes_per_day, fetch_titles)
    fd = _feed_nodes(con, day, feed_nodes_per_day)
    parts = [p for p in (gd, fd) if not p.empty]
    if not parts:
        log.warning("no records for %s", day)
        return {"day": str(day), **stats, "nodes": 0, "feed_nodes": 0, "edges": 0}
    nodes = pd.concat(parts, ignore_index=True)
    nodes["entity_ids"] = [sorted(e) for e in extract_entities(nodes["title"].tolist())]

    members = pd.DataFrame([{"event_id": eid, "source": "gdelt", "source_row_id": str(m)}
                            for eid, ms in zip(gd.get("event_id", []), gd.get("member_ids", [])) for m in ms],
                           columns=["event_id", "source", "source_row_id"])

    # replace this day's nodes (GDELT 'gd-' and feed 'fd-') and every edge touching them
    for prefix in (f"gd-{day:%Y%m%d}-%", f"fd-{day:%Y%m%d}-%"):
        con.execute("DELETE FROM edges WHERE source_event_id LIKE ? OR target_event_id LIKE ?",
                    [prefix, prefix]).fetchall()
        con.execute("DELETE FROM event_members WHERE event_id LIKE ?", [prefix]).fetchall()
        con.execute("DELETE FROM events WHERE event_id LIKE ?", [prefix]).fetchall()
    _insert(con, "events", nodes, EVENT_COLS)
    _insert(con, "event_members", members, ["event_id", "source", "source_row_id"])

    window = con.execute(
        "SELECT event_id, event_date, title, countries, actors, rep_url, entity_ids FROM events "
        "WHERE event_date BETWEEN ? AND ?",
        [day - timedelta(days=EDGE_WINDOW_DAYS), day + timedelta(days=EDGE_WINDOW_DAYS)]).df()
    edges = related_edges(window, day)
    _insert(con, "edges", edges,
            ["source_event_id", "target_event_id", "edge_type", "method", "confidence", "reason"])

    is_feed = edges["source_event_id"].str.startswith("fd-") | edges["target_event_id"].str.startswith("fd-")
    summary = {"day": str(day), **stats,
               "topics": nodes["topic"].value_counts().to_dict(),
               "nodes": len(gd), "feed_nodes": len(fd), "edges": len(edges),
               "feed_edges": int(is_feed.sum())}
    log.info("graph built: %s", summary)
    return summary
