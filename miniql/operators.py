"""Physical operators (the "Volcano" / iterator model).

Every operator is iterable and yields rows (tuples). Each one pulls rows
from its child only when its own consumer asks for the next row, so rows
stream through the chain one at a time:

    Limit <- Project <- Sort <- HashAggregate <- Filter <- Scan

Only Sort and HashAggregate must see all of their input before producing
output; everything else is fully streaming, so ``SELECT * ... LIMIT 5``
stops reading the CSV after the first few matching rows.
"""

import csv
import heapq
import itertools
from operator import itemgetter

from .errors import PlanError
from .values import converter_for, infer_kind, sort_key

INFER_SAMPLE_ROWS = 100


class Operator:
    """Base class. Subclasses set ``columns`` and implement ``__iter__``."""

    columns = ()

    def __init__(self, child=None):
        self.child = child

    def children(self):
        return [self.child] if self.child is not None else []

    def describe(self):
        return type(self).__name__

    def explain(self, depth=0):
        lines = ["  " * depth + ("-> " if depth else "") + self.describe()]
        for child in self.children():
            lines.extend(child.explain(depth + 1))
        return lines

    def __iter__(self):
        raise NotImplementedError


# ---------------------------------------------------------------------- Scan


def read_header(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        header = next(csv.reader(f), None)
    if not header:
        raise PlanError(f"{path} is empty (expected a header row)")
    return [name.strip() for name in header]


class Scan(Operator):
    """Read a CSV file, yielding only the columns the query needs.

    Column types (int / float / text) are inferred from the first rows of
    the file; empty fields become NULL. Columns the query never references
    are skipped entirely, which saves most of the conversion work.
    """

    def __init__(self, path, header, columns):
        super().__init__()
        self.path = path
        self.header = list(header)
        self.columns = list(columns)
        self.indices = [self.header.index(c) for c in self.columns]

    def describe(self):
        cols = ", ".join(self.columns) if self.columns else "(none)"
        return f"Scan {self.path.name} columns=[{cols}]"

    def __iter__(self):
        width = len(self.header)
        with open(self.path, newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            next(reader, None)  # header

            sample = list(itertools.islice(reader, INFER_SAMPLE_ROWS))
            convs = []
            for i in self.indices:
                kind = infer_kind(row[i] if i < len(row) else "" for row in sample)
                convs.append(converter_for(kind))

            yield from self._rows(itertools.chain(sample, reader), width, convs)

    def _rows(self, rows, width, convs):
        idx = self.indices
        n = len(idx)
        pairs = list(zip(idx, convs))

        def slow(row):
            """Blank or short row: skip it, or treat missing fields as NULL."""
            if not row:
                return None
            row = row + [""] * (width - len(row))
            return tuple([c(row[i]) for i, c in pairs])

        # Unrolled fast paths for the common narrow cases. Well-formed rows
        # never touch the except branch, which is free in CPython 3.11+.
        if n == 0:
            for row in rows:
                if row:
                    yield ()
        elif n == 1:
            (i0,), (c0,) = idx, convs
            for row in rows:
                try:
                    yield (c0(row[i0]),)
                except IndexError:
                    out = slow(row)
                    if out is not None:
                        yield out
        elif n == 2:
            (i0, i1), (c0, c1) = idx, convs
            for row in rows:
                try:
                    yield (c0(row[i0]), c1(row[i1]))
                except IndexError:
                    out = slow(row)
                    if out is not None:
                        yield out
        elif n == 3:
            (i0, i1, i2), (c0, c1, c2) = idx, convs
            for row in rows:
                try:
                    yield (c0(row[i0]), c1(row[i1]), c2(row[i2]))
                except IndexError:
                    out = slow(row)
                    if out is not None:
                        yield out
        else:
            for row in rows:
                try:
                    yield tuple([c(row[i]) for i, c in pairs])
                except IndexError:
                    out = slow(row)
                    if out is not None:
                        yield out


# -------------------------------------------------------------------- Filter


class Filter(Operator):
    def __init__(self, child, predicate, label):
        super().__init__(child)
        self.predicate = predicate
        self.label = label
        self.columns = child.columns

    def describe(self):
        return f"Filter {self.label}"

    def __iter__(self):
        predicate = self.predicate
        for row in self.child:
            if predicate(row):
                yield row


# ------------------------------------------------------------------- Project


class Project(Operator):
    def __init__(self, child, exprs, names, slots=None):
        """``slots``: if every output is a plain input column, their positions
        (lets us use one C-level itemgetter instead of N Python calls)."""
        super().__init__(child)
        self.exprs = exprs
        self.columns = list(names)
        self.slots = slots

    def describe(self):
        return f"Project [{', '.join(self.columns)}]"

    def __iter__(self):
        if self.slots is not None and len(self.slots) > 1:
            getter = itemgetter(*self.slots)
            for row in self.child:
                yield getter(row)
            return
        exprs = self.exprs
        if len(exprs) == 1:
            (f,) = exprs
            for row in self.child:
                yield (f(row),)
            return
        for row in self.child:
            yield tuple([f(row) for f in exprs])


# ------------------------------------------------------------- HashAggregate


class HashAggregate(Operator):
    """GROUP BY using a dict from group key to a list of accumulators.

    Input is consumed in batches of ``BATCH_SIZE`` rows. Within a batch,
    each row is only appended to a per-group buffer (one dict lookup and a
    C-level append). At the end of the batch, every group's buffered rows
    are transposed with ``zip(*rows)`` and handed to the accumulators as
    whole columns, so SUM/MIN/MAX/COUNT run inside C builtins. Memory stays
    bounded by the batch size plus one accumulator set per group, so the
    operator still streams over inputs much larger than RAM.

    Output rows are ``(key_1, ..., key_k, agg_1, ..., agg_m)``. With no
    GROUP BY there is a single group, and one row is produced even when the
    input is empty (``SELECT COUNT(*) ... WHERE false`` returns 0).
    """

    BATCH_SIZE = 4096

    def __init__(self, child, key_fns, key_labels, aggregates, agg_labels, key_slots=None):
        """``aggregates``: list of (factory, arg_fn, arg_slot) triples. arg_fn
        is None for COUNT(*); arg_slot is the input position when the argument
        is a plain column (else None). ``key_slots``: positions when all group
        keys are plain columns."""
        super().__init__(child)
        self.key_fns = key_fns
        self.key_labels = key_labels
        self.aggregates = aggregates
        self.agg_labels = agg_labels
        self.key_slots = key_slots
        self.columns = list(key_labels) + list(agg_labels)

    def describe(self):
        keys = ", ".join(self.key_labels) or "(all rows)"
        return f"HashAggregate keys=[{keys}] aggregates=[{', '.join(self.agg_labels)}]"

    def _key_function(self):
        k = len(self.key_fns)
        if k == 0:
            return lambda row: ()
        if self.key_slots is not None:
            return itemgetter(*self.key_slots)  # scalar if k == 1, else tuple
        if k == 1:
            return self.key_fns[0]
        fns = self.key_fns
        return lambda row: tuple([f(row) for f in fns])

    def __iter__(self):
        key_of = self._key_function()
        factories = [spec[0] for spec in self.aggregates]
        groups = {}  # group key -> list of accumulators

        def flush(buffers):
            for key, rows in buffers.items():
                accs = groups.get(key)
                if accs is None:
                    accs = groups[key] = [make() for make in factories]
                columns = None
                for acc, (_, arg_fn, arg_slot) in zip(accs, self.aggregates):
                    if arg_fn is None:  # COUNT(*)
                        values = rows
                    elif arg_slot is not None:
                        if columns is None:
                            columns = list(zip(*rows))  # transpose, in C
                        values = columns[arg_slot]
                    else:
                        values = [arg_fn(row) for row in rows]
                    acc.step_batch(values)

        it = iter(self.child)
        batch_size = self.BATCH_SIZE
        while True:
            batch = list(itertools.islice(it, batch_size))
            if not batch:
                break
            buffers = {}
            get = buffers.get
            for row in batch:
                key = key_of(row)
                buf = get(key)
                if buf is None:
                    buffers[key] = [row]
                else:
                    buf.append(row)
            flush(buffers)

        k = len(self.key_fns)
        if k == 0 and not groups:
            yield tuple(make().result() for make in factories)
            return

        for key, accs in groups.items():
            results = tuple([acc.result() for acc in accs])
            if k == 0:
                yield results
            elif k == 1:
                yield (key,) + results
            else:
                yield tuple(key) + results


# ---------------------------------------------------------------------- Sort


class Sort(Operator):
    """ORDER BY. Materialises its input, then sorts it.

    Multi-key sorts with mixed ASC/DESC are done as a series of stable sorts,
    from the last key to the first. When a LIMIT n sits directly above, only
    the top n rows are kept (heap-based partial sort).
    """

    def __init__(self, child, keys, labels, limit=None):
        super().__init__(child)
        self.keys = keys  # list of (fn, descending)
        self.labels = labels
        self.limit = limit
        self.columns = child.columns

    def describe(self):
        top = f" top={self.limit}" if self.limit is not None else ""
        return f"Sort [{', '.join(self.labels)}]{top}"

    def __iter__(self):
        keys = self.keys
        if self.limit is not None and len({desc for _, desc in keys}) == 1:
            descending = keys[0][1]
            fns = [f for f, _ in keys]

            def composite(row):
                return tuple([sort_key(f(row)) for f in fns])

            pick = heapq.nlargest if descending else heapq.nsmallest
            yield from pick(self.limit, self.child, key=composite)
            return

        rows = list(self.child)
        for f, descending in reversed(keys):
            rows.sort(key=lambda row, f=f: sort_key(f(row)), reverse=descending)
        yield from rows


# ------------------------------------------------------------------ Distinct


class Distinct(Operator):
    def __init__(self, child):
        super().__init__(child)
        self.columns = child.columns

    def __iter__(self):
        seen = set()
        for row in self.child:
            if row not in seen:
                seen.add(row)
                yield row


# --------------------------------------------------------------------- Limit


class Limit(Operator):
    def __init__(self, child, limit, offset=0):
        super().__init__(child)
        self.limit = limit
        self.offset = offset or 0
        self.columns = child.columns

    def describe(self):
        text = f"Limit {self.limit if self.limit is not None else 'ALL'}"
        return text + (f" offset={self.offset}" if self.offset else "")

    def __iter__(self):
        stop = None if self.limit is None else self.offset + self.limit
        # islice stops pulling from the child as soon as it has enough rows.
        return itertools.islice(iter(self.child), self.offset, stop)
