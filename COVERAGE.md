# Fixture coverage

The 278 cases span all nine forks from Shanghai through TsukiV2. Each case
names a fork explicitly. The transaction entry point handles 252 single
transactions and four two-transaction sequences. Twenty-two fixtures exercise
the fee formula directly.

| Case ID prefix | Cases | Behavior pinned |
| --- | ---: | --- |
| `precompiles.` | 44 | RIPEMD-160 disabled before Tsuki and active in Tsuki and TsukiV2. Exact and one-short gas for 0/1/32 bytes, with 33-byte rejection. Bernoulli SHA-256 activation and gas, ECRECOVER, identity, MODEXP limits, BN254 add/mul and pairing length and shape, disabled BLAKE2F, and P256VERIFY activation, pricing and invalid signature. |
| `transfer.` | 37 | 0xfd absent at Galileo. Tsuki and TsukiV2 cover caller and call mode, 95/96/97 bytes and 8999/9000 gas, insufficient funds, receiver overflow, self-transfer at maximum balance, zero value and outer revert. At 12000 forwarded gas, success and balance failures spend 9000, unauthorized CALL spends 12000, and a successful CALL produces empty returndata. |
| `eth-transfer.` | 15 | Top-level ETH transfers to code-free accounts at Galileo, Tsuki and TsukiV2. Receiver addition lands one below or exactly at the `uint256` maximum, or overflows by one. Also covers zero value to a receiver at maximum balance and self-transfer at maximum balance. |
| `value-call.` | 15 | Value-bearing CALL to a funded code-free account one below or exactly at the balance ceiling, or overflowing by one. Exact and overflow cases also exercise an outer REVERT. Pins the CALL flag, value debit and credit, and forwarded gas with stipend. |
| `value-create.` | 24 | Value-bearing CREATE opcode and top-level creation against prefunded derived addresses at the same three boundaries. Opcode exact and overflow cases also exercise outer REVERT. Pins creator nonce, created address, deployed STOP code and gas. |
| `beneficiary.` | 27 | Gas-only and dynamic gas plus L1 fee rewards at the three balance boundaries. Also tests zero fees, L1 message exemption and charging after execution REVERT. |
| `l1-fee.` | 22 | Bernoulli, Curie, Feynman and Galileo formulas. Threshold comparison, zero penalty factor, rounding, missing or invalid compression inputs, u64/u96 clamps below/at/above and fees above u64 at Tsuki and TsukiV2. |
| `fee-transactions.` | 9 | Effective gas price and L1 fee paid to the beneficiary. Galileo and Tsuki exact and one-short balance after gas prepayment. Tsuki acceptance and TsukiV2 rejection at the old balance boundary, plus exact and one-short combined balance at TsukiV2. |
| `l1-message.` | 12 | Fee, nonce validation, refund, charged floor and cap exemptions. Nonce still increments. Block gas and floor gas limit validation apply. Insufficient balance is rejected before Euclid and included as a halt at Euclid. |
| `gas-cap.` | 9 | EIP-7825 cap minus one, exact cap and cap plus one at Galileo, Tsuki and TsukiV2. |
| `opcodes.` | 32 | SELFDESTRUCT disabled, DIFFICULTY zero. Curie gates BASEFEE, TLOAD, TSTORE and MCOPY. Galileo gates CLZ. BLOCKHASH synthetic hash before Feynman, history storage afterward, 256/257 window, current/future and ring wrap, Tsuki's fixed 20 gas, TsukiV2's 2120/120 cold/warm pricing, access lists, account warmth independence and successful versus reverting child frames. |
| `calldata-floor.` | 3 | EIP-7623 activation, charged floor and validation at Feynman. |
| `set-code.` | 9 | EIP-7702 activation at Euclid, empty list and intrinsic gas rejection, new and existing authorities, one-fifth refund cap, calldata floor overriding the refund, delegated execution and stale nonce. Inputs carry recovered authorities. |
| `state.` | 9 | Storage, logs, value and nonce on success and revert. Contract creation and rollback. Transient storage across successful and reverting nested calls. EXTCODEHASH for explicit empty, absent and funded code-free accounts, with post-state existence and touched-empty deletion. |
| `sequences.` | 4 | An oracle update reprices the next transaction. Transient storage clears before the next transaction. A transaction rejected for L1-fee insufficiency leaves its nonce and balance available for the next transaction in Galileo and Tsuki. |
| `validation.` | 7 | Normalized errors and unchanged state for underpriced legacy gas, wrong chain ID, caller with code, high and low nonces, missing prevrandao and missing RLP. |

[Independent fixture assertions](tests/test_golden_properties.py) derive
hash outputs, gas, fees, refunds, transfer balances and sequence results from
the inputs and protocol constants. The [balance boundary assertions](tests/test_balance_overflow.py)
derive complete results for CALL, CREATE and beneficiary rewards. A
[Rust integration test](tests/reference_cli.rs) verifies the prefunded
CREATE addresses against the creator nonce in pre-state. The full fixture
comparison also checks all committed logs and normalized post-state.

## Ordinary ETH transfer overflow

These fixtures use synthetic near-maximum `uint256` balances to exercise an
execution boundary outside the chain's reachable supply. The pinned baseline
halts with `overflow_payment` on all three forks, uses all 30000 gas, and
increments the sender nonce. The receiver keeps its starting balance, the
sender's balance reflects both gas and value debits, and the beneficiary
receives the gas fee.

In `revm-context` 15.0.0, `transfer_loaded` debits the sender before
checking the receiver's balance and records the transfer only after a
successful credit. The unjournaled debit survives when `make_call_frame`
in `revm-handler` 17.0.0 reverts its checkpoint on overflow. The `0xfd`
native transfer precompile checks for receiver overflow before debiting
the sender.

## CALL, CREATE and beneficiary overflow

Galileo, Tsuki and TsukiV2 share the results below. The fixtures seed
synthetic balances outside the chain's reachable supply to pin compatibility
with the reference adapter and its locked DogeOS EVM.

| Boundary | Reference result |
| --- | --- |
| Value-bearing CALL | Successful child calls return 1 and use 30,330 transaction gas. Overflow returns 0 and uses 44,630 gas, consuming all 12,000 forwarded gas plus the 2,300 value stipend. With an outer RETURN, the wrapper loses 7 wei even when the recipient credit fails. At the exact and overflow boundaries, an outer REVERT restores both pre-balances in the normalized world and still pays gas. |
| Value-bearing CREATE opcode | Successful CREATE deposits one STOP byte at the prefunded address and uses 53,240 gas. Overflow returns zero and uses 118,964 gas, with the outer frame retaining its EIP-150 share before storing and returning the result. A successful outer return commits the creator nonce increment. The overflow case keeps the 7 wei in the creator and preserves the target's funded balance, empty code and nonce zero. An outer REVERT restores creator and target state at the exact and overflow boundaries. |
| Value-bearing top-level creation | Successful creation returns the deployed byte and derived address, uses 53,274 gas and charges value. Overflow halts with `overflow_payment`, consumes the full 120,000 gas, increments the sender nonce and charges gas only. The prefunded target keeps its initial account state. |
| Beneficiary reward | The full reward is credited at the below and exact boundaries. If its addition overflows, the transaction retains its execution status and the entire reward is skipped. The payer still pays gas and any L1 fee, including after execution REVERT. The mixed success case charges 105,000 wei of gas at an effective price of 5, plus 40,000 wei of L1 fee. The gas portion fits at the overflow boundary. The combined reward exceeds the limit by one. |
| Fee exemptions | A zero-fee ordinary transaction and an L1 message both succeed with a beneficiary already at the limit. The L1 message carries a positive gas price and inputs for a positive oracle fee, and the sender pays only the transferred value. |

In the pinned dependencies, CALL overflow follows the unjournaled debit in
`revm-context` 15.0.0. The outer REVERT fixture checks the resulting world
after journal rollback and adapter commit. CREATE checks the target balance
before debiting the creator, after the caller nonce bump in `revm-handler`
17.0.0. For beneficiary credit, `Account::incr_balance` in
`revm-context-interface` 16.0.0 returns false on checked-add overflow.
`balance_incr` in `revm-context` ignores that return value and succeeds.

## Inherited rules covered at TsukiV2

| Rule | Earlier fixtures | TsukiV2 fixtures |
| --- | --- | --- |
| RIPEMD-160 | Galileo disabled, Tsuki enabled | Exact and one-short gas for 0/1/32 bytes, 33-byte rejection |
| Native transfer | Galileo absent, Tsuki active | All 18 Tsuki cases, including exact and excess gas, caller restrictions, balance checks, returndata and rollback |
| Ordinary ETH transfer | All five balance boundaries at Galileo and Tsuki | The same five boundaries, including the overflow halt and its balance effects |
| Value-bearing CALL and CREATE | All 13 CALL, opcode CREATE and creation transaction cases at Galileo and Tsuki | The same cases, including child gas, outer REVERT and top-level creation halt |
| Beneficiary reward | All nine cases at Galileo and Tsuki | Gas-only and mixed-fee credit boundaries, zero fees, L1 message exemption and fees after execution REVERT |
| L1 fee width | Galileo u64, Tsuki u96 | One below, at and one above the u96 clamp, plus fee above u64 |
| Transaction gas cap | Galileo accepts cap plus one, Tsuki rejects it | Cap minus one, exact cap and cap plus one |
| Other precompiles | Feynman pairing limit, Galileo MODEXP and P256VERIFY, Tsuki BLAKE2F rejection | Five-pair and malformed pairing inputs, MODEXP expansion and limit, updated P256VERIFY price and invalid signature, BLAKE2F rejection |
| L1 messages | Feynman floor handling, Tsuki fee, nonce, cap and refund exemptions | Those exemptions and both block gas and floor gas limit checks |
| Opcode rules | Galileo CLZ, Tsuki DIFFICULTY zero | CLZ for nonzero and zero inputs, DIFFICULTY zero, SELFDESTRUCT disabled |
| BLOCKHASH | Feynman history storage, Tsuki fixed gas | History lookup and the TsukiV2 cold/warm pricing rules |

## Public baseline references

- [Precompile activation and pricing](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/precompile/mod.rs) and [native transfer tests](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/tests/transfer_precompile.rs).
- [L1 fee arithmetic](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/l1block.rs), [upfront balance](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/tests/upfront_balance.rs) and [L1 messages](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/tests/l1_message.rs).
- [EIP-7702 tests](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/tests/eip7702.rs) and [EIP-7709 integration patterns](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/tests/eip7709.rs).
- [Upstream license declaration](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/Cargo.toml).
