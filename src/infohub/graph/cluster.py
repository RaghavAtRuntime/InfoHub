"""Turn one day's GDELT records into event nodes.

1. Group records that come from the same story (same `story_key`). This
   collapses syndicated copies and the several actor-pair rows GDELT extracts
   from a single article.
2. Merge stories about the same happening with leader clustering on slug
   TF-IDF similarity (no chaining: a story must be similar to the cluster's
   leader, not just to some member).
3. Score each cluster, counting *distinct stories* among its mentions as its
   coverage instead of GDELT's syndication-inflated NumSources.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from infohub.config import CLUSTER_SIMILARITY, ISO3_CODES
from infohub.text import cosine_matrix, slug_title, slug_tokens, story_key

# Actor types treated as "the state acting". COP/JUD are excluded on purpose:
# police and courts are mostly local crime news.
STATE_TYPES = frozenset({"GOV", "MIL", "LEG", "IGO", "SPY", "ELI"})
CRIME_ROOT_CODES = frozenset({"17"})          # CAMEO 17x: coerce (arrests, detentions, sanctions...)
QUAD_BONUS = {1: 0.0, 2: 0.3, 3: 0.3, 4: 0.6}


def _is_state_actor(code, typ) -> bool:
    if isinstance(typ, str) and typ in STATE_TYPES:
        return True
    # A bare country code (e.g. "RUS") means GDELT resolved the actor to the country itself.
    return isinstance(code, str) and len(code) == 3 and code in ISO3_CODES


def _as_list(v) -> list:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return []
    return list(v)


def cluster_day(rows: pd.DataFrame, mentions: pd.DataFrame, day: date,
                threshold: float = CLUSTER_SIMILARITY) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Cluster records into nodes.

    rows:     gdelt_events rows (as stored) for the day
    mentions: columns global_event_id, story_key, source_name for those rows
    Returns (nodes, members); nodes sorted by importance, descending.
    """
    if rows.empty:
        return pd.DataFrame(), pd.DataFrame(columns=["event_id", "source", "source_row_id"])

    rows = rows.copy()
    rows["story_key"] = rows["source_url"].map(story_key)
    rows["row_importance"] = rows["importance"].astype(float)

    # ---- 1. group by story
    stories = []
    for key, g in rows.groupby("story_key", sort=False):
        g = g.sort_values("row_importance", ascending=False)
        rep = g.iloc[0]
        # merge on article words only; actor names ("united states") are too generic
        tokens = slug_tokens(rep.source_url)
        countries = sorted({c for cs in g["countries"] for c in _as_list(cs)})
        stories.append({"key": key, "rows": g, "rep": rep, "tokens": tokens,
                        "countries": set(countries), "strength": float(g["row_importance"].max())})
    stories.sort(key=lambda s: s["strength"], reverse=True)

    # ---- 2. leader clustering
    sim = cosine_matrix([s["tokens"] for s in stories])
    leader_of = [-1] * len(stories)
    leaders: list[int] = []
    for i, s in enumerate(stories):
        best, best_sim = -1, threshold
        mergeable = len(s["tokens"]) >= 3     # URLs without a real slug only stand alone
        for li in (leaders if mergeable else []):
            if sim[i, li] >= best_sim and s["countries"] & stories[li]["countries"]:
                best, best_sim = li, sim[i, li]
        if best == -1:
            leaders.append(i)
            leader_of[i] = i
        else:
            leader_of[i] = best

    # ---- 3. aggregate + score
    m_by_event = mentions.groupby("global_event_id") if not mentions.empty else None
    nodes, members = [], []
    for li in leaders:
        cluster = [stories[i] for i in range(len(stories)) if leader_of[i] == li]
        g = pd.concat([c["rows"] for c in cluster])
        rep = stories[li]["rep"]
        ids = [int(x) for x in g["global_event_id"]]
        event_id = f"gd-{day:%Y%m%d}-{min(ids)}"

        keys = set(g["story_key"])
        publishers: set[str] = set()
        if m_by_event is not None:
            for gid in ids:
                if gid in m_by_event.groups:
                    m = m_by_event.get_group(gid)
                    keys |= set(m["story_key"].dropna())
                    publishers |= set(m["source_name"].dropna())
        effective_sources = max(1, len(keys))

        state = any(_is_state_actor(r.actor1_code, r.actor1_type) or _is_state_actor(r.actor2_code, r.actor2_type)
                    for r in g.itertuples())
        countries = sorted({c for cs in g["countries"] for c in _as_list(cs)})
        actor_countries = {c for c in pd.concat([g["actor1_country"], g["actor2_country"]]).dropna()} & ISO3_CODES
        crime = str(rep.event_root_code) in CRIME_ROOT_CODES and not state
        location_only = not actor_countries and not state
        quad = g["quad_class"].astype("float").map(QUAD_BONUS).fillna(0).max()

        importance = (
            1.2 * np.log1p(effective_sources)
            + 0.3 * np.log1p(float(g["num_articles"].astype(float).max()))
            + 0.12 * float(g["goldstein"].abs().max() if g["goldstein"].notna().any() else 0)
            + float(quad)
            + 0.5 * state
            + 0.3 * (len(countries) >= 2)
            + 0.15 * np.log1p(len(cluster) - 1)
            - 1.0 * crime
            - 0.3 * location_only
        )
        actors = list(dict.fromkeys(
            n for n in pd.concat([g["actor1_name"], g["actor2_name"]]).dropna() if isinstance(n, str)))[:6]

        nodes.append({
            "event_id": event_id,
            "event_date": day,
            "title": slug_title(rep.source_url),
            "domain": "geopolitics",
            "countries": countries,
            "actors": actors,
            "entity_ids": [],
            "importance": round(float(importance), 4),
            "num_sources": int(g["num_sources"].astype(float).max()),
            "effective_sources": effective_sources,
            "source_urls": list(dict.fromkeys(g["source_url"]))[:10],
            "rep_url": rep.source_url,
            "event_root_code": rep.event_root_code if isinstance(rep.event_root_code, str) else None,
            "lat": None if pd.isna(rep.action_geo_lat) else float(rep.action_geo_lat),
            "lon": None if pd.isna(rep.action_geo_lon) else float(rep.action_geo_lon),
            "n_publishers": len(publishers),
        })
        members += [{"event_id": event_id, "source": "gdelt", "source_row_id": str(i)} for i in ids]

    nodes_df = pd.DataFrame(nodes).sort_values("importance", ascending=False).reset_index(drop=True)
    return nodes_df, pd.DataFrame(members)
