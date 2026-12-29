# Daily Stop authority and restart explanation (29 December 2026)

The coordination audit found the daily Agents Stop route bypassed the authority already present in managed restart
and coordination control. Popup confirmation was consent only. This correction stays in replaceable extensions,
not Core policy, and uses current cooperative C2 attribution (AS6), not process authentication.

`agents.stop_confirmed` now checks before any popup and at the last read-only cut before its existing effect:
configured owner; uniquely observable coherent self; exact coordination stop right; or current protected direct
launcher. Owner is evaluated before ordinary grant parsing and optional coordinator access. The original requester
helper remains the callback/owner definition; `Policy.has` remains the grant definition; the existing read-only
policy-B source check remains the launcher proof. There is no permission inferred from args, environment, labels,
placement or consent. A lagging owner cache cannot grant the former owner's implicit Policy owner right.

A host kill requires authority for every observed served agent. A graceful choice can remain while an unauthorized
collateral kill choice is omitted. Identity, capabilities, coverage, host/serves confirmation, no escalation and
accepted/observed/UNKNOWN reporting stay intact. The guard creates no grant, intent or durable permission ticket;
these are current snapshot cuts, not an atomic Core permission boundary or a lifetime guarantee. A read-only
failure is not evidence of permission; a post-effect UNKNOWN is never converted to a safe retry.

Verified Agents forwarding is allowed only in the existing read-only `notice.restart.check {source}` branch.
Restart prepare and protected continuation still require their existing principals/verified Pi actor. The service
already joins actual connection/supervision fields; the body cannot select a forwarding role.

The existing `notice.parent` resolver optionally explains one protected ACTIVE current-core attested tail. Current
native pin, head and captured receipt/role resolution must agree; a plain session match is not lineage. The bounded
summary says “same conversation, restarted” with predecessor/successor resource ids and an opaque reference.
`agents.context` projects that explanation without qualifying generic snapshot identity or minting stop/resume
rights. Missing/ambiguous/historical/held/changed-pin evidence stays unknown. This is not a new lineage state machine.

Regression tests use existing fake Core and protected coordination handler fixtures only:
`tests/test_agents_stop_authority.py`, `tests/test_stop_preview_lineage.py`; no real stop, backend or runtime.
The preserved baseline RED run had26executions:15assertion failures,3missing-projection/forwarding product errors,
8positive/conservative controls. Existing tests independently cover native rejection/UNKNOWN, exact coverage,
changed host/session and bounded policy-B lineage. No replay or live unauthorized-stop reproduction is needed.

The first signed candidate914 failed real installed-copy qualification: its separate helper was absent from the
explicit install map. Protected controls also caught malformed neighbor-native data breaking grant/refusal handling
and a peer appearing during popup authorization being included in an unchecked kill choice. The successor keeps the
authorizer inside the existing mapped Agents module (no install-map/shared Pi helper change), reuses the existing
native-facts normalizer, and removes the host-kill choice if its served set changes across authorization. The real
product-map import test runs isolated Python on both platform layouts without checkout fallback; all three edge
regressions remain explicit controls. The failed pin, quick and physical-root evidence are retained, never amended.

A later protected R4 control found two genuine popup assertion REDs: revoking the selected target's grant or
removing that selected identity during authorization still allowed a graceful popup because its denial entered the
collateral-only fallback. The combined successor puts only other served endpoints in that fallback and validates
the selected endpoint outside it before constructing any popup. The host set is checked after that fresh cut;
selected denial is never suppressed and no atomic-after-read or unauthorized native-kill claim is made.

The full release gate subsequently exposed an unbound Stop E2E CLI: interaction consent did not select owner
identity. The fixture now selects the actual private owner and observes its callback, retaining an independent
unbound denial and all old assertions. The close-confirm fixture additionally exercises the real default-owner
client's Stop command, rendered consent and click. Its prior KeyError hid an observed ended/bridge-unavailable
launch result before any Stop; the underlying native exit cause is unproven, not repaired or retried here.

For deliberate human CLI use, an explicitly unbound Core client gets a quoted one-line POSIX owner lookup/Stop
command in `next:`; declared agent/ambiguous callbacks still only get ask-owner. The added E2E fixture exercises
the exact offered command once on a separate private synthetic native using the production-default Rust bridge;
that test's actual execution result belongs in its qualification receipt, not inferred from the fixture. No model runs.
An actual default-owner TUI Stop passed on af52; its offered-command E2E then caught an inline-error rendering bug:
the normal RPC-kind suffix contaminated the copied shell text. The correction uses existing `Extension.refuse`
(`next.text`, rejected outcome), so the CLI's existing separate next-action line stays executable; no CLI/Core
change is needed. The E2E selects that one actual rendered line, never strips a kind suffix to conceal the bug.
No new CLI flag, Core policy or automatic retry is added. **The fence prevents mistakes by well-behaved agents,
not deliberate owner-identity borrowing.** Unbound is not human proof; any tightening belongs to plan-24 later.

Scope excludes gate representation/pair continuity, invalid grant-row repair, general downtime handover, Core,
SDK and native runtime changes. The separately requested wording correction to D32/coordination§4 is doc-only:
ordinary daily message sends are open, not protected by the coordination notice-permission gate.
