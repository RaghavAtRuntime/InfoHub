"""Build the graph for one day: cluster -> select -> titles -> persist nodes -> edges."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pandas as pd

from infohub.config import EDGE_WINDOW_DAYS, FETCH_TITLES, NODES_PER_DAY
from infohub.graph.cluster import cluster_day, merge_similar
from infohub.graph.entities import extract as extract_entities
from infohub.text import words
from infohub.graph.edges import related_edges

if TYPE_CHECKING:
    import duckdb

log = logging.getLogger(__name__)

EVENT_COLS = ["event_id", "event_date", "title", "summary", "domain", "countries", "entity_ids",
              "importance", "num_sources", "source_urls", "lat", "lon", "actors",
              "effective_sources", "rep_url", "event_root_code", "topic"]


def _insert(con: duckdb.DuckDBPyConnection, table: str, frame: pd.DataFrame, cols: list[str]) -> None:
    if frame.empty:
        return
    con.register("batch_df", frame[cols])
    try:
        con.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) "
                    f"SELECT {', '.join(cols)} FROM batch_df").fetchall()
    finally:
        con.unregister("batch_df")


def build_day(con: duckdb.DuckDBPyConnection, day: date, nodes_per_day: int = NODES_PER_DAY,
              fetch_titles: bool = FETCH_TITLES) -> dict:
    rows = con.execute(
        "SELECT * FROM gdelt_events WHERE CAST(date_added AS DATE) = ?", [day]).df()
    mentions = con.execute(
        """SELECT m.global_event_id, m.story_key, m.source_name
           FROM gdelt_mentions m JOIN gdelt_events e USING (global_event_id)
           WHERE CAST(e.date_added AS DATE) = ?""", [day]).df()
    nodes, members = cluster_day(rows, mentions, day)
    if nodes.empty:
        log.warning("no records for %s", day)
        return {"day": str(day), "records": 0, "clusters": 0, "nodes": 0, "edges": 0}

    clusters = len(nodes)
    # Over-select, fetch titles, merge near-duplicates by title, re-score, then cut.
    nodes = nodes.head(int(nodes_per_day * 1.7)).copy()
    titles_found = 0
    if fetch_titles:
        from infohub.graph.titles import fetch_titles as _fetch
        titles = _fetch(con, nodes["rep_url"].tolist())
        titles = {u: t for u, t in titles.items() if len(words(t)) >= 3}   # skip junk like "News"
        nodes["title"] = [titles.get(u, t) for u, t in zip(nodes["rep_url"], nodes["title"])]
        titles_found = sum(u in titles for u in nodes["rep_url"])
    nodes = merge_similar(nodes)
    # an event we can't name is no use to a reader (title fell back to a bare domain)
    nodes = nodes[nodes["title"].str.contains(" ", regex=False)].head(nodes_per_day).copy()
    nodes["entity_ids"] = [sorted(e) for e in extract_entities(nodes["title"].tolist())]
    members = pd.DataFrame([{"event_id": eid, "source": "gdelt", "source_row_id": str(m)}
                            for eid, ms in zip(nodes["event_id"], nodes["member_ids"]) for m in ms])
    nodes["summary"] = None

    # replace this day's nodes (and every edge touching them)
    prefix = f"gd-{day:%Y%m%d}-%"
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

    summary = {"day": str(day), "records": len(rows), "clusters": clusters,
               "topics": nodes["topic"].value_counts().to_dict(),
               "nodes": len(nodes), "edges": len(edges),
               "titles_found": titles_found}
    log.info("graph built: %s", summary)
    return summary
