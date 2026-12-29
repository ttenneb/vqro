# Coordination missing-name/pre-load event correction

The December29 independent coordination audit found two missing imports which the
mocked package-claim catalogue tests did not exercise: `Path` in the production
catalogue callback and `CoordinationError` in the bounded pre-load end-event failure.
The callback still uses the existing descriptor-confined packaged catalogue reader;
it never probes a runtime/version/profile to authorize a pull.

`tests/test_coordination_catalogue.py` calls that production callback/reader against a
private packaged layout. `test_plugin_claim_guard.py` exercises a package-bound take
using the same callback rather than a catalogue lambda. The only patched value is
the package directory (`coordination.__file__`), not the callback, asset reader or claim.

A malformed ended-resource event is not end evidence. It is logged and skipped,
including before the service loads; it no longer poisons unrelated coordination
bootstrap or discards valid buffered exact-end facts. Conflicting/bounded capture
failures remain fail-closed and now preserve their true `overloaded` reason rather
than a missing-name error. No absence/quiet time becomes end evidence, no handover or
native effect is inferred from a malformed row, and no input is replayed.

`check.sh quick` (also full/nightly) includes the receipted `undefined-names` step
before the expensive build. `scripts/check_undefined_names.py` adapts the audit's
stdlib AST scan over top-level bundled `extensions/*.py`; it never imports/executes
those files. Findings, unreadable input and syntax errors return nonzero. This is a
coarse whole-module missing-binding check, **not a lexical linter**: a name bound in
another scope can mask an error; wildcard imports are unresolved/skipped; dynamic
bindings are not analyzed. Zero findings is not proof of all Python name resolution.
No new dependency, production loader or broad allowlist is added.

The gate inventory test retains the frozen pre-D31 suite set unchanged and adds this
new check explicitly to quick/full/nightly; no prior test is dropped. These changes
contain no Core/native/protocol code. Extension-only eligibility and no-restart
physical qualification are separate receipts, not permission for a live installation.
Stop authority, gate representation, downtime handover and malformed grant policy
are separate audit work and are not changed by this correction.
