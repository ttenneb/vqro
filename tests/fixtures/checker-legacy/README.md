# Pre-public-name checker fixture

`runtime.tar.gz` is a deterministic `git archive` of these source files at `746fd87c`, compressed with `gzip -n`:

- `extensions/testing_unit.py`
- `extensions/testing_setup.py`
- `extensions/vqro_testing.py`
- `extensions/vqro_process.py`
- `extensions/vqro_transport.py`

Archive SHA-256: `488e388eb02436d6b403c191c3e0723a31fb9b384e9b6014c83060d54e4e1366`.

They are the actual earlier checker bytes, not current modules with their imports patched. The fixture contains
only repository source under the repository licence; no state, receipts, native binaries, profiles or credentials.
The test stages a fresh private representation of an old sealed checker, records its receipt once, then proves
it still verifies and executes `--help` under that original receipt after a new helper-aware closure is staged.
No existing real sealed bundle is opened or changed.
