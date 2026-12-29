from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'research'))
import bird_eval as b


class BirdEvaluationTests(unittest.TestCase):
    def test_strict_ex_ignores_row_order_duplicates_but_not_columns_or_float_error(self):
        self.assertEqual(b.strict_ex([(2,),(1,),(1,)],[(1,),(2,)]),1)
        self.assertEqual(b.strict_ex([(1,2)],[(2,1)]),0)
        self.assertEqual(b.strict_ex([(.1,)],[((.1+.00001),)]),0)

    def test_executor_rejects_writes_attach_and_side_effect_functions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'data.sqlite'
            with sqlite3.connect(path) as db:db.execute('CREATE TABLE x(a INTEGER)');db.execute('INSERT INTO x VALUES (1)')
            before=path.read_bytes()
            self.assertEqual(b.read_only_query(path,'SELECT SUM(a) FROM x'),[(1,)])
            for sql in ("INSERT INTO x VALUES(2)","DROP TABLE x","ATTACH DATABASE ':memory:' AS other","PRAGMA writable_schema=ON","SELECT load_extension('x')","SELECT writefile('x','y')"):
                with self.assertRaises(sqlite3.DatabaseError):b.read_only_query(path,sql)
            self.assertEqual(path.read_bytes(),before)

    def test_query_timeout_and_result_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'data.sqlite';sqlite3.connect(path).close()
            sql='WITH RECURSIVE x(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM x) SELECT SUM(n) FROM x'
            with self.assertRaises(sqlite3.OperationalError):b.read_only_query(path,sql,seconds=.01)
            with self.assertRaises(ValueError):b.read_only_query(path,'SELECT 1 UNION ALL SELECT 2',max_rows=1)


if __name__=='__main__':unittest.main()
