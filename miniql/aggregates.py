"""Accumulators for COUNT, SUM, AVG, MIN and MAX.

Each group in a hash aggregation owns one accumulator per aggregate call.
HashAggregate feeds them a *batch* of values at a time (all of one group's
values from a chunk of input rows) via ``step_batch(values)``, so the inner
loops run inside C builtins (``len``, ``sum``, ``min``, ``max``) rather than
one Python method call per row. ``result()`` is called once at the end.

NULL inputs are ignored by every aggregate except COUNT(*).
"""

from .values import sort_key, to_number


def _non_null(values):
    """Drop NULLs; returns the input unchanged in the common no-NULL case."""
    if None in values:
        return [v for v in values if v is not None]
    return values


def _numeric_sum(values):
    try:
        return sum(values)
    except TypeError:  # text mixed in: SQLite treats it as a number
        return sum(to_number(v) for v in values)


class CountStar:
    __slots__ = ("n",)

    def __init__(self):
        self.n = 0

    def step_batch(self, values):
        self.n += len(values)

    def result(self):
        return self.n


class Count:
    __slots__ = ("n",)

    def __init__(self):
        self.n = 0

    def step_batch(self, values):
        self.n += len(values) - values.count(None)

    def result(self):
        return self.n


class Sum:
    """Integer sum stays an int; any float input makes it a float.
    Sum of no (non-NULL) rows is NULL, as in SQL."""

    __slots__ = ("total", "seen")

    def __init__(self):
        self.total = 0
        self.seen = False

    def step_batch(self, values):
        values = _non_null(values)
        if values:
            self.total += _numeric_sum(values)
            self.seen = True

    def result(self):
        return self.total if self.seen else None


class Avg:
    __slots__ = ("total", "n")

    def __init__(self):
        self.total = 0
        self.n = 0

    def step_batch(self, values):
        values = _non_null(values)
        if values:
            self.total += _numeric_sum(values)
            self.n += len(values)

    def result(self):
        return self.total / self.n if self.n else None


class Min:
    __slots__ = ("value",)

    def __init__(self):
        self.value = None

    def step_batch(self, values):
        values = _non_null(values)
        if not values:
            return
        if self.value is not None:
            values = list(values)
            values.append(self.value)
        try:
            self.value = min(values)
        except TypeError:  # mixed types: numbers sort before text
            self.value = min(values, key=sort_key)

    def result(self):
        return self.value


class Max:
    __slots__ = ("value",)

    def __init__(self):
        self.value = None

    def step_batch(self, values):
        values = _non_null(values)
        if not values:
            return
        if self.value is not None:
            values = list(values)
            values.append(self.value)
        try:
            self.value = max(values)
        except TypeError:
            self.value = max(values, key=sort_key)

    def result(self):
        return self.value


class Distinct:
    """Wraps another accumulator so each distinct value is fed to it once."""

    __slots__ = ("inner", "seen")

    def __init__(self, inner):
        self.inner = inner
        self.seen = set()

    def step_batch(self, values):
        fresh = []
        seen = self.seen
        for v in values:
            if v is not None and v not in seen:
                seen.add(v)
                fresh.append(v)
        if fresh:
            self.inner.step_batch(fresh)

    def result(self):
        return self.inner.result()


_ACCUMULATORS = {"COUNT": Count, "SUM": Sum, "AVG": Avg, "MIN": Min, "MAX": Max}


def accumulator_factory(name, star=False, distinct=False):
    """Return a zero-argument callable that creates a fresh accumulator."""
    if star:
        return CountStar
    cls = _ACCUMULATORS[name]
    if distinct:
        return lambda: Distinct(cls())
    return cls
