PYTHON ?= python3

.PHONY: build check test fmt clippy verify

build:
	cargo build --locked --target-dir target

check: build
	$(PYTHON) -m spec.runner check

test:
	cargo test --locked --target-dir target
	$(PYTHON) -m unittest discover -s tests

fmt:
	cargo fmt --all --check

clippy:
	cargo clippy --locked --all-targets --all-features -- -D warnings

verify: fmt clippy test check
