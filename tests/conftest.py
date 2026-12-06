"""Shared fixtures: generate test CSVs and load the same data into SQLite."""

import csv
import math
import random
import sqlite3

import pytest

from miniql import Engine

REGIONS = ["North", "South", "East", "West", "Central"]
PRODUCTS = {
    "Hardware": ["Widget", "Gadget", "Gizmo", "Sprocket"],
    "Software": ["Editor", "Compiler", "Debugger", "Profiler"],
    "Services": ["Support", "Training", "Consulting", "Audit"],
}
CUSTOMERS = ["Acme", "Globex", "Initech", "Umbrella", "Hooli", "Vandelay", "Wayne", "Stark", "Tyrell", "Cyberdyne"]
DEPTS = ["Engineering", "Sales", "Marketing", "Finance", "Support"]
FIRST = ["Ava", "Ben", "Cara", "Dev", "Eli", "Fay", "Gus", "Hana", "Ivan", "Jo", "Kai", "Lena", "Max", "Nia", "Omar"]


def write_sales(path, n=1500, seed=7):
    rng = random.Random(seed)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "region", "product", "category", "quantity", "price", "discount", "customer"])
        for i in range(1, n + 1):
            category = rng.choice(list(PRODUCTS))
            w.writerow([
                i,
                rng.choice(REGIONS),
                rng.choice(PRODUCTS[category]),
                category,
                rng.randint(1, 50),
                f"{rng.uniform(1, 100):.2f}",
                "" if rng.random() < 0.15 else f"{rng.choice([0.05, 0.1, 0.15, 0.2]):.2f}",
                "" if rng.random() < 0.1 else rng.choice(CUSTOMERS),
            ])


def write_employees(path, n=80, seed=11):
    rng = random.Random(seed)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "name", "dept", "salary", "age", "manager_id", "rating"])
        for i in range(1, n + 1):
            w.writerow([
                i,
                f"{rng.choice(FIRST)} {chr(65 + i % 26)}.",
                rng.choice(DEPTS),
                rng.randrange(40_000, 160_000, 500),
                rng.randint(21, 65),
                "" if i <= 5 else rng.randint(1, 5),
                "" if rng.random() < 0.2 else f"{rng.uniform(1, 5):.1f}",
            ])


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    write_sales(d / "sales.csv")
    write_employees(d / "employees.csv")
    return d


@pytest.fixture(scope="session")
def engine(data_dir):
    return Engine(data_dir)


def _convert(text):
    """Independent field conversion for the SQLite copy of the data."""
    if text == "":
        return None
    for cast in (int, float):
        try:
            return cast(text)
        except ValueError:
            pass
    return text


@pytest.fixture(scope="session")
def sqlite_db(data_dir):
    conn = sqlite3.connect(":memory:")
    for path in sorted(data_dir.glob("*.csv")):
        with open(path, newline="") as f:
            reader = csv.reader(f)
            header = next(reader)
            cols = ", ".join(f'"{c}"' for c in header)
            conn.execute(f'CREATE TABLE "{path.stem}" ({cols})')  # no declared types
            marks = ", ".join("?" for _ in header)
            conn.executemany(
                f'INSERT INTO "{path.stem}" VALUES ({marks})',
                ([_convert(v) for v in row] for row in reader),
            )
    yield conn
    conn.close()


# ------------------------------------------------------------ comparison


def _norm(v):
    if isinstance(v, bool):
        return int(v)
    return v


def _sort_key(row):
    key = []
    for v in row:
        if v is None:
            key.append((0, 0))
        elif isinstance(v, str):
            key.append((2, v))
        else:
            key.append((1, round(v, 6)))
    return key


def _same_value(a, b):
    if isinstance(a, float) or isinstance(b, float):
        if a is None or b is None or isinstance(a, str) or isinstance(b, str):
            return False
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    return a == b and type(a) is type(b)


def assert_matches_sqlite(engine, sqlite_db, sql, ordered):
    ours = engine.query(sql)
    cursor = sqlite_db.execute(sql)
    theirs = cursor.fetchall()

    assert len(ours.columns) == len(cursor.description), "column count differs"
    mine = [tuple(_norm(v) for v in row) for row in ours.rows]
    expected = [tuple(_norm(v) for v in row) for row in theirs]
    assert len(mine) == len(expected), f"row count: miniql={len(mine)} sqlite={len(expected)}"
    if not ordered:
        mine.sort(key=_sort_key)
        expected.sort(key=_sort_key)
    for i, (a, b) in enumerate(zip(mine, expected)):
        assert len(a) == len(b) and all(_same_value(x, y) for x, y in zip(a, b)), (
            f"row {i} differs:\n  miniql: {a!r}\n  sqlite: {b!r}"
        )
