from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from textwrap import dedent
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from spec import protocol, runner


@unittest.skipUnless(os.name == "posix", "adapter processes require POSIX")
class RunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, _, cls.cases = runner.load_suite(runner.DEFAULT_SUITE)
        _, cls.case = cls.cases["state.storage-log-success"]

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

    def reference_wrapper(self, *, rewrite_request="", rewrite_response=""):
        self.assertTrue(runner.REFERENCE.is_file(), "run make build before the adapter tests")
        source = (
            "import json, subprocess, sys\n"
            "request = json.load(sys.stdin)\n"
            + dedent(rewrite_request)
            + "response = json.loads(subprocess.check_output(\n"
            "    [sys.argv[1]], input=json.dumps(request).encode()))\n"
            + dedent(rewrite_response)
            + "print(json.dumps(response))\n"
        )
        return "--adapter", sys.executable, "-c", source, str(runner.REFERENCE)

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

    def test_record_canonicalizes_results_from_adapters_with_opposite_key_order(self):
        _, _, cases = runner.load_suite(runner.DEFAULT_SUITE)
        sequence = cases["sequences.oracle-update-reprices-next-transaction"][1]
        self.write_suite(sequence, self.case)
        case_file = "cases/test.json"
        original = (self.suite / case_file).read_bytes()
        candidates = self.root / "candidates"
        reverse_adapter = self.reference_wrapper(rewrite_response="""\
            def reverse_objects(value):
                if isinstance(value, dict):
                    return {key: reverse_objects(value[key]) for key in reversed(value)}
                if isinstance(value, list):
                    return [reverse_objects(item) for item in value]
                return value

            original = response["result"]
            response["result"] = reverse_objects(original)
            assert json.dumps(original) != json.dumps(response["result"])
        """)
        with patch.object(runner, "CANDIDATES", candidates):
            self.assertEqual(self.cli("record", "baseline", "--suite", str(self.suite),
                                      "--adapter", str(runner.REFERENCE)), (0, ""))
            self.assertEqual(self.cli("record", "reversed", "--suite", str(self.suite),
                                      *reverse_adapter), (0, ""))

        baseline = candidates / "baseline"
        reversed_candidate = candidates / "reversed"
        self.assertEqual((reversed_candidate / case_file).read_bytes(),
                         (baseline / case_file).read_bytes())
        self.assertEqual((reversed_candidate / "manifest.json").read_bytes(),
                         (baseline / "manifest.json").read_bytes())
        self.assertEqual((self.suite / case_file).read_bytes(), original)
        _, _, recorded = runner.load_suite(reversed_candidate)
        self.assertEqual(list(recorded), [sequence["id"], self.case["id"]])
        for case in (sequence, self.case):
            captured = recorded[case["id"]][1]
            self.assertEqual(captured, case)
            self.assertEqual(json.dumps(captured["request"]), json.dumps(case["request"]))
            self.assertEqual(json.dumps(captured["expected"]),
                             json.dumps(case["expected"], sort_keys=True))

    def assert_mutant_rejected(self, filter_pattern, failing_cases, rewrite="", *,
                               rewrite_response=""):
        self.assertEqual(self.cli("check", "--filter", filter_pattern), (0, ""))
        code, error = self.cli("check", "--filter", filter_pattern,
                               *self.reference_wrapper(rewrite_request=rewrite,
                                                       rewrite_response=rewrite_response))
        self.assertEqual(code, 1)
        failures = [line for line in error.splitlines() if line.startswith("FAIL ")]
        self.assertEqual(len(failures), len(failing_cases), error)
        for case_id in failing_cases:
            self.assertIn(f"FAIL {case_id}: $.", error)
        return error

    def test_check_rejects_tsuki_v2_adapter_without_ripemd(self):
        failing_cases = [
            f"precompiles.ripemd-{size}-bytes-{boundary}-tsuki-v2"
            for size in (0, 1, 32) for boundary in ("exact-gas", "gas-short")
        ]
        self.assert_mutant_rejected("precompiles.ripemd-*-tsuki-v2", failing_cases, """\
            if (request["fork"] == "tsukiV2" and request["kind"] == "transaction"
                    and request["input"]["tx"]["to"] == "0x" + "00" * 19 + "03"):
                request["fork"] = "galileo"
        """)

    def test_check_rejects_adapter_changing_eth_transfer_overflow_balances(self):
        filter_pattern = "eth-transfer.*"
        self.assertEqual(self.cli("check", "--filter", filter_pattern), (0, ""))
        overflow_cases = [
            f"eth-transfer.receiver-overflow-by-one-{fork}"
            for fork in ("galileo", "tsuki", "tsuki-v2")
        ]
        for mutation, address_field, balance in (
            ("wrap receiver", "to", "total % (maximum + 1)"),
            ("saturate receiver", "to", "maximum"),
            ("refund sender value", "caller", 'int(state[caller]["balance"]) + value'),
        ):
            with self.subTest(mutation=mutation):
                adapter = self.reference_wrapper(rewrite_response=f"""\
                    data = request["input"]
                    tx = data["tx"]
                    caller, receiver = tx["caller"], tx["to"]
                    value = int(tx["value"])
                    total = int(data["pre_state"][receiver]["balance"]) + value
                    maximum = 2**256 - 1
                    if caller != receiver and total > maximum:
                        state = response["result"]["state"]
                        state[tx[{address_field!r}]]["balance"] = str({balance})
                """)
                code, error = self.cli("check", "--filter", filter_pattern, *adapter)
                self.assertEqual(code, 1, error)
                failures = [line for line in error.splitlines() if line.startswith("FAIL ")]
                self.assertEqual(len(failures), len(overflow_cases), error)
                for case_id in overflow_cases:
                    _, case = self.cases[case_id]
                    address = case["request"]["input"]["tx"][address_field]
                    self.assertIn(f"FAIL {case_id}: $.state.{address}.balance: expected ", error)

    def test_check_rejects_adapter_refunding_value_on_call_overflow(self):
        failing = [f"value-call.overflow-{fork}" for fork in ("galileo", "tsuki", "tsuki-v2")]
        error = self.assert_mutant_rejected("value-call.overflow-*", failing, rewrite_response="""\
            tx = request["input"]["tx"]
            result = response["result"]
            if result["status"] == "success":
                code = result["state"][tx["to"]]["code"]
                value = int(code[len("0x5f5f5f5f60"):len("0x5f5f5f5f60") + 2], 16)
                caller = result["state"][tx["to"]]
                caller["balance"] = str(int(caller["balance"]) + value)
        """)
        for case_id in failing:
            address = self.cases[case_id][1]["request"]["input"]["tx"]["to"]
            self.assertIn(f"FAIL {case_id}: $.state.{address}.balance: expected ", error)

    def test_check_rejects_adapter_refunding_child_gas_on_call_overflow(self):
        failing = [f"value-call.{variant}-{fork}"
                   for variant in ("overflow", "overflow-revert")
                   for fork in ("galileo", "tsuki", "tsuki-v2")]
        error = self.assert_mutant_rejected("value-call.overflow-*", failing, rewrite_response="""\
            data = request["input"]
            result = response["result"]
            # Pretend the child overflow returns all gas like a REVERT.
            returned_gas = 12000 + 2300
            for field in ("spent", "used"):
                result["gas"][field] -= returned_gas
            payer = result["state"][data["tx"]["caller"]]
            beneficiary = result["state"][data["block"]["beneficiary"]]
            payer["balance"] = str(int(payer["balance"]) + returned_gas)
            beneficiary["balance"] = str(int(beneficiary["balance"]) - returned_gas)
        """)
        for case_id in failing:
            self.assertIn(f"FAIL {case_id}: $.gas.spent: expected ", error)

    def test_check_rejects_adapter_debiting_value_on_create_overflow(self):
        failing = [f"value-create.opcode-overflow-{fork}"
                   for fork in ("galileo", "tsuki", "tsuki-v2")]
        error = self.assert_mutant_rejected("value-create.opcode-overflow-*", failing,
                                            rewrite_response="""\
            result = response["result"]
            if result["status"] == "success":
                creator = result["state"][request["input"]["tx"]["to"]]
                creator["balance"] = str(int(creator["balance"]) - 7)
        """)
        for case_id in failing:
            address = self.cases[case_id][1]["request"]["input"]["tx"]["to"]
            self.assertIn(f"FAIL {case_id}: $.state.{address}.balance: expected ", error)

    def test_check_rejects_adapter_preserving_created_code_and_nonce_after_revert(self):
        failing = [f"value-create.opcode-exact-revert-{fork}"
                   for fork in ("galileo", "tsuki", "tsuki-v2")]
        error = self.assert_mutant_rejected("value-create.opcode-exact-revert-*", failing,
                                            rewrite_response="""\
            result = response["result"]
            target = "0x" + result["output"][-40:]
            result["state"][target].update(nonce=1, code="0x00")
        """)
        for case_id in failing:
            address = "0x" + self.cases[case_id][1]["expected"]["output"][-40:]
            self.assertIn(f"FAIL {case_id}: $.state.{address}.code: expected ", error)

    def test_check_rejects_adapter_wrapping_or_saturating_beneficiary_balance(self):
        failing = [f"beneficiary.{variant}-overflow-{fork}"
                   for variant in ("gas", "mixed", "revert")
                   for fork in ("galileo", "tsuki", "tsuki-v2")]
        for balance in (0, 2**256 - 1):
            with self.subTest(balance=balance):
                error = self.assert_mutant_rejected(
                    "beneficiary.*-overflow-*", failing, rewrite_response=f"""\
                    beneficiary = request["input"]["block"]["beneficiary"]
                    response["result"]["state"][beneficiary]["balance"] = {str(balance)!r}
                """)
                for case_id in failing:
                    address = self.cases[case_id][1]["request"]["input"]["block"]["beneficiary"]
                    self.assertIn(f"FAIL {case_id}: $.state.{address}.balance: expected ", error)

    def test_check_rejects_adapter_bypassing_nonce_validation(self):
        self.assert_mutant_rejected("validation.nonce-*",
                                    ("validation.nonce-high", "validation.nonce-low"), """\
            data = request["input"]
            tx = data["tx"]
            tx["nonce"] = data["pre_state"][tx["caller"]]["nonce"]
        """)

    def test_check_rejects_adapter_bypassing_base_fee_validation(self):
        self.assert_mutant_rejected("validation.underpriced", ("validation.underpriced",), """\
            request["input"]["block"]["base_fee"] = 0
        """)

    def test_sequence_rejects_missing_steps(self):
        _, _, cases = runner.load_suite(runner.DEFAULT_SUITE)
        _, case = cases["sequences.transient-storage-clears-next-transaction"]
        with self.assertRaisesRegex(protocol.SpecError, "result count"):
            protocol.response({"version": 1, "result": {"steps": case["expected"]["steps"][:1]}},
                              case["request"], "test")
