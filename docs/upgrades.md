# Upgrading the EVM

Use the checked-in fixture requests and expected results to compare the
current and proposed EVM implementations through the same
[v1 adapter protocol](protocol.md). The public reference baseline is
`DogeOS69/dogeos-revm` tag `tsuki-v0.13`, commit
`516ff663b2fb2503dba8ef6b0d667f16334ac05a`.

## Check the baseline and proposed adapter

Run these commands from the repository root on a POSIX system. The default
runner uses `target/debug/dogeos-reference`. The build target passes
`--target-dir target` explicitly so Cargo writes the executable there even
when `CARGO_TARGET_DIR` or Cargo configuration selects another directory.
Use the toolchain pinned in `rust-toolchain.toml` and the dependency resolution
in the working `Cargo.lock`.

```sh
make build
python3 -m spec.runner check
```

Build or wrap the proposed implementation as an executable that speaks v1.
The runner starts adapters in a temporary directory, so use absolute paths
for the executable and any repository files it needs. The example uses the
built reference binary to demonstrate the external adapter interface. For a
build in a different directory or profile, pass the absolute path to its
executable as `--adapter`.

```sh
adapter="$PWD/target/debug/dogeos-reference"
python3 -m spec.runner check --adapter "$adapter"
python3 -m spec.runner check --filter 'sequences.*' --timeout 10 --adapter "$adapter"
```

`--adapter` goes last and consumes the remaining command and arguments.
`--filter` matches case IDs by glob. `--timeout` is per case and defaults
to five seconds. Use the full suite for the upgrade decision. The check
compares the entire normalized result for each case and reports the first
differing field within each failed case.

## Update the reference adapter dependencies

Review the upstream source diff from the baseline commit to the proposed
commit. Check the fork mapping, environment and transaction validation,
gas accounting, precompiles, oracle fee calculation, and state changes
relevant to any affected cases.

Pin the proposed `revm-scroll` Git revision in `Cargo.toml`. Align the direct
`revm` and `alloy-evm` dependencies and their features with the proposed
upstream version so types at the adapter boundary come from compatible
crate versions. Review any required Rust toolchain change. Resolve the
updated dependencies with `cargo build --target-dir target --bin dogeos-reference`.
Review `Cargo.lock`, then run `make check` to build with `--locked` and run
the original suite. Keep the source fixture requests, expected results, and
baseline provenance intact for this comparison.

Handle source compatibility in `src/reference.rs`. Changes to builder or
trait APIs, imports, fork enum names, environment field types, transaction
and recovered authorization constructors, database state representations,
and result accessors or error variants belong in the adapter when the
underlying behavior stays the same. Preserve wire names, widths, nulls,
gas meanings, and full-world state semantics. Map renamed upstream
variants to their existing wire reasons when semantically equivalent.
Review any genuinely new wire behavior as a protocol change.

## Capture and review differences

When a check differs, capture candidate results under a fresh name while
keeping `fixtures/` as the source of truth. The following uses the adapter
path set above.

```sh
python3 -m spec.runner record proposed-evm --adapter "$adapter"
git diff --no-index -- fixtures/cases candidates/proposed-evm/cases
```

`record` runs the same requests, validates responses, and writes a separate
suite under `candidates/proposed-evm/` after all selected invocations
succeed. It sorts object keys recursively in each recorded `expected`
result and preserves array order, source requests, and case order within
each file. That name must be unused. Use `--filter` before `--adapter` for
a focused capture. A diff exit status of 1 means the compared files differ.

Review each changed result alongside the upstream and adapter source diff.
Fix an adapter translation problem or an unintended execution regression
and run `check` again against the original fixtures. Keep expected results
fixed during diagnosis. Regenerating expected results to make the check
pass hides regressions. For an intentional reviewed behavior change, record
the rationale and affected cases, update only the warranted expectations
and related manifest entries, and rerun the full suite.

## Integrity and provenance

`fixtures/manifest.json` identifies the suite format and version and records
each case file's path, case count, and SHA-256 of its raw bytes. Formatting
changes also affect that hash. The runner validates the inventory, hashes,
case counts, IDs, requests, and expected results before starting adapters.

The baseline metadata records the upstream repository, tag, commit, and
`upstream_lock_sha256` for that revision's `Cargo.lock`. The
`adapter_lock_sha256` identifies the adapter's lockfile at baseline capture.
`make verify` checks that hash against the archived
[adapter.Cargo.lock](../fixtures/provenance/adapter.Cargo.lock). Commit the
updated working `Cargo.lock` with a reviewed dependency upgrade. The archived
lockfile and baseline manifest hashes identify the original capture.

Candidate manifests carry forward the source suite's baseline provenance
and hash the newly captured case files. An independent suite needs its own
manifest and case files to run a check. The candidate's `capture.json`
records the source manifest hash, filter, and whether the adapter was
built-in or external. For a built-in capture it records the SHA-256 of the
working `Cargo.lock` and for an external capture that field is null. Record
the actual candidate revision, dependency resolution, and build command
in the upgrade review, since the capture metadata does not identify the
external binary or verify which lockfile a prebuilt binary used.
