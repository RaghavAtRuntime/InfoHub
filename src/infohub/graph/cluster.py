"""Turn one day's GDELT records into event nodes.

1. Group records that come from the same story (same `story_key`). This
   collapses syndicated copies and the several actor-pair rows GDELT extracts
   from a single article.
2. Merge stories about the same happening with leader clustering on slug
   TF-IDF similarity (no chaining: a story must be similar to the cluster's
   leader, not just to some member).
3. Score each cluster, counting *distinct stories* among its mentions as its
   coverage instead of GDELT's syndication-inflated NumSources.

`merge_similar` runs a second, title-based merge once page titles are known.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from infohub.config import CLUSTER_SIMILARITY, ISO3_CODES
from infohub.graph.topics import TOPIC_PENALTY, topic_of
from infohub.text import cosine_matrix, slug_title, slug_tokens, story_key, words

# Explicitly coded state actors. COP/JUD are excluded on purpose (mostly local
# crime news), and so are bare country codes ("GBR"): GDELT assigns those
# loosely to any story set in a country.
STATE_TYPES = frozenset({"GOV", "MIL", "LEG", "IGO", "SPY", "ELI"})
CRIME_ROOT_CODES = frozenset({"17"})          # CAMEO 17x: coerce (arrests, detentions...)
QUAD_BONUS = {1: 0.0, 2: 0.3, 3: 0.3, 4: 0.6}


def _as_list(v) -> list:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return []
    return list(v)


def score(n: dict) -> float:
    """Importance of a node from its features (see cluster_day for the fields)."""
    crime = (n["code_crime"] or n.get("topic") == "crime") and not n["state"]
    return round(float(
        1.2 * np.log1p(len(n["story_keys"]))
        + 0.3 * np.log1p(n["max_articles"])
        + 0.12 * n["max_goldstein"]
        + n["quad_bonus"]
        + 0.5 * n["state"]
        + 0.3 * (len(n["countries"]) >= 2)
        + 0.15 * np.log1p(n["n_stories"] - 1)
        - 1.0 * crime
        - 0.3 * n["location_only"]
        - TOPIC_PENALTY.get(n.get("topic"), 0.0)
    ), 4)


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
        countries = {c for cs in g["countries"] for c in _as_list(cs)}
        # merge on article words only; actor names ("united states") are too generic
        stories.append({"key": key, "rows": g, "rep": rep, "tokens": slug_tokens(rep.source_url),
                        "countries": countries, "strength": float(g["row_importance"].max())})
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
        if m_by_event is not None:
            for gid in ids:
                if gid in m_by_event.groups:
                    keys |= set(m_by_event.get_group(gid)["story_key"].dropna())

        state = any(isinstance(t, str) and t in STATE_TYPES
                    for t in pd.concat([g["actor1_type"], g["actor2_type"]]))
        actor_countries = set(pd.concat([g["actor1_country"], g["actor2_country"]]).dropna()) & ISO3_CODES
        gold = g["goldstein"].abs()
        node = {
            "event_id": event_id,
            "event_date": day,
            "title": slug_title(rep.source_url),
            "domain": "geopolitics",
            "countries": sorted({c for cs in g["countries"] for c in _as_list(cs)}),
            "actors": list(dict.fromkeys(
                n for n in pd.concat([g["actor1_name"], g["actor2_name"]]).dropna() if isinstance(n, str)))[:6],
            "entity_ids": [],
            "num_sources": int(g["num_sources"].astype(float).max()),
            "source_urls": list(dict.fromkeys(g["source_url"]))[:10],
            "rep_url": rep.source_url,
            "event_root_code": rep.event_root_code if isinstance(rep.event_root_code, str) else None,
            "lat": None if pd.isna(rep.action_geo_lat) else float(rep.action_geo_lat),
            "lon": None if pd.isna(rep.action_geo_lon) else float(rep.action_geo_lon),
            # scoring features
            "story_keys": keys,
            "max_articles": float(g["num_articles"].astype(float).max()),
            "max_goldstein": float(gold.max()) if gold.notna().any() else 0.0,
            "quad_bonus": float(g["quad_class"].astype("float").map(QUAD_BONUS).fillna(0).max()),
            "state": state,
            "code_crime": str(rep.event_root_code) in CRIME_ROOT_CODES,
            "location_only": not actor_countries and not state,
            "n_stories": len(cluster),
            "topic": None,
            "member_ids": ids,
        }
        node["effective_sources"] = len(keys)
        node["importance"] = score(node)
        nodes.append(node)
        members += [{"event_id": event_id, "source": "gdelt", "source_row_id": str(i)} for i in ids]

    nodes_df = pd.DataFrame(nodes).sort_values("importance", ascending=False).reset_index(drop=True)
    return nodes_df, pd.DataFrame(members)


def merge_similar(nodes: pd.DataFrame, threshold: float = 0.5) -> pd.DataFrame:
    """Second merge pass using titles (once fetched), then re-tag topics and re-score.

    Leader clustering in importance order; two nodes merge when their
    title+slug words are similar enough and they share a country.
    """
    nodes = nodes.sort_values("importance", ascending=False).reset_index(drop=True)
    docs = [words(t) + slug_tokens(u) for t, u in zip(nodes["title"], nodes["rep_url"])]
    sim = cosine_matrix(docs)
    countries = [set(c) for c in nodes["countries"]]
    leaders: list[int] = []
    groups: dict[int, list[int]] = {}
    for i in range(len(nodes)):
        target = next((li for li in leaders
                       if sim[i, li] >= threshold and (countries[i] & countries[li])), None)
        if target is None:
            leaders.append(i)
            groups[i] = [i]
        else:
            groups[target].append(i)

    merged = []
    for li, idx in groups.items():
        n = nodes.iloc[li].to_dict()
        if len(idx) > 1:
            rest = nodes.iloc[idx[1:]]
            n["story_keys"] = set(n["story_keys"]).union(*rest["story_keys"])
            n["countries"] = sorted(set(n["countries"]).union(*map(set, rest["countries"])))
            n["actors"] = list(dict.fromkeys(list(n["actors"]) + [a for al in rest["actors"] for a in al]))[:6]
            n["source_urls"] = list(dict.fromkeys(
                list(n["source_urls"]) + [u for ul in rest["source_urls"] for u in ul]))[:10]
            n["member_ids"] = list(n["member_ids"]) + [m for ml in rest["member_ids"] for m in ml]
            n["n_stories"] = int(n["n_stories"] + rest["n_stories"].sum())
            n["max_articles"] = max(n["max_articles"], rest["max_articles"].max())
            n["max_goldstein"] = max(n["max_goldstein"], rest["max_goldstein"].max())
            n["quad_bonus"] = max(n["quad_bonus"], rest["quad_bonus"].max())
            n["state"] = bool(n["state"] or rest["state"].any())
            n["location_only"] = bool(n["location_only"] and rest["location_only"].all())
        n["topic"] = topic_of(n["title"])
        n["effective_sources"] = len(n["story_keys"])
        n["importance"] = score(n)
        merged.append(n)
    return pd.DataFrame(merged).sort_values("importance", ascending=False).reset_index(drop=True)
