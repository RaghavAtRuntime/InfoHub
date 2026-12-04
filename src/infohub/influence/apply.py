"""Turn local-model judgements (influence/judgements.jsonl) into graph edges."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from infohub.config import INFLUENCE_FILE, INFLUENCE_MIN_CONFIDENCE
from infohub.influence.judge import LINKS

if TYPE_CHECKING:
    import duckdb

log = logging.getLogger(__name__)


def load_judgements(path: Path = INFLUENCE_FILE) -> list[dict]:
    """All judgements on file; when a pair was judged twice the latest wins."""
    if not path.exists():
        return []
    latest: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
            latest[rec["key"]] = rec
        except (json.JSONDecodeError, KeyError):
            continue
    return list(latest.values())


def influence_edges(judgements: list[dict], min_conf: float = INFLUENCE_MIN_CONFIDENCE) -> pd.DataFrame:
    rows = [{
        "source_event_id": j["source"], "target_event_id": j["target"], "edge_type": j["relation"],
        "method": "llm", "confidence": float(j["confidence"]),
        "reason": f"{j['reason']} ({j.get('model', 'local model')})",
    } for j in judgements if j.get("relation") in LINKS and float(j.get("confidence", 0)) >= min_conf]
    return pd.DataFrame(rows, columns=["source_event_id", "target_event_id", "edge_type", "method",
                                       "confidence", "reason"])


def apply_judgements(con: duckdb.DuckDBPyConnection, path: Path = INFLUENCE_FILE) -> dict:
    """Replace all LLM edges with the ones on file, for events that still exist."""
    judgements = load_judgements(path)
    edges = influence_edges(judgements)
    con.execute("DELETE FROM edges WHERE method = 'llm'").fetchall()
    if not edges.empty:
        ids = {r[0] for r in con.execute("SELECT event_id FROM events").fetchall()}
        edges = edges[edges["source_event_id"].isin(ids) & edges["target_event_id"].isin(ids)]
        con.register("llm_edges", edges)
        try:
            con.execute("INSERT OR REPLACE INTO edges (source_event_id, target_event_id, edge_type, method, "
                        "confidence, reason) SELECT * FROM llm_edges").fetchall()
        finally:
            con.unregister("llm_edges")
    summary = {"judgements": len(judgements), "edges": len(edges)}
    log.info("influence edges applied: %s", summary)
    return summary
