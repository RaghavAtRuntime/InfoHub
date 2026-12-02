"""Generate tests/fixtures/sample.export.CSV: synthetic rows in the exact GDELT 2.0 export layout.

Run:  python tests/make_fixture.py
URLs point at example.com; actors and events are illustrative, not real reporting.
"""

from pathlib import Path

from infohub.sources.gdelt import GDELT_COLUMNS

# (id, a1code, a1name, a1country, a2code, a2name, a2country, root, event, quad, goldstein,
#  mentions, sources, articles, tone, geo_name, geo_fips, lat, lon)
ROWS = [
    (1001, "USAGOV", "UNITED STATES", "USA", "CHNGOV", "CHINA", "CHN", "1", "0831", 2, 5.0, 120, 40, 110, -1.2, "Beijing, China", "CH", 39.9, 116.4),
    (1002, "RUSMIL", "RUSSIA", "RUS", "UKRMIL", "UKRAINE", "UKR", "1", "190", 4, -10.0, 300, 90, 280, -7.5, "Kharkiv, Ukraine", "UP", 49.99, 36.23),
    (1003, "CANGOV", "CANADA", "CAN", "", "", "", "0", "043", 1, 2.8, 6, 3, 6, 0.4, "Ottawa, Ontario, Canada", "CA", 45.42, -75.69),
    (1004, "BRAGOV", "BRAZIL", "BRA", "ARGGOV", "ARGENTINA", "ARG", "1", "036", 1, 4.0, 50, 20, 45, 1.0, "Brasilia, Brazil", "BR", -15.8, -47.9),  # out of scope
    (1005, "GBRGOV", "UNITED KINGDOM", "GBR", "FRAGOV", "FRANCE", "FRA", "1", "057", 1, 8.0, 40, 15, 38, 2.1, "London, United Kingdom", "UK", 51.5, -0.12),
    (1006, "INDBUS", "INDIA", "IND", "", "", "", "0", "010", 1, 0.0, 2, 1, 2, 0.0, "Mumbai, India", "IN", 19.07, 72.88),  # too few sources
    (1007, "", "", "", "", "", "", "1", "145", 4, -6.5, 25, 12, 24, -5.0, "Berlin, Germany", "GM", 52.52, 13.4),  # in scope by location only
    (1008, "JPNGOV", "JAPAN", "JPN", "USAGOV", "UNITED STATES", "USA", "1", "061", 2, 6.4, 60, 22, 55, 1.8, "Tokyo, Japan", "JA", 35.68, 139.69),
    (1002, "RUSMIL", "RUSSIA", "RUS", "UKRMIL", "UKRAINE", "UKR", "1", "190", 4, -10.0, 300, 90, 280, -7.5, "Kharkiv, Ukraine", "UP", 49.99, 36.23),  # duplicate id
    (1009, "ITAGOV", "ITALY", "ITA", "", "", "", "0", "", "", "", 4, 2, 4, "", "", "", "", ""),  # sparse row
]


SLUGS = {
    1001: "us-china-trade-talks-reach-tariff-truce", 1002: "russian-forces-shell-kharkiv-overnight",
    1003: "canada-finance-minister-comments-on-budget", 1004: "brazil-argentina-sign-trade-pact",
    1005: "uk-france-agree-channel-migration-plan", 1006: "mumbai-startup-raises-funding-round",
    1007: "berlin-protest-over-energy-prices-turns-violent", 1008: "japan-us-defence-cooperation-pact-signed",
    1009: "italy-government-statement-on-budget-rules",
}


def row_to_line(r) -> str:
    (gid, a1c, a1n, a1cc, a2c, a2n, a2cc, root, ev, quad, gold,
     ment, src, art, tone, geo, fips, lat, lon) = r
    v = dict.fromkeys(GDELT_COLUMNS, "")
    v.update({
        "GLOBALEVENTID": gid, "SQLDATE": "20261201", "MonthYear": "202612", "Year": "2026",
        "FractionDate": "2026.9151",
        "Actor1Code": a1c, "Actor1Name": a1n, "Actor1CountryCode": a1cc,
        "Actor2Code": a2c, "Actor2Name": a2n, "Actor2CountryCode": a2cc,
        "IsRootEvent": root, "EventCode": ev, "EventBaseCode": ev[:3], "EventRootCode": ev[:2],
        "QuadClass": quad, "GoldsteinScale": gold, "NumMentions": ment, "NumSources": src,
        "NumArticles": art, "AvgTone": tone,
        "ActionGeo_Type": "4" if geo else "", "ActionGeo_FullName": geo, "ActionGeo_CountryCode": fips,
        "ActionGeo_Lat": lat, "ActionGeo_Long": lon,
        "DATEADDED": "20261201143000", "SOURCEURL": f"https://example.com/world/{gid}-{SLUGS[gid]}",
    })
    return "\t".join(str(v[c]) for c in GDELT_COLUMNS)


if __name__ == "__main__":
    out = Path(__file__).parent / "fixtures" / "sample.export.CSV"
    out.write_text("\n".join(row_to_line(r) for r in ROWS) + "\n", encoding="utf-8")
    print(f"wrote {len(ROWS)} rows to {out}")
