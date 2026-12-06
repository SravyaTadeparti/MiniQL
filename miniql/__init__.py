"""MiniQL - a small SQL query engine over CSV files, in plain Python.

    >>> from miniql import Engine
    >>> engine = Engine("data")
    >>> result = engine.query("SELECT region, COUNT(*) FROM sales GROUP BY region")
    >>> print(result.to_table())
"""

from .engine import Catalog, Engine, Result
from .errors import ExecutionError, MiniQLError, PlanError, SQLSyntaxError
from .parser import parse
from .tokenizer import tokenize

__all__ = [
    "Catalog",
    "Engine",
    "Result",
    "MiniQLError",
    "SQLSyntaxError",
    "PlanError",
    "ExecutionError",
    "parse",
    "tokenize",
]
