import json

import pytest

from infohub.influence import judge
from infohub.influence.apply import influence_edges, load_judgements
from infohub.influence.candidates import build_candidates, pair_key


def node(i, date, title, imp, countries=("USA",), domain="geopolitics", topic="politics", feed=False):
    return {"id": f"{'fd' if feed else 'gd'}-{date.replace('-', '')}-{i}", "date": date, "title": title,
            "importance": imp, "countries": list(countries), "domain": domain, "topic": topic,
            "entities": [], "code": "04", "url": f"https://e.com/{i}"}


NODES = [
    node(1, "2026-11-30", "US announces new tariffs on Japanese cars", 9.0, ("USA", "JPN"), topic="economy"),
    node(2, "2026-12-01", "Japan protests US car tariffs", 8.0, ("JPN", "USA"), topic="diplomacy"),
    node(3, "2026-12-01", "Nikkei 225 falls 3.1%, an unusually large daily move", 6.5, ("JPN",),
         domain="finance", topic="economy", feed=True),
    node(4, "2026-12-01", "Canada wildfire season ends", 5.0, ("CAN",), topic="disaster"),
    node(5, "2026-11-20", "Old US budget story", 9.5, ("USA",)),
]
EDGES = [{"source": NODES[0]["id"], "target": NODES[1]["id"], "type": "related", "confidence": 0.6},
         {"source": NODES[0]["id"], "target": NODES[1]["id"], "type": "continues", "confidence": 0.9}]


def test_candidates_cover_related_crossdomain_and_skip_judged():
    pairs = build_candidates(NODES, EDGES)
    keys = {p["key"]: p for p in pairs}
    k12 = pair_key(NODES[0]["id"], NODES[1]["id"])
    k13 = pair_key(NODES[0]["id"], NODES[2]["id"])
    assert keys[k12]["why"] == "related" and keys[k12]["a"]["id"] == NODES[0]["id"]   # earlier first
    assert keys[k13]["why"] == "cross-domain"                                         # market vs tariff news
    assert pairs[0]["b"]["date"] == "2026-12-01"                                      # newest day first
    assert not any(NODES[3]["id"] in k for k in keys)        # Canada shares nothing
    assert not any(NODES[4]["id"] in k for k in keys)        # > 3 days apart
    assert k12 not in {p["key"] for p in build_candidates(NODES, EDGES, judged={k12})}


def test_parse_reply_and_direction():
    v = judge.parse_reply('{"relation":"responds_to","direction":"A->B","confidence":0.82,"reason":"Japan objects to the tariffs."}')
    assert v == {"relation": "responds_to", "direction": "A->B", "confidence": 0.82, "reason": "Japan objects to the tariffs."}
    pair = build_candidates(NODES, EDGES)[0]
    rec = judge.to_record(pair, {**v, "direction": "B->A"}, "m")
    assert rec["source"] == pair["b"]["id"] and rec["target"] == pair["a"]["id"]
    for bad in ('{"relation":"causes","direction":"A->B","confidence":0.5,"reason":"x"}',
                '{"relation":"none","direction":"A->B","confidence":1.5,"reason":"x"}', "not json"):
        with pytest.raises((ValueError, json.JSONDecodeError)):
            judge.parse_reply(bad)


def test_prompt_mentions_both_events():
    msgs = judge.build_messages(build_candidates(NODES, EDGES)[0])
    assert msgs[0]["role"] == "system" and "none" in msgs[0]["content"]
    assert "US announces new tariffs" in msgs[1]["content"] and "Japan protests" in msgs[1]["content"]


class FakeModel:
    """Answers like a model would; malformed first reply exercises the retry."""
    def __init__(self):
        self.calls = 0

    def chat(self, messages):
        self.calls += 1
        if self.calls == 1:
            return "{broken"
        if "Nikkei" in messages[1]["content"]:
            return '{"relation":"influences","direction":"A->B","confidence":0.7,"reason":"Tariffs hit Japanese exporters."}'
        return '{"relation":"none","direction":"A->B","confidence":0.9,"reason":"Unrelated."}'


def test_run_is_resumable_and_writes_jsonl(tmp_path):
    cands = tmp_path / "candidates.json"
    cands.write_text(json.dumps({"pairs": build_candidates(NODES, EDGES)}))
    out = tmp_path / "influence" / "judgements.jsonl"
    stats = judge.run(source=str(cands), out=out, model="fake", client=FakeModel())
    assert stats["judged"] == len(build_candidates(NODES, EDGES)) and stats["failed"] == 0
    assert stats["linked"] >= 1
    again = judge.run(source=str(cands), out=out, model="fake", client=FakeModel())
    assert again["judged"] == 0                                   # everything already on file
    recs = load_judgements(out)
    edges = influence_edges(recs)
    assert len(edges) == stats["linked"] and set(edges["method"]) == {"llm"}
    assert all("(fake)" in r for r in edges["reason"])


def test_influence_edges_threshold():
    recs = [{"key": "a|b", "source": "a", "target": "b", "relation": "influences", "confidence": 0.55, "reason": "x"},
            {"key": "a|c", "source": "a", "target": "c", "relation": "escalates", "confidence": 0.8, "reason": "y"},
            {"key": "b|c", "source": "b", "target": "c", "relation": "none", "confidence": 0.9, "reason": "z"},
            {"key": "b|d", "source": "b", "target": "d", "relation": "same_story", "confidence": 0.9, "reason": "z"}]
    edges = influence_edges(recs)
    assert list(edges["edge_type"]) == ["escalates"]


def test_pick_model_returns_known_tag():
    assert judge.pick_model() in ("qwen3.5:9b", "qwen3.5:4b")


def test_apply_and_export_end_to_end(tmp_path):
    pytest.importorskip("duckdb")
    from datetime import date
    from pathlib import Path

    from infohub import db
    from infohub.export import export_graph
    from infohub.graph.build import build_day
    from infohub.influence.apply import apply_judgements
    from infohub.sources import gdelt

    con = db.connect(tmp_path / "t.duckdb")
    gdelt.ingest_files(con, [Path(__file__).parent / "fixtures" / "sample.export.CSV"], target_date=date(2026, 12, 1))
    build_day(con, date(2026, 12, 1), fetch_titles=False)
    ids = [r[0] for r in con.execute("SELECT event_id FROM events ORDER BY importance DESC").fetchall()]
    jf = tmp_path / "judgements.jsonl"
    jf.write_text(json.dumps({"key": pair_key(ids[0], ids[1]), "source": ids[0], "target": ids[1],
                              "relation": "escalates", "direction": "A->B", "confidence": 0.8,
                              "reason": "test", "model": "fake"}) + "\n")
    assert apply_judgements(con, jf)["edges"] == 1
    assert apply_judgements(con, jf)["edges"] == 1                  # idempotent
    info = export_graph(con, tmp_path / "site", influence_file=jf)
    payload = json.loads((tmp_path / "site" / "graph.json").read_text())
    llm = [e for e in payload["edges"] if e["method"] == "llm"]
    assert len(llm) == 1 and llm[0]["type"] == "escalates"
    cands = json.loads((tmp_path / "site" / "candidates.json").read_text())["pairs"]
    assert pair_key(ids[0], ids[1]) not in {p["key"] for p in cands} and info["candidates"] == len(cands)


def test_major_pairs_need_more_than_a_common_country():
    day = "2026-12-01"
    ns = [node(i, day, f"US story number {i} about something", 9 - i * 0.1, ("USA",)) for i in range(8)]
    ns.append(node(20, day, "Estonia closes border with Russia", 8.5, ("RUS",)))
    ns.append(node(21, day, "Russia warns Estonia over border closure", 8.4, ("RUS",)))
    ns.append(node(22, day, "Same story twice", 8.3, ("GBR",)))
    ns.append(node(23, day, "Same story twice!", 8.2, ("GBR",)))
    pairs = build_candidates(ns, [])
    keys = {p["key"] for p in pairs}
    assert pair_key(ns[8]["id"], ns[9]["id"]) in keys                     # RUS is distinctive that day
    assert not any(ns[0]["id"] in k and ns[1]["id"] in k for k in keys)  # sharing only the US is not enough
    assert pair_key(ns[10]["id"], ns[11]["id"]) not in keys               # identical titles skipped


def test_same_story_pairs_skipped_and_events_capped():
    day = "2026-12-01"
    hub = node(1, day, "Nvidia chief Jensen Huang testifies before Congress", 9.5, ("USA",))
    dup = node(2, day, "Jensen Huang testifies before Congress on Nvidia chips", 9.0, ("USA",))
    others = [node(10 + i, day, f"Distinct follow-up event {w}", 8.0, ("USA",))
              for i, w in enumerate(["alpha", "bravo", "charlie", "delta", "echo"])]
    edges = [{"source": hub["id"], "target": dup["id"], "type": "related", "confidence": 0.9}] + [
        {"source": hub["id"], "target": o["id"], "type": "related", "confidence": 0.5} for o in others]
    pairs = build_candidates([hub, dup, *others], edges)
    assert pair_key(hub["id"], dup["id"]) not in {p["key"] for p in pairs}      # same story
    assert sum(hub["id"] in p["key"] for p in pairs) == 3                        # per-event cap


def test_subject_cap_and_learned_stories():
    day = "2026-12-01"
    ns = []
    for i in range(10):
        words_ = ["export", "hearing", "pardon", "lawsuit", "shares", "board", "chips", "senate", "probe", "ceo"]
        n = node(i, day, f"{words_[i]} {chr(97 + i) * 5} {chr(107 + i) * 4}", 9 - i * 0.1, ("USA",))
        n["entities"] = ["Nvidia", "Huang"]
        ns.append(n)
    edges = [{"source": ns[i]["id"], "target": ns[j]["id"], "type": "related", "confidence": 0.6}
             for i in range(10) for j in range(i + 1, 10)]
    pairs = build_candidates(ns, edges)
    assert len(pairs) == 3                                   # one subject, capped at 3 per day
    same = [{"key": pair_key(ns[i]["id"], ns[i + 1]["id"]), "source": ns[i]["id"], "target": ns[i + 1]["id"],
             "relation": "same_story"} for i in range(9)]    # the model said they're all one story
    assert build_candidates(ns, edges, judgements=same) == []
