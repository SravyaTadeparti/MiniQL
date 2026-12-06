# MiniQL

A SQL query engine written from scratch in plain Python (standard library only).
It runs `SELECT` queries directly over CSV files: a hand-written tokenizer and
recursive-descent parser turn the SQL into a syntax tree, a planner turns that
into a chain of streaming operators, and the operators pull rows from one another
until the result comes out the top.

```
$ python -m miniql -d examples "SELECT region, COUNT(*) AS orders, SUM(quantity * price) AS revenue
                                FROM sales WHERE price > 4.5 OR quantity >= 10
                                GROUP BY region ORDER BY revenue DESC"
region | orders | revenue
-------+--------+--------
East   |      3 |  414.93
South  |      3 |   366.0
West   |      2 |  294.95
North  |      3 |  207.46
(4 rows)
```

## What it supports

| Clause | Supported |
|---|---|
| `SELECT` | columns, `*`, expressions, `AS` aliases, `DISTINCT` |
| `FROM` | `name` (reads `<data-dir>/name.csv`) or a quoted path `'dir/file.csv'` |
| `WHERE` | `AND` / `OR` / `NOT`, `= != <> < <= > >=`, `IS [NOT] NULL`, `[NOT] IN (...)`, `[NOT] BETWEEN`, `[NOT] LIKE`, arithmetic `+ - * / %`, string `\|\|` |
| `GROUP BY` | any expressions, by alias, or by position (`GROUP BY 1`) |
| Aggregates | `COUNT(*)`, `COUNT`, `SUM`, `AVG`, `MIN`, `MAX`, each optionally `DISTINCT` |
| `HAVING` | any condition over group keys and aggregates |
| `ORDER BY` | multiple keys, `ASC` / `DESC`, by alias or position |
| `LIMIT` | `LIMIT n [OFFSET m]` |
| `EXPLAIN` | prints the operator tree |

NULL handling follows SQL (and SQLite): empty CSV fields are `NULL`, comparisons
with `NULL` are unknown, `AND`/`OR` use three-valued logic, aggregates skip `NULL`s,
`NULL`s sort first. Column types (integer, real, text) are inferred per column
from the first 100 rows.

Not supported: joins, subqueries, `CASE`, scalar functions such as `UPPER()`, and
any statement other than `SELECT`.

## How it works

```
 SQL text ──► tokenizer.py ──► parser.py ──► planner.py ──► operators.py ──► rows
             tokens          syntax tree   operator tree   pull-based iterators
```

1. **Tokenizer** ([miniql/tokenizer.py](miniql/tokenizer.py)): a character-by-character scanner
   producing keyword, identifier, number, string, operator and punctuation tokens.
   Each token records its position so errors can point at the problem:
   ```
   error: expected an expression, found end of input (at position 38)
     SELECT region FROM sales WHERE price >
                                           ^
   ```
2. **Parser** ([miniql/parser.py](miniql/parser.py)): recursive descent, one method per grammar
   rule. Operator precedence (`OR` < `AND` < `NOT` < comparison < `+ -` < `* /` < unary)
   comes from the order the methods call each other.
3. **Planner** ([miniql/planner.py](miniql/planner.py)): resolves columns against the CSV
   header, aliases and ordinals, collects aggregate calls, and decides which columns
   the query actually touches, so the scan converts only those. Every expression is then
   compiled once into a Python closure ([miniql/expressions.py](miniql/expressions.py)),
   so rows are not evaluated by walking the syntax tree.
4. **Executor** ([miniql/operators.py](miniql/operators.py)): Volcano-style iterators, each
   pulling from its child:

   ```
   $ python -m miniql -d examples --explain "SELECT product, price FROM sales
                     WHERE region IN ('North','East') ORDER BY price DESC LIMIT 3"
   Limit 3
     -> Project [product, price]
       -> Sort [price DESC] top=3
         -> Filter region IN ('North', 'East')
           -> Scan sales.csv columns=[region, product, price]
   ```

   | Operator | What it does |
   |---|---|
   | `Scan` | reads the CSV with `csv.reader`, converts only the needed columns |
   | `Filter` | yields rows where the compiled predicate is true |
   | `HashAggregate` | groups rows in a dict keyed by the group values |
   | `Sort` | stable multi-key sort; a heap-based top-N when a `LIMIT` follows |
   | `Project` | computes the select list |
   | `Distinct` | drops repeated rows |
   | `Limit` | stops pulling from its child once it has enough rows |

   Only `Sort` and `HashAggregate` need all of their input before producing output.
   Everything else streams, so `SELECT * FROM big LIMIT 5` reads only a few lines of
   the file.

   `HashAggregate` reads its input in batches of 4,096 rows. Within a batch each row is
   only appended to its group's buffer. At the end of the batch each group's rows are
   transposed with `zip(*rows)` and passed to `len`, `sum`, `min` and `max`, which run
   in C, instead of making five Python method calls per row. Memory stays bounded
   by the batch size plus one set of accumulators per group. This cut the benchmark
   time by about 3×.

## Testing against SQLite

```
python -m pytest
```

114 tests. 61 of them are differential tests ([tests/test_vs_sqlite.py](tests/test_vs_sqlite.py)):
the same SQL runs in MiniQL and in SQLite (Python's built-in `sqlite3`), loaded with
the same generated data, and the results must match. Rows are compared in order when
the query's `ORDER BY` fixes the order, and as a multiset otherwise. Values must have
the same type, and floats must match to a relative tolerance of 1e-9. The data
includes NULLs, so the tests cover three-valued logic, NULL groups, NULL sort order
and aggregates over empty input. The rest are unit tests for the tokenizer, parser
(precedence and error messages), planner errors, CSV edge cases (BOM, blank and short
rows), streaming behaviour and `EXPLAIN`.

## Benchmark

```
python bench/benchmark.py
```

This generates a 1,000,000-row, 42 MB CSV (fixed seed) in `bench/data/`, then times:

```sql
SELECT region, COUNT(*), SUM(quantity), AVG(price), MIN(price), MAX(price)
FROM orders_1000000 GROUP BY region ORDER BY region
```

| | Time |
|---|---|
| MiniQL, best of 5 runs (CSV parse + group + sort) | **1.9 s** |
| `csv.reader` alone, just reading the file | ~0.9 s |
| SQLite, same query on a table already loaded in memory | ~1.0 s |

The result is checked against SQLite at the end of every benchmark run.

Measured on an Intel i5-11300H laptop, Python 3.11, Windows 11, running on battery.
That laptop throttles under sustained load: even plain `csv.reader` slowed from 0.9 s to
3 s over repeated runs. The script therefore pauses between runs and reports the best,
median and worst times; the best run is the one least affected by throttling.

## Usage

```
python -m miniql -d examples "SELECT ..."          # run one query
python -m miniql -d examples --explain "SELECT ..." # show the plan
python -m miniql -d examples --time "SELECT ..."    # with timing
python -m miniql -d examples                        # interactive prompt (.tables, .timing, .quit)
```

From Python:

```python
from miniql import Engine

engine = Engine("examples")
result = engine.query("SELECT region, AVG(price) FROM sales GROUP BY region")
print(result.columns, result.rows)

for row in engine.execute("SELECT * FROM sales WHERE quantity > 5"):  # streams lazily
    print(row)
```

## Layout

```
miniql/
  tokenizer.py    SQL text -> tokens
  parser.py       tokens -> syntax tree (recursive descent)
  nodes.py        syntax tree classes, tree walking, SQL rendering
  planner.py      syntax tree -> operator tree
  expressions.py  expression -> Python closure compiler
  operators.py    Scan, Filter, HashAggregate, Sort, Project, Distinct, Limit
  aggregates.py   COUNT / SUM / AVG / MIN / MAX accumulators
  values.py       NULL, type and comparison rules
  engine.py       Engine, Catalog, result formatting
  __main__.py     command line
tests/            pytest suite (61 differential tests against SQLite)
bench/            1M-row benchmark
```

No dependencies to run; `pip install pytest` to run the tests.
