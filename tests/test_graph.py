from datetime import date
from pathlib import Path

import pandas as pd

from infohub.graph.cluster import cluster_day
from infohub.graph.edges import related_edges
from infohub.graph.titles import extract_title
from infohub.sources import gdelt
from infohub.text import clean_title, cosine_matrix, slug_title, story_key

FIXTURE = Path(__file__).parent / "fixtures" / "sample.export.CSV"
DAY = date(2026, 12, 1)

SYND_A = "https://www.dunmowbroadcast.co.uk/news/national/26778372.uk-ambassadors-residence-hit-shrapnel-russian-attack-ukraine---pm/"
SYND_B = "https://www.eppingforestguardian.co.uk/news/national/26778372.uk-ambassadors-residence-hit-shrapnel-russian-attack-ukraine---pm/"
OTHER_KYIV = "https://www.example.org/world/russian-drone-attack-kyiv-ambassador-residence-ukraine"
ARREST = "https://www.countypress.co.uk/news/national/26780355.man-arrested-after-london-street-brawl/"


def test_story_key_matches_syndicated_copies():
    assert story_key(SYND_A) == story_key(SYND_B)
    assert story_key(SYND_A) != story_key(OTHER_KYIV)
    assert story_key("https://example.com/news/1001") == "example.com/news/1001"


def test_slug_title_and_clean_title():
    assert slug_title(SYND_A).startswith("Uk ambassadors residence hit")
    assert clean_title("Russia strikes Kyiv | BBC News") == "Russia strikes Kyiv"
    assert clean_title("Estonia closes border - The Guardian") == "Estonia closes border"
    assert clean_title("Well-known co-op wins award") == "Well-known co-op wins award"


def test_extract_title_prefers_og():
    page = '<html><head><title>Site | x</title><meta property="og:title" content="Real &amp; headline"></head>'
    assert extract_title(page) == "Real & headline"


def test_cosine_identical_and_disjoint():
    s = cosine_matrix([["russia", "kyiv"], ["russia", "kyiv"], ["budget", "canada"]])
    assert abs(s[0, 1] - 1) < 1e-5 and s[0, 2] == 0


def _rows():
    frame = gdelt.to_table_frame(gdelt.filter_in_scope(gdelt.read_export(FIXTURE), 2), "r")
    frame = frame.set_index("global_event_id")
    # 1002 (Russia-Ukraine) appears via a syndicated copy and a second outlet
    extra = frame.loc[[1002, 1002, 1002]].copy()
    extra.index = [2001, 2002, 2003]
    extra["source_url"] = [SYND_B, OTHER_KYIV, SYND_A]
    frame.loc[1002, "source_url"] = SYND_A
    # make 1003 a local arrest story with no state actor
    frame.loc[1003, ["source_url", "event_root_code", "actor1_code", "actor1_type"]] = [ARREST, "17", None, None]
    return pd.concat([frame, extra]).rename_axis("global_event_id").reset_index()


def test_cluster_collapses_syndication_and_counts_stories():
    rows = _rows()
    mentions = pd.DataFrame({
        "global_event_id": [1002, 1002, 1002, 2002],
        "story_key": [story_key(SYND_A), story_key(SYND_B), story_key(OTHER_KYIV), story_key(OTHER_KYIV)],
        "source_name": ["dunmow", "epping", "example.org", "example.org"],
    })
    nodes, members = cluster_day(rows, mentions, DAY)
    kyiv = nodes[nodes["rep_url"].isin([SYND_A, SYND_B, OTHER_KYIV])]
    assert len(kyiv) == 1, "syndicated copies + similar story should form one event"
    k = kyiv.iloc[0]
    assert k["effective_sources"] == 2         # 3 mentions but only 2 distinct stories
    assert set(members[members.event_id == k.event_id]["source_row_id"]) >= {"1002", "2001", "2002", "2003"}
    assert nodes.iloc[0]["event_id"] == k["event_id"]   # most important node
    assert nodes["event_id"].is_unique


def test_crime_penalty():
    rows = _rows()
    nodes, _ = cluster_day(rows, pd.DataFrame(columns=["global_event_id", "story_key", "source_name"]), DAY)
    arrest = nodes.set_index("rep_url")["importance"][ARREST]
    rows.loc[rows.source_url == ARREST, "event_root_code"] = "04"     # same story, not coercion
    nodes2, _ = cluster_day(rows, pd.DataFrame(columns=["global_event_id", "story_key", "source_name"]), DAY)
    assert nodes2.set_index("rep_url")["importance"][ARREST] - arrest >= 0.99


def test_topics():
    from infohub.graph.topics import topic_of
    assert topic_of("Russian drone strike kills five in Kyiv") == "conflict"
    assert topic_of("AP's top albums of 2026: Olivia Rodrigo and more") == "culture"
    assert topic_of("Bank of Canada holds interest rate as inflation cools") == "economy"
    assert topic_of("Something unclassifiable happened") == "other"


def test_merge_similar_by_title():
    from infohub.graph.cluster import merge_similar
    nodes, _ = cluster_day(_rows(), pd.DataFrame(columns=["global_event_id", "story_key", "source_name"]), DAY)
    nodes["title"] = [f"unique headline number {i} {chr(97 + i) * 4}" for i in range(len(nodes))]
    nodes.loc[0, "title"] = "Five killed in Russian aerial attack on Ukraine"
    nodes.loc[1, "title"] = "Five killed and 20 injured in Russian aerial attack on Ukraine"
    nodes.loc[1, "countries"] = list(nodes.loc[0, "countries"])
    nodes.loc[1, "rep_url"] = nodes.loc[0, "rep_url"].replace("uk-ambassadors", "five-killed")
    merged = merge_similar(nodes)
    assert len(merged) == len(nodes) - 1
    top = merged.iloc[0]
    assert top["n_stories"] >= 2 and top["topic"] == "conflict"
    assert set(nodes.loc[1, "member_ids"]) <= set(top["member_ids"])


def test_related_edges():
    nodes = pd.DataFrame([
        {"event_id": "a", "event_date": DAY, "title": "Russia strikes Kyiv", "countries": ["RUS"],
         "actors": ["RUSSIA", "UKRAINE"], "rep_url": OTHER_KYIV},
        {"event_id": "b", "event_date": DAY, "title": "UK condemns Russian strike on embassy residence",
         "countries": ["GBR", "RUS"], "actors": ["UNITED KINGDOM", "RUSSIA"], "rep_url": SYND_A},
        {"event_id": "c", "event_date": DAY, "title": "Canada budget passes", "countries": ["CAN"],
         "actors": ["CANADA"], "rep_url": "https://example.com/canada-federal-budget-passes-vote"},
        {"event_id": "d", "event_date": date(2026, 11, 20), "title": "Russia strikes Kyiv again",
         "countries": ["RUS"], "actors": ["RUSSIA", "UKRAINE"], "rep_url": OTHER_KYIV},
    ])
    edges = related_edges(nodes, DAY)
    pairs = {(e.source_event_id, e.target_event_id) for e in edges.itertuples()}
    assert ("a", "b") in pairs
    assert not any("c" in p for p in pairs)       # unrelated
    assert not any("d" in p for p in pairs)       # outside the time window
    assert "Russia" in edges.iloc[0]["reason"]


def test_build_and_export_end_to_end(tmp_path):
    import json

    import pytest

    pytest.importorskip("duckdb")
    from infohub import db
    from infohub.export import export_graph
    from infohub.graph.build import build_day

    con = db.connect(tmp_path / "t.duckdb")
    gdelt.ingest_files(con, [FIXTURE], target_date=DAY)
    first = build_day(con, DAY, fetch_titles=False)
    assert first["nodes"] >= 5
    again = build_day(con, DAY, fetch_titles=False)          # idempotent rebuild
    assert con.execute("SELECT count(*) FROM events").fetchall()[0][0] == again["nodes"] == first["nodes"]
    info = export_graph(con, tmp_path / "out")
    payload = json.loads((tmp_path / "out" / "graph.json").read_text())
    assert info["nodes"] == first["nodes"] and payload["days"] == ["2026-12-01"]
    assert {"id", "title", "countries", "importance", "sources", "code", "topic"} <= payload["nodes"][0].keys()


def test_entities_heuristic_and_alias(monkeypatch):
    from infohub.graph import entities
    monkeypatch.setattr(entities, "_nlp", lambda: None)
    out = entities.extract([
        "Lawmakers describe willful blindness by Nvidia's Jensen Huang",
        "Congress grills Huang over chips sent to China",
        "Schumer Wins Reelection To Lead Senate Democrats",          # Title Case -> no signal
    ])
    assert "ent:nvidia" in out[0] and "ent:huang" in out[0]       # alias from "Jensen Huang"
    assert "ent:huang" in out[1] and "ent:china" not in out[1]     # in-scope country skipped
    assert out[2] == {}


def test_entities_spacy_if_installed():
    import pytest
    from infohub.graph import entities
    if not entities.using_spacy():
        pytest.skip("spaCy model not installed")
    out = entities.extract(["Nvidia's Jensen Huang questioned by Congress over Taiwan chip exports"])[0]
    # spaCy's labels vary (it may tag Nvidia as a place); links only compare names
    names = {k.split(":", 1)[1] for k in out}
    assert {"huang", "nvidia", "taiwan"} <= names
