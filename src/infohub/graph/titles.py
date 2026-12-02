"""Fetch page titles for representative URLs (metadata only, cached in DuckDB)."""

from __future__ import annotations

import html
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import requests

from infohub.text import clean_title

if TYPE_CHECKING:
    import duckdb

log = logging.getLogger(__name__)

_OG = re.compile(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', re.I)
_OG_REV = re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title', re.I)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_HEADERS = {"User-Agent": "InfoHub/0.1 (personal research project; +https://github.com/RaghavAtRuntime/InfoHub)"}


def extract_title(page: str) -> str | None:
    for rx in (_OG, _OG_REV, _TITLE):
        m = rx.search(page)
        if m:
            return clean_title(html.unescape(m.group(1)))
    return None


def _fetch(url: str) -> str | None:
    try:
        with requests.get(url, headers=_HEADERS, timeout=8, stream=True) as r:
            if r.status_code != 200:
                return None
            chunk = r.raw.read(200_000, decode_content=True)  # titles are in <head>
            return extract_title(chunk.decode(r.encoding or "utf-8", errors="replace"))
    except Exception as exc:  # any network trouble -> fall back to slug title
        log.debug("title fetch failed %s: %s", url, exc)
        return None


def fetch_titles(con: duckdb.DuckDBPyConnection, urls: list[str], workers: int = 16) -> dict[str, str]:
    """Return {url: title} for urls with a usable title, using and filling the cache."""
    urls = list(dict.fromkeys(urls))
    if not urls:
        return {}
    cached = dict(con.execute(
        "SELECT url, title FROM title_cache WHERE list_contains(?, url)", [urls]).fetchall())
    todo = [u for u in urls if u not in cached]
    if todo:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            fetched = list(pool.map(_fetch, todo))
        import pandas as pd

        con.register("title_batch", pd.DataFrame({"url": todo, "title": fetched}, dtype=object))
        try:
            con.execute("INSERT OR REPLACE INTO title_cache (url, title) "
                        "SELECT url, CAST(title AS VARCHAR) FROM title_batch").fetchall()
        finally:
            con.unregister("title_batch")
        cached.update(zip(todo, fetched))
    ok = {u: t for u, t in cached.items() if t}
    log.info("titles: %d/%d found (%d fetched now)", len(ok), len(urls), len(todo))
    return ok
