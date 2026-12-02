from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from infohub.sources import gdelt

FIXTURE = Path(__file__).parent / "fixtures" / "sample.export.CSV"


@pytest.fixture(scope="module")
def raw():
    return gdelt.read_export(FIXTURE)


def test_urls_cover_whole_day():
    urls = gdelt.export_urls_for_date(date(2026, 12, 1))
    assert len(urls) == 96
    assert urls[0].endswith("/20261201000000.export.CSV.zip")
    assert urls[-1].endswith("/20261201234500.export.CSV.zip")


def test_read_export_shape(raw):
    assert list(raw.columns) == gdelt.GDELT_COLUMNS
    assert len(raw) == 10
    assert raw.loc[0, "Actor1CountryCode"] == "USA"
    assert pd.isna(raw.loc[2, "Actor2Code"])  # empty strings become missing


def test_filter_in_scope(raw):
    scoped = gdelt.filter_in_scope(raw, min_sources=2)
    ids = set(scoped["GLOBALEVENTID"])
    assert "1004" not in ids          # Brazil-Argentina: out of scope
    assert "1006" not in ids          # only 1 source
    assert "1007" in ids              # actors unknown, but happened in Germany
    row = scoped[scoped["GLOBALEVENTID"] == "1007"].iloc[0]
    assert row["countries"] == ["DEU"]
    us_cn = scoped[scoped["GLOBALEVENTID"] == "1001"].iloc[0]
    assert us_cn["countries"] == ["CHN", "USA"]


def test_table_frame(raw):
    frame = gdelt.to_table_frame(gdelt.filter_in_scope(raw, 2), "run-x")
    assert list(frame.columns) == gdelt.TABLE_COLUMNS
    assert frame["global_event_id"].is_unique             # duplicate 1002 collapsed
    assert set(frame["global_event_id"]) == {1001, 1002, 1003, 1005, 1007, 1008, 1009}
    assert frame["event_date"].iloc[0] == date(2026, 12, 1)
    sparse = frame[frame["global_event_id"] == 1009].iloc[0]
    assert sparse["importance"] > 0                       # sparse rows still score


def test_importance_ordering(raw):
    frame = gdelt.to_table_frame(gdelt.filter_in_scope(raw, 2), "run-x").set_index("global_event_id")
    imp = frame["importance"]
    # widely-reported material conflict > minor single-country statement
    assert imp[1002] > imp[1001] > imp[1003]
    # a bilateral event between two in-scope powers gets the bilateral bonus
    assert imp[1008] > imp[1007]


def test_load_into_duckdb(raw, tmp_path):
    duckdb = pytest.importorskip("duckdb")
    from infohub import db

    con = db.connect(tmp_path / "t.duckdb")
    summary = gdelt.ingest_files(con, [FIXTURE], target_date=date(2026, 12, 1))
    assert summary["status"] == "ok"
    assert summary["rows_kept"] == 7
    # idempotent: re-ingesting adds nothing
    assert gdelt.ingest_files(con, [FIXTURE])["rows_kept"] == 0
    countries = con.execute(
        "SELECT countries FROM gdelt_events WHERE global_event_id = 1001").fetchone()[0]
    assert countries == ["CHN", "USA"]
    assert isinstance(duckdb.__version__, str)
