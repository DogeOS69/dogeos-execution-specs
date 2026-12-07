"""Arithmetic and state assertions independent of the Rust reference adapter."""

import hashlib
import unittest

from spec import runner


PRECISION = 10**9
ORACLE = "0x5300000000000000000000000000000000000002"


def raw(text):
    return bytes.fromhex(text[2:])


def word(value):
    return f"0x{value:064x}"


def token_count(data):
    return sum(1 if byte == 0 else 4 for byte in raw(data))


class GoldenProperties(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, _, indexed = runner.load_suite(runner.DEFAULT_SUITE)
        cls.cases = {case_id: case for case_id, (_, case) in indexed.items()}

    def test_reference_lock_provenance(self):
        actual = runner.digest((runner.ROOT / "Cargo.lock").read_bytes())
        self.assertEqual(self.manifest["baseline"]["adapter_lock_sha256"], actual)

    def test_hash_precompiles_and_gas(self):
        # Fixed RIPEMD-160 digests also cover Python builds without an OpenSSL RIPEMD provider.
        ripemd = {
            0: "9c1185a5c5e9fc54612808977ee8f548b2258d31",
            1: "f291ba5015df348c80853fa5bb0f7946f5c9e1b3",
            32: "ceabd92651ba5d8b6b26f4723e5eb1d8410e9904",
        }
        for size, known_hash in ripemd.items():
            name = f"precompiles.ripemd-{size}-bytes"
            case = self.cases[name + "-exact-gas"]
            tx = case["request"]["input"]["tx"]
            data = raw(tx["data"])
            result = case["expected"]
            self.assertEqual(len(data), size)
            try:
                calculated = hashlib.new("ripemd160", data).hexdigest()
            except ValueError:
                calculated = known_hash
            self.assertEqual(calculated, known_hash)
            self.assertEqual(result["output"], "0x" + "00" * 12 + calculated)
            cost = 600 + 120 * ((size + 31) // 32)
            intrinsic = 21000 + 4 * token_count(tx["data"])
            self.assertEqual(result["gas"]["used"], intrinsic + cost)
            self.assertEqual(tx["gas_limit"], intrinsic + cost)
            short = self.cases[name + "-gas-short"]
            self.assertEqual(short["request"]["input"]["tx"]["gas_limit"], intrinsic + cost - 1)
            self.assertEqual(short["expected"]["reason"], "precompile_out_of_gas")
        for name in ("ripemd-disabled-galileo", "ripemd-33-bytes-over-limit", "sha256-disabled-shanghai"):
            self.assertEqual(self.cases[f"precompiles.{name}"]["expected"]["reason"], "precompile_error")
        sha = self.cases["precompiles.sha256-active-bernoulli"]
        data = sha["request"]["input"]["tx"]["data"]
        self.assertEqual(sha["expected"]["output"], "0x" + hashlib.sha256(raw(data)).hexdigest())
        self.assertEqual(sha["expected"]["gas"]["used"], 21000 + 4 * token_count(data) + 72)

    def test_successful_l1_fee_arithmetic(self):
        for name, case in self.cases.items():
            request, result = case["request"], case["expected"]
            if request["kind"] != "l1_fee" or result["status"] != "success":
                continue
            with self.subTest(case=name):
                data = request["input"]
                slots = data["oracle_storage"]
                base, overhead, scalar, blob_base, exec_scalar, blob_scalar, threshold, factor = (
                    int(slots.get(word(slot), "0")) for slot in (1, 2, 3, 5, 6, 7, 9, 10)
                )
                fee_per_byte = base * exec_scalar + blob_base * blob_scalar
                size = len(raw(data["rlp"]))
                fork = request["fork"]
                if fork == "bernoulli":
                    expected = (64 + overhead + 4 * token_count(data["rlp"])) * base * scalar // PRECISION
                elif fork == "curie":
                    expected = (base * exec_scalar + size * blob_base * blob_scalar) // PRECISION
                elif fork == "feynman":
                    penalty = factor if int(data["compression_ratio"]) < threshold else PRECISION
                    expected = size * fee_per_byte * penalty // PRECISION**2
                else:
                    compressed = data["compressed_size"]
                    principal = compressed * fee_per_byte
                    expected = (principal + principal * compressed // max(factor, 1)) // PRECISION
                clamp = 2**(96 if fork in ("tsuki", "tsukiV2") else 64) - 1
                self.assertEqual(int(result["fee"]), min(clamp, expected))

    def test_transfer_return_codes_and_atomic_balances(self):
        successful = {
            "absent-galileo", "authorized-exact-gas-and-length",
            "outer-revert", "self-transfer-with-max-balance", "zero-value",
        }
        for name, case in self.cases.items():
            if not name.startswith("transfer."):
                continue
            with self.subTest(case=name):
                scenario = name.split(".")[1]
                result = case["expected"]
                self.assertEqual(result["output"], word(int(scenario in successful)))
                self.assertEqual(result["status"], "revert" if scenario == "outer-revert" else "success")
                data = case["request"]["input"]
                payload = raw(data["tx"]["data"])
                amount = int.from_bytes(payload[64:96], "big")
                sender = "0x" + payload[12:32].hex()
                receiver = "0x" + payload[44:64].hex()
                balances = {key: int(data["pre_state"][key]["balance"]) for key in (sender, receiver)}
                if scenario == "authorized-exact-gas-and-length":
                    balances[sender] -= amount
                    balances[receiver] += amount
                for account, balance in balances.items():
                    self.assertEqual(int(result["state"][account]["balance"]), balance)

        # The wrapper is the same size. Both nested calls spend all gas they receive.
        exact = self.cases["transfer.authorized-exact-gas-and-length"]["expected"]["gas"]["used"]
        short = self.cases["transfer.gas-8999"]["expected"]["gas"]["used"]
        self.assertEqual(exact - short, 1)

    def test_fee_upfront_balance_and_beneficiary(self):
        for name in ("tsuki-boundary-accepted", "tsuki-v2-boundary-rejected",
                     "tsuki-v2-combined-exact", "tsuki-v2-one-short",
                     "dynamic-fee-pays-beneficiary"):
            case = self.cases["fee-transactions." + name]
            request, result = case["request"], case["expected"]
            tx = request["input"]["tx"]
            pre = request["input"]["pre_state"]
            block = request["input"]["block"]
            payment = min(int(tx["gas_price"]), block["base_fee"] + int(tx["priority_fee"]))
            balance = int(pre[tx["caller"]]["balance"])
            value = int(tx["value"])
            fee = tx["compressed_size"] * 10000
            required = tx["gas_limit"] * int(tx["gas_price"]) + value + fee
            if request["fork"] == "tsukiV2" and balance < required:
                self.assertEqual(result["reason"], "insufficient_funds")
                self.assertEqual(result["error_data"], {"required": str(required), "balance": str(balance)})
                self.assertEqual(result["state"], pre)
            else:
                charge = 21000 * payment + fee
                self.assertEqual(result["status"], "success")
                self.assertEqual(int(result["state"][tx["caller"]]["balance"]), balance - charge - value)
                beneficiary = block["beneficiary"]
                prior_reward = int(pre.get(beneficiary, {}).get("balance", 0))
                self.assertEqual(int(result["state"][beneficiary]["balance"]), prior_reward + charge)

    def test_l1_message_floor_and_refund(self):
        for name in ("calldata-floor.feynman-floor-applied", "l1-message.floor-not-charged",
                     "l1-message.floor-limit-retained", "calldata-floor.feynman-floor-limit"):
            case = self.cases[name]
            tokens = token_count(case["request"]["input"]["tx"]["data"])
            floor = 21000 + 10 * tokens
            result = case["expected"]
            if name.endswith("limit") or name.endswith("retained"):
                self.assertEqual(result["reason"], "floor_gas_limit")
                self.assertEqual(result["error_data"]["floor"], floor)
            else:
                intrinsic = 21000 + 4 * tokens
                message = name.startswith("l1-message")
                self.assertEqual(result["gas"]["intrinsic"], intrinsic)
                self.assertEqual(result["gas"]["floor"], 0 if message else floor)
                self.assertEqual(result["gas"]["used"], intrinsic if message else floor)
        msg = self.cases["l1-message.storage-refund-disabled"]["expected"]
        user = self.cases["state.basic-storage-refund"]["expected"]
        self.assertEqual(msg["gas"]["used"], 21000 + 5000 + 4)
        self.assertEqual(msg["gas"]["refund"], 0)
        self.assertEqual(user["gas"]["refund"], 4800)
        self.assertEqual(user["gas"]["used"], msg["gas"]["used"] - 4800)

    def test_blockhash_storage_gas_and_frame_warmth(self):
        def observed(name):
            return self.cases[f"opcodes.blockhash-{name}"]["expected"]

        synthetic = "0x786d92d82f1829d0d618aad7264b6ed200cfff98c3409dadc748fe4cb47755eb"
        self.assertEqual(observed("pre-feynman-synthetic")["output"], synthetic)
        self.assertEqual(observed("feynman-storage")["output"], word(42))
        self.assertEqual(observed("age-256")["output"], word(88))
        self.assertEqual(observed("age-257")["output"], word(0))
        self.assertEqual(observed("ring-second-wrap")["output"], word(42))
        self.assertEqual(observed("ring-last-slot")["output"], word(99))
        # A single read wrapper adds 16 gas for PUSH2 and the return sequence.
        for case, cost in (("access-list-slot-warm", 120), ("access-list-account-only", 2120)):
            gas = observed(case)["gas"]
            self.assertEqual(gas["used"] - gas["intrinsic"], cost + 16)
        # POP/PUSH20/BALANCE add 2+3+2600 over the original cold-slot transaction.
        extra = observed("keeps-account-cold")["gas"]["used"] - observed("age-256")["gas"]["used"]
        self.assertEqual(extra, 2 + 3 + 2600)
        fixed = observed("tsuki-fixed-twice")["gas"]["used"]
        self.assertEqual(observed("tsuki-v2-cold-warm")["gas"]["used"] - fixed, 2100 + 100)
        for case, second in (("child-success-keeps-slot-warm", 120),
                             ("child-revert-rolls-back-slot-warmth", 2120)):
            measured = raw(observed(case)["output"])
            self.assertEqual([int.from_bytes(measured[i:i+32], "big") for i in (0, 32)],
                             [2120 + 7, second + 7])

    def test_sequences_commit_oracle_and_clear_transient_storage(self):
        case = self.cases["sequences.oracle-update-reprices-next-transaction"]
        setup = case["request"]["input"]
        beneficiary = setup["block"]["beneficiary"]
        before = int(setup["pre_state"][ORACLE]["storage"][word(5)])
        first, second = case["expected"]["steps"]
        after = int(first["state"][ORACLE]["storage"][word(5)])
        self.assertEqual(after, 24000)
        first_reward = int(first["state"][beneficiary]["balance"])
        second_reward = int(second["state"][beneficiary]["balance"]) - first_reward
        self.assertEqual(first_reward, first["gas"]["used"] + before * 4)
        self.assertEqual(second_reward, second["gas"]["used"] + after * 4)
        transient = self.cases["sequences.transient-storage-clears-next-transaction"]["expected"]
        self.assertEqual([step["output"] for step in transient["steps"]], [word(42), word(0)])
        for case_id, value in (("state.transient-child-success", 42), ("state.transient-child-revert", 7)):
            self.assertEqual(self.cases[case_id]["expected"]["output"], word(value))

    def test_eip7702_intrinsic_and_refund(self):
        new = self.cases["set-code.euclid-new-authority"]
        old = self.cases["set-code.euclid-existing-authority-refund"]
        self.assertEqual(new["expected"]["gas"]["intrinsic"], 21000 + 25000)
        spent = 21000 + 25000 + 4 * token_count(old["request"]["input"]["tx"]["data"])
        self.assertEqual(old["expected"]["gas"]["used"], spent - 12500)
        self.assertEqual(new["expected"]["gas"]["refund"], 0)
        self.assertEqual(old["expected"]["gas"]["refund"], 12500)
