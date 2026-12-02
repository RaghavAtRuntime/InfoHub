from datetime import date, timedelta

import numpy as np
import pandas as pd

from infohub.sources import feeds

DAY = date(2026, 12, 1)


def test_place_to_iso3():
    assert feeds.place_to_iso3("45 km E of Iwaki, Japan") == "JPN"
    assert feeds.place_to_iso3("10 km SW of Ridgecrest, CA") == "USA"
    assert feeds.place_to_iso3("Andreanof Islands, Aleutian Islands, Alaska") == "USA"
    assert feeds.place_to_iso3("120 km S of Sumbawa, Indonesia") is None


def test_parse_usgs_filters_by_magnitude_and_scope():
    def q(i, mag, place, alert=None, tsunami=0):
        return {"id": f"us{i}", "geometry": {"coordinates": [140.1, 37.0, 10]},
                "properties": {"mag": mag, "place": place, "alert": alert, "tsunami": tsunami,
                               "url": f"https://earthquake.usgs.gov/earthquakes/eventpage/us{i}"}}
    data = {"features": [q(1, 6.4, "45 km E of Iwaki, Japan", "yellow", 1),
                         q(2, 6.4, "Sumbawa, Indonesia"),           # out of scope, < 7
                         q(3, 7.3, "Sumbawa, Indonesia", "orange"), # global threshold
                         q(4, 5.8, "Ridgecrest, CA")]}              # too small
    rows = feeds.parse_usgs(data, DAY)
    assert [r["event_id"] for r in rows] == ["fd-20261201-usgs-us1", "fd-20261201-usgs-us3"]
    jp, indo = rows
    assert jp["countries"] == ["JPN"] and "tsunami" in jp["title"] and jp["domain"] == "disaster"
    assert indo["countries"] == [] and indo["importance"] > jp["importance"]


def test_parse_gdacs():
    def ev(eid, etype, level, iso, name):
        return {"geometry": {"type": "Point", "coordinates": [121.0, 14.6]},
                "properties": {"eventtype": etype, "eventid": eid, "episodeid": 3, "alertlevel": level,
                               "name": name, "country": "Japan" if iso == "JPN" else "Philippines",
                               "iso3": iso, "severitydata": {"severitytext": "Category 3"},
                               "url": {"report": f"https://www.gdacs.org/report.aspx?eventid={eid}"}}}
    stale = ev(6, "DR", "Orange", "JPN", "Drought")
    stale["properties"]["fromdate"] = "2026-10-01T00:00:00"        # ongoing alert listed again
    data = {"features": [stale, ev(1, "TC", "Orange", "JPN", "Typhoon X"),
                         ev(2, "FL", "Orange", "PHL", "Flood"),   # out of scope, not red
                         ev(3, "TC", "Red", "PHL", "Typhoon Y"),  # red anywhere
                         ev(4, "EQ", "Red", "JPN", "Quake"),      # quakes come from USGS
                         ev(5, "WF", "Green", "USA", "Fire")]}    # green ignored
    rows = feeds.parse_gdacs(data, DAY)
    assert [r["details"] for r in rows] and len(rows) == 2
    assert rows[0]["countries"] == ["JPN"] and rows[0]["title"].startswith("Orange alert: Typhoon X")
    assert rows[1]["countries"] == [] and rows[1]["importance"] > rows[0]["importance"]
    assert rows[0]["url"].startswith("https://www.gdacs.org/")


def _series(last_change_pct: float, n=120, seed=0) -> pd.Series:
    rng = np.random.default_rng(seed)
    vals = 5000 * np.cumprod(1 + rng.normal(0, 0.008, n))
    vals[-1] = vals[-2] * (1 + last_change_pct / 100)
    idx = [DAY - timedelta(days=n - 1 - i) for i in range(n)]
    return pd.Series(vals, index=idx)


def test_market_move_only_when_unusual():
    big = feeds.market_move(_series(-3.5), "SP500", DAY)
    assert big and "falls 3.5%" in big["title"] and big["countries"] == ["USA"]
    assert feeds.market_move(_series(0.2), "SP500", DAY) is None
    assert feeds.market_move(_series(-3.5), "SP500", DAY + timedelta(days=1)) is None  # no data that day


def test_parse_fred_csv_handles_missing_and_header_variants():
    for header in ("observation_date", "DATE"):
        s = feeds.parse_fred_csv(f"{header},DGS10\n2026-11-27,4.10\n2026-11-28,.\n2026-12-01,4.25\n")
        assert list(s.index) == [date(2026, 11, 27), date(2026, 12, 1)] and s.iloc[-1] == 4.25


RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Federal Reserve issues FOMC statement</title><link>https://www.federalreserve.gov/a.htm</link>
<pubDate>Mon, 01 Dec 2026 19:00:00 GMT</pubDate></item>
<item><title>Federal Reserve announces new board appointment</title><link>https://x/b</link>
<pubDate>Mon, 01 Dec 2026 15:00:00 GMT</pubDate></item>
<item><title>Speech by Governor X on monetary policy and the FOMC statement</title><link>https://x/s</link>
<pubDate>Mon, 01 Dec 2026 16:00:00 GMT</pubDate></item>
<item><title>FOMC statement</title><link>https://x/c</link><pubDate>Wed, 05 Nov 2026 19:00:00 GMT</pubDate></item>
</channel></rss>"""

ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Bank Rate maintained at 3.75% - December 2026</title><link href="https://boe/x"/>
<updated>2026-12-01T12:00:00Z</updated></entry></feed>"""


def test_parse_central_bank_rss_and_atom():
    fed = feeds.parse_central_bank(RSS, "Federal Reserve", ["USA"], feeds.CENTRAL_BANKS[0][3], DAY)
    assert len(fed) == 1 and fed[0]["title"] == "Federal Reserve issues FOMC statement"
    boe = feeds.parse_central_bank(ATOM, "Bank of England", ["GBR"], feeds.CENTRAL_BANKS[2][3], DAY)
    assert len(boe) == 1 and boe[0]["title"].startswith("Bank of England: Bank Rate maintained")
    again = feeds.parse_central_bank(ATOM, "Bank of England", ["GBR"], feeds.CENTRAL_BANKS[2][3], DAY)
    assert again[0]["event_id"] == boe[0]["event_id"]          # stable ids across runs


def test_parse_hn():
    data = {"hits": [{"objectID": str(i), "title": f"Story {i}", "url": f"https://e.com/{i}",
                      "points": p, "num_comments": 10} for i, p in enumerate([1500, 250, 400, 900])]
            + [{"objectID": "9", "title": "Tell HN: Happy Thanksgiving", "points": 2000}]}
    rows = feeds.parse_hn(data, DAY)
    assert [r["details"].count("points") for r in rows] == [1, 1, 1]
    assert [r["title"] for r in rows] == ["Story 0", "Story 3", "Story 2"]
    assert rows[0]["importance"] > rows[-1]["importance"] and rows[0]["domain"] == "tech"


def test_feeds_end_to_end(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    import pytest

    pytest.importorskip("duckdb")
    from infohub import db
    from infohub.export import export_graph
    from infohub.graph.build import build_day
    from infohub.sources import gdelt

    quake = feeds._row(DAY, "usgs", "us1", "M6.8 earthquake 40 km E of Kyiv Oblast", "https://usgs/x",
                       "disaster", "disaster", [], 6.0)
    move = feeds._row(DAY, "fred", "SP500", "S&P 500 falls 3.1%, an unusually large daily move (3.2σ)",
                      "https://fred.stlouisfed.org/series/SP500", "finance", "economy", ["USA"], 6.4)
    monkeypatch.setattr(feeds, "FETCHERS", {"usgs": lambda d: [quake], "fred": lambda d: [move],
                                            "hn": lambda d: (_ for _ in ()).throw(RuntimeError("down"))})
    con = db.connect(tmp_path / "t.duckdb")
    summary = feeds.ingest_feeds(con, DAY)
    assert summary == {"usgs": 1, "fred": 1, "hn": "error: RuntimeError"}   # one failure doesn't stop others
    feeds.ingest_feeds(con, DAY)                                              # idempotent
    assert con.execute("SELECT count(*) FROM feed_events").fetchall()[0][0] == 2
    monkeypatch.setitem(feeds.FETCHERS, "usgs", lambda d: [])                 # source now returns nothing
    feeds.ingest_feeds(con, DAY, ["usgs"])
    assert con.execute("SELECT count(*) FROM feed_events").fetchall()[0][0] == 1
    monkeypatch.setitem(feeds.FETCHERS, "usgs", lambda d: [quake])

    feeds.ingest_feeds(con, DAY, ["usgs"])
    gdelt.ingest_files(con, [Path(__file__).parent / "fixtures" / "sample.export.CSV"], target_date=DAY)
    out = build_day(con, DAY, fetch_titles=False)
    assert out["feed_nodes"] == 2 and out["nodes"] >= 5
    export_graph(con, tmp_path / "site")
    payload = json.loads((tmp_path / "site" / "graph.json").read_text())
    by_id = {n["id"]: n for n in payload["nodes"]}
    assert by_id["fd-20261201-usgs-us1"]["domain"] == "disaster"
    assert by_id["fd-20261201-usgs-us1"]["countries"] == []
    assert by_id["fd-20261201-fred-SP500"]["topic"] == "economy"
