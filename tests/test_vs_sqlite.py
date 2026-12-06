"""Differential tests: run each query in MiniQL and in SQLite, compare results.

``ordered=True`` means the query's ORDER BY fully determines row order, so
rows are compared position by position. Otherwise rows are compared as a
multiset (SQL gives no ordering guarantee without ORDER BY).
"""

import pytest

from conftest import assert_matches_sqlite

ORDERED = True
UNORDERED = False

QUERIES = [
    # --- projection & filtering
    ("SELECT * FROM sales", UNORDERED),
    ("SELECT id, region, price FROM sales WHERE price > 50", UNORDERED),
    ("SELECT id FROM sales WHERE region = 'North' AND quantity >= 10", UNORDERED),
    ("SELECT id FROM sales WHERE region = 'North' OR region = 'South' AND quantity < 5", UNORDERED),
    ("SELECT id FROM sales WHERE (region = 'North' OR region = 'South') AND quantity < 5", UNORDERED),
    ("SELECT id FROM sales WHERE NOT (price < 20 OR quantity > 40)", UNORDERED),
    ("SELECT id FROM sales WHERE region <> 'East' AND price <= 10.5", UNORDERED),
    ("SELECT id, discount FROM sales WHERE discount IS NULL", UNORDERED),
    ("SELECT id FROM sales WHERE discount IS NOT NULL AND discount > 0.1", UNORDERED),
    ("SELECT id FROM sales WHERE discount > 0.1 OR quantity > 45", UNORDERED),
    ("SELECT id FROM sales WHERE NOT discount > 0.1", UNORDERED),
    ("SELECT id FROM sales WHERE discount = NULL", UNORDERED),
    ("SELECT id FROM sales WHERE region IN ('East', 'West') AND product NOT IN ('Widget', 'Gadget')", UNORDERED),
    ("SELECT id FROM sales WHERE quantity IN (1, 2, 3, NULL)", UNORDERED),
    ("SELECT id FROM sales WHERE price BETWEEN 10 AND 20", UNORDERED),
    ("SELECT id FROM sales WHERE quantity NOT BETWEEN 5 AND 45", UNORDERED),
    ("SELECT id, product FROM sales WHERE product LIKE 'g%'", UNORDERED),
    ("SELECT id, customer FROM sales WHERE customer LIKE '_n%' OR customer NOT LIKE '%e%'", UNORDERED),
    ("SELECT id, quantity * price AS revenue, price - discount, quantity / 3, quantity % 7, -quantity FROM sales", UNORDERED),
    ("SELECT id, (quantity + 1) * 2 - price / 4, quantity / 0 FROM sales WHERE id < 50", UNORDERED),
    ("SELECT id, region || '-' || product AS label FROM sales WHERE id <= 20", UNORDERED),
    ("SELECT id, price > 50, discount IS NULL FROM sales WHERE id <= 30", UNORDERED),
    # --- aggregates without GROUP BY
    ("SELECT COUNT(*) FROM sales", UNORDERED),
    ("SELECT COUNT(*), COUNT(discount), COUNT(customer), SUM(quantity), AVG(price), MIN(price), MAX(price) FROM sales", UNORDERED),
    ("SELECT COUNT(*), SUM(quantity), AVG(price), MIN(price), MAX(price) FROM sales WHERE price > 1000", UNORDERED),
    ("SELECT MIN(customer), MAX(customer), COUNT(DISTINCT customer), COUNT(DISTINCT region) FROM sales", UNORDERED),
    ("SELECT SUM(quantity * price) / COUNT(*), MAX(price) - MIN(price) FROM sales", UNORDERED),
    # --- GROUP BY
    ("SELECT region, COUNT(*) FROM sales GROUP BY region", UNORDERED),
    ("SELECT region, COUNT(*), SUM(quantity), AVG(price), MIN(price), MAX(price) FROM sales GROUP BY region ORDER BY region", ORDERED),
    ("SELECT region, product, COUNT(*) AS n, SUM(quantity * price) AS revenue FROM sales GROUP BY region, product ORDER BY region, product", ORDERED),
    ("SELECT region, AVG(discount), COUNT(discount), SUM(discount) FROM sales GROUP BY region", UNORDERED),
    ("SELECT customer, COUNT(*) FROM sales GROUP BY customer", UNORDERED),
    ("SELECT region, COUNT(*) AS n FROM sales GROUP BY region HAVING COUNT(*) > 290", UNORDERED),
    ("SELECT region, SUM(quantity) AS total FROM sales WHERE price > 20 GROUP BY region HAVING total > 1000 ORDER BY total DESC", ORDERED),
    ("SELECT region, MAX(price) - MIN(price) AS spread FROM sales GROUP BY region ORDER BY spread DESC", ORDERED),
    ("SELECT category, COUNT(DISTINCT product), COUNT(DISTINCT customer) FROM sales GROUP BY category ORDER BY category", ORDERED),
    ("SELECT region, MIN(product), MAX(customer) FROM sales GROUP BY region ORDER BY 1", ORDERED),
    ("SELECT region, COUNT(*) FROM sales GROUP BY region ORDER BY COUNT(*) DESC, region", ORDERED),
    ("SELECT region AS r, COUNT(*) FROM sales GROUP BY r ORDER BY r", ORDERED),
    ("SELECT category, region, AVG(quantity) FROM sales WHERE customer IS NOT NULL GROUP BY 1, 2 HAVING AVG(quantity) > 25 ORDER BY 3 DESC, 1, 2", ORDERED),
    ("SELECT quantity / 10 AS bucket, COUNT(*), SUM(price) FROM sales GROUP BY quantity / 10 ORDER BY bucket", ORDERED),
    # --- ORDER BY / LIMIT / DISTINCT
    ("SELECT id, price FROM sales ORDER BY price DESC, id LIMIT 10", ORDERED),
    ("SELECT id, discount FROM sales ORDER BY discount, id", ORDERED),
    ("SELECT id, discount FROM sales ORDER BY discount DESC, id LIMIT 30", ORDERED),
    ("SELECT id, region FROM sales ORDER BY region DESC, id ASC LIMIT 25 OFFSET 40", ORDERED),
    ("SELECT id, quantity * price AS revenue FROM sales ORDER BY revenue DESC, id LIMIT 5", ORDERED),
    ("SELECT id FROM sales ORDER BY 1 DESC LIMIT 3", ORDERED),
    ("SELECT id FROM sales WHERE price > 50 AND price < 60 ORDER BY id LIMIT 5 OFFSET 2", ORDERED),
    ("SELECT id FROM sales LIMIT 0", ORDERED),
    ("SELECT DISTINCT region FROM sales", UNORDERED),
    ("SELECT DISTINCT region, category FROM sales ORDER BY region, category", ORDERED),
    ("SELECT DISTINCT customer FROM sales ORDER BY customer LIMIT 4", ORDERED),
    # --- second table
    ("SELECT dept, COUNT(*), AVG(salary), MAX(age) FROM employees GROUP BY dept ORDER BY dept", ORDERED),
    ("SELECT id, name, salary FROM employees WHERE manager_id IS NULL ORDER BY id", ORDERED),
    ("SELECT dept, AVG(rating), COUNT(rating) FROM employees GROUP BY dept HAVING AVG(rating) IS NOT NULL ORDER BY dept", ORDERED),
    ("SELECT id, name FROM employees WHERE salary > 50000 AND (age < 30 OR rating >= 4.5) ORDER BY name, id", ORDERED),
    ("SELECT salary / 10000, COUNT(*) FROM employees GROUP BY salary / 10000 ORDER BY 1", ORDERED),
    ("SELECT dept, age > 40 AS senior, COUNT(*) FROM employees GROUP BY dept, age > 40 ORDER BY dept, senior", ORDERED),
    ("SELECT SUM(salary) / COUNT(*), SUM(rating), AVG(age) FROM employees", UNORDERED),
    ("SELECT id, salary FROM employees ORDER BY salary DESC, id LIMIT 3", ORDERED),
    ("SELECT manager_id, COUNT(*) FROM employees GROUP BY manager_id ORDER BY manager_id", ORDERED),
]


@pytest.mark.parametrize("sql,ordered", QUERIES, ids=[q for q, _ in QUERIES])
def test_matches_sqlite(engine, sqlite_db, sql, ordered):
    assert_matches_sqlite(engine, sqlite_db, sql, ordered)
