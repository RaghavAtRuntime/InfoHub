"""Pick event pairs worth asking the local model about.

A judged pair costs a few seconds of local compute, so we only offer pairs
where influence is plausible:

  related      the two events already share entities or coverage (edge pass A)
  cross        a market/central-bank/disaster event and a news event about the
               same country (or a global market move), within a day or two
  major        two of the day's biggest news events about the same country

Pairs are ordered earlier -> later (A, B) and capped per day of B.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from infohub.config import CANDIDATE_MAX_GAP_DAYS, CANDIDATES_PER_DAY


def pair_key(a_id: str, b_id: str) -> str:
    """Order-independent key for a pair of events."""
    return "|".join(sorted((a_id, b_id)))


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _brief(n: dict) -> dict:
    return {k: n.get(k) for k in ("id", "date", "title", "domain", "topic", "countries", "entities", "code", "url")}


def build_candidates(nodes: list[dict], edges: list[dict], judged: set[str] | None = None,
                     per_day: int = CANDIDATES_PER_DAY, max_gap: int = CANDIDATE_MAX_GAP_DAYS) -> list[dict]:
    judged = judged or set()
    by_id = {n["id"]: n for n in nodes}
    # importance rank within (day, kind) so "major" means major for that day
    rank: dict[str, int] = {}
    groups = defaultdict(list)
    for n in nodes:
        groups[(n["date"], n["id"].startswith("fd-"))].append(n)
    for g in groups.values():
        for i, n in enumerate(sorted(g, key=lambda x: -x["importance"]), 1):
            rank[n["id"]] = i

    scored: dict[str, tuple[float, str, str, str]] = {}   # key -> (score, a, b, why)

    def offer(x: dict, y: dict, score: float, why: str) -> None:
        a, b = (x, y) if (x["date"], x["id"]) <= (y["date"], y["id"]) else (y, x)
        if (_d(b["date"]) - _d(a["date"])).days > max_gap:
            return
        key = pair_key(a["id"], b["id"])
        if key in judged:
            return
        if key not in scored or scored[key][0] < score:
            scored[key] = (score, a["id"], b["id"], why)

    # 1. related pairs from edge pass A ('continues' is the same story, not influence)
    for e in edges:
        if e.get("type") == "related" and e["source"] in by_id and e["target"] in by_id:
            offer(by_id[e["source"]], by_id[e["target"]], 0.5 + 0.5 * e["confidence"], "related")

    # 2. cross-domain: market / central bank / disaster event vs top news in the same country
    news = [n for n in nodes if not n["id"].startswith("fd-") and rank[n["id"]] <= 40]
    for f in nodes:
        if not f["id"].startswith("fd-") or f.get("domain") not in ("finance", "disaster"):
            continue
        fc = set(f.get("countries") or [])
        matches = []
        for g in news:
            gap = (_d(g["date"]) - _d(f["date"])).days
            if not -2 <= gap <= 2:
                continue
            gc = set(g.get("countries") or [])
            if fc and not (fc & gc):
                continue
            if not fc and g.get("topic") not in ("economy", "conflict", "diplomacy", "politics"):
                continue        # a global market move vs. big economic/geopolitical news only
            matches.append((g["importance"], g))
        for imp, g in sorted(matches, key=lambda m: -m[0])[:6]:
            offer(f, g, 0.45 + 0.03 * min(imp, 10), "cross-domain")

    # 3. the day's major news events that share a country
    major = [n for n in news if rank[n["id"]] <= 12]
    for i, x in enumerate(major):
        for y in major[i + 1:]:
            if x["id"] != y["id"] and set(x.get("countries") or []) & set(y.get("countries") or []):
                offer(x, y, 0.4 + 0.02 * min(x["importance"] + y["importance"], 20), "major")

    # cap per day of the later event, best first
    per_b_day = defaultdict(list)
    for key, (score, a, b, why) in scored.items():
        per_b_day[by_id[b]["date"]].append((score, key, a, b, why))
    out = []
    for day in sorted(per_b_day):
        for score, key, a, b, why in sorted(per_b_day[day], reverse=True)[:per_day]:
            out.append({"key": key, "why": why, "prior": round(score, 3),
                        "a": _brief(by_id[a]), "b": _brief(by_id[b])})
    return out
