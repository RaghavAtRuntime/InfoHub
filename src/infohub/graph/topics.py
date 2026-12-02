"""Keyword topic tagging from titles.

GDELT's CAMEO codes say *what kind of action* happened, not *what it is about*,
so celebrity, sport and local-crime stories that are widely covered would
otherwise crowd out geopolitics. This is a deliberately simple keyword
classifier; Phase 3's LLM pass can replace it.
"""

from __future__ import annotations

from infohub.text import norm_token, words

_RAW = {
    # most keyword hits wins; ties go to the earlier topic
    "conflict": """war missile drone strike airstrike troop army military ceasefire invasion shelling
                   frontline navy warship nato bomb attack killed hostage militant rebel offensive""",
    "disaster": """earthquake quake flood flooding storm hurricane typhoon cyclone wildfire volcano
                    eruption tsunami landslide drought blizzard tornado heatwave mudslide""",
    "economy": """tariff trade economy inflation rate bank market stock bond gdp budget tax deficit oil
                  gas price export import sanction investment currency recession jobs unemployment""",
    "tech": """ai chip semiconductor nvidia tech software cyber cyberattack hack data satellite
               spacex quantum startup algorithm""",
    "diplomacy": """summit talks visit minister diplomat embassy ambassador treaty agreement accord
                    bilateral sanctions envoy foreign""",
    "politics": """election vote parliament senate congress party leader government policy law bill
                   referendum campaign poll minister president prime cabinet""",
    "crime": """murder shooting shooter stabbing stabbed jail jailed sentenced trial charged arrested
                suspect robbery theft rape abuse execution prison police court""",
    "culture": """album film movie documentary actor actress singer celebrity rapper concert
                  festival parade christmas holiday decor oscar grammy netflix sitcom episode
                  fashion tribute dies died obituary royal wedding""",
    "sports": """football soccer nfl nba nhl mlb cricket rugby tennis golf olympic league match coach
                 player quarterback playoff championship tournament""",
}
TOPIC_WORDS = {t: {norm_token(w) for w in ws.split()} for t, ws in _RAW.items()}
TOPICS = list(TOPIC_WORDS) + ["other"]

# importance penalty by topic (applied in addition to the code-based crime penalty)
TOPIC_PENALTY = {"culture": 1.5, "sports": 1.5}


def topic_of(title: str | None) -> str:
    toks = set(words(title or ""))
    best, best_hits = "other", 0
    for topic, vocab in TOPIC_WORDS.items():
        hits = len(toks & vocab)
        if hits > best_hits:
            best, best_hits = topic, hits
    return best
