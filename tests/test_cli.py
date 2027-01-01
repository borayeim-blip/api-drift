import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from api_drift.cli import (
    DriftError, compare, infer, make_snapshot, snapshot_schema,
    validate_limits, format_report, report,
)


def changes(before, after):
    return compare(infer(before), infer(after))


class Shapes(unittest.TestCase):
    def test_numbers_and_booleans(self):
        self.assertEqual(changes(1, 0.5), [])
        self.assertEqual(changes(True, 1)[0]["kind"], "types_changed")

    def test_removed_added_and_nested_types(self):
        result = changes({"a": 1, "b": {"x": True}}, {"b": {"x": None}, "c": 1})
        self.assertEqual([(c["path"], c["kind"]) for c in result], [("/a", "key_removed"), ("/c", "key_added"), ("/b/x", "types_changed")])

    def test_union_optional(self):
        result = changes([{"x": 1}, {"x": 2}], [{"x": 3}, {}])
        self.assertEqual(result[0]["kind"], "key_became_optional")
        self.assertEqual(result[0]["path"], "/*/x")

    def test_optional_becomes_required(self):
        result = changes([{"x": 1}, {}], [{"x": 3}])
        self.assertEqual(result[0]["severity"], "info")

    def test_array_order_ignored(self):
        self.assertEqual(changes([1, "x", True], [True, "y", 2]), [])

    def test_new_array_type_is_breaking(self):
        self.assertEqual(changes([1], [1, "x"])[0]["severity"], "breaking")

    def test_empty_arrays_unknown(self):
        self.assertEqual(changes([], [1])[0]["severity"], "info")
        self.assertEqual(changes([1], [])[0]["kind"], "array_items_unobserved")
        self.assertEqual(changes([], []), [])

    def test_object_array_root_change(self):
        result = changes({}, [])
        self.assertEqual(result[0]["path"], "")
        self.assertEqual(result[0]["severity"], "breaking")

    def test_pointer_escaped(self):
        self.assertEqual(changes({"a~/b": 1}, {})[0]["path"], "/a~0~1b")

    def test_value_privacy_and_snapshot_roundtrip(self):
        sample = {"a": "TOP_SECRET", "b": 49819723}
        snap = make_snapshot(sample)
        self.assertNotIn("TOP_SECRET", json.dumps(snap))
        self.assertNotIn("49819723", json.dumps(snap))
        self.assertEqual(snapshot_schema(snap), infer(sample))

    def test_invalid_snapshot_rejected(self):
        for bad in ({}, {"format": "api-drift/v1", "schema": {"number": "raw secret"}}, {"format": "api-drift/v1", "schema": {"object": {"required": ["missing"], "properties": {}}}}):
            with self.assertRaises(DriftError):
                snapshot_schema(bad)

    def test_markdown_no_markup_injection(self):
        output = format_report(report(changes({}, {"<script>|\n`": "secret"})), "markdown")
        for raw in ("<script>", "secret", "|\n`"):
            self.assertNotIn(raw, output)
        self.assertIn("&lt;script&gt;", output)

    def test_depth(self):
        value = 1
        for _ in range(50):
            value = [value]
        with self.assertRaises(DriftError):
            validate_limits(value)


class InstalledCLI(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.response = self.base / "response.json"
        self.response.write_text('{"user":{"name":"VERY_SECRET","count":842219}}', encoding="utf-8")
        self.snap = self.base / "baseline.json"

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args, input=None):
        return subprocess.run([sys.executable, "-m", "api_drift", *map(str, args)], cwd=self.base, input=input, text=True, capture_output=True, timeout=20)

    def create_snap(self):
        result = self.run_cli("snapshot", self.response, "-o", self.snap)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("VERY_SECRET", self.snap.read_text())

    def test_cli_version(self):
        self.assertEqual(self.run_cli("--version").stdout.strip(), "0.1.0")

    def test_compatible_and_breaking_exit_codes(self):
        self.create_snap()
        ok = self.run_cli("compare", self.snap, "-", input='{"user":{"name":"NEW_SECRET","count":1,"new":true}}')
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout)["counts"]["nonbreaking"], 1)
        bad = self.run_cli("compare", self.snap, "-", input='{"user":{"name":801177}}')
        self.assertEqual(bad.returncode, 1, bad.stderr)
        self.assertEqual(json.loads(bad.stdout)["counts"]["breaking"], 2)
        self.assertNotIn("801177", bad.stdout)

    def test_compare_snapshot(self):
        self.create_snap()
        result = self.run_cli("compare", self.snap, self.snap, "--current-snapshot")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["changes"], [])

    def test_no_overwrite(self):
        original = self.response.read_bytes()
        result = self.run_cli("snapshot", self.response, "-o", self.response)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.response.read_bytes(), original)

    def test_bad_input_private_diagnostic(self):
        for invalid in ('{"private-token":"RAW_SECRET",}', '{"a":1,"a":2}', '[NaN]', '[1e9999]'):
            result = self.run_cli("snapshot", "-", input=invalid)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("RAW_SECRET", result.stderr)
            self.assertEqual(result.stdout, "")

    def test_file_size(self):
        self.response.write_bytes(b" " * (5 * 1024 * 1024 + 1))
        result = self.run_cli("snapshot", self.response)
        self.assertEqual(result.returncode, 2)
        self.assertIn("5 MiB", result.stderr)

    def test_wrong_snapshot_format(self):
        result = self.run_cli("compare", self.response, self.response)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("VERY_SECRET", result.stderr)

    def test_markdown_output_file(self):
        self.create_snap()
        dest = self.base / "report.md"
        result = self.run_cli("compare", self.snap, "-", "--format", "markdown", "-o", dest, input="{}")
        self.assertEqual(result.returncode, 1)
        self.assertIn("# API Drift report", dest.read_text())
        self.assertNotIn("VERY_SECRET", dest.read_text())


if __name__ == "__main__":
    unittest.main()
