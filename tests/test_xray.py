"""Check inferred facts against the real Repo Radar source."""

import ast
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from radar.xray import build_graph
from radar.xray import graph

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "75872ac999ab2c5b10afb4642ba4861fcf90c940"


class XrayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = build_graph("Nextoz/repo-radar", COMMIT, ROOT)

    def test_imports_link_to_existing_files_and_import_source_lines(self):
        edges = {(edge["from"], edge["to"]): edge for edge in self.result["edges"]}
        for pair in [("radar/__main__.py", "radar/cli.py"), ("radar/cli.py", "radar/collect.py"),
                     ("radar/collect.py", "radar/github.py"), ("scripts/capture_fixtures.py", "radar/github.py")]:
            self.assertIn(pair, edges)
        for edge in edges.values():
            tree = ast.parse((ROOT / edge["from"]).read_bytes())
            import_lines = {node.lineno for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))}
            self.assertLessEqual(set(edge["lines"]), import_lines, edge)
            self.assertTrue((ROOT / edge["to"]).is_file(), edge)

    def test_module_and_symbol_usage_lines_follow_real_source(self):
        edges = {(edge["from"], edge["to"]): edge for edge in self.result["edges"]}
        symbols = {(row["name"], row["type"]): row for row in edges["radar/cli.py", "radar/collect.py"]["symbols"]}
        definition = symbols["collect", "function"]
        lines = (ROOT / "radar/cli.py").read_text(encoding="utf-8").splitlines()
        expected = [number for number, line in enumerate(lines, 1) if "collector.collect(" in line]
        self.assertEqual(definition["used_at"], expected)
        self.assertTrue(expected)
        imports = {row["name"]: row for row in edges["radar/__main__.py", "radar/cli.py"]["symbols"]}
        self.assertEqual(imports["main"]["type"], "function")
        self.assertTrue(imports["main"]["used_at"])

    def test_external_imports_entry_points_and_deterministic_output(self):
        external = {row["name"]: row for row in self.result["external"]}
        self.assertEqual(external["urllib"]["group"], "stdlib")
        self.assertIn("radar/github.py", external["urllib"]["imported_by"])
        files = {row["path"]: row for row in self.result["files"]}
        self.assertEqual(files["radar/__main__.py"]["entry_point"], "module-main")
        self.assertEqual(files["scripts/capture_fixtures.py"]["entry_point"], "main-guard")
        self.assertEqual(json.dumps(self.result), json.dumps(build_graph("Nextoz/repo-radar", COMMIT, ROOT)))

    def test_source_file_budget_stops_the_scan(self):
        with patch.object(graph, "MAX_FILES", 1):
            result = build_graph("Nextoz/repo-radar", COMMIT, ROOT)
        self.assertTrue(result["limits"]["truncated"])
        self.assertEqual(len(result["files"]), 1)

    def test_requires_full_commit_and_normal_repo_name(self):
        with self.assertRaisesRegex(ValueError, "full lowercase Git SHA"):
            build_graph("Nextoz/repo-radar", "main", ROOT)
        with self.assertRaisesRegex(ValueError, "owner/repository"):
            build_graph("Nextoz/..", COMMIT, ROOT)
