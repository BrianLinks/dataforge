import json
import tempfile
import unittest
from pathlib import Path

from dataforge.compare import CompareError, compare_sources, summarize
from tests.props import forall


class CompareTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def csv(self, name, header, rows):
        p = self.dir / name
        p.write_text(header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
        return str(p)

    def test_added_removed_changed_unchanged(self):
        old = self.csv("o.csv", "id,name,qty", ["1,a,5", "2,b,6", "3,c,7", "4,d,8"])
        new = self.csv("n.csv", "id,name,qty", ["1,a,5", "2,b,60", "4,d,8", "5,e,9"])
        r = compare_sources(old, new, ["id"])
        self.assertEqual((r.added, r.removed, r.changed, r.unchanged), (1, 1, 1, 2))
        self.assertEqual(r.added_sample, [("5",)])
        self.assertEqual(r.removed_sample, [("3",)])
        self.assertEqual(r.changes_by_column, {"qty": 1})
        (c,) = r.change_sample
        self.assertEqual((c.key, c.column, c.old, c.new), (("2",), "qty", "6", "60"))
        self.assertFalse(r.identical)

    def test_identical_and_whitespace_null_normalisation(self):
        old = self.csv("o.csv", "id,v", ["1, x ", "2,"])
        new = self.csv("n.csv", "id,v", ["1,x", "2,NULL"])
        self.assertTrue(compare_sources(old, new, ["id"]).identical)

    def test_row_order_does_not_matter(self):
        old = self.csv("o.csv", "id,v", ["1,a", "2,b", "3,c"])
        new = self.csv("n.csv", "id,v", ["3,c", "1,a", "2,b"])
        self.assertTrue(compare_sources(old, new, ["id"]).identical)

    def test_composite_key_ignore_and_columns(self):
        old = self.csv("o.csv", "a,b,v,ts", ["1,x,1,t1", "1,y,2,t1"])
        new = self.csv("n.csv", "a,b,v,ts,extra", ["1,x,1,t2,z", "1,y,3,t2,z"])
        r = compare_sources(old, new, ["a", "b"], ignore=["ts"])
        self.assertEqual((r.changed, r.unchanged), (1, 1))
        self.assertEqual(r.columns_added, ["extra"])
        self.assertEqual(r.changes_by_column, {"v": 1})

    def test_duplicate_keys_use_first_and_are_reported(self):
        old = self.csv("o.csv", "id,v", ["1,a", "1,zzz"])
        new = self.csv("n.csv", "id,v", ["1,a", "1,other"])
        r = compare_sources(old, new, ["id"])
        self.assertEqual((r.duplicate_keys_old, r.duplicate_keys_new, r.unchanged), (1, 1, 1))

    def test_cross_format(self):
        old = self.csv("o.csv", "id,v", ["1,a", "2,b"])
        jl = self.dir / "n.jsonl"
        jl.write_text('{"id": 1, "v": "a"}\n{"id": 2, "v": "B"}\n', encoding="utf-8")
        r = compare_sources(old, str(jl), ["id"])
        self.assertEqual(r.changes_by_column, {"v": 1})

    def test_errors(self):
        a = self.csv("a.csv", "id,v", ["1,a"])
        with self.assertRaisesRegex(CompareError, "at least one key"):
            compare_sources(a, a, [])
        with self.assertRaisesRegex(CompareError, "not found in the new"):
            compare_sources(a, self.csv("b.csv", "x,y", ["1,2"]), ["id"])

    def test_sample_limit_and_summary(self):
        old = self.csv("o.csv", "id,v", [f"{i},a" for i in range(100)])
        new = self.csv("n.csv", "id,v", [f"{i},b" for i in range(100)])
        r = compare_sources(old, new, ["id"], sample=5)
        self.assertEqual(r.changed, 100)
        self.assertEqual(len(r.change_sample), 5)
        text = "\n".join(summarize(r))
        self.assertIn("changed 100", text)
        self.assertIn("most-changed columns: v (100)", text)
        self.assertNotIn("counted over", text)
        json.dumps(r.to_dict())

    def test_column_counts_are_exact_below_limit_and_labelled_above(self):
        old = self.csv("o.csv", "id,v", [f"{i},a" for i in range(100)])
        new = self.csv("n.csv", "id,v", [f"{i},b" for i in range(100)])
        capped = compare_sources(old, new, ["id"], explain_limit=30)
        self.assertEqual((capped.changed, capped.explained_rows, capped.changes_by_column["v"]), (100, 30, 30))
        self.assertIn("first 30 of 100 changed rows", "\n".join(summarize(capped)))

    def test_set_algebra_property(self):
        def gen(rng):
            old = {i: rng.randint(0, 3) for i in rng.sample(range(40), rng.randint(0, 25))}
            new = {i: rng.randint(0, 3) for i in rng.sample(range(40), rng.randint(0, 25))}
            return old, new

        def prop(case):
            old, new = case
            if not old or not new:
                return
            o = self.csv("po.csv", "id,v", [f"{k},{v}" for k, v in old.items()])
            n = self.csv("pn.csv", "id,v", [f"{k},{v}" for k, v in new.items()])
            r = compare_sources(o, n, ["id"])
            self.assertEqual(r.added, len(set(new) - set(old)))
            self.assertEqual(r.removed, len(set(old) - set(new)))
            both = set(old) & set(new)
            self.assertEqual(r.changed, sum(1 for k in both if old[k] != new[k]))
            self.assertEqual(r.unchanged, sum(1 for k in both if old[k] == new[k]))

        forall(gen, prop, runs=60)


if __name__ == "__main__":
    unittest.main()
