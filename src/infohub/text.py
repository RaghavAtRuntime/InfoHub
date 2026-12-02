"""Small text utilities: URL slugs, story keys and a dependency-free TF-IDF.

GDELT Events carry no headline, only a source URL. Most news URLs end in a
readable slug ("five-killed-20-injured-russian-aerial-attack-ukraine"), which
is enough to (a) recognise syndicated copies of the same article across
different domains and (b) measure rough similarity between articles.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from urllib.parse import urlsplit

import numpy as np

STOPWORDS = frozenset("""
a an and are as at be by for from has have he her his in is it its of on or
that the their they this to was were will with after over into amid says said
new news national world local article story amp html htm php aspx index www com
co uk us live video watch latest update updates breaking
""".split())

_WORD = re.compile(r"[a-z]{2,}")

# Light normalisation so "Russian strikes" and "Russia strike" match.
DEMONYMS = {
    "russian": "russia", "russians": "russia", "ukrainian": "ukraine", "ukrainians": "ukraine",
    "chinese": "china", "american": "america", "americans": "america", "british": "britain",
    "canadian": "canada", "canadians": "canada", "french": "france", "german": "germany",
    "italian": "italy", "japanese": "japan", "indian": "india", "israeli": "israel",
    "iranian": "iran", "palestinian": "palestine", "european": "europe", "korean": "korea",
}


def norm_token(w: str) -> str:
    w = DEMONYMS.get(w, w)
    if len(w) > 4 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    return w


def words(text: str) -> list[str]:
    """Normalised content words of free text."""
    return [norm_token(w) for w in _WORD.findall(text.lower()) if w not in STOPWORDS]
_EXT = re.compile(r"\.(s?html?|php|aspx?|cms|story)$")


def _wordlike(w: str) -> bool:
    """False for hex/id fragments such as 'bfd' or 'dcb' that slugs often contain."""
    return bool(re.search(r"[aeiouy]", w)) and not (len(w) <= 4 and set(w) <= set("abcdef"))


def _slug_segment(url: str) -> tuple[str, str]:
    """Return (host, best path segment) for a URL."""
    parts = urlsplit(url.strip().lower())
    host = parts.netloc.removeprefix("www.")
    segments = [s for s in parts.path.split("/") if s]
    # prefer the last segment with real words; look back at most 3 segments
    for seg in reversed(segments[-3:]):
        seg = _EXT.sub("", seg)
        if sum(map(_wordlike, _WORD.findall(seg))) >= 3:
            return host, seg
    return host, "/".join(segments)


def slug_tokens(url: str) -> list[str]:
    """Meaningful words from a URL slug, in order."""
    _, seg = _slug_segment(url)
    return words(seg)


def story_key(url: str) -> str:
    """A key that is identical for syndicated copies of the same article.

    Newsquest, Reach, Gannett etc. republish one story on dozens of local
    domains with the same slug (sometimes with different numeric ids), so the
    key is built from slug words only. URLs without a usable slug fall back to
    host + path, i.e. they are only equal to themselves.
    """
    words = slug_tokens(url)
    if len(words) >= 3:
        return "-".join(words)
    host, seg = _slug_segment(url)
    return f"{host}/{seg}"


def slug_title(url: str) -> str:
    """Best-effort human title from a URL slug (used when no page title is available)."""
    _, seg = _slug_segment(url)
    toks = [w for w in _WORD.findall(seg) if _wordlike(w)]
    if len(toks) < 3:
        return urlsplit(url).netloc.removeprefix("www.")
    text = " ".join(toks)
    return text[:1].upper() + text[1:]


def tfidf_matrix(docs: list[list[str]]) -> np.ndarray:
    """Row-normalised TF-IDF matrix (dense, float32) for tokenised documents."""
    n = len(docs)
    if n == 0:
        return np.zeros((0, 0), dtype=np.float32)
    df: Counter[str] = Counter()
    for d in docs:
        df.update(set(d))
    vocab = {w: i for i, w in enumerate(sorted(df))}
    idf = np.array([math.log((1 + n) / (1 + df[w])) + 1.0 for w in sorted(df)], dtype=np.float32)
    x = np.zeros((n, len(vocab)), dtype=np.float32)
    for r, d in enumerate(docs):
        for w, c in Counter(d).items():
            x[r, vocab[w]] = (1 + math.log(c)) * idf[vocab[w]]
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return x / norms


def cosine_matrix(docs: list[list[str]]) -> np.ndarray:
    x = tfidf_matrix(docs)
    return x @ x.T if len(x) else x


def clean_title(title: str | None) -> str | None:
    """Strip site-name suffixes like ' | BBC News' or ' - The Guardian'."""
    if not title:
        return None
    t = re.sub(r"\s+", " ", title).strip()
    t = re.split(r"\s+[|–—]\s+|\s+-\s+(?=[^-]{2,40}$)", t)[0].strip()
    return t or None
