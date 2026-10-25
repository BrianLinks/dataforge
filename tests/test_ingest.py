import json
import os
import tempfile
import unittest
from pathlib import Path

from dataforge.errors import IngestError, PathSecurityError
from dataforge.ingest import Quarantined, chunked, file_sha256, open_source, safe_path, write_csv
from dataforge.ingest.readers import detect_delimiter, detect_encoding
from tests.props import forall


class IngestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, name, text, encoding="utf-8"):
        p = self.dir / name
        p.write_bytes(text.encode(encoding))
        return p


class CsvTests(IngestBase):
    def test_reads_rows_and_quarantines_ragged_lines(self):
        p = self.write("a.csv", "id,name\n1,ann\n2\n3,cy\n\n4,di,extra\n")
        src = open_source(p)
        rows = list(src.rows())
        self.assertEqual([r.data["id"] for r in rows], ["1", "3"])
        self.assertEqual(src.rows_quarantined, 2)
        self.assertEqual(src.columns, ["id", "name"])
        reasons = [q.reason for q in src.quarantine_sample]
        self.assertTrue(all("expected 2 columns" in r for r in reasons))

    def test_delimiter_and_encoding_detection(self):
        p = self.write("b.csv", "id;name\n1;Zoë\n2;Ünal\n", "latin-1")
        src = open_source(p)
        self.assertEqual(src.encoding, "latin-1")
        self.assertEqual(list(src.rows())[0].data["name"], "Zoë")
        self.assertEqual(detect_delimiter("a|b|c\n1|2|3\n"), "|")

    def test_bom_and_tsv(self):
        p = self.write("c.tsv", "\ufeffid\tv\n1\tx\n")
        self.assertEqual(detect_encoding(p), "utf-8-sig")
        self.assertEqual(list(open_source(p).rows())[0].data, {"id": "1", "v": "x"})

    def test_quoted_newlines_survive(self):
        p = self.write("d.csv", 'id,note\n1,"line1\nline2"\n')
        (row,) = list(open_source(p).rows())
        self.assertEqual(row.data["note"], "line1\nline2")

    def test_errors(self):
        with self.assertRaisesRegex(IngestError, "not found"):
            open_source(self.dir / "nope.csv")
        with self.assertRaisesRegex(IngestError, "empty"):
            open_source(self.write("e.csv", ""))
        with self.assertRaisesRegex(IngestError, "duplicate column"):
            list(open_source(self.write("f.csv", "a,a\n1,2\n")).rows())
        with self.assertRaisesRegex(IngestError, "extension"):
            open_source(self.write("g.xyz", "a"))
        with self.assertRaisesRegex(IngestError, "unsupported format"):
            open_source(self.write("h.csv", "a"), fmt="xml")


class JsonTests(IngestBase):
    def test_jsonl_quarantine(self):
        p = self.write("a.jsonl", '{"a":1}\nnot json\n[1,2]\n\n{"a":2,"b":3}\n')
        src = open_source(p)
        rows = list(src.rows())
        self.assertEqual([r.data for r in rows], [{"a": 1}, {"a": 2, "b": 3}])
        self.assertEqual(src.rows_quarantined, 2)
        self.assertEqual(src.columns, ["a", "b"])

    def test_json_array_streaming_across_block_boundaries(self):
        records = [{"id": i, "txt": "x" * (i % 50), "nested": {"k": [i, i + 1]}} for i in range(3000)]
        p = self.write("a.json", json.dumps(records, indent=1))
        self.assertGreater(p.stat().st_size, 1 << 16)  # forces several refills
        got = [r.data for r in open_source(p).rows()]
        self.assertEqual(got, records)

    def test_json_array_with_non_objects_and_numbers_at_boundary(self):
        body = ",".join(["1234567890"] * 20000)
        p = self.write("b.json", "[" + body + "]")
        src = open_source(p)
        recs = list(src.records())
        self.assertEqual(len(recs), 20000)
        self.assertTrue(all(isinstance(r, Quarantined) for r in recs))

    def test_json_errors(self):
        with self.assertRaisesRegex(IngestError, "array"):
            list(open_source(self.write("c.json", '{"a":1}')).rows())
        with self.assertRaisesRegex(IngestError, "invalid JSON|unexpected end"):
            list(open_source(self.write("d.json", '[{"a":1},{"a":')).rows())
        with self.assertRaisesRegex(IngestError, "expected ','"):
            list(open_source(self.write("e.json", '[{"a":1} {"a":2}]')).rows())

    def test_empty_array(self):
        self.assertEqual(list(open_source(self.write("f.json", "[]")).rows()), [])


class HostileInputTests(IngestBase):
    def test_oversized_csv_field_is_a_clean_error(self):
        import csv as _csv
        size = _csv.field_size_limit() + 10
        p = self.write("big.csv", "a,b\n1," + "x" * size + "\n")
        with self.assertRaisesRegex(IngestError, "cannot parse CSV near record 1"):
            list(open_source(p).records())

    def test_deeply_nested_jsonl_line_is_quarantined_not_a_crash(self):
        p = self.write("deep.jsonl", '{"a": 1}\n' + "[" * 100_000 + "]" * 100_000 + '\n{"a": 2}\n')
        src = open_source(p)
        rows = list(src.rows())
        self.assertEqual([r.data["a"] for r in rows], [1, 2])
        self.assertEqual(src.rows_quarantined, 1)
        self.assertIn("nested too deeply", src.quarantine_sample[0].reason)

    def test_deeply_nested_json_array_is_a_clean_error(self):
        p = self.write("deep.json", "[" + "[" * 100_000 + "]" * 100_000 + "]")
        with self.assertRaises(IngestError):
            list(open_source(p).records())


class MiscTests(IngestBase):
    def test_safe_path(self):
        self.assertEqual(safe_path(self.dir, "x/y.csv"), (self.dir / "x/y.csv").resolve())
        with self.assertRaises(PathSecurityError):
            safe_path(self.dir, "../etc/passwd")
        with self.assertRaises(PathSecurityError):
            safe_path(self.dir, "/etc/passwd")

    def test_symlink_escape_blocked(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(lambda: os.rmdir(outside))
        link = self.dir / "link"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("creating symlinks needs extra privileges on this platform")
        with self.assertRaises(PathSecurityError):
            safe_path(self.dir, "link/file.csv")

    def test_hash_changes_with_content(self):
        a = self.write("a.txt", "one")
        h1 = file_sha256(a)
        a.write_text("two", encoding="utf-8")
        self.assertNotEqual(h1, file_sha256(a))

    def test_chunked_property(self):
        def prop(case):
            items, size = case
            chunks = list(chunked(items, size))
            self.assertEqual([x for c in chunks for x in c], items)
            self.assertTrue(all(len(c) == size for c in chunks[:-1]))

        forall(lambda r: ([r.random() for _ in range(r.randint(0, 100))], r.randint(1, 17)), prop)
        with self.assertRaises(ValueError):
            list(chunked([1], 0))

    def test_csv_write_read_round_trip_property(self):
        def prop(rows):
            p = self.dir / "rt.csv"
            if not rows:
                return
            write_csv(p, ["a", "b"], rows)
            back = [r.data for r in open_source(p, fmt="csv", delimiter=",").rows()]
            self.assertEqual(back, [{"a": str(r["a"]), "b": r["b"]} for r in rows])

        alphabet = 'abc ,"\n;é'
        forall(
            lambda r: [
                {"a": r.randint(0, 999), "b": "".join(r.choice(alphabet) for _ in range(r.randint(1, 8)))}
                for _ in range(r.randint(0, 20))
            ],
            prop, runs=100,
        )


if __name__ == "__main__":
    unittest.main()
