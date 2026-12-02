"""Command-line entry point.

    infohub init-db
    infohub ingest-gdelt [--date YYYY-MM-DD] [--file PATH ...]
    infohub stats [--date YYYY-MM-DD] [--top N]
"""

from __future__ import annotations

import argparse
import logging
from datetime import date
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

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args.func(args)


app = main

if __name__ == "__main__":
    main()
