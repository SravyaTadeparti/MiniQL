"""Public entry point: ``Engine(data_dir).query("SELECT ...")``."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from .errors import PlanError
from .nodes import Explain
from .parser import parse
from .planner import build_plan


class Catalog:
    """Maps table names to CSV files.

    ``FROM sales`` reads ``<data_dir>/sales.csv``; ``FROM 'some/file.csv'``
    reads that path (relative to ``data_dir`` unless absolute).
    """

    def __init__(self, data_dir="."):
        self.data_dir = Path(data_dir)

    def tables(self):
        return sorted(p.stem for p in self.data_dir.glob("*.csv"))

    def resolve(self, table):
        p = Path(table)
        if p.suffix.lower() == ".csv" or len(p.parts) > 1:
            path = p if p.is_absolute() else self.data_dir / p
            if path.is_file():
                return path
            raise PlanError(f"no such file: {path}")

        path = self.data_dir / f"{table}.csv"
        if path.is_file():
            return path
        for candidate in self.data_dir.glob("*.csv"):
            if candidate.stem.lower() == table.lower():
                return candidate
        available = ", ".join(self.tables()) or "none"
        raise PlanError(f"no such table: {table!r} in {self.data_dir} (available: {available})")


@dataclass
class Result:
    columns: List[str]
    rows: List[tuple] = field(default_factory=list)

    def __iter__(self):
        return iter(self.rows)

    def __len__(self):
        return len(self.rows)

    def to_table(self, max_rows=None):
        return format_table(self.columns, self.rows, max_rows)


class Engine:
    def __init__(self, data_dir="."):
        self.catalog = Catalog(data_dir)

    def plan(self, sql):
        """Parse and plan ``sql``; returns the root operator (iterable of rows)."""
        stmt = parse(sql)
        if isinstance(stmt, Explain):
            stmt = stmt.statement
        return build_plan(stmt, self.catalog)

    def explain(self, sql):
        return "\n".join(self.plan(sql).explain())

    def execute(self, sql):
        """Return the root operator; iterate it to stream rows lazily."""
        return self.plan(sql)

    def query(self, sql):
        """Run ``sql`` and return all rows as a Result.

        ``EXPLAIN SELECT ...`` returns the plan, one line per row.
        """
        stmt = parse(sql)
        if isinstance(stmt, Explain):
            plan = build_plan(stmt.statement, self.catalog)
            return Result(["plan"], [(line,) for line in plan.explain()])
        plan = build_plan(stmt, self.catalog)
        return Result(list(plan.columns), list(plan))


def _format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, float):
        if v != v or abs(v) >= 1e15:  # NaN or huge
            return repr(v)
        text = f"{v:.6f}".rstrip("0")
        return text + "0" if text.endswith(".") else text
    return str(v)


def format_table(columns, rows, max_rows=None):
    shown = rows if max_rows is None else rows[:max_rows]
    cells = [[_format_value(v) for v in row] for row in shown]
    numeric = [
        all(isinstance(row[i], (int, float)) or row[i] is None for row in shown)
        for i in range(len(columns))
    ]
    widths = [len(c) for c in columns]
    for row in cells:
        for i, text in enumerate(row):
            widths[i] = max(widths[i], len(text))

    def line(values):
        parts = []
        for i, text in enumerate(values):
            parts.append(text.rjust(widths[i]) if numeric[i] else text.ljust(widths[i]))
        return " | ".join(parts).rstrip()

    out = [line(columns), "-+-".join("-" * w for w in widths)]
    out.extend(line(row) for row in cells)
    footer = f"({len(rows)} row{'s' if len(rows) != 1 else ''})"
    if max_rows is not None and len(rows) > max_rows:
        footer = f"(showing {max_rows} of {len(rows)} rows)"
    out.append(footer)
    return "\n".join(out)
