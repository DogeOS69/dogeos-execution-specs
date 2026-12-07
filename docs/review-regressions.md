# Review regression checks

The 67 additions to the original 130 fixtures were recorded with the adapter
pinned to `dogeos-revm` `516ff663b2fb2503dba8ef6b0d667f16334ac05a`.
Run `make verify` to check the full fixture suite and the regressions below.

| Review finding | Regression check |
| --- | --- |
| Historical adapter lock | The golden properties check the archived lock against the original manifest digest. A temporary working lock update passes that check and an altered archive fails it. |
| Native transfer gas | Both Tsuki forks forward 12000 gas. The wrapper checks the CALL flag and balances. Independent gas arithmetic checks total gas of 30597 on success and balance reverts, and 33597 on unauthorized CALL. A separate wrapper observes zero returndata on success. |
| TsukiV2 inheritance | The [coverage matrix](../COVERAGE.md#inherited-rules-covered-at-tsukiv2) lists the pinned boundaries. A wrapper routes TsukiV2 RIPEMD-160 calls through Galileo and the runner rejects six mismatches. |
| Pre-TsukiV2 L1 fee | Galileo and Tsuki cover exact and one-short funds after gas prepayment. Each fork has a sequence in which rejection preserves balance and nonce for a subsequent transaction. |
| Cargo build directory | CI sets `CARGO_TARGET_DIR` during `make build` and checks that the default runner's executable exists at the explicit target path. |
| Refund cap and floor | An existing EIP-7702 authority triggers the one-fifth cap at Euclid. At Feynman the calldata floor wins over spent gas minus the capped refund. Both results have independent gas and delegation-state assertions. |
| Candidate object order | Recording through the reference and a wrapper with recursively reversed result keys produces equal case bytes and manifest hashes. Requests and ordered sequence steps are preserved. |
| CALL value overflow | A reference wrapper that refunds the value on outer success fails on the wrapper balance. Returning child gas on overflow fails on spent gas with either outer outcome. |
| CREATE value overflow | Charging value to the creator on an overflowing CREATE fails on creator balance. Keeping the deployed code and nonce after outer REVERT fails on target state. |
| Beneficiary reward overflow | Reference wrappers that wrap or saturate beneficiary balance fail on gas-only, mixed-fee and execution REVERT vectors across all three forks. |
| Normalized validation errors | The `validation.*` fixtures check reason, error data and unchanged state. Reference wrappers that bypass nonce and base-fee checks produce mismatches. |
