"""SQL value semantics shared by expressions, aggregates and sorting.

Values are plain Python objects: ``None`` (NULL), ``int``, ``float``, ``str``.
The rules follow SQLite so results can be checked against it:

* any comparison or arithmetic involving NULL yields NULL
* numbers sort before text; NULL sorts before everything
* integer / integer truncates toward zero; division by zero yields NULL
* text used as a number is converted (non-numeric text counts as 0)
"""

import math
import re

_INT_RE = re.compile(r"\s*[+-]?[0-9]+\s*\Z")
_FLOAT_RE = re.compile(r"\s*[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?\s*\Z")


# ----------------------------------------------------------- CSV conversion


def convert_value(text):
    """Convert one raw CSV field to int, float, str or None (empty field)."""
    if text == "":
        return None
    if _INT_RE.match(text):
        return int(text)
    if _FLOAT_RE.match(text):
        return float(text)
    return text


def infer_kind(samples):
    """Pick int, float or str for a column from a sample of raw fields."""
    kind = int
    for text in samples:
        if text == "":
            continue
        if kind is int and _INT_RE.match(text):
            continue
        if _FLOAT_RE.match(text):
            kind = float
            continue
        return str
    return kind


def _int_field(text):
    try:
        return int(text)
    except ValueError:  # '' or a stray non-integer value
        return convert_value(text)


def _float_field(text):
    try:
        return float(text) if text else None
    except ValueError:
        return convert_value(text)


def _str_field(text):
    return text if text else None


def converter_for(kind):
    """Fast per-field converter for a column whose type was inferred."""
    return {int: _int_field, float: _float_field, str: _str_field}[kind]


# ------------------------------------------------------------ coercions


def to_number(v):
    """Coerce a value used in arithmetic to a number (SQLite-style)."""
    if v is None or v.__class__ is not str:
        return v
    s = v.strip()
    if _INT_RE.match(s):
        return int(s)
    if _FLOAT_RE.match(s):
        return float(s)
    return 0


def to_text(v):
    if v is None:
        return None
    if v.__class__ is str:
        return v
    if v is True or v is False:
        return "1" if v else "0"
    return repr(v) if isinstance(v, float) else str(v)


def truth(v):
    """SQL truth value: True, False or None (unknown)."""
    if v is None or v is True or v is False:
        return v
    if v.__class__ is str:
        v = to_number(v)
    return v != 0


# ------------------------------------------------------------- ordering


def type_rank(v):
    """NULL < numbers < text, used when values of different types meet."""
    if v is None:
        return 0
    return 2 if v.__class__ is str else 1


def sort_key(v):
    """Total-order key for ORDER BY / MIN / MAX across mixed types."""
    if v is None:
        return (0, 0)
    if v.__class__ is str:
        return (2, v)
    return (1, v)


def compare(pyop, a, b):
    """Apply a Python comparison operator, falling back to type rank."""
    try:
        return pyop(a, b)
    except TypeError:
        return pyop(type_rank(a), type_rank(b))


# ----------------------------------------------------------- arithmetic


def divide(a, b):
    if b == 0:
        return None
    if isinstance(a, int) and isinstance(b, int):
        q = abs(a) // abs(b)
        return q if (a < 0) == (b < 0) else -q
    return a / b


def modulo(a, b):
    if isinstance(a, int) and isinstance(b, int):
        if b == 0:
            return None
        r = abs(a) % abs(b)
        return r if a >= 0 else -r
    a, b = int(a), int(b)
    if b == 0:
        return None
    return math.fmod(a, b)
