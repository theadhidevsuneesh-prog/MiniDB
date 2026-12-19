"""Executes parsed statements against B+trees."""
import copy
import re

from .btree import BTree
from .pager import Pager
from .sql import Parser, SQLError


def sortkey(value):
    """NULL sorts first, then numbers, then text."""
    if value is None:
        return [0]
    return [2, value] if isinstance(value, str) else [1, value]


def truthy(value):
    return None if value is None else bool(value) if not isinstance(value, str) else False


def evaluate(expr, env, group=None):
    kind = expr[0]
    if kind == "lit":
        return expr[1]
    if kind == "col":
        return env[resolve(expr, env)]
    if kind == "agg":
        if group is None:
            raise SQLError("aggregate not allowed here")
        return aggregate(expr[1], expr[2], group)
    if kind == "not":
        value = truthy(evaluate(expr[1], env, group))
        return None if value is None else int(not value)
    if kind in ("and", "or"):
        a = truthy(evaluate(expr[1], env, group))
        b = truthy(evaluate(expr[2], env, group))
        decisive = kind == "or"  # TRUE decides OR, FALSE decides AND
        if a is decisive or b is decisive:
            return int(decisive)
        return None if a is None or b is None else int(not decisive)
    if kind == "isnull":
        return int((evaluate(expr[1], env, group) is None) != expr[2])
    op = expr[1]
    a, b = evaluate(expr[2], env, group), evaluate(expr[3], env, group)
    if a is None or b is None:
        return None
    if kind == "cmp":
        if op == "like":
            pattern = "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in str(b))
            return int(bool(re.fullmatch(pattern, str(a), re.I | re.S | re.A)))
        x, y = sortkey(a), sortkey(b)
        return int({"=": x == y, "!=": x != y, "<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y}[op])
    if isinstance(a, str) or isinstance(b, str):
        raise SQLError("arithmetic needs numbers")
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if b == 0:
        return None
    if isinstance(a, int) and isinstance(b, int):
        quotient = abs(a) // abs(b)  # truncate toward zero
        return quotient if (a < 0) == (b < 0) else -quotient
    return a / b


def resolve(expr, env):
    _, table, column = expr
    if table:
        key = (table, column)
        if key not in env:
            raise SQLError(f"unknown column {table}.{column}")
        return key
    matches = [k for k in env if k[1] == column]
    if len(matches) != 1:
        raise SQLError(f"{'ambiguous' if matches else 'unknown'} column {column}")
    return matches[0]


def check(expr, env, aggregates=False):
    """Reject unknown columns up front, even when there are no rows to evaluate."""
    if expr is None:
        return
    if expr[0] == "col":
        resolve(expr, env)
        return
    if expr[0] == "agg" and not aggregates:
        raise SQLError("aggregate not allowed here")
    for part in expr[1:]:
        if isinstance(part, tuple):
            check(part, env, aggregates and expr[0] != "agg")


def aggregate(name, arg, group):
    if arg is None:
        return len(group)
    values = [v for v in (evaluate(arg, env) for env in group) if v is not None]
    if name == "count":
        return len(values)
    if not values:
        return None
    if name in ("sum", "avg"):
        if any(isinstance(v, str) for v in values):
            raise SQLError(f"{name.upper()} needs numbers")
        return sum(values) if name == "sum" else sum(values) / len(values)
    return (min if name == "min" else max)(values, key=sortkey)


def walk(expr):
    yield expr
    if expr[0] != "agg":
        for part in expr[1:]:
            if isinstance(part, tuple):
                yield from walk(part)


class Result:
    def __init__(self, columns=(), rows=(), count=0):
        self.columns, self.rows, self.count = list(columns), list(rows), count


class Database:
    def __init__(self, path):
        self.pager = Pager(path)
        self.in_transaction = False
        if self.pager.page_count == 0:
            BTree(self.pager)  # page 0 is the catalog
            self.pager.commit()
        self.catalog = BTree(self.pager, 0)

    def close(self):
        self.pager.rollback()
        self.pager.close()

    def execute(self, text):
        statement = Parser(text).statement()
        kind = statement[0]
        if kind == "begin":
            if self.in_transaction:
                raise SQLError("already in a transaction")
            self.in_transaction = True
            return Result()
        if kind in ("commit", "rollback"):
            if not self.in_transaction:
                raise SQLError("no transaction is open")
            getattr(self.pager, kind)()
            self.in_transaction = False
            return Result()
        snapshot = self.pager.snapshot()
        try:
            result = getattr(self, "_" + kind)(*statement[1:])
        except BaseException:
            self.pager.restore(snapshot)  # a failed statement changes nothing
            raise
        if not self.in_transaction:
            self.pager.commit()
        return result

    # ---- catalog ----
    def _table(self, name):
        table = self.catalog.get([name])
        if table is None:
            raise SQLError(f"no such table: {name}")
        return copy.deepcopy(table)

    def _save_table(self, name, table):
        self.catalog.put([name], table)

    def _create_table(self, name, columns):
        if self.catalog.get([name]) is not None:
            raise SQLError(f"table {name} already exists")
        names = [c["name"] for c in columns]
        if len(set(names)) != len(names):
            raise SQLError("duplicate column name")
        primaries = [c["name"] for c in columns if c["primary"]]
        if len(primaries) > 1:
            raise SQLError("only one primary key is supported")
        table = {"columns": columns, "root": BTree(self.pager).root, "next": 1, "indexes": {}}
        for column in primaries:
            table["indexes"][f"pk_{name}"] = {"column": column, "unique": True, "root": BTree(self.pager).root}
        self._save_table(name, table)
        return Result()

    def _drop_table(self, name):
        self._table(name)
        self.catalog.delete([name])
        return Result()

    def _create_index(self, name, table_name, column, unique):
        table = self._table(table_name)
        if column not in [c["name"] for c in table["columns"]]:
            raise SQLError(f"no such column: {column}")
        if any(name in t["indexes"] for _, t in self.catalog.scan()):
            raise SQLError(f"index {name} already exists")
        index = {"column": column, "unique": unique, "root": BTree(self.pager).root}
        position = [c["name"] for c in table["columns"]].index(column)
        for key, row in BTree(self.pager, table["root"]).scan():
            self._index_add(index, row[position], key[0][1])
        table["indexes"][name] = index
        self._save_table(table_name, table)
        return Result()

    # ---- rows ----
    def _index_add(self, index, value, rowid):
        tree = BTree(self.pager, index["root"])
        if index["unique"] and value is not None:
            for key, _ in tree.scan([sortkey(value)]):
                if key[0] == sortkey(value):
                    raise SQLError(f"duplicate value for unique column {index['column']}: {value!r}")
                break
        tree.put([sortkey(value), [1, rowid]], rowid)

    @staticmethod
    def _coerce(column, value):
        if value is None:
            if column["notnull"]:
                raise SQLError(f"{column['name']} cannot be NULL")
            return None
        kind = column["type"]
        if kind == "TEXT" and isinstance(value, str):
            return value
        if kind == "REAL" and isinstance(value, (int, float)):
            return float(value)
        if kind == "INTEGER" and isinstance(value, int) and -2**63 <= value < 2**63:
            return value
        raise SQLError(f"{column['name']} expects {kind}, got {value!r}")

    def _add_row(self, table, rowid, row):
        BTree(self.pager, table["root"]).put([[1, rowid]], row)
        names = [c["name"] for c in table["columns"]]
        for index in table["indexes"].values():
            self._index_add(index, row[names.index(index["column"])], rowid)

    def _remove_row(self, table, rowid, row):
        BTree(self.pager, table["root"]).delete([[1, rowid]])
        names = [c["name"] for c in table["columns"]]
        for index in table["indexes"].values():
            BTree(self.pager, index["root"]).delete([sortkey(row[names.index(index["column"])]), [1, rowid]])

    def _insert(self, name, columns, rows):
        table = self._table(name)
        names = [c["name"] for c in table["columns"]]
        columns = columns or names
        if unknown := set(columns) - set(names):
            raise SQLError(f"no such column: {sorted(unknown)[0]}")
        for values in rows:
            if len(values) != len(columns):
                raise SQLError("wrong number of values")
            given = dict(zip(columns, (evaluate(v, {}) for v in values)))
            row = [self._coerce(c, given.get(c["name"])) for c in table["columns"]]
            self._add_row(table, table["next"], row)
            table["next"] += 1
        self._save_table(name, table)
        return Result(count=len(rows))

    # ---- access paths ----
    def _plan(self, table, alias, where):
        """Find an indexed `column <op> literal` condition that every result must satisfy."""
        conditions, pending = [], [where] if where else []
        while pending:
            e = pending.pop()
            if e[0] == "and":
                pending += e[1:]
            elif e[0] == "cmp" and e[1] in ("=", "<", "<=", ">", ">="):
                conditions.append(e)
        conditions.sort(key=lambda e: e[1] != "=")
        for _, op, left, right in conditions:
            if left[0] == "col" and right[0] == "lit" and left[1] in (None, alias):
                for name, index in table["indexes"].items():
                    if index["column"] == left[2]:
                        return name, index, op, right[1]
        return None

    def _rows(self, table, alias, where=None):
        """Yield (rowid, row), using an index when one helps. Callers still filter."""
        data = BTree(self.pager, table["root"])
        plan = self._plan(table, alias, where)
        if not plan:
            yield from ((key[0][1], row) for key, row in data.scan())
            return
        _, index, op, value = plan
        target = sortkey(value)
        start = [[1]] if op in ("<", "<=") else [target]
        for key, rowid in BTree(self.pager, index["root"]).scan(start):
            if (op == "=" and key[0] != target) or (op in ("<", "<=") and key[0] > target):
                return
            yield rowid, data.get([[1, rowid]])

    @staticmethod
    def _env(table, alias, row):
        return {(alias, c["name"]): v for c, v in zip(table["columns"], row)}

    def _matching(self, name, where):
        table = self._table(name)
        check(where, self._env(table, name, [None] * len(table["columns"])))
        found = [(rowid, row) for rowid, row in self._rows(table, name, where)
                 if where is None or truthy(evaluate(where, self._env(table, name, row)))]
        return table, found

    def _delete(self, name, where):
        table, found = self._matching(name, where)
        for rowid, row in found:
            self._remove_row(table, rowid, row)
        return Result(count=len(found))

    def _update(self, name, assignments, where):
        table, found = self._matching(name, where)
        names = [c["name"] for c in table["columns"]]
        empty = self._env(table, name, [None] * len(names))
        for _, expr in assignments:
            check(expr, empty)
        changed = []
        for rowid, row in found:
            env, new = self._env(table, name, row), list(row)
            for column, expr in assignments:
                if column not in names:
                    raise SQLError(f"no such column: {column}")
                i = names.index(column)
                new[i] = self._coerce(table["columns"][i], evaluate(expr, env))
            changed.append((rowid, row, new))
        # Remove everything first so that swapping unique values works.
        for rowid, row, _ in changed:
            self._remove_row(table, rowid, row)
        for rowid, _, new in changed:
            self._add_row(table, rowid, new)
        return Result(count=len(changed))

    # ---- queries ----
    def _explain(self, statement):
        query = statement[1]
        name, alias = query["from"]
        plan = self._plan(self._table(name), alias, query["where"])
        lines = [f"SEARCH {name} USING INDEX {plan[0]} ({plan[1]['column']} {plan[2]} ?)" if plan else f"SCAN {name}"]
        lines += [f"NESTED LOOP JOIN {ref[0]}" for ref, _ in query["joins"]]
        return Result(["plan"], [(line,) for line in lines])

    def _select(self, query):
        name, alias = query["from"]
        table = self._table(name)
        envs = [self._env(table, alias, row) for _, row in self._rows(table, alias, query["where"])]
        tables = [(table, alias)]
        for (join_name, join_alias), on in query["joins"]:
            other = self._table(join_name)
            if join_alias in [a for _, a in tables]:
                raise SQLError(f"duplicate table alias {join_alias}")
            tables.append((other, join_alias))
            right = [self._env(other, join_alias, row) for _, row in self._rows(other, join_alias)]
            envs = [{**a, **b} for a in envs for b in right if truthy(evaluate(on, {**a, **b}))]
        empty = {(a, c["name"]): None for t, a in tables for c in t["columns"]}
        check(query["where"], empty)
        for _, on in query["joins"]:
            check(on, empty)
        if query["where"]:
            envs = [e for e in envs if truthy(evaluate(query["where"], e))]

        items = []
        for item in query["items"]:
            if item[0] == "*":
                items += [(("col", a, c["name"]), c["name"]) for t, a in tables for c in t["columns"]]
            else:
                items.append((item[1], item[2]))
        order = [self._order_target(e, items, empty) for e, _ in query["order"]]
        expressions = [e for e, _ in items] + order
        for e in expressions:
            check(e, empty, aggregates=True)
        grouped = bool(query["group"]) or any(n[0] == "agg" for e in expressions for n in walk(e))

        if grouped:
            keys = [resolve(e, empty) if e[0] == "col" else None for e in query["group"]]
            if None in keys:
                raise SQLError("GROUP BY takes column names")
            for e in expressions:
                for node in walk(e):
                    if node[0] == "col" and resolve(node, empty) not in keys:
                        raise SQLError(f"column {node[2]} must be in GROUP BY or inside an aggregate")
            groups = {}
            for env in envs:
                groups.setdefault(tuple(env[k] for k in keys), []).append(env)
            if not keys and not groups:
                groups[()] = []
            contexts = [(g[0] if g else empty, g) for g in groups.values()]
        else:
            contexts = [(env, None) for env in envs]

        rows = [([evaluate(e, env, g) for e, _ in items], [evaluate(e, env, g) for e in order])
                for env, g in contexts]
        # Stable sorts applied from the last key to the first.
        for i in range(len(order) - 1, -1, -1):
            rows.sort(key=lambda r: sortkey(r[1][i]), reverse=query["order"][i][1])
        start = query["offset"]
        end = None if query["limit"] is None else start + query["limit"]
        return Result([label for _, label in items], [tuple(r[0]) for r in rows[start:end]])

    @staticmethod
    def _order_target(expr, items, empty):
        """ORDER BY may name an output column alias."""
        if expr[0] == "col" and expr[1] is None and not any(k[1] == expr[2] for k in empty):
            for item, label in items:
                if label == expr[2]:
                    return item
        return expr
