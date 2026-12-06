"""Benchmark: GROUP BY over a ~1,000,000-row CSV.

    python bench/benchmark.py              # 1M rows, 5 timed runs, best one reported
    python bench/benchmark.py --rows 200000 --runs 3

The CSV is generated once (deterministic seed) into bench/data/ and reused.
After timing, the same query runs in SQLite (on the same data) and the
results are compared.
"""

import argparse
import csv
import math
import random
import sqlite3
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from miniql import Engine  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent / "data"

REGIONS = ["North", "South", "East", "West", "Central", "Northeast", "Northwest", "Southeast", "Southwest", "Overseas"]
CATEGORIES = [f"cat_{i:02d}" for i in range(40)]

QUERY = """
SELECT region,
       COUNT(*)       AS orders,
       SUM(quantity)  AS units,
       AVG(price)     AS avg_price,
       MIN(price)     AS min_price,
       MAX(price)     AS max_price
FROM {table}
GROUP BY region
ORDER BY region
"""


def generate(path, rows, seed=42):
    rng = random.Random(seed)
    start = time.perf_counter()
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["order_id", "region", "category", "customer_id", "quantity", "price", "shipped"])
        for i in range(1, rows + 1):
            w.writerow([
                i,
                rng.choice(REGIONS),
                rng.choice(CATEGORIES),
                rng.randint(1, 50_000),
                rng.randint(1, 100),
                f"{rng.uniform(0.5, 500):.2f}",
                rng.choice(("yes", "no")),
            ])
    print(f"generated {path.name}: {rows:,} rows, {path.stat().st_size / 1e6:.1f} MB "
          f"in {time.perf_counter() - start:.1f} s")


def sqlite_result(path, sql):
    conn = sqlite3.connect(":memory:")
    with open(path, newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        conn.execute(f"CREATE TABLE t ({', '.join(header)})")
        types = [int, str, str, int, int, float, str]
        conn.executemany(
            f"INSERT INTO t VALUES ({', '.join('?' * len(header))})",
            ([cast(v) for cast, v in zip(types, row)] for row in reader),
        )
    start = time.perf_counter()
    rows = conn.execute(sql).fetchall()
    elapsed = time.perf_counter() - start
    conn.close()
    return rows, elapsed


def same(a, b):
    if len(a) != len(b):
        return False
    for ra, rb in zip(a, b):
        for x, y in zip(ra, rb):
            if isinstance(x, float) or isinstance(y, float):
                if not math.isclose(x, y, rel_tol=1e-9):
                    return False
            elif x != y:
                return False
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=1_000_000)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--cooldown", type=float, default=10.0,
                    help="seconds to pause between runs (laptops throttle under sustained load)")
    ap.add_argument("--no-verify", action="store_true", help="skip the SQLite cross-check")
    args = ap.parse_args()

    DATA_DIR.mkdir(exist_ok=True)
    table = f"orders_{args.rows}"
    path = DATA_DIR / f"{table}.csv"
    if not path.exists():
        generate(path, args.rows)

    engine = Engine(DATA_DIR)
    sql = QUERY.format(table=table)
    print("\nplan:")
    print(engine.explain(sql))

    times = []
    result = None
    for i in range(args.runs):
        if i:
            time.sleep(args.cooldown)
        start = time.perf_counter()
        result = engine.query(sql)
        times.append(time.perf_counter() - start)
        print(f"run {i + 1}: {times[-1]:.2f} s")

    print()
    print(result.to_table())
    rows_per_sec = args.rows / min(times)
    print(f"\nMiniQL GROUP BY over {args.rows:,} rows: best {min(times):.2f} s, "
          f"median {statistics.median(times):.2f} s, worst {max(times):.2f} s  "
          f"({rows_per_sec / 1e6:.2f}M rows/s at best)")
    print(f"Python {sys.version.split()[0]} on {sys.platform}")

    if not args.no_verify:
        print("\nloading the same CSV into SQLite to cross-check...")
        expected, sqlite_time = sqlite_result(path, QUERY.format(table="t"))
        ok = same(result.rows, expected)
        print(f"SQLite query time (table already in memory): {sqlite_time:.2f} s")
        print(f"results match SQLite: {ok}")
        if not ok:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
