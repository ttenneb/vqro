# Invalid additive grants and owner recovery (29 December 2026)

The coordination audit P2-3 probe supplied one valid send grant and one unknown-right row. The old pure Policy
constructor rejected the whole snapshot, so an unrelated ordinary grant could disable owner scope preview,
pause and resume. Parent approved replacing whole-snapshot failure for grant validation with whole-row denial.

Policy still uses its one strict `_validate_grant` definition. During snapshot construction only, typed validation
failures exclude the entire row from additive authority. No supported-right subset is retained; no ordinary entry
is repaired or deleted. Explicit new grant issuance/mutation remains strict. Names/membership/overall snapshot
validation, raw traversal and quotas keep their existing error semantics. Every raw grant, invalid or valid, counts
toward MAX_GRANTS so malformed rows cannot manufacture capacity. New-row admission also uses that captured raw
count and actual key presence, not the filtered authority list or a null value as an absence test. Existing valid
updates and occupied-null-key replacement retain their prior admission behavior at the limit; no general
malformed-row repair is added.

Protected R1 controls on83b found two genuine assertion REDs: pure grant issuance and the public fake configuration
action admitted a new absent-key row at the full raw limit because admission still counted only valid grants.
The successor keeps those controls verbatim as regressions (including full-limit update/null-key positives), counts
raw keys for issuance, and preserves the failed source/controls rather than amending them.

Pure Policy retains exact invalid-row count and bounded scalar details: at most8rows/8KiB encoded, including JSON
list/comma overhead, and an explicit incomplete marker. Validator messages are bounded; raw payloads are not echoed.
The existing `coord.status.configuration` returns these details beside unchanged membership diagnostics. There is
no new UI, normal-state prose, panel, ledger, command or Core policy. This respects the relay-172 details-only rule.

The owner rule and independently valid grants remain available despite invalid rows within the existing declared
configuration bounds. Resource exhaustion/oversized overall snapshots still report quota and use generic Core
recovery; this is not a quota bypass. Shared consumers include Agents Stop and tasking authority, so unknown task
rights still confer nothing and supported task rights keep project scope. Older readers can retain the historical
whole-snapshot rejection; no cross-version interoperability promise is made.

`tests/test_coordination_invalid_grants.py` uses pure policy and existing fake engine/store/native-ledger fixtures.
It ports the audit probe and checks actual owner preview/pause/resume, invalid/mixed rows, strict issuance,
additive expiry/task semantics, input immutability, raw quota, bounded diagnostics and ungranted caller refusal.
After P1-1 was installed, fresh baseline controls also exercised its production Agents Stop handler over fake RPC:
an unrelated invalid grant row blocked a separately valid Stop grant, while the mixed-invalid-row denial control
still passed. The successor retains both controls unchanged and runs the actual P1 Stop regression module with
shared policy/tasking tests. This is mock-handler integration coverage, not a native or unauthorized Stop claim.

The baseline13methods produced one assertion RED and22 expected product/API errors (including malformed subtests),
with strict-write/unrelated-config controls still passing. The first normal admission attempt expired before any
Python; the preserved requeue executed normally. No live Core/backend/runtime/model or native effect was used.

Scope excludes automatic grant repair, new grant vocabulary, task engine behavior, P2-1 handover, Core/native
changes and install-map expansion. All qualification uses normal admission/shared-heavy/owned-target/lifetime
isolation, no load waiver. Source, focused/quick, protected review, physical no-restart and live install remain
separate claims.
