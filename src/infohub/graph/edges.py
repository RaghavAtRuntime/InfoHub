"""Edge pass A: cheap links between event nodes.

    confidence = 0.4 * text similarity + 0.6 * weighted entity overlap

Entity overlap is an IDF-weighted Jaccard over countries, *specific* GDELT
actor names and named entities from headlines (see entities.py); country entities count at reduced weight and generic GDELT roles
("JUDGE", "GOVERNMENT", "AMERICAN") are ignored, so sharing "United States"
alone never makes a link.

Edge types:
  continues  same story on a different day (very high text similarity)
  related    shared specific actors and/or similar coverage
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
# GDELT role/demonym actor names that say nothing specific about an event.
GENERIC_ACTORS = frozenset("""
GOVERNMENT POLICE JUDGE ACTOR LAWMAKER LAWMAKERS COMPANY COMPANIES AMERICAN AMERICANS CHINESE
BRITISH RUSSIAN INDIAN CANADIAN FRENCH GERMAN ITALIAN JAPANESE TRADER FARMER ADMINISTRATION
MINISTRY PRESIDENT ATTORNEY MILITARY ARMY PROSECUTOR COURT STUDENT UNIVERSITY SCHOOL HOSPITAL
DOCTOR CITIZEN RESIDENT PEOPLE COMMUNITY OFFICIAL AUTHORITIES MEDIA NEWSPAPER BUSINESS EMPLOYEE
WORKER UNION PARTY OPPOSITION LEGISLATOR PARLIAMENT INTELLIGENCE CRIMINAL SUSPECT PRISON
TERRORIST PROTESTER ACTIVIST MILITANT REBEL SOLDIER CHILD CHILDREN WOMAN MAN MEN WOMEN STATE
CABINET CONGRESS SENATE MINISTER LEADER SPOKESMAN SPOKESPERSON COMMISSION COUNCIL MAYOR GOVERNOR
INVESTOR BANK INDUSTRY MANUFACTURER PROTESTERS VOTER VOTERS FAMILY TEACHER PATIENT
REUTERS AFP BBC CNN AP
""".split()) | {"PRIME MINISTER", "CHIEF MINISTER", "FEDERAL JUDGE", "LAW ENFORCEMENT", "POLICE OFFICER",
                "SECURITY FORCES", "WHITE HOUSE", "SUPREME COURT", "FOREIGN MINISTER", "STATE MEDIA",
                "ASSOCIATED PRESS", "NEW YORK TIMES", "WASHINGTON POST", "FOX NEWS"}
COUNTRY_WEIGHT = 0.3       # countries are shared by many unrelated events
CONTINUES_SIMILARITY = 0.75


def _as_list(v) -> list:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return []
    return list(v)


def node_entities(row) -> dict[str, str]:
    """entity key -> display label. 'c:' = country, 'e:' = specific actor/headline entity.

    GDELT actors and headline entities share the 'e:' namespace so that the
    actor "NVIDIA" matches the headline entity "Nvidia".
    """
    ents = {f"c:{c}": ISO3_NAME.get(c, c) for c in _as_list(row.countries)}
    for a in _as_list(row.actors):
        name = a.strip().upper() if isinstance(a, str) else ""
        if name and name not in _COUNTRY_ACTOR_NAMES and name not in GENERIC_ACTORS:
            ents[f"e:{name.lower()}"] = name.title()
    for k in _as_list(getattr(row, "entity_ids", None)):
        if isinstance(k, str) and ":" in k:
            v = k.split(":", 1)[1]
            ents.setdefault(f"e:{v}", v.title())
    return ents


def headline_entities(row) -> set[str]:
    """'e:' keys that come from the headline (stronger evidence than GDELT actor coding)."""
    return {f"e:{k.split(':', 1)[1]}" for k in _as_list(getattr(row, "entity_ids", None))
            if isinstance(k, str) and ":" in k}


def node_tokens(row) -> list[str]:
    toks = slug_tokens(row.rep_url) if isinstance(row.rep_url, str) else []
    if isinstance(row.title, str) and " " in row.title:      # skip bare-domain fallback titles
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
    heads = [headline_entities(r) for r in nodes.itertuples()]
    df = Counter(k for e in ents for k in e)
    n = len(nodes)
    weight = {k: (math.log((1 + n) / (1 + c)) + 0.1) * (COUNTRY_WEIGHT if k.startswith("c:") else 1.0)
              for k, c in df.items()}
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
            specific = [k for k in shared if k.startswith("e:")]
            in_both = [k for k in specific if k in heads[i] and k in heads[j]]
            txt = float(sim[i, j])
            # Need real textual overlap, an entity named in BOTH headlines, or a shared entity backed by
            # some text overlap. (GDELT's actor coding alone is too loose: it tags 'Google' on gift guides.)
            if not (txt >= 0.3
                    or (in_both and (txt >= 0.05 or sum(weight[k] for k in in_both) >= 3.0))
                    or (specific and txt >= 0.15)):
                continue
            union = ents[i].keys() | ents[j].keys()
            ent = sum(weight[k] for k in shared) / max(sum(weight[k] for k in union), 1e-9)
            conf = 0.4 * txt + 0.6 * ent
            if conf < min_conf:
                continue
            same_story = txt >= CONTINUES_SIMILARITY and dates[i] != dates[j]
            top = sorted(shared, key=lambda k: -weight[k])[:3]
            parts = []
            if same_story:
                parts.append("Same story, next development")
            if top:
                parts.append("Shared: " + ", ".join(ents[i][k] for k in top))
            if txt >= 0.25 and not same_story:
                parts.append(f"similar coverage ({txt:.2f})")
            # older -> newer for 'continues'; sorted ids otherwise
            if same_story:
                a, b = (ids[i], ids[j]) if dates[i] < dates[j] else (ids[j], ids[i])
            else:
                a, b = sorted((ids[i], ids[j]))
            candidates.append((a, b, "continues" if same_story else "related", round(conf, 4), "; ".join(parts)))

    # keep each node's strongest links only
    candidates.sort(key=lambda c: -c[3])
    degree: Counter[str] = Counter()
    kept = []
    for a, b, etype, conf, reason in candidates:
        if degree[a] >= per_node and degree[b] >= per_node:
            continue
        degree[a] += 1
        degree[b] += 1
        kept.append({"source_event_id": a, "target_event_id": b, "edge_type": etype,
                     "method": "entity_overlap", "confidence": conf, "reason": reason})
    return pd.DataFrame(kept, columns=cols)
