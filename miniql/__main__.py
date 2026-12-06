"""Command line interface.

    python -m miniql -d examples "SELECT region, COUNT(*) FROM sales GROUP BY region"
    python -m miniql -d examples --explain "SELECT ..."
    python -m miniql -d examples            # interactive prompt
"""

import argparse
import sys
import time

from .engine import Engine
from .errors import MiniQLError


def run(engine, sql, explain=False, timing=False, max_rows=None):
    try:
        if explain:
            print(engine.explain(sql))
            return True
        start = time.perf_counter()
        result = engine.query(sql)
        elapsed = time.perf_counter() - start
    except MiniQLError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return False
    print(result.to_table(max_rows))
    if timing:
        print(f"Time: {elapsed:.3f} s")
    return True


def repl(engine, timing, max_rows):
    print("MiniQL - end statements with ';'. Commands: .tables  .timing  .quit")
    buffer = []
    while True:
        try:
            line = input("miniql> " if not buffer else "   ...> ")
        except (EOFError, KeyboardInterrupt):
            print()
            return
        stripped = line.strip()
        if not buffer and stripped.startswith("."):
            if stripped in (".quit", ".exit"):
                return
            if stripped == ".tables":
                print("\n".join(engine.catalog.tables()) or "(no .csv files)")
            elif stripped == ".timing":
                timing = not timing
                print(f"timing {'on' if timing else 'off'}")
            else:
                print(f"unknown command {stripped}")
            continue
        buffer.append(line)
        if stripped.endswith(";"):
            run(engine, "\n".join(buffer), timing=timing, max_rows=max_rows)
            buffer = []


def main(argv=None):
    parser = argparse.ArgumentParser(prog="miniql", description="Run SQL SELECT queries over CSV files.")
    parser.add_argument("query", nargs="?", help="SQL to run (omit for an interactive prompt)")
    parser.add_argument("-d", "--data-dir", default=".", help="directory holding <table>.csv files")
    parser.add_argument("--explain", action="store_true", help="print the query plan instead of running it")
    parser.add_argument("--time", action="store_true", help="print how long the query took")
    parser.add_argument("--max-rows", type=int, default=50, help="rows to print (default 50)")
    args = parser.parse_args(argv)

    engine = Engine(args.data_dir)
    if args.query is None:
        repl(engine, args.time, args.max_rows)
        return 0
    ok = run(engine, args.query, explain=args.explain, timing=args.time, max_rows=args.max_rows)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
