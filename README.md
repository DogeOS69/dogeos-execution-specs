# DogeOS execution specs

This repository contains 278 versioned JSON fixtures for DogeOS EVM behavior.
Use them to compare an upgraded EVM with the behavior of the public
[dogeos-revm tsuki-v0.13 baseline](https://github.com/DogeOS69/dogeos-revm/tree/516ff663b2fb2503dba8ef6b0d667f16334ac05a).
The fixture manifest pins the baseline revision, both Cargo lockfile digests and
each case file's SHA-256 digest.

## Run the suite

Use Linux or macOS, Python 3.10 or newer, and Rust 1.96.1 with the components
specified in [rust-toolchain.toml](rust-toolchain.toml). Building downloads
public Cargo dependencies. Executing fixtures requires no network node, keys
or chain data.

```sh
make check
make verify
python3 -m spec.runner check --filter 'opcodes.blockhash-*'
```

The check runner executes each case through the reference adapter and compares
the entire result with the committed expectation. The Rust adapter calls
DogeOS transaction execution for single transactions and transaction sequences.
Dedicated fee vectors call the L1 fee function against seeded oracle storage.
The Makefile builds the default adapter at `target/debug/dogeos-reference`.

## Compare another implementation

```sh
python3 -m spec.runner check --timeout 10 --adapter /path/to/adapter
python3 -m spec.runner record proposed-upgrade --adapter /path/to/adapter
```

An adapter reads one input JSON object on stdin and writes one result JSON
object on stdout. The runner sends only the version, fork, execution kind and
input data. Recording places results under a new `candidates/<name>/`
directory for review.

- [Coverage matrix](COVERAGE.md)
- [Fixture format and adapter protocol](docs/protocol.md)
- [Upgrade and candidate review workflow](docs/upgrades.md)
- [Review regression checks](docs/review-regressions.md)

## Scope

The suite covers selected execution-layer behavior from Shanghai through
TsukiV2. Full block state-transition validation, fork scheduling, signed
transaction decoding and signature recovery, and compression implementation
are outside its scope. The Reth-level one-time NativeDogeToken predeploy,
witness generation and verification, txpool behavior and data availability
are also outside its scope. Native transfer fixtures seed minimal EVM bytecode
at the authorized NativeDogeToken address. Value transfers, contract creation,
and beneficiary rewards use synthetic balances near the `uint256` limit to
pin compatibility at boundaries outside the chain's reachable supply.

## License and attribution

Dual-licensed under [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE).
The public baseline crate declares the same license options. Fixture patterns
for precompile boundaries, upfront balance, EIP-7702 authorizations and
EIP-7709 warmth draw on its published tests. See the source references in the
[coverage matrix](COVERAGE.md).
