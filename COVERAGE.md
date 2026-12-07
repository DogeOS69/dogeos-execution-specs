# Fixture coverage

The 130 cases span all nine forks from Shanghai through TsukiV2. Each case
names a fork explicitly. The transaction entry point handles 110 single
transactions and two two-transaction sequences. Eighteen fixtures exercise
the fee formula directly.

| Case ID prefix | Cases | Behavior pinned |
| --- | ---: | --- |
| `precompiles.` | 30 | RIPEMD-160 disabled before Tsuki, 0/1/32 bytes at exact gas and one below, 33-byte length rejection. SHA-256 Bernoulli activation and gas. ECRECOVER valid and invalid recovery ID, identity, MODEXP 32/33 and Galileo 1025-byte rejection, BN254 add/mul and pairing length and shape, disabled BLAKE2F, and P256VERIFY activation, pricing and invalid signature. |
| `transfer.` | 14 | 0xfd absent before Tsuki. Authorized CALL with 96 bytes and 9000 gas, unauthorized CALL, STATICCALL, DELEGATECALL and CALLCODE. 95/97 bytes and 8999 gas. Insufficient funds, receiver overflow with unchanged source, self-transfer at maximum balance, zero value and outer revert. |
| `l1-fee.` | 18 | Bernoulli, Curie, Feynman and Galileo formulas. Threshold comparison, zero penalty factor, integer rounding, missing or invalid compression inputs, u64/u96 clamps below/at/above and a Tsuki fee above u64. |
| `fee-transactions.` | 5 | Effective gas price plus L1 fee paid to the beneficiary. Paired Tsuki acceptance and TsukiV2 rejection at the old balance boundary, plus exact and one-short combined balance. |
| `l1-message.` | 7 | Fees, nonce validation, refunds, charged floor and cap exemptions. Nonce still increments. Block gas and floor gas limit validation still apply. Insufficient balance is rejected before Euclid and included as a halt at Euclid. |
| `gas-cap.` | 6 | EIP-7825 cap minus one, exact cap and cap plus one at Galileo and Tsuki. |
| `opcodes.` | 29 | SELFDESTRUCT disabled, DIFFICULTY zero. Curie gates BASEFEE, TLOAD, TSTORE and MCOPY. Galileo gates CLZ. BLOCKHASH synthetic hash before Feynman, history storage afterward, 256/257 window, current/future and ring wrap, Tsuki's fixed 20 gas, TsukiV2's 2120/120 cold/warm pricing, access lists, account warmth independence and successful versus reverting child frames. |
| `calldata-floor.` | 3 | EIP-7623 activation, charged floor and validation at Feynman. |
| `set-code.` | 7 | EIP-7702 activation at Euclid, empty list and intrinsic gas rejection, new and existing authorities, refund, delegated execution and stale nonce. Inputs carry recovered authorities. |
| `state.` | 9 | Storage, logs, value and nonce on success and revert. Contract creation and rollback. Transient storage across successful and reverting nested calls. EXTCODEHASH for explicit empty, absent and funded code-free accounts, with post-state existence and touched-empty deletion. |
| `sequences.` | 2 | Update the L1 oracle in one transaction and price the next from the updated storage. Write and read transient storage in the first transaction, then read zero in the second. |

[Independent fixture assertions](tests/test_golden_properties.py) derive
hash outputs, gas, fees, refunds, transfer balances and sequence results from
the inputs and protocol constants. The full fixture comparison also checks
all committed logs and normalized post-state.

## Public baseline references

- [Precompile activation and pricing](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/precompile/mod.rs) and [native transfer tests](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/tests/transfer_precompile.rs).
- [L1 fee arithmetic](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/l1block.rs), [upfront balance](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/tests/upfront_balance.rs) and [L1 messages](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/tests/l1_message.rs).
- [EIP-7702 tests](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/src/tests/eip7702.rs) and [EIP-7709 integration patterns](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/tests/eip7709.rs).
- [Upstream license declaration](https://github.com/DogeOS69/dogeos-revm/blob/516ff663b2fb2503dba8ef6b0d667f16334ac05a/Cargo.toml).
