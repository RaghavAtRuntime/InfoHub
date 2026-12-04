"""Pick event pairs worth asking the local model about.

A judged pair costs a few seconds of local compute, so we only offer pairs
where influence is plausible:

  related      the two events already share entities or coverage (edge pass A)
  cross        a market/central-bank/disaster event and a news event about the
               same country (or a global market move), within a day or two
  major        two of the day's biggest news events sharing a named entity or a
               *distinctive* country (not one that half the day's news mentions)

Pairs are ordered earlier -> later (A, B), capped per day of B, newest day first.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date

from infohub.config import CANDIDATE_MAX_GAP_DAYS, CANDIDATES_PER_DAY
from infohub.text import words

MAX_TITLE_OVERLAP = 0.6    # near-identical headlines; subtler duplicates are left to the model (same_story)
MAX_PAIRS_PER_EVENT = 3    # so one big story can't use up the day's budget...
MAX_PAIRS_PER_SUBJECT = 3  # ...nor one subject: pairs sharing the same set of named entities (e.g. Nvidia + Huang)


class _Stories:
    """Union-find over events the model has called the same story; pairs inside a story aren't offered again."""

    def __init__(self, judgements: list[dict]):
        self.parent: dict[str, str] = {}
        for j in judgements:
            if j.get("relation") == "same_story":
                self.union(j["source"], j["target"])

    def find(self, x: str) -> str:
        while self.parent.get(x, x) != x:
            self.parent[x] = self.parent.get(self.parent[x], self.parent[x])
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        self.parent.setdefault(a, a)
        self.parent.setdefault(b, b)
        self.parent[self.find(a)] = self.find(b)

    def same(self, a: str, b: str) -> bool:
        return a in self.parent and b in self.parent and self.find(a) == self.find(b)


def pair_key(a_id: str, b_id: str) -> str:
    """Order-independent key for a pair of events."""
    return "|".join(sorted((a_id, b_id)))


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _norm_title(t: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (t or "").lower()))


def _overlap(t1: str, t2: str) -> float:
    a, b = set(words(t1 or "")), set(words(t2 or ""))
    return len(a & b) / max(len(a | b), 1)


def _brief(n: dict) -> dict:
    return {k: n.get(k) for k in ("id", "date", "title", "domain", "topic", "countries", "entities", "code", "url")}


def build_candidates(nodes: list[dict], edges: list[dict], judged: set[str] | None = None,
                     per_day: int = CANDIDATES_PER_DAY, max_gap: int = CANDIDATE_MAX_GAP_DAYS,
                     judgements: list[dict] | None = None) -> list[dict]:
    """judged: keys already judged (never offered again); judgements: full records, used to learn stories."""
    judgements = judgements or []
    judged = (judged or set()) | {j["key"] for j in judgements if "key" in j}
    stories = _Stories(judgements)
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
        if _norm_title(a["title"]) == _norm_title(b["title"]) or _overlap(a["title"], b["title"]) >= MAX_TITLE_OVERLAP:
            return          # two reports of the same story: continuation, not influence
        key = pair_key(a["id"], b["id"])
        if key in judged or stories.same(a["id"], b["id"]):
            return
        if key not in scored or scored[key][0] < score:
            scored[key] = (score, a["id"], b["id"], why)

    # 1. related pairs from edge pass A ('continues' is the same story, not influence)
    for e in edges:
        if e.get("type") == "related" and e["source"] in by_id and e["target"] in by_id:
            offer(by_id[e["source"]], by_id[e["target"]], 0.5 + 0.5 * e["confidence"], "related")

    # 2. cross-domain: market / central-bank event vs top political & economic news in the same country.
    #    (Disasters link to news through text overlap in pass 1; a quake and a court case merely
    #    sharing a country are not worth a model call.)
    news = [n for n in nodes if not n["id"].startswith("fd-") and rank[n["id"]] <= 40]
    for f in nodes:
        if not f["id"].startswith("fd-") or f.get("domain") != "finance":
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
            if g.get("topic") not in ("economy", "conflict", "diplomacy", "politics", "tech"):
                continue        # markets vs. economic / geopolitical news only
            matches.append((g["importance"], g))
        for imp, g in sorted(matches, key=lambda m: -m[0])[:6]:
            offer(f, g, 0.45 + 0.03 * min(imp, 10), "cross-domain")

    # 3. the day's major news events sharing an entity or a distinctive country
    day_news = defaultdict(list)
    for n in news:
        day_news[n["date"]].append(n)
    country_share = {}
    for day, ns in day_news.items():
        c = Counter(code for n in ns for code in set(n.get("countries") or []))
        country_share[day] = {code: k / len(ns) for code, k in c.items()}
    major = [n for n in news if rank[n["id"]] <= 12]
    major_offers = []
    for i, x in enumerate(major):
        for y in major[i + 1:]:
            shared_c = set(x.get("countries") or []) & set(y.get("countries") or [])
            distinctive = {c for c in shared_c
                           if max(country_share[x["date"]].get(c, 1), country_share[y["date"]].get(c, 1)) <= 0.2}
            shared_e = set(x.get("entities") or []) & set(y.get("entities") or [])
            if distinctive or shared_e:
                major_offers.append((0.4 + 0.02 * min(x["importance"] + y["importance"], 20), x, y))
    per_day_major = Counter()
    for score, x, y in sorted(major_offers, key=lambda m: -m[0]):
        day = max(x["date"], y["date"])
        if per_day_major[day] < 10:
            per_day_major[day] += 1
            offer(x, y, score, "major")

    # cap per day of the later event, best first
    per_b_day = defaultdict(list)
    for key, (score, a, b, why) in scored.items():
        per_b_day[by_id[b]["date"]].append((score, key, a, b, why))
    def subject(a: str, b: str) -> tuple:
        shared = set(by_id[a].get("entities") or []) & set(by_id[b].get("entities") or [])
        return tuple(sorted(shared)) or ("countries",) + tuple(sorted(
            set(by_id[a].get("countries") or []) & set(by_id[b].get("countries") or [])))

    out = []
    uses: Counter[str] = Counter()
    subjects: Counter[tuple] = Counter()
    seen_titles: set[tuple] = set()      # the same two headlines can recur as events on different days
    for day in sorted(per_b_day, reverse=True):          # newest day first: judged first when --limit is used
        kept = 0
        for score, key, a, b, why in sorted(per_b_day[day], reverse=True):
            if kept >= per_day:
                break
            titles = tuple(sorted((_norm_title(by_id[a]["title"]), _norm_title(by_id[b]["title"]))))
            if titles in seen_titles:
                continue
            subj = (day, subject(a, b))
            if uses[a] >= MAX_PAIRS_PER_EVENT or uses[b] >= MAX_PAIRS_PER_EVENT or subjects[subj] >= MAX_PAIRS_PER_SUBJECT:
                continue
            uses[a] += 1
            uses[b] += 1
            subjects[subj] += 1
            seen_titles.add(titles)
            kept += 1
            out.append({"key": key, "why": why, "prior": round(score, 3),
                        "a": _brief(by_id[a]), "b": _brief(by_id[b])})
    return out
