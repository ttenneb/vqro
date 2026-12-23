# Sidebar tab selection and alias focus

Relay-124 native qualification exposed a lost target in `sidebar.tab`: rows already carry an explicit
layout, group path and tab index, but the producer returned only `client.focus.view`. Repeated view IDs
then opened the occurrence picker instead of focusing the selected tab. The repair preserves the known
canonical selector and returns Reveal plus Focus, as structural placement already does. It selects the
same first leaf of the chosen tab as before; it does not reinterpret resource identity as view identity.

## Supported shapes and verification

The real alias cases are distinct view IDs sharing one resource, and a shared view qualified by distinct
Stack entries. Tests cover both, full nested Stack ancestry, a changed group path and an empty tab.
The selector is obtained from the public SDK's `layout_occurrences`, matched to the selected tab's subtree;
there is no client-private `@occ` construction, visible-ordinal guess, new contract or client policy change.
The producer's focused tests first failed three genuine selector assertions with one empty-tab control
passing; after the repair, the existing sidebar regression set and the new tests pass. Native qualification
is separate and must demonstrate both supported alias shapes against a private production sidebar.

## Explicit limitation / follow-up

The literal same view repeated in two **plain** tabs outside Stacks has the same canonical selector
`{entries: [], view: shared}` twice. The existing protocol deliberately requires refusal or an explicit
picker even with the complete selector; Reveal cannot add identity that the selector does not contain.
That picker remains correct and is not changed by this repair. If a real workflow needs direct targeting
of that shape, consider a generic path-qualified leaf selector with suitable identity/version fences;
never select the first or currently visible candidate as a workaround. This is a follow-up, not a new
contract in relay-124.

Private qualification retained the initial defaults-bootstrap and unsupported-key-scope fixture failures.
A later literal plain-tab shared-view run showed this picker in both clients; its baseline band-only
"focus passed" observation was invalid because it did not establish focus leave. The corrected fixture
and assertions must distinguish actual pane focus from an unmapped selection band, and keep the shared
resource in the distinct-alias-view case. The final offer must identify which evidence passed and which
attempts were unsuccessful, rather than treating these setup/shape failures as product regressions.
