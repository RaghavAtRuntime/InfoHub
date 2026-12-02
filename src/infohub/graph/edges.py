"""Edge pass A: cheap "related" links between event nodes.

score = 0.5 * weighted entity overlap + 0.5 * text similarity

Entity overlap is an IDF-weighted Jaccard over countries and actor names, so
sharing a rare entity ("ESTONIA") counts for much more than sharing a common
one ("UNITED STATES").
"""

from __future__ import annotations

import math
from collections import Counter
from datetime import date

import pandas as pd

from infohub.config import COUNTRIES, EDGE_MIN_CONFIDENCE, EDGE_WINDOW_DAYS, EDGES_PER_NODE
from infohub.text import cosine_matrix, slug_tokens, words

ISO3_NAME = {c.iso3: c.name for c in COUNTRIES}
# Actor names that just restate a country already captured by its country code.
_COUNTRY_ACTOR_NAMES = {c.name.upper() for c in COUNTRIES} | {"THE US", "US", "UK", "BRITAIN", "AMERICA"}


def _as_list(v) -> list:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return []
    return list(v)


def node_entities(row) -> dict[str, str]:
    """entity key -> display label."""
    ents = {f"c:{c}": ISO3_NAME.get(c, c) for c in _as_list(row.countries)}
    for a in _as_list(row.actors):
        if isinstance(a, str) and a.strip() and a.strip().upper() not in _COUNTRY_ACTOR_NAMES:
            ents[f"a:{a.strip().upper()}"] = a.strip().title()
    return ents


def node_tokens(row) -> list[str]:
    toks = slug_tokens(row.rep_url) if isinstance(row.rep_url, str) else []
    if isinstance(row.title, str):
        toks += words(row.title)
    return toks


def related_edges(nodes: pd.DataFrame, focus_day: date,
                  window_days: int = EDGE_WINDOW_DAYS,
                  min_conf: float = EDGE_MIN_CONFIDENCE,
                  per_node: int = EDGES_PER_NODE) -> pd.DataFrame:
    """Edges among `nodes` where at least one endpoint is on `focus_day`."""
    cols = ["source_event_id", "target_event_id", "edge_type", "method", "confidence", "reason"]
    if len(nodes) < 2:
        return pd.DataFrame(columns=cols)
    nodes = nodes.reset_index(drop=True)
    ents = [node_entities(r) for r in nodes.itertuples()]
    df = Counter(k for e in ents for k in e)
    n = len(nodes)
    idf = {k: math.log((1 + n) / (1 + c)) + 0.1 for k, c in df.items()}
    sim = cosine_matrix([node_tokens(r) for r in nodes.itertuples()])
    dates = pd.to_datetime(nodes["event_date"]).dt.date.tolist()
    ids = nodes["event_id"].tolist()

    candidates = []
    for i in range(n):
        for j in range(i + 1, n):
            if dates[i] != focus_day and dates[j] != focus_day:
                continue
            if abs((dates[i] - dates[j]).days) > window_days:
                continue
            shared = ents[i].keys() & ents[j].keys()
            union = ents[i].keys() | ents[j].keys()
            ent = sum(idf[k] for k in shared) / max(sum(idf[k] for k in union), 1e-9)
            txt = float(sim[i, j])
            if not shared and txt < 0.5:
                continue
            conf = 0.5 * ent + 0.5 * txt
            if conf < min_conf:
                continue
            top = sorted(shared, key=lambda k: -idf[k])[:3]
            parts = []
            if top:
                parts.append("Shared: " + ", ".join(ents[i][k] for k in top))
            if txt >= 0.25:
                parts.append(f"similar coverage ({txt:.2f})")
            a, b = sorted((ids[i], ids[j]))
            candidates.append((a, b, round(conf, 4), "; ".join(parts)))

    # keep each node's strongest links only
    candidates.sort(key=lambda c: -c[2])
    degree: Counter[str] = Counter()
    kept = []
    for a, b, conf, reason in candidates:
        if degree[a] >= per_node and degree[b] >= per_node:
            continue
        degree[a] += 1
        degree[b] += 1
        kept.append({"source_event_id": a, "target_event_id": b, "edge_type": "related",
                     "method": "entity_overlap", "confidence": conf, "reason": reason})
    return pd.DataFrame(kept, columns=cols)

