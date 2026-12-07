# Execution fixture protocol v1

An adapter reads one UTF-8 JSON request from stdin through EOF and writes one
UTF-8 JSON response to stdout. A fixture record contains `id`, `request`, and
`expected`. The runner sends only `request`, with the fields `version` (the
integer `1`), `fork`, `kind`, and `input`. The response has exactly two fields,
`version` (also `1`) and `result`. There is one fresh process and temporary
working directory per request, including one process for an entire sequence.

Exit zero with a valid response for every representable outcome, including a
revert, halt, or normalized `error`. Use a nonzero exit and stderr for execution
failures outside the protocol, such as malformed input or an upstream error
with no v1 mapping. Reserve stdout for the response and stderr for diagnostics.
The runner treats a nonzero exit, timeout, or malformed response as a failed
case.

## Encoding and fork selection

Every listed field is required. A nullable field takes either its specified
type or JSON `null`. Unknown fields and duplicate object keys are invalid.
Object key order and insignificant whitespace do not affect comparison.
Arrays preserve order. The runner enforces the wire schema on fixture
requests and adapter responses.

| Type | Encoding |
| --- | --- |
| `u64` | JSON integer from 0 through 2⁶⁴ − 1 |
| `u128`, `u256` | Quoted unsigned decimal, within the indicated bit width. Use `"0"` for zero and omit leading zeroes, signs, and separators. |
| Bytes | Lowercase `0x`-prefixed hex with two digits per byte. Use `"0x"` for empty bytes. |
| Address | Bytes of exactly 20 bytes |
| Word | Bytes of exactly 32 bytes, including leading zeroes |

The case-sensitive fork names, in activation order, are `shanghai`,
`bernoulli`, `curie`, `darwin`, `euclid`, `feynman`, `galileo`, `tsuki`,
and `tsukiV2`. Select the supplied DogeOS fork explicitly. The block number
and timestamp supply EVM context.

## Requests

| `kind` | Fields of `input` |
| --- | --- |
| `transaction` | `chain_id` (u64), `block` (block object), `tx` (transaction object), `pre_state` (world) |
| `sequence` | `chain_id` (u64), `block` (block object), `transactions` (array of at least two transaction objects), `pre_state` (world) |
| `l1_fee` | `rlp` (bytes), `compression_ratio` (nullable u256), `compressed_size` (nullable u64), `oracle_storage` (storage map) |

A block has `number`, `timestamp`, `gas_limit`, and `base_fee` (u64),
`beneficiary` (address), `difficulty` (u256), and `prevrandao` (nullable word).

| Transaction field | Type and meaning |
| --- | --- |
| `type` | `legacy` (0x00), `access_list` (EIP-2930, 0x01), `dynamic_fee` (EIP-1559, 0x02), `set_code` (EIP-7702, 0x04), or `l1_message` (0x7e) |
| `caller` | Address of the already determined sender |
| `to` | Nullable address. Null requests contract creation. |
| `nonce`, `gas_limit` | u64 |
| `chain_id` | Nullable u64 transaction chain ID. The input-level chain ID configures execution. |
| `gas_price` | u128 gas price or maximum fee per gas for a dynamic-fee transaction |
| `priority_fee` | Nullable u128 maximum priority fee per gas |
| `value` | u256 |
| `data` | Bytes of calldata or initcode |
| `access_list` | Array of objects with `address` (address) and `slots` (array of words) |
| `authorizations` | Array of objects with `chain_id` (u256), `delegate` (address), `nonce` (u64), and `authority` (nullable address) |
| `rlp` | Nullable bytes supplied to L1-fee accounting |
| `compression_ratio` | Nullable u256 fixed-point ratio supplied to L1-fee accounting |
| `compressed_size` | Nullable u64 compressed payload size in bytes |

`dynamic_fee` and `set_code` require a non-null priority fee. `set_code`
requires a call destination and is the only type that can carry authorizations.
Legacy transactions require an empty access list. Fork-specific transaction
validation still applies, including the Euclid activation of `set_code`.
The v1 type list excludes blob transactions.

EIP-7702 authorities are supplied pre-recovered. An address means valid
recovery and a null authority means invalid recovery. The EVM still applies
the authorization rules. `rlp` supplies opaque bytes for fee accounting.
Adapters use the structured fields for execution and perform no signature
recovery, RLP encoding validation, or consistency check between those bytes
and the structured transaction. A null `rlp` means the payload is missing,
while `"0x"` is a supplied payload of length zero.

For `l1_fee`, `oracle_storage` supplies slots at the L1 gas price oracle
address `0x5300000000000000000000000000000000000002`. The request evaluates
the fork's fee calculation directly. Feynman uses `compression_ratio` until
Galileo, with unity represented by `"1000000000"`. Galileo and later use
`compressed_size`. Fee-charged `transaction` and `sequence` steps obtain
oracle values from their current world state.

## World state and sequence execution

A world is an object keyed by address. Each account has `balance` (u256),
`nonce` (u64), `code` (raw bytes), and `storage` (storage map). A storage map
uses word keys and nonzero u256 values. Absent slots read as zero, and zero
slots are omitted from both inputs and results. EIP-7702 delegation
designations are represented by their raw bytes, `0xef0100` followed by the
20-byte delegate address.

`pre_state` supplies the entire fixture world. Each transaction's `state`
returns the full committed world, including unchanged accounts. Accounts
created by execution appear if they survive, and deleted or nonexistent
accounts are omitted. An explicit empty account is distinct from an absent
address. Untouched empty accounts remain present. EIP-161 clears touched empty
accounts on commit, with the reference preserving newly created accounts in
that cleanup.

Each sequence step runs with the same fork, chain ID, and block environment.
Commit each executed transaction before the next step, including the
transaction-level effects of reverts and halts. A normalized error commits
nothing and the next step still runs. Per-transaction execution context, such
as transient storage and access warming, resets between steps. The EVM applies
per-transaction validation, including checks against the supplied block
environment. The sequence requires no block assembly or cumulative block gas
validation.

## Results

A `transaction` result is the object described below. A `sequence` result
contains only `steps`, an array of these transaction results in input order,
with one entry per transaction.

| Field | Type and meaning |
| --- | --- |
| `status` | `success`, `revert`, `halt`, or `error` |
| `reason` | Stable reason string on halt or error, null on success or revert |
| `error_data` | Reason-specific object on error, null otherwise |
| `gas` | Gas object on success, revert, or halt, null on error |
| `output` | Return or creation bytes on success, revert bytes on revert, null on halt or error. Empty output is `"0x"`. |
| `created_address` | Address on successful top-level creation, null otherwise |
| `logs` | Committed receipt logs in order on success, empty array otherwise. A log has `address` (address), `topics` (array of up to four words), and `data` (bytes). |
| `state` | Full world after the step, equal to the pre-step world on error |

The gas object has five u64 fields.

| Field | Meaning |
| --- | --- |
| `used` | Final receipt gas, the greater of the floor and gas spent minus the capped refund |
| `spent` | Total gas consumed before the refund and floor adjustment, including intrinsic gas |
| `refund` | Effective refund after capping and the floor check. It is zero when the floor exceeds gas spent minus the capped refund. |
| `intrinsic` | Upfront transaction gas computed from the fork and transaction fields |
| `floor` | EIP-7623 minimum gas reported for the transaction, zero before Feynman and in L1 message results |

The floor can raise `used` above `spent`. L1 message results report zero
refund. L1 data fees are accounted for separately from EVM gas units.

Halt reasons are `out_of_gas`, `memory_limit`, `memory_out_of_gas`,
`precompile_out_of_gas`, `invalid_operand`, `sstore_sentry`,
`opcode_not_found`, `invalid_fe_opcode`, `invalid_jump`, `not_activated`,
`stack_underflow`, `stack_overflow`, `out_of_offset`, `create_collision`,
`precompile_error`, `nonce_overflow`, `create_code_limit`,
`create_code_prefix`, `initcode_limit`, `overflow_payment`,
`static_state_change`, `static_call_with_value`, `out_of_funds`, and
`call_too_deep`. Detailed engine diagnostics are outside the normalized reason.

| Transaction error reason | `error_data` fields |
| --- | --- |
| `insufficient_funds` | `required`, `balance` (u256, the values from the failing balance check) |
| `intrinsic_gas_limit` | `intrinsic`, `gas_limit` (u64) |
| `floor_gas_limit` | `floor`, `gas_limit` (u64) |
| `tx_gas_cap` | `cap`, `gas_limit` (u64) |
| `nonce_too_high`, `nonce_too_low` | `tx`, `state` (u64 nonces) |

The following transaction error reasons take an empty `error_data` object.

`priority_fee_over_max`, `gas_price_below_base_fee`, `block_gas_limit`,
`caller_has_code`, `overflow_payment`, `nonce_overflow`, `initcode_limit`,
`invalid_chain_id`, `missing_chain_id`, `empty_authorizations`,
`set_code_not_supported`, `missing_prevrandao`, `missing_excess_blob_gas`,
and `missing_rlp`. Other upstream execution errors, including unhandled
transaction-path L1-fee calculation errors, cause a nonzero adapter exit.

An `l1_fee` result has `status`, `fee`, `reason`, and `error_data`. Success
uses `status: "success"`, a u256 `fee` in wei, and null `reason` and
`error_data`. An error uses `status: "error"`, null `fee`, and one of these
reason and data pairs.

| L1 fee error reason | `error_data` fields |
| --- | --- |
| `missing_oracle_value`, `missing_compression_ratio`, `missing_compressed_size` | Empty object |
| `invalid_compression_ratio` | `ratio` (u256) |
| `invalid_compressed_size` | `compressed_size`, `tx_size` (u64 byte counts) |

## Scope

Fixtures cover selected EVM execution and L1-fee behavior. The full-block
state root, Reth predeploy transitions and other block-level processing,
witness generation, transaction pool, data availability, proof generation
and verification, and stateless block verification (SBV) require separate
coverage.
