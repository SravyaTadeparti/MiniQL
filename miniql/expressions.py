"""Compile expression trees into plain Python closures.

Instead of walking the syntax tree for every row, each expression is turned
once, at plan time, into a nested closure ``f(row) -> value``. Rows are
tuples, and a ``Scope`` says which tuple position holds which expression
(a column before aggregation; a group key or aggregate result after it).
"""

import functools
import operator
import re

from .errors import PlanError
from .nodes import (
    COMPARISON_OPS,
    Between,
    BinaryOp,
    Column,
    FuncCall,
    InList,
    IsNull,
    Like,
    Literal,
    Star,
    UnaryOp,
    to_sql,
)
from .values import compare, divide, modulo, to_number, to_text, truth, type_rank

_COMPARE = {
    "=": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}

_ARITH = {
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
    "/": divide,
    "%": modulo,
}


class Scope:
    """Maps expressions to positions in the rows flowing through the plan.

    ``grouped`` is True after a GROUP BY, which changes the error raised for
    a bare column that is neither grouped nor aggregated.
    """

    def __init__(self, slots, grouped=False):
        self.slots = dict(slots)
        self.grouped = grouped

    def lookup(self, node):
        return self.slots.get(node)


def compile_expr(node, scope, clause="expression"):
    """Return a function ``row -> value`` that evaluates ``node``."""
    slot = scope.lookup(node)
    if slot is not None:
        return operator.itemgetter(slot)

    if isinstance(node, Literal):
        value = node.value
        return lambda row: value

    if isinstance(node, Column):
        if scope.grouped:
            raise PlanError(
                f"column {node.name!r} must appear in the GROUP BY clause "
                f"or be used in an aggregate function"
            )
        raise PlanError(f"unknown column {node.name!r}")

    if isinstance(node, FuncCall):
        if scope.grouped:
            raise PlanError(f"nested aggregate functions are not allowed: {to_sql(node)}")
        raise PlanError(f"aggregate function {to_sql(node)} is not allowed in {clause}")

    if isinstance(node, Star):
        raise PlanError("'*' is not allowed here")

    def sub(child):
        return compile_expr(child, scope, clause)

    if isinstance(node, UnaryOp):
        f = sub(node.operand)
        if node.op == "NOT":
            def not_(row):
                v = truth(f(row))
                return None if v is None else not v
            return not_

        def negate(row):
            v = f(row)
            if v is None:
                return None
            return -to_number(v)
        return negate

    if isinstance(node, BinaryOp):
        if node.op == "AND":
            return _compile_and(sub(node.left), sub(node.right))
        if node.op == "OR":
            return _compile_or(sub(node.left), sub(node.right))
        if node.op in COMPARISON_OPS:
            return _compile_comparison(node, scope, sub)
        if node.op == "||":
            return _compile_concat(sub(node.left), sub(node.right))
        return _compile_arithmetic(_ARITH[node.op], sub(node.left), sub(node.right))

    if isinstance(node, IsNull):
        f = sub(node.operand)
        if node.negated:
            return lambda row: f(row) is not None
        return lambda row: f(row) is None

    if isinstance(node, InList):
        return _compile_in(node, scope, sub)

    if isinstance(node, Between):
        rewritten = BinaryOp(
            "AND",
            BinaryOp(">=", node.operand, node.low),
            BinaryOp("<=", node.operand, node.high),
        )
        if node.negated:
            rewritten = UnaryOp("NOT", rewritten)
        return compile_expr(rewritten, scope, clause)

    if isinstance(node, Like):
        return _compile_like(node, scope, sub)

    raise PlanError(f"cannot evaluate {node!r}")


_BOOLEAN_NODES = (IsNull, InList, Between, Like)


def compile_predicate(node, scope, clause):
    """Compile a WHERE/HAVING condition; the result is truthy only for SQL TRUE."""
    f = compile_expr(node, scope, clause)
    is_boolean = isinstance(node, _BOOLEAN_NODES) or (
        isinstance(node, BinaryOp) and (node.op in COMPARISON_OPS or node.op in ("AND", "OR"))
    ) or (isinstance(node, UnaryOp) and node.op == "NOT")
    if is_boolean:
        return f  # already returns True / False / None
    return lambda row: truth(f(row))


# ----------------------------------------------------------- logical ops
# Three-valued logic: FALSE AND NULL = FALSE, TRUE OR NULL = TRUE,
# anything else involving NULL is NULL.


def _compile_and(lf, rf):
    def and_(row):
        a = truth(lf(row))
        if a is False:
            return False
        b = truth(rf(row))
        if b is False:
            return False
        if a is None or b is None:
            return None
        return True
    return and_


def _compile_or(lf, rf):
    def or_(row):
        a = truth(lf(row))
        if a is True:
            return True
        b = truth(rf(row))
        if b is True:
            return True
        if a is None or b is None:
            return None
        return False
    return or_


# ------------------------------------------------------------ comparisons


def _compile_comparison(node, scope, sub):
    pyop = _COMPARE[node.op]
    lf = sub(node.left)
    right = node.right

    if isinstance(right, Literal) and scope.lookup(right) is None:
        const = right.value
        if const is None:
            return lambda row: None
        # Specialised path for the very common "column <op> constant".
        def compare_const(row):
            a = lf(row)
            if a is None:
                return None
            try:
                return pyop(a, const)
            except TypeError:
                return pyop(type_rank(a), type_rank(const))
        return compare_const

    rf = sub(right)

    def compare_(row):
        a = lf(row)
        if a is None:
            return None
        b = rf(row)
        if b is None:
            return None
        try:
            return pyop(a, b)
        except TypeError:
            return pyop(type_rank(a), type_rank(b))
    return compare_


def _compile_in(node, scope, sub):
    lf = sub(node.operand)
    negated = node.negated
    items = node.items

    if all(isinstance(i, Literal) and i.value is not None for i in items):
        values = frozenset(i.value for i in items)

        def in_set(row):
            v = lf(row)
            if v is None:
                return None
            return (v in values) != negated
        return in_set

    fs = [sub(i) for i in items]

    def in_list(row):
        v = lf(row)
        if v is None:
            return None
        saw_null = False
        for f in fs:
            w = f(row)
            if w is None:
                saw_null = True
            elif compare(operator.eq, v, w):
                return not negated
        return None if saw_null else negated
    return in_list


@functools.lru_cache(maxsize=256)
def _like_regex(pattern):
    parts = []
    for ch in pattern:
        if ch == "%":
            parts.append(".*")
        elif ch == "_":
            parts.append(".")
        else:
            parts.append(re.escape(ch))
    # SQLite's LIKE is case-insensitive for ASCII letters only.
    return re.compile("".join(parts), re.IGNORECASE | re.ASCII | re.DOTALL)


def _compile_like(node, scope, sub):
    lf = sub(node.operand)
    negated = node.negated

    if isinstance(node.pattern, Literal) and node.pattern.value is not None:
        regex = _like_regex(to_text(node.pattern.value))

        def like_const(row):
            v = lf(row)
            if v is None:
                return None
            return (regex.fullmatch(to_text(v)) is not None) != negated
        return like_const

    pf = sub(node.pattern)

    def like(row):
        v = lf(row)
        p = pf(row)
        if v is None or p is None:
            return None
        return (_like_regex(to_text(p)).fullmatch(to_text(v)) is not None) != negated
    return like


# ------------------------------------------------------------- arithmetic


def _compile_arithmetic(fn, lf, rf):
    def arith(row):
        a = lf(row)
        if a is None:
            return None
        b = rf(row)
        if b is None:
            return None
        if a.__class__ is str or b.__class__ is str:
            a, b = to_number(a), to_number(b)
        return fn(a, b)
    return arith


def _compile_concat(lf, rf):
    def concat(row):
        a = lf(row)
        if a is None:
            return None
        b = rf(row)
        if b is None:
            return None
        return to_text(a) + to_text(b)
    return concat
