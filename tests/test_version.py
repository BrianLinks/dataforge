import re
import unittest
from pathlib import Path

import dataforge


class VersionTests(unittest.TestCase):
    def test_package_and_pyproject_versions_agree(self):
        text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
        declared = re.search(r'^version = "([^"]+)"', text, re.M).group(1)
        self.assertEqual(dataforge.__version__, declared)

    def test_changelog_mentions_current_version(self):
        text = (Path(__file__).resolve().parents[1] / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"[{dataforge.__version__}]", text)


if __name__ == "__main__":
    unittest.main()


class DocsExamplesTests(unittest.TestCase):
    """The JSON examples in docs/CONFIG.md must be accepted by the real parsers."""

    @classmethod
    def blocks(cls):
        import json
        text = (Path(__file__).resolve().parents[1] / "docs" / "CONFIG.md").read_text(encoding="utf-8")
        return [json.loads(b) for b in re.findall(r"```json\n(.*?)```", text, re.S)]

    def test_schema_example_parses(self):
        from dataforge.schema import Schema
        schema = next(b for b in self.blocks() if "fields" in b)
        parsed = Schema.from_dict(schema)
        self.assertEqual(parsed.primary_key, ("order_id",))

    def test_pipeline_example_parses_and_runs(self):
        import tempfile

        from dataforge.pipeline import parse_pipeline, run_pipeline
        pipe = next(b for b in self.blocks() if "steps" in b)
        with tempfile.TemporaryDirectory() as t:
            src = Path(t) / "in.csv"
            rows = ["order_id,email,amount", "1, A@X.COM ,5.5", "1,dup@x.com,6", "2,b@x.com,oops", "3,c@x.com,-1"]
            src.write_text("\n".join(rows) + "\n", encoding="utf-8")
            res = run_pipeline(parse_pipeline(pipe), src, Path(t) / "out.csv")
            self.assertEqual(res.rows_out, 1)
            self.assertIn("a@x.com", (Path(t) / "out.csv").read_text(encoding="utf-8"))
            self.assertIn("550", (Path(t) / "out.csv").read_text(encoding="utf-8"))

    def test_volume_and_aggregate_example_validates_against_the_documented_schema(self):
        import json
        import tempfile

        from dataforge.config import parse_project

        blocks = self.blocks()
        schema = next(b for b in blocks if "fields" in b)
        example = next(b for b in blocks if "aggregates" in b)
        with tempfile.TemporaryDirectory() as t:
            base = Path(t)
            (base / "s.json").write_text(json.dumps(schema), encoding="utf-8")
            (base / "d.csv").write_text("order_id,email,status\n1,a@b.co,new\n", encoding="utf-8")
            dataset = {"name": "o", "path": "d.csv", "schema": "s.json", **example}
            ds = parse_project({"datasets": [dataset]}, base).datasets[0]
            self.assertEqual(ds.volume["max_change_pct"], 40.0)
            self.assertEqual([a.label for a in ds.aggregates], ["count_order_id", "status_kinds", "id_ceiling"])
