from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from spec import protocol, runner


@unittest.skipUnless(os.name == "posix", "adapter processes require POSIX")
class RunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, _, cases = runner.load_suite(runner.DEFAULT_SUITE)
        _, cls.case = cases["state.storage-log-success"]

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.suite = self.root / "fixtures"

    def write_suite(self, *cases):
        self.suite.mkdir()
        runner.write_suite(
            self.suite,
            self.manifest["baseline"],
            {"cases/test.json": list(cases)} if cases else {},
        )

    def cli(self, *args):
        stderr = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            code = runner.main(args)
        return code, stderr.getvalue()

    def check(self, *args):
        return self.cli("check", "--suite", str(self.suite), *args)

    def successful_adapter(self):
        request = json.dumps(self.case["request"])
        response = json.dumps({"version": 1, "result": self.case["expected"]})
        return (
            "--adapter", sys.executable, "-c",
            "import json, pathlib, sys\n"
            "assert list(pathlib.Path.cwd().iterdir()) == []\n"
            f"assert json.load(sys.stdin) == json.loads({request!r})\n"
            f"print({response!r})",
        )

    def test_input_only_and_external_adapter(self):
        self.write_suite(self.case)
        self.assertEqual(self.check(*self.successful_adapter()), (0, ""))

    def test_gas_output_and_state_mismatches_are_errors(self):
        for field, expected_patch, diagnostic in (
            ("gas", {"used": 0}, "$.gas.used"),
            ("output", "0x", "$.output"),
            ("state", {}, "$.state."),
        ):
            with self.subTest(field=field), tempfile.TemporaryDirectory(dir=self.root) as scratch:
                self.suite = Path(scratch) / "fixtures"
                mutation = deepcopy(self.case)
                if field == "gas":
                    mutation["expected"]["gas"].update(expected_patch)
                else:
                    mutation["expected"][field] = expected_patch
                self.write_suite(mutation)
                code, error = self.check(*self.successful_adapter())
                self.assertEqual(code, 1)
                self.assertIn(diagnostic, error)

    def test_empty_suite_fails(self):
        self.write_suite()
        code, error = self.check()
        self.assertEqual(code, 1)
        self.assertIn("empty suite", error)

    def test_filter_miss_fails(self):
        self.write_suite(self.case)
        code, error = self.check("--filter", "no-such-*")
        self.assertEqual(code, 1)
        self.assertIn("no matching cases", error)

    def test_filter_does_not_hide_unknown_fork(self):
        invalid = deepcopy(self.case)
        invalid["id"] = "state.unknown-fork"
        invalid["request"]["fork"] = "unknown"
        self.write_suite(self.case, invalid)
        code, error = self.check("--filter", self.case["id"])
        self.assertEqual(code, 1)
        self.assertIn(".fork: unknown", error)

    def test_duplicate_id_fails(self):
        self.write_suite(self.case, self.case)
        code, error = self.check()
        self.assertEqual(code, 1)
        self.assertIn("duplicate case ID", error)

    def test_unknown_nested_input_field_fails(self):
        invalid = deepcopy(self.case)
        invalid["request"]["input"]["tx"]["gaas"] = 21000
        self.write_suite(invalid)
        code, error = self.check()
        self.assertEqual(code, 1)
        self.assertIn("unknown fields ['gaas']", error)

    def test_hash_mismatch_fails(self):
        self.write_suite(self.case)
        with (self.suite / "cases/test.json").open("ab") as changed:
            changed.write(b"\n")
        code, error = self.check()
        self.assertEqual(code, 1)
        self.assertIn("SHA-256 mismatch", error)

    def test_missing_or_invalid_result_and_nonzero_exit_fail(self):
        self.write_suite(self.case)
        for source, diagnostic in (
            ("pass", "adapter stdout"),
            ("print('{}')", "missing fields"),
            ('print(\'{"version":1,"version":1}\')', "duplicate JSON key"),
            ("import sys; sys.exit(9)", "adapter exited 9"),
        ):
            with self.subTest(source=source):
                code, error = self.check("--adapter", sys.executable, "-c", source)
                self.assertEqual(code, 1)
                self.assertIn(diagnostic, error)

    def test_timeout_kills_wrapped_child_even_after_wrapper_exits(self):
        self.write_suite(self.case)
        ran = self.root / "child-started"
        completed = self.root / "child-completed"
        child = (
            "from pathlib import Path\n"
            "import os, time\n"
            f"Path({str(ran)!r}).write_text(str(os.getpid()))\n"
            "time.sleep(1)\n"
            f"Path({str(completed)!r}).touch()\n"
        )
        wrapper = (
            "import subprocess, sys\n"
            f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
        )
        started = time.monotonic()
        code, error = self.check("--timeout", "0.5", "--adapter", sys.executable, "-c", wrapper)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(code, 1)
        self.assertIn("timed out", error)
        pid = ran.read_text()
        status = subprocess.run(
            ["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True, check=False,
        ).stdout.strip()
        # An orphan can briefly be a zombie until the OS reaps it.
        self.assertTrue(not status or status.startswith("Z"), status)
        time.sleep(0.65)
        self.assertFalse(completed.exists())

    def test_record_is_exclusive_and_source_stays_unchanged(self):
        self.write_suite(self.case)
        source = (self.suite / "manifest.json").read_bytes()
        golden = (self.suite / "cases/test.json").read_bytes()
        candidates = self.root / "candidates"
        with patch.object(runner, "CANDIDATES", candidates):
            args = ("record", "test-review", "--suite", str(self.suite), *self.successful_adapter())
            self.assertEqual(self.cli(*args), (0, ""))
            self.assertEqual(self.cli(*args)[0], 1)
            self.assertEqual(self.cli("record", "../fixtures", "--suite", str(self.suite),
                                      *self.successful_adapter())[0], 1)
        capture = json.loads((candidates / "test-review/capture.json").read_bytes())
        self.assertEqual(capture["source_manifest_sha256"], runner.digest(source))
        self.assertEqual((self.suite / "manifest.json").read_bytes(), source)
        self.assertEqual((self.suite / "cases/test.json").read_bytes(), golden)

    def test_sequence_rejects_missing_steps(self):
        _, _, cases = runner.load_suite(runner.DEFAULT_SUITE)
        _, case = cases["sequences.transient-storage-clears-next-transaction"]
        with self.assertRaisesRegex(protocol.SpecError, "result count"):
            protocol.response({"version": 1, "result": {"steps": case["expected"]["steps"][:1]}},
                              case["request"], "test")
