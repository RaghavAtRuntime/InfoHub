"""Command-line entry point.

    infohub init-db
    infohub ingest-gdelt [--date YYYY-MM-DD] [--file PATH ...]
    infohub stats [--date YYYY-MM-DD] [--top N]
    infohub build-graph [--date YYYY-MM-DD]
    infohub export [--out site/data] [--days 14]
    infohub daily [--date YYYY-MM-DD] [--days N] [--out site/data]   # ingest + build + export
"""

from __future__ import annotations

import argparse
import logging
from datetime import date, timedelta
from pathlib import Path

from infohub import db
from infohub.config import DB_PATH
from infohub.sources import gdelt


def _cmd_init_db(args: argparse.Namespace) -> None:
    db.connect(args.db).close()
    print(f"Database ready at {args.db}")


def _cmd_ingest_gdelt(args: argparse.Namespace) -> None:
    con = db.connect(args.db)
    try:
        if args.file:
            summary = gdelt.ingest_files(con, [Path(p) for p in args.file], target_date=args.date)
        else:
            day = args.date or gdelt.yesterday_utc()
            print(f"Downloading GDELT exports for {day} (96 files)...")
            summary = gdelt.ingest_date(con, day)
    finally:
        con.close()
    print(
        f"[{summary['status']}] files ok={summary['files_ok']} failed={summary['files_failed']} "
        f"rows read={summary['rows_read']:,} kept={summary['rows_kept']:,}"
    )


def _days(args: argparse.Namespace) -> list[date]:
    end = args.date or gdelt.yesterday_utc()
    n = getattr(args, "days", 1) or 1
    return [end - timedelta(days=i) for i in reversed(range(n))]


def _cmd_build_graph(args: argparse.Namespace) -> None:
    from infohub.graph.build import build_day

    con = db.connect(args.db)
    try:
        for day in _days(args):
            print(build_day(con, day))
    finally:
        con.close()


def _cmd_export(args: argparse.Namespace) -> None:
    from infohub.export import export_graph

    con = db.connect(args.db)
    try:
        print(export_graph(con, Path(args.out), args.days))
    finally:
        con.close()


def _cmd_daily(args: argparse.Namespace) -> None:
    from infohub.export import export_graph
    from infohub.graph.build import build_day
    from infohub.sources.feeds import ingest_feeds

    con = db.connect(args.db)
    try:
        days = _days(args)
        for day in days:
            done = con.execute(
                "SELECT count(*) FROM ingest_runs WHERE source='gdelt' AND target_date=? AND status='ok'",
                [day]).fetchall()[0][0]
            if done and not args.force:
                print(f"{day}: GDELT already ingested, skipping download")
            else:
                print(f"{day}: GDELT", gdelt.ingest_date(con, day))
        # Feeds for each day and the day before: FRED often publishes a day late.
        feed_days = [days[0] - timedelta(days=1)] + days
        for day in feed_days:
            print(f"{day}: feeds", ingest_feeds(con, day))
        for day in feed_days:
            has_gdelt = con.execute(
                "SELECT count(*) FROM ingest_runs WHERE source='gdelt' AND target_date=? AND status IN ('ok','partial')",
                [day]).fetchall()[0][0]
            if has_gdelt:          # don't create a feed-only day before the history starts
                print(f"{day}: graph", build_day(con, day))
        from infohub.influence.apply import apply_judgements
        print("influence:", apply_judgements(con))
        print("export:", export_graph(con, Path(args.out)))
    finally:
        con.close()


def _cmd_influence(args: argparse.Namespace) -> None:
    """Runs on your own machine: judge candidate pairs with a local model via Ollama."""
    from infohub.config import INFLUENCE_FILE, SITE_URL
    from infohub.influence import judge

    args.source = args.source or SITE_URL
    args.out = args.out or str(INFLUENCE_FILE)
    stats = judge.run(source=args.source, out=Path(args.out), model=args.model, host=args.host, limit=args.limit)
    print(stats)
    if args.push and stats["judged"]:
        judge.git_push(Path(args.out), stats)


def _cmd_ingest_feeds(args: argparse.Namespace) -> None:
    from infohub.sources.feeds import ingest_feeds

    con = db.connect(args.db)
    try:
        for day in _days(args):
            print(day, ingest_feeds(con, day, args.source))
    finally:
        con.close()


def _cmd_stats(args: argparse.Namespace) -> None:
    con = db.connect(args.db)
    where, params = ("WHERE event_date = ?", [args.date]) if args.date else ("", [])
    try:
        total = con.execute(f"SELECT count(*) FROM gdelt_events {where}", params).fetchall()[0][0]
        print(f"\nGDELT records{' on ' + str(args.date) if args.date else ''}: {total:,}\n")
        if not total:
            return

        print("By country (a record can touch several):")
        for c, n in con.execute(
            f"""SELECT c, count(*) FROM (SELECT unnest(countries) AS c FROM gdelt_events {where})
                GROUP BY c ORDER BY 2 DESC""", params).fetchall():
            print(f"  {c}  {n:>8,}")

        print("\nBy QuadClass (1 verbal coop, 2 material coop, 3 verbal conflict, 4 material conflict):")
        for q, n in con.execute(
            f"SELECT quad_class, count(*) FROM gdelt_events {where} GROUP BY 1 ORDER BY 1", params).fetchall():
            print(f"  {q}  {n:>8,}")

        print("\nImportance percentiles (use these to choose the Phase 1 threshold):")
        p = con.execute(
            f"""SELECT quantile_cont(importance, [0.5, 0.9, 0.99, 0.999]) FROM gdelt_events {where}""",
            params).fetchall()[0][0]
        print("  p50={:.2f}  p90={:.2f}  p99={:.2f}  p99.9={:.2f}".format(*p))

        print(f"\nTop {args.top} by importance:")
        rows = con.execute(
            f"""SELECT importance, event_date, actor1_name, event_code, actor2_name, num_sources, source_url
                FROM gdelt_events {where} ORDER BY importance DESC LIMIT ?""", params + [args.top]).fetchall()
        for imp, d, a1, code, a2, ns, url in rows:
            print(f"  {imp:5.2f}  {d}  {a1 or '?'} -[{code}]-> {a2 or '?'}  ({ns} src)  {url}")
    finally:
        con.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="infohub", description="Information Hub pipeline")
    parser.add_argument("--db", default=str(DB_PATH), help="DuckDB file (default: data/infohub.duckdb)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create the database and schema").set_defaults(func=_cmd_init_db)

    p = sub.add_parser("ingest-gdelt", help="ingest one day of GDELT events")
    p.add_argument("--date", type=date.fromisoformat, help="UTC day to ingest (default: yesterday)")
    p.add_argument("--file", nargs="+", help="ingest local export file(s) instead of downloading")
    p.set_defaults(func=_cmd_ingest_gdelt)

    p = sub.add_parser("stats", help="summarise what is in the database")
    p.add_argument("--date", type=date.fromisoformat)
    p.add_argument("--top", type=int, default=15)
    p.set_defaults(func=_cmd_stats)

    p = sub.add_parser("build-graph", help="cluster records into event nodes and link them")
    p.add_argument("--date", type=date.fromisoformat, help="UTC day (default: yesterday)")
    p.add_argument("--days", type=int, default=1, help="number of days ending at --date")
    p.set_defaults(func=_cmd_build_graph)

    p = sub.add_parser("export", help="write the recent graph as JSON for the site")
    p.add_argument("--out", default="site/data")
    p.add_argument("--days", type=int, default=14)
    p.set_defaults(func=_cmd_export)

    p = sub.add_parser("ingest-feeds", help="fetch disaster/market/central-bank/tech feeds")
    p.add_argument("--date", type=date.fromisoformat)
    p.add_argument("--days", type=int, default=1)
    p.add_argument("--source", nargs="+", choices=["usgs", "gdacs", "fred", "cb", "hn"])
    p.set_defaults(func=_cmd_ingest_feeds)

    p = sub.add_parser("influence", help="(local) judge candidate pairs with a local model via Ollama")
    p.add_argument("--source", default=None, help="site URL or candidates.json path (default: the live site)")
    p.add_argument("--model", default="auto", help="Ollama model, or 'auto' (qwen3.5:9b if it fits, else 4b)")
    p.add_argument("--host", default="http://localhost:11434")
    p.add_argument("--limit", type=int, help="judge at most this many pairs")
    p.add_argument("--out", default=None, help="judgements file (default: influence/judgements.jsonl)")
    p.add_argument("--push", action="store_true", help="commit and push the judgements when done")
    p.set_defaults(func=_cmd_influence)

    p = sub.add_parser("daily", help="ingest + build graph + export, for one or more days")
    p.add_argument("--date", type=date.fromisoformat, help="last UTC day (default: yesterday)")
    p.add_argument("--days", type=int, default=1, help="backfill this many days ending at --date")
    p.add_argument("--out", default="site/data")
    p.add_argument("--force", action="store_true", help="re-download days already ingested")
    p.set_defaults(func=_cmd_daily)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args.func(args)


app = main

if __name__ == "__main__":
    main()
