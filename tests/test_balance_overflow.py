"""Derive complete results for synthetic near-uint256 balance boundaries."""

from copy import deepcopy
from itertools import product
import unittest

from spec import runner


MAX_BALANCE = 2**256 - 1
FORKS = (("galileo", "galileo"), ("tsuki", "tsuki"), ("tsukiV2", "tsuki-v2"))
BOUNDARIES = {"below": -1, "exact": 0, "overflow": 1}
WRAPPER_CASES = (*BOUNDARIES, "exact-revert", "overflow-revert")
INTRINSIC = 21000
VALUE = 7
ORACLE = "0x5300000000000000000000000000000000000002"

# PUSH1 1, PUSH0, RETURN returns one zero byte from freshly expanded memory.
INITCODE = "60015ff3"
INIT_AND_DEPOSIT = 3 + 2 + 3 + 200  # Pushes, one memory word, one deployed byte.
RETURN_WORD_GAS = 2 + 3 + 3 + 2  # PUSH0, MSTORE, PUSH1 32, PUSH0.


def account(balance, *, code="0x", nonce=0):
    return {"balance": str(balance), "nonce": nonce, "code": code, "storage": {}}


def word(value):
    return f"0x{value:064x}"


def initcode_cost():
    # EIP-3860 charges two gas per 32-byte word, rounded up.
    return 2 * ((len(bytes.fromhex(INITCODE)) + 31) // 32)


def apply_settlement(data, state, *, fee, credit, value=0):
    payer = state[data["tx"]["caller"]]
    # Prepayment less the unused-gas reimbursement leaves the net fee.
    payer["balance"] = str(int(payer["balance"]) - fee - value)
    payer["nonce"] += 1
    beneficiary = state[data["block"]["beneficiary"]]
    beneficiary["balance"] = str(int(beneficiary["balance"]) + credit)


class BalanceOverflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, _, cls.cases = runner.load_suite(runner.DEFAULT_SUITE)

    def case(self, name, fork):
        _, case = self.cases[name]
        request = case["request"]
        self.assertEqual(request["kind"], "transaction")
        self.assertEqual(request["fork"], fork)
        return request["input"], case["expected"]

    def value_case(self, name, fork):
        data, expected = self.case(name, fork)
        tx = data["tx"]
        self.assertEqual((tx["type"], tx["gas_limit"], tx["gas_price"]), ("legacy", 120000, "1"))
        self.assertEqual((tx["nonce"], tx["access_list"], tx["compressed_size"]), (0, [], 0))
        self.assertEqual(data["block"]["base_fee"], 0)
        self.assertEqual(data["pre_state"][tx["caller"]], account(220000))
        self.assertEqual(data["pre_state"][data["block"]["beneficiary"]], account(3))
        return data, expected

    def assert_execution(self, actual, state, used, *, status="success", reason=None,
                         output="0x", created=None, intrinsic=INTRINSIC, floor=INTRINSIC):
        self.assertEqual(actual, {
            "status": status,
            "reason": reason,
            "error_data": None,
            "gas": {"used": used, "spent": used, "refund": 0, "intrinsic": intrinsic, "floor": floor},
            "output": output,
            "created_address": created,
            "logs": [],
            "state": state,
        })

    def test_call_value_boundaries_and_outer_reverts(self):
        for (fork, suffix), variant in product(FORKS, WRAPPER_CASES):
            name = f"value-call.{variant}-{suffix}"
            with self.subTest(case=name):
                data, expected = self.value_case(name, fork)
                tx, pre = data["tx"], data["pre_state"]
                self.assertEqual((tx["value"], tx["data"]), ("0", "0x"))
                wrapper = tx["to"]
                recipient, = pre.keys() - {wrapper, tx["caller"], data["block"]["beneficiary"]}
                boundary, _, outer_revert = variant.partition("-")
                balance = MAX_BALANCE - VALUE + BOUNDARIES[boundary]
                overflow = balance + VALUE > MAX_BALANCE
                requested = 12000
                final = "fd" if outer_revert else "f3"
                code = (
                    "0x5f5f5f5f"  # PUSH0 for output length, output offset, input length, input offset.
                    f"60{VALUE:02x}73{recipient[2:]}61{requested:04x}f1"  # CALL(value, to, gas).
                    f"5f5260205f{final}"  # Store and return or revert with the CALL flag.
                )
                self.assertEqual(pre[wrapper], account(20, code=code))
                self.assertEqual(pre[recipient], account(balance))

                # Four PUSH0s, three PUSHNs, cold account access and value transfer.
                # The funded target already exists and both CALL memory ranges are empty.
                fixed = 4 * 2 + 3 * 3 + 2600 + 9000
                available = tx["gas_limit"] - INTRINSIC - fixed
                cap = available - available // 64  # EIP-150, before the value stipend.
                self.assertLess(requested, cap)
                forwarded = min(requested, cap)
                child_gas = forwarded + 2300
                returned = 0 if overflow else child_gas  # Empty successful frame spends zero.
                used = INTRINSIC + fixed + forwarded - returned + RETURN_WORD_GAS + 3
                # The final MSTORE expands memory by one word.

                state = deepcopy(pre)
                apply_settlement(data, state, fee=used, credit=used)
                if not outer_revert:
                    # The debit is visible on a successful outer return even when credit fails.
                    state[wrapper]["balance"] = str(20 - VALUE)
                    if not overflow:
                        state[recipient]["balance"] = str(balance + VALUE)
                self.assert_execution(expected, state, used, output=word(int(not overflow)),
                                      status="revert" if outer_revert else "success")

    def test_create_opcode_value_boundaries_and_outer_reverts(self):
        for (fork, suffix), variant in product(FORKS, WRAPPER_CASES):
            name = f"value-create.opcode-{variant}-{suffix}"
            with self.subTest(case=name):
                data, expected = self.value_case(name, fork)
                tx, pre = data["tx"], data["pre_state"]
                self.assertEqual((tx["value"], tx["data"]), ("0", "0x"))
                creator = tx["to"]
                target, = pre.keys() - {creator, tx["caller"], data["block"]["beneficiary"]}
                boundary, _, outer_revert = variant.partition("-")
                balance = MAX_BALANCE - VALUE + BOUNDARIES[boundary]
                overflow = balance + VALUE > MAX_BALANCE
                final = "fd" if outer_revert else "f3"
                code = (
                    f"0x63{INITCODE}5f52"  # PUSH4 initcode, PUSH0, MSTORE at offset zero.
                    "6004601c6007f0"  # CREATE(value=7, offset=28, size=4).
                    f"5f5260205f{final}"  # Store and return or revert with the CREATE word.
                )
                self.assertEqual(pre[creator], account(20, code=code, nonce=1))
                self.assertEqual(pre[target], account(balance))  # Rust verifies the derived address.

                # MSTORE setup includes one memory word. CREATE reads the same word.
                setup = (3 + 2 + 3 + 3) + 3 * 3
                fixed = setup + 32000 + initcode_cost()
                available = tx["gas_limit"] - INTRINSIC - fixed
                retained = available // 64
                forwarded = available - retained  # EIP-150 caps CREATE without a stipend.
                self.assertGreaterEqual(retained, RETURN_WORD_GAS)
                returned = 0 if overflow else forwarded - INIT_AND_DEPOSIT
                used = INTRINSIC + fixed + forwarded - returned + RETURN_WORD_GAS

                state = deepcopy(pre)
                apply_settlement(data, state, fee=used, credit=used)
                if not outer_revert:
                    # The creator nonce is incremented before the child checkpoint.
                    state[creator]["nonce"] += 1
                    if not overflow:
                        state[creator]["balance"] = str(20 - VALUE)
                        state[target] = account(balance + VALUE, code="0x00", nonce=1)
                output = word(0 if overflow else int(target, 16))
                self.assert_execution(expected, state, used, output=output,
                                      status="revert" if outer_revert else "success")

    def test_top_level_create_value_boundaries(self):
        for (fork, suffix), (boundary, offset) in product(FORKS, BOUNDARIES.items()):
            name = f"value-create.tx-{boundary}-{suffix}"
            with self.subTest(case=name):
                data, expected = self.value_case(name, fork)
                tx, pre = data["tx"], data["pre_state"]
                self.assertEqual((tx["to"], tx["value"], tx["data"]), (None, str(VALUE), "0x" + INITCODE))
                target, = pre.keys() - {tx["caller"], data["block"]["beneficiary"]}
                balance = MAX_BALANCE - VALUE + offset
                self.assertEqual(pre[target], account(balance))
                overflow = balance + VALUE > MAX_BALANCE
                tokens = sum(4 if byte else 1 for byte in bytes.fromhex(INITCODE))
                intrinsic = INTRINSIC + 32000 + 4 * tokens + initcode_cost()
                floor = INTRINSIC + 10 * tokens
                # The top frame has no EIP-150 reservation on a creation halt.
                used = tx["gas_limit"] if overflow else intrinsic + INIT_AND_DEPOSIT
                state = deepcopy(pre)
                apply_settlement(data, state, fee=used, credit=used, value=0 if overflow else VALUE)
                if not overflow:
                    state[target] = account(balance + VALUE, code="0x00", nonce=1)
                self.assert_execution(expected, state, used,
                                      status="halt" if overflow else "success",
                                      reason="overflow_payment" if overflow else None,
                                      output=None if overflow else "0x00",
                                      created=None if overflow else target,
                                      intrinsic=intrinsic, floor=floor)

    def oracle_fee(self, data):
        tx = data["tx"]
        slots = {int(slot, 16): int(value)
                 for slot, value in data["pre_state"][ORACLE]["storage"].items()}
        size = tx["compressed_size"]
        self.assertEqual(size, len(bytes.fromhex(tx["rlp"][2:])))
        self.assertEqual(set(slots), {5, 7, 10})  # Blob base fee, blob scalar, penalty factor.
        # With zero execution scalars, only the blob term contributes to the raw fee.
        principal = size * slots[5] * slots[7]
        fee = (principal + principal * size // slots[10]) // 10**9
        self.assertGreater(fee, 0)
        return fee

    def dynamic_price(self, data):
        tx = data["tx"]
        self.assertEqual(tx["type"], "dynamic_fee")
        base_fee = data["block"]["base_fee"]
        cap, tip = int(tx["gas_price"]), int(tx["priority_fee"])
        self.assertGreater(base_fee, 0)
        self.assertGreater(tip, 0)
        self.assertLess(base_fee + tip, cap)
        return min(cap, base_fee + tip)

    def assert_fee_transfer(self, data, expected, fee, credit, *, floor=INTRINSIC):
        tx, state = data["tx"], deepcopy(data["pre_state"])
        self.assertEqual((tx["data"], tx["access_list"]), ("0x", []))
        self.assertGreater(tx["gas_limit"], INTRINSIC)
        value = int(tx["value"])
        self.assertGreater(value, 0)
        receiver = state.setdefault(tx["to"], account(0))
        self.assertEqual(receiver["code"], "0x")
        receiver["balance"] = str(int(receiver["balance"]) + value)
        apply_settlement(data, state, fee=fee, credit=credit, value=value)
        self.assert_execution(expected, state, INTRINSIC, floor=floor)

    def test_beneficiary_reward_boundaries(self):
        for (fork, suffix), (boundary, offset), kind in product(
            FORKS, BOUNDARIES.items(), ("gas", "mixed")
        ):
            name = f"beneficiary.{kind}-{boundary}-{suffix}"
            with self.subTest(case=name):
                data, expected = self.case(name, fork)
                tx = data["tx"]
                if kind == "mixed":
                    price, l1_fee = self.dynamic_price(data), self.oracle_fee(data)
                else:
                    self.assertEqual((tx["type"], tx["compressed_size"]), ("legacy", 0))
                    self.assertEqual(data["block"]["base_fee"], 0)
                    self.assertNotIn(ORACLE, data["pre_state"])
                    price, l1_fee = int(tx["gas_price"]), 0
                    self.assertGreater(price, 0)
                gas_fee = INTRINSIC * price
                reward = gas_fee + l1_fee
                beneficiary = data["block"]["beneficiary"]
                balance = int(data["pre_state"][beneficiary]["balance"])
                self.assertEqual(balance + reward, MAX_BALANCE + offset)
                if kind == "mixed" and boundary == "overflow":
                    self.assertLessEqual(balance + gas_fee, MAX_BALANCE)
                credit = 0 if boundary == "overflow" else reward
                self.assert_fee_transfer(data, expected, reward, credit)

    def test_beneficiary_zero_fee_and_l1_message(self):
        for fork, suffix in FORKS:
            with self.subTest(fork=fork, tx_type="legacy"):
                data, expected = self.case(f"beneficiary.zero-fee-{suffix}", fork)
                tx = data["tx"]
                self.assertEqual((tx["type"], tx["gas_price"], tx["compressed_size"]), ("legacy", "0", 0))
                self.assertEqual(data["block"]["base_fee"], 0)
                self.assertNotIn(ORACLE, data["pre_state"])
                self.assertEqual(int(data["pre_state"][data["block"]["beneficiary"]]["balance"]), MAX_BALANCE)
                self.assert_fee_transfer(data, expected, 0, 0)
            with self.subTest(fork=fork, tx_type="l1_message"):
                data, expected = self.case(f"beneficiary.l1-message-{suffix}", fork)
                self.assertEqual(data["tx"]["type"], "l1_message")
                self.assertGreater(int(data["tx"]["gas_price"]), 0)
                self.assertGreater(data["block"]["base_fee"], 0)
                self.oracle_fee(data)
                self.assertEqual(int(data["pre_state"][data["block"]["beneficiary"]]["balance"]), MAX_BALANCE)
                self.assert_fee_transfer(data, expected, 0, 0, floor=0)

    def test_beneficiary_reward_overflow_after_revert_still_charges_payer(self):
        for fork, suffix in FORKS:
            name = f"beneficiary.revert-overflow-{suffix}"
            with self.subTest(case=name):
                data, expected = self.case(name, fork)
                tx, state = data["tx"], deepcopy(data["pre_state"])
                self.assertEqual((tx["data"], tx["access_list"]), ("0x", []))
                self.assertGreater(int(tx["value"]), 0)
                self.assertEqual(state[tx["to"]], account(0, code="0x5f5ffd"))
                used = INTRINSIC + 2 * 2  # Two PUSH0s and a zero-length REVERT.
                fee = self.dynamic_price(data) * used + self.oracle_fee(data)
                balance = int(state[data["block"]["beneficiary"]]["balance"])
                self.assertEqual(balance + fee, MAX_BALANCE + 1)
                apply_settlement(data, state, fee=fee, credit=0)
                self.assert_execution(expected, state, used, status="revert")
