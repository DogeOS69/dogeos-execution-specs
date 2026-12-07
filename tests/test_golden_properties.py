"""Arithmetic and state assertions independent of the Rust reference adapter."""

from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest

from spec import runner


PRECISION = 10**9
ORACLE = "0x5300000000000000000000000000000000000002"
HISTORICAL_LOCK = Path("provenance/adapter.Cargo.lock")
TSUKI_FORKS = (("tsuki", ""), ("tsukiV2", "-tsuki-v2"))


def raw(text):
    return bytes.fromhex(text[2:])


def word(value):
    return f"0x{value:064x}"


def token_count(data):
    return sum(1 if byte == 0 else 4 for byte in raw(data))


def galileo_fee(compressed_size, slots):
    base, blob_base, exec_scalar, blob_scalar, factor = (
        int(slots.get(word(slot), "0")) for slot in (1, 5, 6, 7, 10)
    )
    fee_per_byte = base * exec_scalar + blob_base * blob_scalar
    principal = compressed_size * fee_per_byte
    return (principal + principal * compressed_size // max(factor, 1)) // PRECISION


def seeded_l1_fee(data, tx):
    slots = data["pre_state"][ORACLE]["storage"]
    return galileo_fee(tx["compressed_size"], slots)


class GoldenProperties(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, _, indexed = runner.load_suite(runner.DEFAULT_SUITE)
        cls.cases = {case_id: case for case_id, (_, case) in indexed.items()}

    def assert_historical_lock(self, suite):
        path = suite / HISTORICAL_LOCK
        self.assertEqual(runner.digest(path.read_bytes()),
                         self.manifest["baseline"]["adapter_lock_sha256"], str(path))

    def test_reference_lock_provenance(self):
        self.assert_historical_lock(runner.DEFAULT_SUITE)

    def test_historical_lock_survives_working_lock_update_and_detects_corruption(self):
        original = (runner.DEFAULT_SUITE / HISTORICAL_LOCK).read_bytes()
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            suite = root / "fixtures"
            historical = suite / HISTORICAL_LOCK
            historical.parent.mkdir(parents=True)
            historical.write_bytes(original)
            working = root / "Cargo.lock"
            working.write_bytes(original)
            self.assert_historical_lock(suite)

            updated = original + b"# Simulated dependency update\n"
            working.write_bytes(updated)
            self.assertNotEqual(runner.digest(working.read_bytes()),
                                self.manifest["baseline"]["adapter_lock_sha256"])
            self.assert_historical_lock(suite)

            historical.write_bytes(updated)
            with self.assertRaisesRegex(AssertionError, "adapter[.]Cargo[.]lock"):
                self.assert_historical_lock(suite)

    def assert_rejected(self, result, pre_state, reason, error_data):
        self.assertEqual(result, {
            "status": "error",
            "reason": reason,
            "error_data": error_data,
            "gas": None,
            "output": None,
            "created_address": None,
            "logs": [],
            "state": pre_state,
        })

    def test_hash_precompiles_and_gas(self):
        # Fixed RIPEMD-160 digests also cover Python builds without an OpenSSL RIPEMD provider.
        ripemd = {
            0: "9c1185a5c5e9fc54612808977ee8f548b2258d31",
            1: "f291ba5015df348c80853fa5bb0f7946f5c9e1b3",
            32: "ceabd92651ba5d8b6b26f4723e5eb1d8410e9904",
        }
        for fork, suffix in TSUKI_FORKS:
            for size, known_hash in ripemd.items():
                with self.subTest(fork=fork, size=size):
                    name = f"precompiles.ripemd-{size}-bytes"
                    case = self.cases[name + "-exact-gas" + suffix]
                    self.assertEqual(case["request"]["fork"], fork)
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
                    short = self.cases[name + "-gas-short" + suffix]
                    self.assertEqual(short["request"],
                                     {**case["request"], "input": {
                                         **case["request"]["input"],
                                         "tx": {**tx, "gas_limit": intrinsic + cost - 1},
                                     }})
                    self.assertEqual(short["expected"]["reason"], "precompile_out_of_gas")
            oversized = self.cases["precompiles.ripemd-33-bytes-over-limit" + suffix]
            self.assertEqual(oversized["request"]["fork"], fork)
            self.assertEqual(len(raw(oversized["request"]["input"]["tx"]["data"])), 33)
            self.assertEqual(oversized["expected"]["reason"], "precompile_error")
        for name in ("ripemd-disabled-galileo", "sha256-disabled-shanghai"):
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
                    expected = galileo_fee(data["compressed_size"], slots)
                clamp = 2**(96 if fork in ("tsuki", "tsukiV2") else 64) - 1
                self.assertEqual(int(result["fee"]), min(clamp, expected))

    def test_tsuki_v2_fee_clamp_boundaries(self):
        maximum = 2**96 - 1
        for fork, prefix in (("tsuki", "tsuki"), ("tsukiV2", "tsuki-v2")):
            for boundary, adjustment in (("below", -1), ("at", 0), ("above", 1)):
                with self.subTest(fork=fork, boundary=boundary):
                    case = self.cases[f"l1-fee.{prefix}-clamp-{boundary}"]
                    request, result = case["request"], case["expected"]
                    self.assertEqual(request["fork"], fork)
                    data = request["input"]
                    unclamped = galileo_fee(data["compressed_size"], data["oracle_storage"])
                    self.assertEqual(unclamped, maximum + adjustment)
                    self.assertEqual(int(result["fee"]), min(maximum, unclamped))
            wider = self.cases[f"l1-fee.{prefix}-wider-than-u64"]
            self.assertEqual(wider["request"]["fork"], fork)
            self.assertGreater(int(wider["expected"]["fee"]), 2**64 - 1)

    def test_transaction_gas_cap_activation_and_inheritance(self):
        cap = 2**24
        for fork, prefix in (("galileo", "galileo"), ("tsuki", "tsuki"), ("tsukiV2", "tsuki-v2")):
            for boundary, adjustment in (("minus-one", -1), ("exact", 0), ("plus-one", 1)):
                with self.subTest(fork=fork, boundary=boundary):
                    case = self.cases[f"gas-cap.{prefix}-{boundary}"]
                    request, result = case["request"], case["expected"]
                    self.assertEqual(request["fork"], fork)
                    data = request["input"]
                    gas_limit = data["tx"]["gas_limit"]
                    self.assertEqual(gas_limit, cap + adjustment)
                    if fork != "galileo" and gas_limit > cap:
                        self.assert_rejected(result, data["pre_state"], "tx_gas_cap",
                                             {"gas_limit": gas_limit, "cap": cap})
                    else:
                        self.assertEqual(result["status"], "success")
                        self.assertEqual(result["gas"]["used"], 21000)

    def test_transfer_return_codes_and_atomic_balances(self):
        successful = {
            "absent-galileo", "authorized-exact-gas-and-length",
            "authorized-gas-12000", "outer-revert", "self-transfer-with-max-balance", "zero-value",
        }
        moved = {"authorized-exact-gas-and-length", "authorized-gas-12000",
                 "authorized-returndata-size-12000"}
        for name, case in self.cases.items():
            if not name.startswith("transfer."):
                continue
            with self.subTest(case=name):
                scenario = name.split(".")[1].removesuffix("-tsuki-v2")
                result = case["expected"]
                self.assertEqual(result["output"], word(int(scenario in successful)))
                self.assertEqual(result["status"], "revert" if scenario == "outer-revert" else "success")
                data = case["request"]["input"]
                payload = raw(data["tx"]["data"])
                amount = int.from_bytes(payload[64:96], "big")
                sender = "0x" + payload[12:32].hex()
                receiver = "0x" + payload[44:64].hex()
                balances = {key: int(data["pre_state"][key]["balance"]) for key in (sender, receiver)}
                if scenario in moved:
                    balances[sender] -= amount
                    balances[receiver] += amount
                for account, balance in balances.items():
                    self.assertEqual(int(result["state"][account]["balance"]), balance)

        # The wrapper is the same size. Both nested calls spend all gas they receive.
        for _, suffix in TSUKI_FORKS:
            exact = self.cases["transfer.authorized-exact-gas-and-length" + suffix]
            short = self.cases["transfer.gas-8999" + suffix]
            self.assertEqual(exact["expected"]["gas"]["used"] - short["expected"]["gas"]["used"], 1)

    def test_tsuki_v2_inherits_native_transfer_cases(self):
        for name, case in self.cases.items():
            if name.startswith("transfer.") and case["request"]["fork"] == "tsuki":
                with self.subTest(case=name):
                    inherited = self.cases[name + "-tsuki-v2"]
                    self.assertEqual(inherited["request"], {**case["request"], "fork": "tsukiV2"})
                    self.assertEqual(inherited["expected"], case["expected"])

    def test_transfer_extra_gas_and_empty_returndata(self):
        scenarios = ("authorized-gas-12000", "insufficient-funds-gas-12000",
                     "receiver-overflow-gas-12000", "unauthorized-caller-gas-12000",
                     "authorized-returndata-size-12000")
        for fork, suffix in TSUKI_FORKS:
            for scenario in scenarios:
                with self.subTest(fork=fork, scenario=scenario):
                    allowance = 12000
                    case = self.cases[f"transfer.{scenario}{suffix}"]
                    request, result = case["request"], case["expected"]
                    self.assertEqual(request["fork"], fork)
                    data = request["input"]
                    tx = data["tx"]
                    self.assertEqual(len(raw(tx["data"])), 96)
                    returndata = scenario == "authorized-returndata-size-12000"
                    prologue = f"365f5f375f5f365f5f60fd61{allowance:04x}f1"
                    epilogue = ("503d" if returndata else "") + "5f5260205ff3"
                    self.assertEqual(data["pre_state"][tx["to"]]["code"], "0x" + prologue + epilogue)

                    tokens = token_count(tx["data"])
                    intrinsic = 21000 + 4 * tokens
                    floor = 21000 + 10 * tokens
                    # CALLDATACOPY of three words includes memory expansion.
                    copy_cost = 2 + 2 + 2 + (3 + 3 * 3 + 3 * 3)
                    call_cost = 4 * 2 + 2 + 2 * 3 + 100  # Stack setup and warm call.
                    return_cost = 2 + 3 + 3 + 2  # PUSH0, MSTORE, PUSH1, PUSH0.
                    if returndata:
                        return_cost += 2 + 2  # POP and RETURNDATASIZE.
                    nested = allowance if scenario == "unauthorized-caller-gas-12000" else 9000
                    spent = intrinsic + copy_cost + call_cost + nested + return_cost
                    self.assertGreater(spent, floor)
                    self.assertEqual(result["gas"], {
                        "floor": floor, "intrinsic": intrinsic, "refund": 0,
                        "spent": spent, "used": spent,
                    })

    def test_eth_transfer_u256_balance_boundaries(self):
        maximum = 2**256 - 1
        scenarios = (
            ("receiver-max-minus-one", maximum - 8, 7),
            ("receiver-max", maximum - 7, 7),
            ("receiver-overflow-by-one", maximum - 6, 7),
            ("zero-value-to-max", maximum, 0),
            ("self-transfer-at-max", maximum, 40000),
        )
        for fork, slug in (("galileo", "galileo"), ("tsuki", "tsuki"), ("tsukiV2", "tsuki-v2")):
            for scenario, receiver_balance, value in scenarios:
                with self.subTest(fork=fork, scenario=scenario):
                    case = self.cases[f"eth-transfer.{scenario}-{slug}"]
                    request = case["request"]
                    self.assertEqual((request["fork"], request["kind"]), (fork, "transaction"))
                    data = request["input"]
                    tx, block, pre = data["tx"], data["block"], data["pre_state"]
                    sender, receiver, beneficiary = tx["caller"], tx["to"], block["beneficiary"]
                    self_transfer = sender == receiver
                    self.assertEqual(self_transfer, scenario == "self-transfer-at-max")
                    self.assertNotIn(beneficiary, (sender, receiver))
                    self.assertEqual(set(pre), {sender, receiver, beneficiary})
                    for address, account in pre.items():
                        self.assertGreater(int(address, 16), 0xffff)
                        self.assertEqual((account["nonce"], account["code"], account["storage"]),
                                         (0, "0x", {}))
                    self.assertEqual(int(pre[sender]["balance"]), maximum if self_transfer else 100000)
                    self.assertEqual(int(pre[receiver]["balance"]), receiver_balance)
                    self.assertEqual(int(pre[beneficiary]["balance"]), 3)
                    self.assertEqual(int(tx["value"]), value)
                    self.assertEqual((data["chain_id"], tx["chain_id"], tx["nonce"]), (42, 42, 0))
                    self.assertEqual((tx["type"], tx["gas_limit"], tx["gas_price"], block["base_fee"]),
                                     ("legacy", 30000, "1", 0))
                    self.assertEqual((tx["data"], tx["rlp"], tx["compressed_size"]), ("0x", "0x", 0))

                    received = int(pre[receiver]["balance"]) + int(tx["value"])
                    overflow = not self_transfer and received > maximum
                    intrinsic = 21000
                    used = tx["gas_limit"] if overflow else intrinsic
                    fee = used * int(tx["gas_price"])
                    state = deepcopy(pre)
                    sender_balance = int(pre[sender]["balance"]) - fee
                    if not self_transfer:
                        # The pinned journal debits value before checking the receiver's balance.
                        sender_balance -= value
                        if not overflow:
                            state[receiver]["balance"] = str(received)
                    state[sender]["balance"] = str(sender_balance)
                    state[sender]["nonce"] += 1
                    state[beneficiary]["balance"] = str(int(pre[beneficiary]["balance"]) + fee)
                    self.assertEqual(case["expected"], {
                        "status": "halt" if overflow else "success",
                        "reason": "overflow_payment" if overflow else None,
                        "error_data": None,
                        "gas": {
                            "floor": intrinsic, "intrinsic": intrinsic, "refund": 0,
                            "spent": used, "used": used,
                        },
                        "output": None if overflow else "0x",
                        "created_address": None,
                        "logs": [],
                        "state": state,
                    })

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

    def test_pre_v2_l1_fee_balance_boundary(self):
        for fork in ("galileo", "tsuki"):
            for boundary, delta in (("exact", 0), ("one-short", -1)):
                with self.subTest(fork=fork, boundary=boundary):
                    case = self.cases[f"fee-transactions.{fork}-l1-fee-{boundary}"]
                    request, result = case["request"], case["expected"]
                    self.assertEqual(request["fork"], fork)
                    data = request["input"]
                    tx = data["tx"]
                    pre = data["pre_state"]
                    payer = pre[tx["caller"]]
                    price = int(tx["gas_price"])
                    self.assertEqual(price, data["block"]["base_fee"])
                    self.assertEqual(int(tx["priority_fee"]), 0)
                    self.assertEqual(int(tx["value"]), 0)
                    prepaid = tx["gas_limit"] * price
                    fee = seeded_l1_fee(data, tx)
                    self.assertEqual(fee, 40000)
                    balance = int(payer["balance"])
                    self.assertEqual(balance - prepaid, fee + delta)
                    if delta:
                        self.assert_rejected(result, pre, "insufficient_funds",
                                             {"required": str(fee), "balance": str(balance - prepaid)})
                    else:
                        self.assertEqual(result["status"], "success")
                        self.assertEqual(result["gas"]["used"], tx["gas_limit"])
                        post = deepcopy(pre)
                        post[tx["caller"]].update(balance="0", nonce=payer["nonce"] + 1)
                        beneficiary = data["block"]["beneficiary"]
                        post[beneficiary] = {"balance": str(prepaid + fee), "nonce": 0,
                                             "code": "0x", "storage": {}}
                        self.assertEqual(result["state"], post)

    def test_pre_v2_l1_fee_rejection_keeps_same_nonce_usable(self):
        for fork in ("galileo", "tsuki"):
            with self.subTest(fork=fork):
                case = self.cases[f"sequences.{fork}-l1-fee-rejected-then-same-nonce"]
                request = case["request"]
                self.assertEqual(request["fork"], fork)
                data = request["input"]
                rejected, accepted = data["transactions"]
                first, second = case["expected"]["steps"]
                self.assertEqual(accepted, {**rejected, "rlp": "0x", "compressed_size": 0})
                pre = data["pre_state"]
                caller = rejected["caller"]
                self.assertEqual(rejected["nonce"], pre[caller]["nonce"])
                prepaid = rejected["gas_limit"] * int(rejected["gas_price"])
                self.assertEqual(int(pre[caller]["balance"]), prepaid)
                self.assert_rejected(first, pre, "insufficient_funds",
                                     {"required": str(seeded_l1_fee(data, rejected)), "balance": "0"})
                self.assertEqual(seeded_l1_fee(data, accepted), 0)
                self.assertEqual(second["status"], "success")
                self.assertEqual(second["gas"]["used"], accepted["gas_limit"])
                post = deepcopy(pre)
                post[caller].update(balance="0", nonce=accepted["nonce"] + 1)
                beneficiary = data["block"]["beneficiary"]
                post[beneficiary] = {"balance": str(prepaid), "nonce": 0,
                                     "code": "0x", "storage": {}}
                self.assertEqual(second["state"], post)

    def test_normalized_validation_errors_leave_world_unchanged(self):
        reasons = {
            "underpriced": "gas_price_below_base_fee",
            "chain-id": "invalid_chain_id",
            "caller-code": "caller_has_code",
            "nonce-high": "nonce_too_high",
            "nonce-low": "nonce_too_low",
            "prevrandao": "missing_prevrandao",
            "missing-rlp": "missing_rlp",
        }
        for scenario, reason in reasons.items():
            with self.subTest(scenario=scenario):
                case = self.cases[f"validation.{scenario}"]
                data = case["request"]["input"]
                tx = data["tx"]
                pre = data["pre_state"]
                error_data = {}
                if scenario.startswith("nonce-"):
                    error_data = {"tx": tx["nonce"], "state": pre[tx["caller"]]["nonce"]}
                    compare = self.assertGreater if scenario == "nonce-high" else self.assertLess
                    compare(error_data["tx"], error_data["state"])
                self.assert_rejected(case["expected"], pre, reason, error_data)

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

    def test_eip7702_refund_cap_and_calldata_floor(self):
        cases = {
            "euclid-existing-authority-refund-cap": (0, False),
            "feynman-floor-overrides-authorization-refund": (1000, True),
        }
        for name, (size, floor_active) in cases.items():
            with self.subTest(case=name):
                case = self.cases["set-code." + name]
                result = case["expected"]
                data = case["request"]["input"]
                tx = data["tx"]
                self.assertEqual(raw(tx["data"]), b"\xff" * size)
                self.assertEqual(len(tx["authorizations"]), 1)
                auth = tx["authorizations"][0]
                authority = auth["authority"]
                before = data["pre_state"][authority]
                self.assertEqual(result["state"][authority], {
                    **before, "nonce": before["nonce"] + 1, "code": "0xef0100" + auth["delegate"][2:],
                })
                self.assertEqual(result["status"], "success")

                tokens = token_count(tx["data"])
                spent = 21000 + 25000 + 4 * tokens
                refund_credit = 25000 - 12500
                cap = spent // 5
                self.assertLess(cap, refund_credit)
                after_refund = spent - cap
                floor = 0
                if floor_active:
                    floor = 21000 + 10 * tokens
                    self.assertGreater(floor, after_refund)
                    self.assertLess(floor, spent)
                self.assertEqual(result["gas"], {
                    "floor": floor, "intrinsic": spent, "spent": spent,
                    "used": max(floor, after_refund), "refund": 0 if floor_active else cap,
                })
