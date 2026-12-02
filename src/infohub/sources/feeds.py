"""Structured open-data feeds that produce graph events directly (Phase 2).

    usgs   earthquakes (USGS FDSN GeoJSON)
    gdacs  floods, cyclones, wildfires, volcanoes, droughts (GDACS alerts)
    fred   unusually large daily market moves (FRED series, no API key needed)
    cb     central-bank rate decisions (official RSS feeds)
    hn     the day's most discussed tech stories (Hacker News, via Algolia)

Every source has a pure `parse_*` function (tested offline) and a thin fetch
wrapper. A failing source never stops the others.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import re
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING

import pandas as pd
import requests

from infohub.config import (
    COUNTRIES,
    HN_MAX_PER_DAY,
    HN_MIN_POINTS,
    ISO3_CODES,
    MARKET_MOVE_Z,
    QUAKE_MIN_MAG_GLOBAL,
    QUAKE_MIN_MAG_SCOPE,
)

if TYPE_CHECKING:
    import duckdb

log = logging.getLogger(__name__)
HEADERS = {"User-Agent": "InfoHub/0.2 (personal research project; +https://github.com/RaghavAtRuntime/InfoHub)"}
TIMEOUT = 30

# ------------------------------------------------------------------ helpers

_NAME_TO_ISO3 = {c.name.lower(): c.iso3 for c in COUNTRIES} | {
    "usa": "USA", "us": "USA", "uk": "GBR", "britain": "GBR", "england": "GBR", "scotland": "GBR",
    "wales": "GBR", "northern ireland": "GBR", "russian federation": "RUS", "people's republic of china": "CHN",
}
_US_STATES = set("""
AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC
ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR
""".split()) | {s.lower() for s in """Alabama Alaska Arizona Arkansas California Colorado Connecticut
Delaware Florida Georgia Hawaii Idaho Illinois Indiana Iowa Kansas Kentucky Louisiana Maine Maryland
Massachusetts Michigan Minnesota Mississippi Missouri Montana Nebraska Nevada Ohio Oklahoma Oregon
Pennsylvania Tennessee Texas Utah Vermont Virginia Washington Wisconsin Wyoming""".split()} | {
    "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota",
    "rhode island", "south carolina", "south dakota", "west virginia", "puerto rico"}


def place_to_iso3(place: str | None) -> str | None:
    """'45 km E of Iwaki, Japan' -> 'JPN'; '10 km SW of Ridgecrest, CA' -> 'USA'. In-scope only."""
    if not place:
        return None
    tail = place.rsplit(",", 1)[-1].strip()
    if tail in _US_STATES or tail.lower() in _US_STATES:
        return "USA"
    return _NAME_TO_ISO3.get(tail.lower())


def _event_id(day: date, source: str, sid: str) -> str:
    sid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(sid))[:60]
    return f"fd-{day:%Y%m%d}-{source}-{sid}"


def _row(day, source, sid, title, url, domain, topic, countries, importance,
         lat=None, lon=None, **details) -> dict:
    return {
        "event_id": _event_id(day, source, sid), "source": source, "event_date": day,
        "title": title, "url": url, "domain": domain, "topic": topic,
        "countries": sorted(set(countries)), "lat": lat, "lon": lon,
        "importance": round(float(importance), 3), "details": json.dumps(details, default=str),
    }


def _get(url: str, **params) -> requests.Response:
    r = requests.get(url, params=params or None, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r


# ------------------------------------------------------------------ USGS earthquakes

USGS_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"


def parse_usgs(data: dict, day: date) -> list[dict]:
    out = []
    for f in data.get("features", []):
        p = f.get("properties") or {}
        mag = p.get("mag")
        if mag is None:
            continue
        iso = place_to_iso3(p.get("place"))
        if not ((iso and mag >= QUAKE_MIN_MAG_SCOPE) or mag >= QUAKE_MIN_MAG_GLOBAL):
            continue
        lon, lat, *_ = (f.get("geometry") or {}).get("coordinates", [None, None])
        alert = p.get("alert")  # USGS PAGER: green/yellow/orange/red
        imp = 4.0 + 1.2 * (mag - 6.0) + {"yellow": 0.5, "orange": 1.2, "red": 2.0}.get(alert, 0.0) \
            + (0.5 if p.get("tsunami") else 0.0)
        title = f"M{mag:.1f} earthquake {p.get('place') or ''}".strip()
        if p.get("tsunami"):
            title += " (tsunami alert)"
        out.append(_row(day, "usgs", f.get("id") or p.get("code"), title, p.get("url"), "disaster",
                        "disaster", [iso] if iso else [], imp, lat, lon,
                        magnitude=mag, alert=alert, tsunami=p.get("tsunami"), place=p.get("place")))
    return out


def fetch_usgs(day: date) -> list[dict]:
    data = _get(USGS_URL, format="geojson", starttime=day.isoformat(),
                endtime=(day + timedelta(days=1)).isoformat(),
                minmagnitude=min(QUAKE_MIN_MAG_SCOPE, QUAKE_MIN_MAG_GLOBAL)).json()
    return parse_usgs(data, day)


# ------------------------------------------------------------------ GDACS alerts

GDACS_URL = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
GDACS_TYPES = {"EQ": "Earthquake", "TC": "Tropical cyclone", "FL": "Flood", "VO": "Volcano",
               "DR": "Drought", "WF": "Wildfire", "TS": "Tsunami"}


def parse_gdacs(data: dict, day: date) -> list[dict]:
    out = []
    for f in data.get("features", []):
        p = f.get("properties") or {}
        etype = p.get("eventtype")
        level = (p.get("alertlevel") or "").capitalize()
        if etype == "EQ" or level not in ("Orange", "Red"):   # quakes come from USGS
            continue
        # GDACS lists ongoing alerts every day; keep each episode once, on the day it started
        started = str(p.get("fromdate") or "")[:10]
        if started and started != day.isoformat():
            continue
        isos = {p.get("iso3")} | {c.get("iso3") for c in p.get("affectedcountries") or [] if isinstance(c, dict)}
        scoped = sorted(i for i in isos if i in ISO3_CODES)
        if not scoped and level != "Red":
            continue
        coords = (f.get("geometry") or {}).get("coordinates") or [None, None]
        lon, lat = (coords[0], coords[1]) if isinstance(coords[0], (int, float)) else (None, None)
        name = p.get("name") or p.get("eventname") or GDACS_TYPES.get(etype, etype)
        sev = (p.get("severitydata") or {}).get("severitytext")
        title = f"{level} alert: {name}" + (f" ({sev})" if sev else "")
        if p.get("country") and p["country"] not in title:
            names = [c.strip() for c in str(p["country"]).split(",") if c.strip()]
            title += " in " + (", ".join(names) if len(names) <= 3 else f"{', '.join(names[:3])} +{len(names) - 3} more")
        url = (p.get("url") or {}).get("report") if isinstance(p.get("url"), dict) else p.get("url")
        imp = {"Orange": 6.0, "Red": 7.5}[level]
        out.append(_row(day, "gdacs", f"{etype}{p.get('eventid')}-{p.get('episodeid', '')}", title, url,
                        "disaster", "disaster", scoped, imp, lat, lon,
                        event_type=GDACS_TYPES.get(etype, etype), alert=level, country=p.get("country")))
    return out


def fetch_gdacs(day: date) -> list[dict]:
    r = _get(GDACS_URL, fromdate=day.isoformat(), todate=day.isoformat(), alertlevel="Orange;Red")
    if not r.text.strip():          # GDACS answers an empty body (not an empty list) when nothing matched
        return []
    return parse_gdacs(r.json(), day)


# ------------------------------------------------------------------ FRED market moves

FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
# series id -> (label, countries, mode) ; mode 'pct' = % change, 'diff' = level change
MARKET_SERIES = {
    "SP500": ("S&P 500", ["USA"], "pct"),
    "NASDAQCOM": ("Nasdaq Composite", ["USA"], "pct"),
    "NIKKEI225": ("Nikkei 225", ["JPN"], "pct"),
    "VIXCLS": ("VIX volatility index", ["USA"], "diff"),
    "DGS10": ("US 10-year Treasury yield", ["USA"], "diff"),
    "DCOILBRENTEU": ("Brent crude oil", [], "pct"),
    "DCOILWTICO": ("WTI crude oil", ["USA"], "pct"),
    "DEXJPUS": ("Japanese yen per US dollar", ["JPN", "USA"], "pct"),
    "DEXCHUS": ("Chinese yuan per US dollar", ["CHN", "USA"], "pct"),
    "DEXCAUS": ("Canadian dollars per US dollar", ["CAN", "USA"], "pct"),
    "DEXUSUK": ("US dollars per British pound", ["GBR", "USA"], "pct"),
    "DEXUSEU": ("US dollars per euro", ["FRA", "DEU", "ITA", "USA"], "pct"),
    "DEXINUS": ("Indian rupees per US dollar", ["IND", "USA"], "pct"),
}


def parse_fred_csv(text: str) -> pd.Series:
    df = pd.read_csv(io.StringIO(text))
    date_col, val_col = df.columns[0], df.columns[1]      # 'observation_date' (or legacy 'DATE')
    s = pd.to_numeric(df[val_col], errors="coerce")       # '.' marks a missing day
    s.index = pd.to_datetime(df[date_col]).dt.date
    return s.dropna()


def market_move(series: pd.Series, sid: str, day: date, z_min: float = MARKET_MOVE_Z) -> dict | None:
    """An event if `day`'s change is unusual versus the previous 90 trading days."""
    label, countries, mode = MARKET_SERIES[sid]
    if day not in series.index:
        return None
    s = series[series.index <= day].tail(91)
    if len(s) < 30:
        return None
    change = s.pct_change() * 100 if mode == "pct" else s.diff()
    today, history = change.iloc[-1], change.iloc[:-1].dropna()
    sd = history.std()
    if not sd or math.isnan(today):
        return None
    z = (today - history.mean()) / sd
    if abs(z) < z_min:
        return None
    direction = "rises" if today > 0 else "falls"
    if mode == "pct":
        amount = f"{abs(today):.1f}%"
    elif sid == "DGS10":
        amount = f"{abs(today) * 100:.0f} bp to {s.iloc[-1]:.2f}%"
    else:
        amount = f"{abs(today):.1f} points to {s.iloc[-1]:.1f}"
    title = f"{label} {direction} {amount}, an unusually large daily move ({abs(z):.1f}σ)"
    imp = 4.5 + min(abs(z), 6.0) * 0.6
    url = f"https://fred.stlouisfed.org/series/{sid}"
    return _row(day, "fred", sid, title, url, "finance", "economy", countries, imp,
                series=sid, change=round(float(today), 4), z=round(float(z), 2), level=float(s.iloc[-1]))


def fetch_fred_moves(day: date) -> list[dict]:
    out = []
    for sid in MARKET_SERIES:
        try:
            text = _get(FRED_URL, id=sid, cosd=(day - timedelta(days=200)).isoformat(),
                        coed=day.isoformat()).text
            ev = market_move(parse_fred_csv(text), sid, day)
            if ev:
                out.append(ev)
        except Exception as exc:
            log.warning("FRED %s failed: %s", sid, exc)
    return out


# ------------------------------------------------------------------ central banks (RSS)

# (bank, country codes, feed url, keyword regex that marks a rate decision)
CENTRAL_BANKS = [
    ("Federal Reserve", ["USA"], "https://www.federalreserve.gov/feeds/press_monetary.xml",
     r"FOMC statement|target range for the federal funds rate"),
    ("Bank of Canada", ["CAN"], "https://www.bankofcanada.ca/content_type/press-releases/feed/",
     r"(maintains|holds|lowers|raises|cuts|increases|reduces).*policy (interest )?rate|interest rate announcement"),
    ("Bank of England", ["GBR"], "https://www.bankofengland.co.uk/rss/news",
     r"Bank Rate|Monetary Policy Summary"),
    ("European Central Bank", ["FRA", "DEU", "ITA"], "https://www.ecb.europa.eu/rss/press.html",
     r"monetary policy decisions"),
    ("Bank of Japan", ["JPN"], "https://www.boj.or.jp/en/rss/whatsnew.xml",
     r"Statement on Monetary Policy|Changes in the Guideline for Market Operations"),
    ("Reserve Bank of India", ["IND"], "https://www.rbi.org.in/pressreleases_rss.xml",
     r"Monetary Policy Statement|repo rate|Monetary Policy Committee"),
]


def _rss_items(xml_text: str) -> list[dict]:
    """Items from RSS 2.0, RSS 1.0 (RDF) or Atom, as {title, link, published}."""
    root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    items = []
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        fields = {c.tag.rsplit("}", 1)[-1]: c for c in el}
        title = (fields.get("title").text or "").strip() if fields.get("title") is not None else ""
        link_el = fields.get("link")
        link = (link_el.get("href") or link_el.text or "").strip() if link_el is not None else ""
        when = None
        for k in ("pubDate", "published", "updated", "date"):
            if fields.get(k) is not None and fields[k].text:
                raw = fields[k].text.strip()
                try:
                    when = parsedate_to_datetime(raw)
                except (TypeError, ValueError):
                    try:
                        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    except ValueError:
                        when = None
                break
        if when is not None and when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        items.append({"title": title, "link": link, "published": when})
    return items


_NOT_DECISION = re.compile(r"\b(speech|remarks|testimony|minutes|summary of opinions|webcast|conference)\b", re.I)


def parse_central_bank(xml_text: str, bank: str, countries: list[str], pattern: str, day: date) -> list[dict]:
    out = []
    for it in _rss_items(xml_text):
        if _NOT_DECISION.search(it["title"]):
            continue
        if it["published"] is None or it["published"].astimezone(UTC).date() != day:
            continue
        if not re.search(pattern, it["title"], re.I):
            continue
        title = it["title"] if bank.lower() in it["title"].lower() else f"{bank}: {it['title']}"
        out.append(_row(day, "cb", f"{bank[:12]}-{hashlib.md5((it['link'] or it['title']).encode()).hexdigest()[:10]}",
                        title, it["link"], "finance", "economy", countries, 7.5, bank=bank))
    return out


def fetch_central_banks(day: date) -> list[dict]:
    out = []
    for bank, countries, url, pattern in CENTRAL_BANKS:
        try:
            out += parse_central_bank(_get(url).content, bank, countries, pattern, day)
        except Exception as exc:
            log.warning("%s feed failed: %s", bank, exc)
    return out


# ------------------------------------------------------------------ Hacker News

HN_URL = "https://hn.algolia.com/api/v1/search"


def parse_hn(data: dict, day: date, limit: int = HN_MAX_PER_DAY) -> list[dict]:
    hits = [h for h in data.get("hits", []) if (h.get("points") or 0) >= HN_MIN_POINTS and h.get("title")
            and not re.match(r"(Ask|Tell|Show) HN\b", h["title"])]          # community chatter, not events
    hits.sort(key=lambda h: -(h.get("points") or 0))
    out = []
    for h in hits[:limit]:
        pts = h["points"]
        url = h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}"
        imp = 4.5 + 1.5 * math.log10(max(pts, 1) / 200)
        out.append(_row(day, "hn", h.get("objectID"), h["title"], url, "tech", "tech", [], imp,
                        points=pts, comments=h.get("num_comments"),
                        discussion=f"https://news.ycombinator.com/item?id={h.get('objectID')}"))
    return out


def fetch_hn(day: date) -> list[dict]:
    start = int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())
    data = _get(HN_URL, tags="story", hitsPerPage=50,
                numericFilters=f"created_at_i>={start},created_at_i<{start + 86400},points>={HN_MIN_POINTS}").json()
    return parse_hn(data, day)


# ------------------------------------------------------------------ ingest

FETCHERS = {"usgs": fetch_usgs, "gdacs": fetch_gdacs, "fred": fetch_fred_moves,
            "cb": fetch_central_banks, "hn": fetch_hn}
FEED_COLS = ["event_id", "source", "event_date", "title", "url", "domain", "topic", "countries",
             "lat", "lon", "importance", "details"]


def ingest_feeds(con: duckdb.DuckDBPyConnection, day: date, sources: list[str] | None = None) -> dict:
    """Fetch every feed for `day` and upsert into feed_events. Returns {source: count or error}."""
    summary: dict[str, object] = {}
    rows: list[dict] = []
    for name in sources or list(FETCHERS):
        try:
            got = FETCHERS[name](day)
            rows += got
            summary[name] = len(got)
            # a successful fetch is the truth for that day: drop rows it no longer returns
            con.execute("DELETE FROM feed_events WHERE event_date = ? AND source = ?", [day, name]).fetchall()
        except Exception as exc:
            log.warning("feed %s failed for %s: %s", name, day, exc)
            summary[name] = f"error: {type(exc).__name__}"
    if rows:
        frame = pd.DataFrame(rows, columns=FEED_COLS).drop_duplicates("event_id")
        con.register("feed_batch", frame)
        try:
            select = ", ".join("CAST(countries AS VARCHAR[])" if c == "countries" else c for c in FEED_COLS)
            con.execute(f"INSERT OR REPLACE INTO feed_events ({', '.join(FEED_COLS)}) "
                        f"SELECT {select} FROM feed_batch").fetchall()
        finally:
            con.unregister("feed_batch")
    return summary
