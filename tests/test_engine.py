"""Planner errors, operator behaviour, CSV handling and EXPLAIN."""

import pytest

from miniql import Engine, PlanError
from miniql.operators import Filter, Limit, Operator


# ---------------------------------------------------------------- plan errors


@pytest.mark.parametrize(
    "sql,message",
    [
        ("SELECT nope FROM sales", "unknown column 'nope'"),
        ("SELECT id FROM missing_table", "no such table: 'missing_table'"),
        ("SELECT region, product, COUNT(*) FROM sales GROUP BY region", "'product' must appear in the GROUP BY"),
        ("SELECT id, COUNT(*) FROM sales", "'id' must appear in the GROUP BY"),
        ("SELECT id FROM sales WHERE COUNT(*) > 1", "not allowed in WHERE"),
        ("SELECT SUM(COUNT(*)) FROM sales", "nested aggregate"),
        ("SELECT region FROM sales GROUP BY COUNT(*)", "not allowed in GROUP BY"),
        ("SELECT id FROM sales ORDER BY 3", "ORDER BY term 3 out of range"),
        ("SELECT COUNT(*) FROM sales GROUP BY 0", "GROUP BY term 0 out of range"),
    ],
)
def test_plan_errors(engine, sql, message):
    with pytest.raises(PlanError, match=message):
        engine.query(sql)


# ------------------------------------------------------------ name handling


def test_column_and_table_names_are_case_insensitive(engine):
    result = engine.query("SELECT REGION, Count(*) AS N FROM SALES GROUP BY Region ORDER BY region")
    assert result.columns == ["REGION", "N"]
    assert len(result) == 5


def test_output_column_names(engine):
    result = engine.query("SELECT id, price * 2, SUM(quantity) total FROM sales GROUP BY id, price * 2 LIMIT 1")
    assert result.columns == ["id", "price * 2", "total"]


def test_select_star_expands_header_order(engine):
    assert engine.query("SELECT * FROM employees LIMIT 1").columns == [
        "id", "name", "dept", "salary", "age", "manager_id", "rating"
    ]


def test_order_by_alias_beats_column_name(engine):
    # "price" here is the alias (negated price), not the column.
    rows = engine.query("SELECT id, -price AS price FROM sales ORDER BY price LIMIT 3").rows
    assert rows == sorted(rows, key=lambda r: r[1])


def test_quoted_csv_path_as_table(engine, data_dir):
    path = (data_dir / "employees.csv").as_posix()
    assert engine.query(f"SELECT COUNT(*) FROM '{path}'").rows == [(80,)]


# ------------------------------------------------------------ CSV handling


def test_type_inference_and_nulls(tmp_path):
    (tmp_path / "t.csv").write_text(
        "a,b,c,d\n"
        "1,1.5,x,\n"
        "2,,y,7\n"
        ",3,,8\n"
        "\n"            # blank line is skipped
        "4,2.0,z\n",    # short row: missing field is NULL
        encoding="utf-8",
    )
    rows = Engine(tmp_path).query("SELECT a, b, c, d FROM t").rows
    assert rows == [(1, 1.5, "x", None), (2, None, "y", 7), (None, 3.0, None, 8), (4, 2.0, "z", None)]


def test_utf8_bom_header(tmp_path):
    (tmp_path / "bom.csv").write_bytes("﻿name,n\nx,1\n".encode("utf-8"))
    assert Engine(tmp_path).query("SELECT name FROM bom").rows == [("x",)]


def test_empty_input_aggregates(tmp_path):
    (tmp_path / "empty.csv").write_text("g,v\n", encoding="utf-8")
    engine = Engine(tmp_path)
    assert engine.query("SELECT COUNT(*), SUM(v), MAX(v) FROM empty").rows == [(0, None, None)]
    assert engine.query("SELECT g, COUNT(*) FROM empty GROUP BY g").rows == []


# ----------------------------------------------------------------- streaming


class CountingSource(Operator):
    """Yields 0, 1, 2, ... and records how many rows were pulled."""

    columns = ["n"]

    def __init__(self, total):
        super().__init__()
        self.total = total
        self.pulled = 0

    def __iter__(self):
        for i in range(self.total):
            self.pulled += 1
            yield (i,)


def test_limit_stops_pulling_from_child():
    source = CountingSource(1_000_000)
    even = Filter(source, lambda row: row[0] % 2 == 0, "n % 2 = 0")
    rows = list(Limit(even, 3))
    assert rows == [(0,), (2,), (4,)]
    assert source.pulled == 5  # not a million


def test_operators_are_lazy_until_iterated(engine):
    plan = engine.execute("SELECT id FROM sales WHERE price > 50")
    it = iter(plan)
    first = next(it)
    assert isinstance(first[0], int)


# -------------------------------------------------------------------- EXPLAIN


def test_explain_shows_operator_chain_and_pruned_scan(engine):
    plan = engine.query(
        "EXPLAIN SELECT region, SUM(quantity) AS q FROM sales WHERE price > 10 "
        "GROUP BY region ORDER BY q DESC LIMIT 3"
    )
    lines = [row[0].strip().removeprefix("-> ") for row in plan.rows]
    assert [line.split()[0] for line in lines] == ["Limit", "Project", "Sort", "HashAggregate", "Filter", "Scan"]
    assert lines[-1] == "Scan sales.csv columns=[region, quantity, price]"
    assert "top=3" in lines[2]
