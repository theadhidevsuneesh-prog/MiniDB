import os
import random
import sqlite3
import tempfile
import unittest
from unittest import mock

from minidb import Database, SQLError
from minidb.btree import BTree
from minidb.pager import Pager


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "test.db")
        self.db = Database(self.path)
        self.addCleanup(lambda: self.db.close())

    def reopen(self):
        self.db.close()
        self.db = Database(self.path)

    def rows(self, sql):
        return self.db.execute(sql).rows


class BTreeTest(Base):
    def test_random_operations_match_a_dict(self):
        pager = Pager(self.path + ".tree")
        self.addCleanup(pager.close)
        tree, model, rnd = BTree(pager), {}, random.Random(1)
        for _ in range(6000):
            key = rnd.randrange(1500)
            if rnd.random() < 0.7:
                value = "x" * rnd.randrange(200)
                tree.put([[1, key]], value)
                model[key] = value
            else:
                tree.delete([[1, key]])
                model.pop(key, None)
        self.assertEqual([(k[0][1], v) for k, v in tree.scan()], sorted(model.items()))
        self.assertEqual([k[0][1] for k, _ in tree.scan([[1, 700]])], sorted(k for k in model if k >= 700))


class SQLTest(Base):
    def test_matches_sqlite_on_random_workload(self):
        real = sqlite3.connect(":memory:")
        self.addCleanup(real.close)
        rnd = random.Random(7)
        for sql in ("CREATE TABLE t (id INTEGER PRIMARY KEY, grp TEXT, n INTEGER, r REAL)",
                    "CREATE TABLE g (name TEXT, label TEXT)",
                    "CREATE INDEX t_n ON t (n)",
                    "INSERT INTO g VALUES ('a','Alpha'), ('b','Beta')"):
            self.db.execute(sql)
            real.execute(sql)
        value = lambda: rnd.choice(["NULL", str(rnd.randrange(-20, 20))])
        queries = [
            "SELECT * FROM t ORDER BY id",
            "SELECT id, n * 2 + 1, n / 3 FROM t WHERE n > 0 ORDER BY id",
            "SELECT id FROM t WHERE n = 5 OR grp IS NULL ORDER BY id",
            "SELECT id FROM t WHERE n <= -3 AND NOT grp = 'a' ORDER BY id",
            "SELECT id FROM t WHERE grp LIKE 'A%' ORDER BY n DESC, id LIMIT 5 OFFSET 2",
            "SELECT grp, COUNT(*), COUNT(n), SUM(n), MIN(n), MAX(n), AVG(r) FROM t GROUP BY grp ORDER BY grp",
            "SELECT COUNT(*) AS c, SUM(n) FROM t WHERE id < 0",
            "SELECT t.id, g.label FROM t JOIN g ON t.grp = g.name WHERE t.n >= 1 ORDER BY t.id",
        ]
        next_id = 0
        for step in range(400):
            roll = rnd.random()
            if roll < 0.6:
                next_id += 1
                grp = rnd.choice(["'a'", "'b'", "'c'", "NULL"])
                sql = f"INSERT INTO t VALUES ({next_id}, {grp}, {value()}, {rnd.randrange(100)}.5)"
            elif roll < 0.8:
                sql = f"UPDATE t SET n = {value()} WHERE n < {rnd.randrange(-20, 20)}"
            else:
                sql = f"DELETE FROM t WHERE id = {rnd.randrange(next_id + 1)}"
            self.db.execute(sql)
            real.execute(sql)
            if step % 40 == 39:
                for query in queries:
                    self.assertEqual(self.rows(query), real.execute(query).fetchall(), query)

    def test_persists_and_uses_indexes(self):
        self.db.execute("CREATE TABLE u (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        for i in range(500):
            self.db.execute(f"INSERT INTO u VALUES ({i}, 'user{i}')")
        self.reopen()
        self.assertEqual(self.rows("SELECT name FROM u WHERE id = 321"), [("user321",)])
        self.assertIn("USING INDEX pk_u", self.rows("EXPLAIN SELECT * FROM u WHERE id = 321")[0][0])
        self.assertEqual(self.rows("EXPLAIN SELECT * FROM u WHERE name = 'x'"), [("SCAN u",)])

    def test_failed_statement_changes_nothing(self):
        self.db.execute("CREATE TABLE u (id INTEGER PRIMARY KEY)")
        with self.assertRaises(SQLError):
            self.db.execute("INSERT INTO u VALUES (1), (2), (1)")
        self.assertEqual(self.rows("SELECT * FROM u"), [])

    def test_transactions(self):
        self.db.execute("CREATE TABLE u (n INTEGER)")
        self.db.execute("BEGIN")
        self.db.execute("INSERT INTO u VALUES (1)")
        self.db.execute("ROLLBACK")
        self.db.execute("BEGIN")
        self.db.execute("INSERT INTO u VALUES (2)")
        self.db.execute("COMMIT")
        self.db.execute("BEGIN")
        self.db.execute("INSERT INTO u VALUES (3)")  # never committed
        self.reopen()
        self.assertEqual(self.rows("SELECT n FROM u"), [(2,)])

    def test_errors_are_reported(self):
        self.db.execute("CREATE TABLE u (n INTEGER)")
        for bad in ("SELEC 1", "SELECT x FROM u", "SELECT * FROM nope", "INSERT INTO u VALUES ('a')",
                    "COMMIT", "SELECT n, COUNT(*) FROM u", "SELECT * FROM u extra junk"):
            with self.assertRaises(SQLError, msg=bad):
                self.db.execute(bad)


class CrashTest(Base):
    def setUp(self):
        super().setUp()
        self.db.execute("CREATE TABLE u (n INTEGER)")

    def test_crash_after_journal_is_recovered(self):
        def crash(file, pages):
            file.write(b"garbage")  # half-written database page
            raise KeyboardInterrupt

        with mock.patch.object(Pager, "_apply", staticmethod(crash)):
            with self.assertRaises(KeyboardInterrupt):
                self.db.execute("INSERT INTO u VALUES (1)")
        self.db.pager.file.close()
        self.db = Database(self.path)
        self.assertEqual(self.rows("SELECT n FROM u"), [(1,)])

    def test_torn_journal_is_ignored(self):
        with open(self.path + ".wal", "wb") as wal:
            wal.write(b"MDBW\x01\x00\x00\x00 torn")
        self.reopen()
        self.assertEqual(self.rows("SELECT n FROM u"), [])
        self.assertFalse(os.path.exists(self.path + ".wal"))


if __name__ == "__main__":
    unittest.main()
