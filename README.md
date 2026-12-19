# MiniDB

A small SQL database written from scratch in Python: page storage, B+tree indexes, a SQL parser, a simple query planner and crash-safe transactions. Standard library only.

## Try it

Needs Python 3.10 or newer.

```
$ python -m minidb shop.db
minidb> CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT NOT NULL, price REAL);
minidb> INSERT INTO items VALUES (1, 'Chai', 15), (2, 'Coffee', 25), (3, 'Vada', 12);
3 row(s)
minidb> SELECT name, price FROM items WHERE price > 13 ORDER BY price DESC;
name   | price
-------+------
Coffee | 25.0
Chai   | 15.0
minidb> EXPLAIN SELECT * FROM items WHERE id = 2;
plan
--------------------------------------------
SEARCH items USING INDEX pk_items (id = ?)
```

Run the tests with `python -m unittest discover -v`. Among other things they compare query results with SQLite over a random workload and simulate a crash in the middle of a commit.

## Supported SQL

`CREATE TABLE`, `CREATE [UNIQUE] INDEX`, `DROP TABLE`, `INSERT`, `SELECT` (inner `JOIN`, `WHERE`, `GROUP BY`, `ORDER BY`, `LIMIT`/`OFFSET`, `COUNT SUM AVG MIN MAX`), `UPDATE`, `DELETE`, `BEGIN`/`COMMIT`/`ROLLBACK`, `EXPLAIN SELECT`. Types: `INTEGER`, `REAL`, `TEXT`.

## Layout

| File | Job |
|---|---|
| `minidb/pager.py` | 4 KB pages; commits go to a checksummed journal, then to the file |
| `minidb/btree.py` | B+tree with linked leaves, for tables and indexes |
| `minidb/sql.py` | Tokenizer and recursive-descent parser |
| `minidb/engine.py` | Execution, constraints, index selection |

## Limits

One process at a time (no file locking). Pages freed by deletes and `DROP TABLE` are not reclaimed. Rows are limited to about 1 KB. Joins are nested loops held in memory. No `LEFT JOIN`, subqueries, `HAVING` or `DISTINCT`. Not for real data.
