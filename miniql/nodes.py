"""Syntax tree produced by the parser.

Expression nodes are frozen dataclasses, so two structurally identical
expressions compare equal and hash the same. The planner relies on that:
``SUM(quantity)`` in the SELECT list and ``SUM(quantity)`` in HAVING map to
the same aggregate slot.
"""

import re
from dataclasses import dataclass, fields, replace
from typing import Optional, Tuple

from .tokenizer import KEYWORDS

AGGREGATE_FUNCTIONS = frozenset({"COUNT", "SUM", "AVG", "MIN", "MAX"})
COMPARISON_OPS = frozenset({"=", "!=", "<", "<=", ">", ">="})
ARITHMETIC_OPS = frozenset({"+", "-", "*", "/", "%", "||"})
LOGICAL_OPS = frozenset({"AND", "OR"})


# ---------------------------------------------------------------- expressions


@dataclass(frozen=True)
class Expr:
    """Base class for expression nodes."""


@dataclass(frozen=True)
class Literal(Expr):
    value: object  # int, float, str or None (NULL)


@dataclass(frozen=True)
class Column(Expr):
    name: str


@dataclass(frozen=True)
class Star(Expr):
    """``*`` in a select list."""


@dataclass(frozen=True)
class UnaryOp(Expr):
    op: str  # "NOT" or "-"
    operand: Expr


@dataclass(frozen=True)
class BinaryOp(Expr):
    op: str  # comparison, arithmetic, AND, OR
    left: Expr
    right: Expr


@dataclass(frozen=True)
class IsNull(Expr):
    operand: Expr
    negated: bool = False


@dataclass(frozen=True)
class InList(Expr):
    operand: Expr
    items: Tuple[Expr, ...]
    negated: bool = False


@dataclass(frozen=True)
class Between(Expr):
    operand: Expr
    low: Expr
    high: Expr
    negated: bool = False


@dataclass(frozen=True)
class Like(Expr):
    operand: Expr
    pattern: Expr
    negated: bool = False


@dataclass(frozen=True)
class FuncCall(Expr):
    """An aggregate call: COUNT(*), SUM(x), COUNT(DISTINCT x), ..."""

    name: str
    args: Tuple[Expr, ...] = ()
    star: bool = False
    distinct: bool = False


# ----------------------------------------------------------------- statements


@dataclass(frozen=True)
class SelectItem:
    expr: Expr
    alias: Optional[str] = None


@dataclass(frozen=True)
class OrderItem:
    expr: Expr
    descending: bool = False


@dataclass(frozen=True)
class Select:
    items: Tuple[SelectItem, ...]
    table: str
    distinct: bool = False
    where: Optional[Expr] = None
    group_by: Tuple[Expr, ...] = ()
    having: Optional[Expr] = None
    order_by: Tuple[OrderItem, ...] = ()
    limit: Optional[int] = None
    offset: Optional[int] = None


@dataclass(frozen=True)
class Explain:
    statement: Select


# -------------------------------------------------------------- tree helpers


def iter_children(node):
    """Yield the direct child expressions of ``node``."""
    for f in fields(node):
        value = getattr(node, f.name)
        if isinstance(value, Expr):
            yield value
        elif isinstance(value, tuple):
            for item in value:
                if isinstance(item, Expr):
                    yield item


def walk(node):
    """Yield ``node`` and every expression below it, depth first."""
    yield node
    for child in iter_children(node):
        yield from walk(child)


def transform(node, fn):
    """Rebuild a tree top-down.

    ``fn(node)`` may return a replacement node (which is used as-is, without
    descending into it) or ``None`` to keep the node and recurse into its
    children.
    """
    replacement = fn(node)
    if replacement is not None:
        return replacement
    changes = {}
    for f in fields(node):
        value = getattr(node, f.name)
        if isinstance(value, Expr):
            new = transform(value, fn)
            if new is not value:
                changes[f.name] = new
        elif isinstance(value, tuple) and any(isinstance(v, Expr) for v in value):
            new = tuple(transform(v, fn) if isinstance(v, Expr) else v for v in value)
            if any(a is not b for a, b in zip(new, value)):
                changes[f.name] = new
    return replace(node, **changes) if changes else node


def contains_aggregate(node):
    return any(isinstance(n, FuncCall) for n in walk(node))


# ------------------------------------------------------------- SQL rendering

_PLAIN_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")

_PRECEDENCE = {"OR": 1, "AND": 2, "||": 5, "+": 5, "-": 5, "*": 6, "/": 6, "%": 6}
_PRECEDENCE.update({op: 4 for op in COMPARISON_OPS})


def _precedence(node):
    if isinstance(node, BinaryOp):
        return _PRECEDENCE[node.op]
    if isinstance(node, (IsNull, InList, Between, Like)):
        return 4
    if isinstance(node, UnaryOp):
        return 3 if node.op == "NOT" else 7
    return 8


def quote_identifier(name):
    if _PLAIN_IDENT.match(name) and name.upper() not in KEYWORDS:
        return name
    return '"' + name.replace('"', '""') + '"'


def to_sql(node):
    """Render an expression back to SQL text (used for column headers and EXPLAIN)."""
    if isinstance(node, Literal):
        v = node.value
        if v is None:
            return "NULL"
        if isinstance(v, str):
            return "'" + v.replace("'", "''") + "'"
        return repr(v)
    if isinstance(node, Column):
        return quote_identifier(node.name)
    if isinstance(node, Star):
        return "*"
    if isinstance(node, FuncCall):
        inner = "*" if node.star else ", ".join(to_sql(a) for a in node.args)
        return f"{node.name}({'DISTINCT ' if node.distinct else ''}{inner})"

    prec = _precedence(node)

    def sub(child, strict=False):
        text = to_sql(child)
        cp = _precedence(child)
        return f"({text})" if cp < prec or (strict and cp == prec) else text

    if isinstance(node, BinaryOp):
        return f"{sub(node.left)} {node.op} {sub(node.right, strict=True)}"
    if isinstance(node, UnaryOp):
        return f"NOT {sub(node.operand)}" if node.op == "NOT" else f"-{sub(node.operand)}"
    not_ = "NOT " if node.negated else ""
    if isinstance(node, IsNull):
        return f"{sub(node.operand)} IS {not_}NULL"
    if isinstance(node, InList):
        items = ", ".join(to_sql(i) for i in node.items)
        return f"{sub(node.operand)} {not_}IN ({items})"
    if isinstance(node, Between):
        return f"{sub(node.operand)} {not_}BETWEEN {sub(node.low)} AND {sub(node.high)}"
    if isinstance(node, Like):
        return f"{sub(node.operand)} {not_}LIKE {sub(node.pattern)}"
    raise TypeError(f"cannot render {node!r}")
