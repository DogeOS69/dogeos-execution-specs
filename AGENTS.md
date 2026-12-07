# Pull requests

Use a scoped title for every pull request in the form
`type(scope): summary`. Choose a scope that names the affected component,
for example `test(fixtures): cover EIP-7709 slot warmth after revert`.

# Golden fixtures

Use the review workflow in [docs/upgrades.md](docs/upgrades.md) for changes to
committed expectations. Run `make verify` before opening a pull request.
