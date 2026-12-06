"""Planner: turns a parsed SELECT into a tree of physical operators.

The plan is always built in the same shape (optional steps in brackets)::

    [Limit] <- [Distinct] <- Project <- [Sort] <- [Filter HAVING]
        <- [HashAggregate] <- [Filter WHERE] <- Scan

Along the way the planner

* expands ``*`` and resolves column names against the CSV header,
* resolves ORDER BY / GROUP BY aliases and ordinals (``ORDER BY 2``),
* works out which columns are referenced so Scan can skip the rest,
* collects aggregate calls and maps them to slots in the aggregate output,
* compiles every expression into a closure (see expressions.py).
"""

from .aggregates import accumulator_factory
from .errors import PlanError
from .expressions import Scope, compile_expr, compile_predicate
from .nodes import (
    Column,
    FuncCall,
    Literal,
    Star,
    contains_aggregate,
    iter_children,
    to_sql,
    transform,
    walk,
)
from .operators import Distinct, Filter, HashAggregate, Limit, Project, Scan, Sort, read_header


class ColumnResolver:
    """Case-insensitive lookup of column names in a CSV header."""

    def __init__(self, header, table):
        self.header = header
        self.table = table
        self.exact = {}
        self.folded = {}
        for name in header:
            self.exact.setdefault(name, name)
            self.folded.setdefault(name.lower(), name)

    def has(self, name):
        return name in self.exact or name.lower() in self.folded

    def resolve(self, name):
        if name in self.exact:
            return self.exact[name]
        if name.lower() in self.folded:
            return self.folded[name.lower()]
        raise PlanError(
            f"unknown column {name!r} in table {self.table!r} "
            f"(columns: {', '.join(self.header)})"
        )

    def canonicalize(self, expr):
        """Replace every column reference with its exact header spelling."""
        if expr is None:
            return None

        def fix(node):
            if isinstance(node, Column):
                return Column(self.resolve(node.name))
            if isinstance(node, Star):
                raise PlanError("'*' is only allowed as a select item or in COUNT(*)")
            return None

        return transform(expr, fix)


def _collect_aggregates(expr, found):
    """Append aggregate calls in ``expr`` to ``found`` (dict used as ordered set)."""
    if expr is None:
        return
    if isinstance(expr, FuncCall):
        for arg in expr.args:
            if contains_aggregate(arg):
                raise PlanError(f"nested aggregate functions are not allowed: {to_sql(expr)}")
        found.setdefault(expr, None)
        return
    for child in iter_children(expr):
        _collect_aggregates(child, found)


def _referenced_columns(exprs):
    names = set()
    for expr in exprs:
        if expr is not None:
            names.update(n.name for n in walk(expr) if isinstance(n, Column))
    return names


def build_plan(stmt, catalog):
    path = catalog.resolve(stmt.table)
    header = read_header(path)
    columns = ColumnResolver(header, stmt.table)

    # ---- SELECT list: expand *, resolve names, pick output headings
    items = []    # (expr, output name)
    aliases = {}  # lower-cased alias -> expr
    for item in stmt.items:
        if isinstance(item.expr, Star):
            items.extend((Column(name), name) for name in header)
            continue
        expr = columns.canonicalize(item.expr)
        if item.alias:
            name = item.alias
            aliases.setdefault(item.alias.lower(), expr)
        elif isinstance(item.expr, Column):
            name = item.expr.name  # as written in the query, like SQLite
        else:
            name = to_sql(expr)
        items.append((expr, name))

    def resolve_reference(expr, clause, prefer_alias):
        """ORDER BY / GROUP BY may use a 1-based ordinal or a SELECT alias."""
        if isinstance(expr, Literal) and type(expr.value) is int:
            n = expr.value
            if not 1 <= n <= len(items):
                raise PlanError(f"{clause} term {n} out of range - should be between 1 and {len(items)}")
            return items[n - 1][0]

        def substitute(node):
            if isinstance(node, Column):
                target = aliases.get(node.name.lower())
                if target is not None and (prefer_alias or not columns.has(node.name)):
                    return target
                return Column(columns.resolve(node.name))
            return None

        return transform(expr, substitute)

    where = columns.canonicalize(stmt.where)
    group_by = [resolve_reference(e, "GROUP BY", prefer_alias=False) for e in stmt.group_by]
    having = None
    if stmt.having is not None:
        having = transform(stmt.having, lambda n: resolve_reference(n, "HAVING", False) if isinstance(n, Column) else None)
    order_by = [(resolve_reference(o.expr, "ORDER BY", prefer_alias=True), o.descending) for o in stmt.order_by]

    # ---- Scan only the columns the query actually touches
    used = _referenced_columns([e for e, _ in items] + [where, having] + group_by + [e for e, _ in order_by])
    needed = [name for name in header if name in used]
    plan = Scan(path, header, needed)
    scope = Scope({Column(name): i for i, name in enumerate(needed)})

    # ---- WHERE
    if where is not None:
        plan = Filter(plan, compile_predicate(where, scope, "WHERE"), to_sql(where))

    # ---- GROUP BY / aggregates
    found = {}
    for expr, _ in items:
        _collect_aggregates(expr, found)
    _collect_aggregates(having, found)
    for expr, _ in order_by:
        _collect_aggregates(expr, found)
    aggregates = list(found)

    if group_by or aggregates or having is not None:
        for g in group_by:
            if contains_aggregate(g):
                raise PlanError(f"aggregate functions are not allowed in GROUP BY: {to_sql(g)}")

        key_fns = [compile_expr(g, scope, "GROUP BY") for g in group_by]
        key_slots = None
        if group_by and all(isinstance(g, Column) for g in group_by):
            key_slots = [scope.lookup(g) for g in group_by]

        agg_specs = []
        for agg in aggregates:
            factory = accumulator_factory(agg.name, agg.star, agg.distinct)
            if agg.star:
                agg_specs.append((factory, None, None))
            else:
                arg = agg.args[0]
                arg_fn = compile_expr(arg, scope, "an aggregate argument")
                agg_specs.append((factory, arg_fn, scope.lookup(arg)))

        plan = HashAggregate(
            plan,
            key_fns,
            [to_sql(g) for g in group_by],
            agg_specs,
            [to_sql(a) for a in aggregates],
            key_slots,
        )

        slots = {}
        for i, g in enumerate(group_by):
            slots.setdefault(g, i)
        for j, agg in enumerate(aggregates):
            slots.setdefault(agg, len(group_by) + j)
        scope = Scope(slots, grouped=True)

        if having is not None:
            plan = Filter(plan, compile_predicate(having, scope, "HAVING"), to_sql(having))

    # ---- ORDER BY (before projection, so it can use any input column)
    if order_by:
        keys = [(compile_expr(e, scope, "ORDER BY"), desc) for e, desc in order_by]
        labels = [to_sql(e) + (" DESC" if desc else "") for e, desc in order_by]
        top_n = None
        if stmt.limit is not None and not stmt.distinct:
            top_n = stmt.limit + (stmt.offset or 0)
        plan = Sort(plan, keys, labels, limit=top_n)

    # ---- SELECT list
    exprs = [compile_expr(e, scope, "SELECT") for e, _ in items]
    slots = [scope.lookup(e) for e, _ in items]
    plan = Project(plan, exprs, [name for _, name in items], None if None in slots else slots)

    if stmt.distinct:
        plan = Distinct(plan)

    if stmt.limit is not None or stmt.offset:
        plan = Limit(plan, stmt.limit, stmt.offset)

    return plan
