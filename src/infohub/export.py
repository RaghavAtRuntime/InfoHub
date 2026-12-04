"""Export the recent graph as static JSON for the frontend."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from infohub.config import COUNTRIES, EXPORT_DAYS, INFLUENCE_FILE
from infohub.graph.topics import TOPICS

if TYPE_CHECKING:
    import duckdb

# CAMEO root codes, for display.
CAMEO_ROOTS = {
    "01": "Public statement", "02": "Appeal", "03": "Intent to cooperate", "04": "Consult",
    "05": "Diplomatic cooperation", "06": "Material cooperation", "07": "Provide aid",
    "08": "Yield", "09": "Investigate", "10": "Demand", "11": "Disapprove", "12": "Reject",
    "13": "Threaten", "14": "Protest", "15": "Show of force", "16": "Reduce relations",
    "17": "Coerce", "18": "Assault", "19": "Fight", "20": "Mass violence",
}


def _clean(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if hasattr(v, "tolist"):
        return v.tolist()
    return v


def export_graph(con: duckdb.DuckDBPyConnection, out_dir: Path, days: int = EXPORT_DAYS,
                 influence_file: Path = INFLUENCE_FILE) -> dict:
    latest = con.execute("SELECT max(event_date) FROM events").fetchall()[0][0]
    out_dir.mkdir(parents=True, exist_ok=True)
    if latest is None:
        payload = {"generated_at": datetime.now(UTC).isoformat(), "days": [], "nodes": [], "edges": []}
    else:
        start = latest - timedelta(days=days - 1)
        nodes = con.execute(
            """SELECT event_id, event_date, title, countries, actors, importance, effective_sources,
                      rep_url, source_urls, lat, lon, event_root_code, domain, topic, entity_ids
               FROM events WHERE event_date BETWEEN ? AND ? ORDER BY event_date, importance DESC""",
            [start, latest]).fetchall()
        ids = {n[0] for n in nodes}
        edges = [e for e in con.execute(
            "SELECT source_event_id, target_event_id, edge_type, confidence, reason, method FROM edges").fetchall()
            if e[0] in ids and e[1] in ids]
        payload = {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "days": sorted({str(n[1]) for n in nodes}),
            "countries": {c.iso3: c.name for c in COUNTRIES},
            "cameo": CAMEO_ROOTS,
            "topics": TOPICS,
            "nodes": [{
                "id": n[0], "date": str(n[1]), "title": n[2], "countries": _clean(n[3]) or [],
                "actors": _clean(n[4]) or [], "importance": round(n[5], 3), "sources": n[6],
                "url": n[7], "urls": (_clean(n[8]) or [])[:5], "lat": _clean(n[9]), "lon": _clean(n[10]),
                "code": n[11], "domain": n[12], "topic": n[13] or "other",
                "entities": [k.split(":", 1)[1].title() for k in (_clean(n[14]) or [])],
            } for n in nodes],
            "edges": [{"source": e[0], "target": e[1], "type": e[2], "method": e[5],
                       "confidence": round(e[3], 3), "reason": e[4]} for e in edges],
        }
    path = out_dir / "graph.json"
    path.write_text(json.dumps(payload, separators=(",", ":"), default=str), encoding="utf-8")

    # pairs for the local model to judge (see influence/judge.py), minus those already judged
    from infohub.influence.apply import load_judgements
    from infohub.influence.candidates import build_candidates

    pairs = build_candidates(payload["nodes"], payload["edges"], judgements=load_judgements(influence_file))
    (out_dir / "candidates.json").write_text(json.dumps(
        {"generated_at": payload["generated_at"], "pairs": pairs}, separators=(",", ":"), default=str),
        encoding="utf-8")
    return {"path": str(path), "days": payload["days"], "nodes": len(payload["nodes"]),
            "edges": len(payload["edges"]), "candidates": len(pairs)}

