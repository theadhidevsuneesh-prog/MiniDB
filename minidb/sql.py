"""Tokenizer and recursive-descent parser. Statements become tuples."""
import re


class SQLError(Exception):
    pass


TOKEN = re.compile(r"""\s*(?:
    (?P<comment>--[^\n]*)
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<string>'(?:[^']|'')*')
  | (?P<name>[A-Za-z_]\w*)
  | (?P<op><>|!=|<=|>=|[-+*/=<>(),.;])
)""", re.X)

KEYWORDS = set("""select from where group by order limit offset join inner on as and or not is null like
insert into values update set delete create table index unique drop primary key begin commit rollback
explain asc desc""".split())
TYPES = {"integer": "INTEGER", "int": "INTEGER", "real": "REAL", "text": "TEXT"}
AGGREGATES = {"count", "sum", "avg", "min", "max"}


def tokenize(text):
    tokens, pos = [], 0
    text = text.rstrip()
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise SQLError(f"cannot read SQL near: {text[pos:pos + 20]!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "comment":
            continue
        value = m.group(kind)
        if kind == "name" and value.lower() in KEYWORDS:
            kind, value = "kw", value.lower()
        tokens.append((kind, value, m.start(m.lastgroup), m.end()))
    return tokens


class Parser:
    def __init__(self, text):
        self.text, self.tokens, self.i = text, tokenize(text), 0

    def peek(self):
        return self.tokens[self.i][:2] if self.i < len(self.tokens) else ("end", "")

    def accept(self, *values):
        kind, value = self.peek()
        if kind in ("kw", "op") and value in values:
            self.i += 1
            return value
        return None

    def expect(self, *values):
        got = self.accept(*values)
        if not got:
            raise SQLError(f"expected {' or '.join(values).upper()}, got {self.peek()[1] or 'end of input'!r}")
        return got

    def name(self):
        kind, value = self.peek()
        if kind != "name":
            raise SQLError(f"expected a name, got {value or 'end of input'!r}")
        self.i += 1
        return value.lower()

    def many(self, item):
        items = [item()]
        while self.accept(","):
            items.append(item())
        return items

    def statement(self):
        word = self.expect("select", "insert", "update", "delete", "create", "drop",
                           "begin", "commit", "rollback", "explain")
        if word == "explain":
            self.expect("select")
            result = ("explain", self.select())
        elif word in ("begin", "commit", "rollback"):
            result = (word,)
        else:
            result = getattr(self, word)()
        self.accept(";")
        if self.peek()[0] != "end":
            raise SQLError(f"unexpected {self.peek()[1]!r}")
        return result

    def create(self):
        unique = bool(self.accept("unique"))
        if self.expect("table", "index") == "index":
            index = self.name()
            self.expect("on")
            table = self.name()
            self.expect("(")
            column = self.name()
            self.expect(")")
            return ("create_index", index, table, column, unique)
        if unique:
            raise SQLError("UNIQUE applies to indexes")
        table = self.name()
        self.expect("(")
        columns = self.many(self.column_def)
        self.expect(")")
        return ("create_table", table, columns)

    def column_def(self):
        column = {"name": self.name(), "primary": False, "notnull": False}
        kind = self.name()
        if kind not in TYPES:
            raise SQLError(f"unknown type {kind}")
        column["type"] = TYPES[kind]
        while word := self.accept("primary", "not"):
            if word == "primary":
                self.expect("key")
                column["primary"] = column["notnull"] = True
            else:
                self.expect("null")
                column["notnull"] = True
        return column

    def drop(self):
        self.expect("table")
        return ("drop_table", self.name())

    def insert(self):
        self.expect("into")
        table, columns = self.name(), None
        if self.accept("("):
            columns = self.many(self.name)
            self.expect(")")
        self.expect("values")

        def row():
            self.expect("(")
            values = self.many(self.expr)
            self.expect(")")
            return values
        return ("insert", table, columns, self.many(row))

    def update(self):
        table = self.name()
        self.expect("set")

        def assign():
            column = self.name()
            self.expect("=")
            return column, self.expr()
        assignments = self.many(assign)
        return ("update", table, assignments, self.where())

    def delete(self):
        self.expect("from")
        return ("delete", self.name(), self.where())

    def where(self):
        return self.expr() if self.accept("where") else None

    def table_ref(self):
        table = self.name()
        alias = self.name() if self.accept("as") or self.peek()[0] == "name" else table
        return table, alias

    def select(self):
        def item():
            if self.accept("*"):
                return ("*",)
            start = self.tokens[self.i][2] if self.i < len(self.tokens) else 0
            expr = self.expr()
            label = self.text[start:self.tokens[self.i - 1][3]]
            if expr[0] == "col":
                label = expr[2]
            if self.accept("as"):
                label = self.name()
            return ("item", expr, label)

        query = {"items": self.many(item), "joins": []}
        self.expect("from")
        query["from"] = self.table_ref()
        while word := self.accept("join", "inner"):
            if word == "inner":
                self.expect("join")
            ref = self.table_ref()
            self.expect("on")
            query["joins"].append((ref, self.expr()))
        query["where"] = self.where()
        query["group"] = []
        if self.accept("group"):
            self.expect("by")
            query["group"] = self.many(self.expr)
        query["order"] = []
        if self.accept("order"):
            self.expect("by")
            query["order"] = self.many(lambda: (self.expr(), self.accept("asc", "desc") == "desc"))
        query["limit"], query["offset"] = None, 0
        if self.accept("limit"):
            query["limit"] = self.integer()
            if self.accept("offset"):
                query["offset"] = self.integer()
        return ("select", query)

    def integer(self):
        kind, value = self.peek()
        if kind != "number" or "." in value:
            raise SQLError("expected a whole number")
        self.i += 1
        return int(value)

    # Expressions, lowest precedence first.
    def expr(self):
        left = self.conjunction()
        while self.accept("or"):
            left = ("or", left, self.conjunction())
        return left

    def conjunction(self):
        left = self.negation()
        while self.accept("and"):
            left = ("and", left, self.negation())
        return left

    def negation(self):
        if self.accept("not"):
            return ("not", self.negation())
        return self.comparison()

    def comparison(self):
        left = self.additive()
        if op := self.accept("=", "!=", "<>", "<", "<=", ">", ">=", "like"):
            return ("cmp", "!=" if op == "<>" else op, left, self.additive())
        if self.accept("is"):
            negate = bool(self.accept("not"))
            self.expect("null")
            return ("isnull", left, negate)
        return left

    def additive(self):
        left = self.term()
        while op := self.accept("+", "-"):
            left = ("math", op, left, self.term())
        return left

    def term(self):
        left = self.factor()
        while op := self.accept("*", "/"):
            left = ("math", op, left, self.factor())
        return left

    def factor(self):
        if self.accept("-"):
            return ("math", "-", ("lit", 0), self.factor())
        if self.accept("("):
            inner = self.expr()
            self.expect(")")
            return inner
        if self.accept("null"):
            return ("lit", None)
        kind, value = self.peek()
        if kind == "number":
            self.i += 1
            return ("lit", float(value) if "." in value else int(value))
        if kind == "string":
            self.i += 1
            return ("lit", value[1:-1].replace("''", "'"))
        name = self.name()
        if name in AGGREGATES and self.accept("("):
            arg = None if name == "count" and self.accept("*") else self.expr()
            self.expect(")")
            return ("agg", name, arg)
        if self.accept("."):
            return ("col", name, self.name())
        return ("col", None, name)
