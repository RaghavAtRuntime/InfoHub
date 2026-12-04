# Information Hub

A daily graph of world events: each node is an event, and each edge shows that two events are related or that one influenced another. The goal is to learn what forces drive decisions around the world.

**Status: Phase 0 (foundations).** Ingests one day of GDELT 2.0 events for the G7 + Russia, China and India into DuckDB, scored for importance.

## Quick start

```bash
# requires Python 3.11+ and uv (https://docs.astral.sh/uv/)
uv sync --extra dev
uv run pytest -q                       # offline tests on the sample fixture

uv run infohub init-db                 # creates data/infohub.duckdb
uv run infohub ingest-gdelt            # yesterday (UTC), 96 x 15-min files
uv run infohub ingest-gdelt --date 2026-12-01
uv run infohub stats --top 25          # counts per country, importance percentiles, top records

# offline, using the bundled sample:
uv run infohub ingest-gdelt --file tests/fixtures/sample.export.CSV
```

The raw zips are cached in `data/cache/`, so re-running a day doesn't download it again. Re-ingesting is idempotent.

## Layout

```
src/infohub/
  config.py          countries in scope (edit to scale up), paths, thresholds
  models.py          Event / Edge / Entity pydantic models
  schema.sql         DuckDB schema: ingest_runs, gdelt_events, events, event_members,
                     entities, edges, llm_edge_cache
  db.py              connect + create schema
  sources/gdelt.py   download → parse → filter → score → load
  cli.py             `infohub` command
tests/
  fixtures/sample.export.CSV   synthetic rows in the real 61-column GDELT layout
  make_fixture.py              regenerates the fixture
.github/workflows/daily.yml    daily 06:17 UTC run on GitHub Actions
```

## How filtering and scoring work

A GDELT record is kept if **any** of these is an in-scope country: Actor1, Actor2 (ISO3 codes) or the action location (FIPS codes, mapped to ISO3). It must also have `NumSources >= 2` (configurable with `INFOHUB_GDELT_MIN_SOURCES`).

`importance` is a heuristic made up of:
- `log(1+sources) + 0.5·log(1+articles)` for how widely it was covered
- `0.15·|Goldstein|` for intensity
- a bonus for material actions (QuadClass 2/4) over statements
- a bonus for root events
- a bonus when two in-scope powers are involved

Phase 0 deliberately keeps a lot of records. Use `infohub stats` on a real day to choose the cut-off for Phase 1.

## Phase 0 checklist
- [x] Project scaffold, config, data model, DuckDB schema
- [x] GDELT export URL generation, cached parallel download
- [x] Parse, country filter, importance score, idempotent load
- [x] CLI, daily GitHub Actions workflow, offline tests
- [ ] Run on a real day and review `stats` output for sanity (needs network)
- [ ] Choose the Phase 1 importance threshold from the real percentiles

## Next (Phase 1)
Cluster records into event nodes (sentence-transformers + HDBSCAN over headline/URL text plus actors), link entities to Wikidata, build "related" edges from shared entities and time, export daily graph JSON, and build the Sigma.js frontend.

## Data notes
GDELT data is free and open; see https://www.gdeltproject.org/about.html#termsofuse. Only metadata and source URLs are stored, never article text.

## Influence links (Phase 3): a local model on your own machine

GitHub builds the graph and publishes `data/candidates.json`: pairs of events where one may have influenced the other. A local model judges those pairs on **your** computer, and the results are pushed to `influence/judgements.jsonl`. That push triggers a rebuild, and confident judgements (≥ 0.6) appear on the site as arrows with a reason.

**Model:** `qwen3.5:9b` (~6.6 GB) through [Ollama](https://ollama.com). It fits a GTX 1070 (8 GB) or an M1 with 16 GB. `--model auto` (the default) picks `qwen3.5:4b` on 8 GB Macs or smaller GPUs.

```bash
# one-time setup
ollama pull qwen3.5:9b          # or qwen3.5:4b on an 8 GB Mac
uv sync

# judge today's pairs and push (≈60 pairs/day; a few seconds each on an M1 or GTX 1070)
scripts/run-influence.sh                 # = git pull + infohub influence --push
uv run infohub influence --limit 5       # try a few without pushing
```

To run it daily on a Mac, see the comments in `scripts/com.infohub.influence.plist` (launchd, 08:30, catches up after sleep).

- **Relations:** `influences`, `responds_to`, `escalates`, `deescalates` or `none`, each with a direction, a confidence and a one-sentence reason. The prompt and JSON schema are in `src/infohub/influence/judge.py`.
- **Pairs offered:** related pairs from the cheap edge pass, cross-domain pairs (a market move or disaster vs. news about the same country, within 2 days) and pairs among each day's 12 biggest news events that share a country. The cap is 60 per day, and pairs already judged are never offered again.
- **Smoke test:** the `influence-smoke` workflow (Actions tab → Run workflow) runs the same code with Ollama on GitHub's CPU, as a check.
