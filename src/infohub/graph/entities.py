"""Named entities from headlines.

Uses spaCy NER (en_core_web_sm) when installed; otherwise a simple
capitalised-phrase heuristic so tests and minimal installs still work.

Entity keys are normalised so the same thing matches across headlines:
  per:huang          people -> surname ("Jensen Huang", "Huang")
  org:nvidia         organisations
  gpe:taiwan         places / nationalities not already covered by in-scope countries
Countries in scope are skipped here: they are already in `countries`.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache

from infohub.config import COUNTRIES

log = logging.getLogger(__name__)

_SCOPE_NAMES = {c.name.lower() for c in COUNTRIES} | {
    "us", "u.s.", "usa", "america", "american", "americans", "uk", "britain", "british", "canada",
    "canadian", "france", "french", "germany", "german", "italy", "italian", "japan", "japanese",
    "russia", "russian", "russians", "china", "chinese", "india", "indian", "united states",
    "the united states", "the us", "the uk", "beijing", "moscow", "washington", "london", "ottawa",
    "paris", "berlin", "rome", "tokyo", "new delhi", "delhi", "kremlin", "the white house",
    # too generic to link two events on their own
    "white house", "ai", "government", "parliament", "police", "democratic", "democrats",
    "republican", "republicans", "gop", "state", "federal", "national", "city", "council",
    "congress", "senate", "house", "commons", "lords", "cabinet", "ministry", "court",
}
_LABEL_PREFIX = {"PERSON": "per", "ORG": "org", "GPE": "gpe", "NORP": "gpe", "LOC": "gpe",
                 "FAC": "fac", "EVENT": "evt", "PRODUCT": "prd", "LAW": "law"}
_POSSESSIVE = re.compile(r"[’']s$|[’']$")
_HEURISTIC_STOP = frozenset("""
the a an and or but of in on at to for with by from as is are was were be after before over
under amid says said new how why what who when where will would could should may might can
this that these those it its his her their our we you he she they i not no yes more most top
first last up down out about into than then just also us uk breaking live watch exclusive
monday tuesday wednesday thursday friday saturday sunday january february march april may june
july august september october november december
""".split())


@lru_cache(maxsize=1)
def _nlp():
    try:
        import spacy

        return spacy.load("en_core_web_sm", disable=["lemmatizer"])
    except Exception as exc:  # not installed -> heuristic
        log.info("spaCy unavailable (%s); using heuristic entity extraction", exc)
        return None


def _key(prefix: str, text: str) -> str | None:
    t = _POSSESSIVE.sub("", text.strip()).strip(" .,:;\"“”‘’'")
    t = re.sub(r"^the\s+", "", t, flags=re.I)
    low = t.lower()
    if len(low) < 2 or low in _SCOPE_NAMES:
        return None
    if prefix == "per":
        low = low.split()[-1]          # surname: matches "Jensen Huang" with "Huang"
    return f"{prefix}:{low}"


def _heuristic(title: str) -> dict[str, str]:
    toks = re.findall(r"[A-Za-z][\w’'.-]*", title)
    caps = [t for t in toks if t[0].isupper()]
    if toks and len(caps) / len(toks) > 0.7:   # Title Case Headline: capitals carry no signal
        return {}
    out: dict[str, str] = {}
    span: list[str] = []

    def flush():
        if span:
            label = " ".join(span)
            k = _key("ent", label)
            if k:
                out[k] = label
            span.clear()

    for i, t in enumerate(toks):
        clean = _POSSESSIVE.sub("", t)
        if t[0].isupper() and clean.lower() not in _HEURISTIC_STOP and i > 0:
            span.append(clean)
            if clean != t:          # possessive ends a name: "Nvidia's Jensen Huang"
                flush()
        else:
            flush()
    flush()
    return out


def extract(titles: list[str]) -> list[dict[str, str]]:
    """For each title, {entity_key: display label}."""
    nlp = _nlp()
    if nlp is None:
        results = [_heuristic(t or "") for t in titles]
        # alias pass: "Jensen Huang" also counts as "Huang" when "Huang" appears alone elsewhere
        singles = {k for r in results for k in r if " " not in k}
        for r in results:
            for k, label in list(r.items()):
                last = "ent:" + k.split()[-1] if " " in k else None
                if last and last in singles:
                    r[last] = label.split()[-1]
        return results

    results = []
    for doc in nlp.pipe([t or "" for t in titles], batch_size=64):
        ents: dict[str, str] = {}
        for e in doc.ents:
            prefix = _LABEL_PREFIX.get(e.label_)
            k = _key(prefix, e.text) if prefix else None
            if k:
                ents[k] = _POSSESSIVE.sub("", e.text.strip())
        results.append(ents)
    return results


def using_spacy() -> bool:
    return _nlp() is not None
