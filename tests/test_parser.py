import pytest

from miniql import SQLSyntaxError, parse
from miniql.nodes import (
    Between,
    BinaryOp,
    Column,
    Explain,
    FuncCall,
    InList,
    IsNull,
    Like,
    Literal,
    OrderItem,
    SelectItem,
    Star,
    UnaryOp,
    to_sql,
)


def where(sql):
    return parse(f"SELECT * FROM t WHERE {sql}").where


def test_full_select():
    stmt = parse(
        "SELECT DISTINCT region, SUM(qty) AS total FROM sales "
        "WHERE price > 10 GROUP BY region HAVING SUM(qty) > 5 "
        "ORDER BY total DESC, region LIMIT 10 OFFSET 5;"
    )
    assert stmt.distinct
    assert stmt.items == (
        SelectItem(Column("region")),
        SelectItem(FuncCall("SUM", (Column("qty"),)), "total"),
    )
    assert stmt.table == "sales"
    assert stmt.where == BinaryOp(">", Column("price"), Literal(10))
    assert stmt.group_by == (Column("region"),)
    assert stmt.having == BinaryOp(">", FuncCall("SUM", (Column("qty"),)), Literal(5))
    assert stmt.order_by == (OrderItem(Column("total"), True), OrderItem(Column("region"), False))
    assert (stmt.limit, stmt.offset) == (10, 5)


def test_star_and_bare_alias():
    stmt = parse("SELECT *, price p FROM t")
    assert stmt.items == (SelectItem(Star()), SelectItem(Column("price"), "p"))


def test_and_binds_tighter_than_or():
    assert where("a = 1 OR b = 2 AND c = 3") == BinaryOp(
        "OR",
        BinaryOp("=", Column("a"), Literal(1)),
        BinaryOp("AND", BinaryOp("=", Column("b"), Literal(2)), BinaryOp("=", Column("c"), Literal(3))),
    )


def test_not_binds_looser_than_comparison():
    assert where("NOT a > 1") == UnaryOp("NOT", BinaryOp(">", Column("a"), Literal(1)))


def test_arithmetic_precedence_and_left_associativity():
    assert to_sql(where("a - b - c * d > 0")) == "a - b - c * d > 0"
    assert where("a - b - c > 0").left == BinaryOp("-", BinaryOp("-", Column("a"), Column("b")), Column("c"))
    assert to_sql(where("(a + b) * c > 0")) == "(a + b) * c > 0"


def test_negative_literals_are_folded():
    assert where("x > -5") == BinaryOp(">", Column("x"), Literal(-5))
    assert where("-x > 0").left == UnaryOp("-", Column("x"))


def test_predicates():
    assert where("x IS NOT NULL") == IsNull(Column("x"), negated=True)
    assert where("x NOT IN (1, 'a')") == InList(Column("x"), (Literal(1), Literal("a")), negated=True)
    assert where("x BETWEEN 1 AND 2 AND y = 1").left == Between(Column("x"), Literal(1), Literal(2))
    assert where("x NOT LIKE 'a%'") == Like(Column("x"), Literal("a%"), negated=True)


def test_operator_spellings_are_normalised():
    assert where("a <> 1").op == "!="
    assert where("a == 1").op == "="


def test_aggregates():
    stmt = parse("SELECT COUNT(*), count(DISTINCT x), avg(y) FROM t")
    assert [i.expr for i in stmt.items] == [
        FuncCall("COUNT", star=True),
        FuncCall("COUNT", (Column("x"),), distinct=True),
        FuncCall("AVG", (Column("y"),)),
    ]


def test_explain():
    assert isinstance(parse("EXPLAIN SELECT a FROM t"), Explain)


def test_table_can_be_a_quoted_path():
    assert parse("SELECT a FROM 'data/x.csv'").table == "data/x.csv"


@pytest.mark.parametrize(
    "sql,message",
    [
        ("SELECT a", "expected FROM, found end of input"),
        ("SELECT FROM t", "expected an expression, found keyword FROM"),
        ("SELECT a FROM t WHERE", "expected an expression"),
        ("SELECT a FROM t GROUP region", "expected BY"),
        ("SELECT a FROM t LIMIT -1", "LIMIT expects a non-negative integer"),
        ("SELECT a FROM t LIMIT 2.5", "LIMIT expects a non-negative integer"),
        ("SELECT a FROM t extra junk", "unexpected input after end of statement"),
        ("SELECT UPPER(a) FROM t", "unknown function 'UPPER'"),
        ("SELECT SUM(*) FROM t", "SUM(*) is not supported"),
        ("SELECT (a FROM t", "expected ')'"),
        ("SELECT a FROM t WHERE a IS 5", "expected NULL"),
    ],
)
def test_syntax_errors(sql, message):
    with pytest.raises(SQLSyntaxError, match=message.replace("(", r"\(").replace(")", r"\)").replace("*", r"\*")):
        parse(sql)


def test_error_message_points_at_token():
    with pytest.raises(SQLSyntaxError) as info:
        parse("SELECT a FROM t WHERE a >")
    assert info.value.pos == 25
    assert str(info.value).endswith("^")
