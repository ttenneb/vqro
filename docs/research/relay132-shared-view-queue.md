# Relay132/135: shared View and message inspection

Original light snapshot `526ea353` used wording-on137 `58c9cdb4`.
The combined wording/UI series is semantically restacked on installed Stage 1
`dafebe23355fded42f15b06f867f9acb3ef84fc4`; its native Queue projection and
independent sent-report history remain intact.
This is not a runtime/client qualification or an install offer.

## View and gear

- `agent_view_settings.presentation_rows` supplies labels, field order and native
  option pickers to both `Agents.view_rows` and `Collections.agent_view`.
- Common field order is Thinking, Tools. Context-specific values retain their
  source-defined order: Stack Tools **Summary, Show**; pane Tools **Show, Summary,
  Hide**. Tools Hide is deliberately not added to Stacks. Owner confirmed this
  interpretation; see `core-protocol.md`, Agent presentation profiles, and
  `agent-view-mode-regression.md` (the explicit Stack restriction).
- The Stack's old per-value list with a default checkmark is replaced by one
  pick-one row per axis showing its current value; the values themselves are not
  expanded or broadened.
- Sender, System and summary filters remain pane-local. Stack-only collection
  settings follow the shared component. Profile authority, inheritance and CAS
  writes are unchanged.
- Delivery details (including Auto help) and Usage details start collapsed. Plain
  summaries disclose the existing exact diagnostics behind Technical details.
  The unchanged retention paragraph lives only inside Delivery Technical details.
  Native queue clearing remains the existing separate native operation.

## Messages

- One unique failed/unconfirmed record opens a focused message. Multiple records
  use Needs attention, Waiting or sending, and History groups. Stage 1 earlier
  ACK reports go into History, never a second current Queue. Their queued summary
  is report-tense ("queued it earlier") and their focused title says "sent earlier";
  failed/unconfirmed titles keep their original distinction. Technical text is
  unchanged. Native queue occurrence identities, duplicate preservation, unavailable
  observations, paging and the nested history hint remain Stage 1's mechanism.
  Full-message links
  select the exact public delivery, not an inferred resource, path or list index.
- A focused message has a creation-time headline, one-line clipped preview,
  producer-supplied reason and existing retry/edit controls plus eligible Dismiss.
  Its complete control-safe retained message is behind collapsed Details; exact
  existing failure/mode diagnostics remain behind Technical details. There is no
  retention paragraph in this popup.
- Clear failed is present only for at least two eligible failed records. It
  selects only `failed`, with exact displayed revisions, never unknown records.
  Per-row Dismiss narrows the existing handler with a delivery selector and keeps
  principal, eligibility, revision and unknown-confirmation checks. It invokes no
  native operation. Unchanged all-row API requests retain their original scope.
- Accepted is not delivered; unknown is not rejection. Retry eligibility and the
  existing duplicate-send confirmation are unchanged. No operation is replayed.

## Popup identity and bounds

`core-protocol.md`, Popup, requires a stored renderer declaration; live-only
publication does not declare a view. Source review caught the initial per-delivery
live-only draft before any renderer qualification. A regression against the real
`Agents.declarations` failed, and that draft/evidence is retained outside git.

Owner approved reuse of the existing declared `agents-send-queue-<resource>` view.
Its transient focus is **resource-shared**, like existing gear/tools popups: two
windows inspecting one resource see the same focus. Independent popup identity is
out of scope. Actions retain exact delivery/revision arguments, and a lost focused
record shows a gap rather than silently selecting another message. The existing
per-client `popup.reveal` points to the public queue row ID.

The full message uses the existing fixed-popup publisher, not ordinary-panel
truncation. `agent_display.VALUE_BYTES` matches `limits::LIVE_VALUE_BYTES` (1 MiB).
Tests pass both an exact 64-KiB ASCII body with a tail sentinel and an exact 64-KiB
Unicode/quotes/backslashes body through that publisher without loss. This is
producer/budget evidence, not executed Rust/OpenTUI rendering evidence.

## Verification status

`tests/test_relay132_ui.py` uses real producers/handlers and in-memory public-core
fixtures without creating workers, sockets or processes. It covers shared pickers,
collapsed gear sections, complete messages, declaration validity, exact resource
pinning, revision/authority refusals, unknown confirmation, failed-only counts,
shared-focus action identity and missing-record disclosure.

The focused suite plus pure wording and Stack policy/group suites: **97 PASS**
on the resolved Stage 1 restack (the original snapshot had 93). New controls cover
independent duplicate native observations, unavailable-queue history nesting and
earlier-ACK popup/history wording. Static comparison also preserves the complete
native-queue module, the bottom-row native projection and unchanged delivery
identity/eligibility mechanisms. This is not native/client execution evidence.
Agents-owner's original pre-commit and semantic-union looks found no defect; the
shared earlier-ACK wording was explicitly approved. The original review's two defensive notes
were applied: copy the helper's technical list before extending it, and use plain
native-queue labels directly. An additional unknown-command Dismiss control
verifies the "may still finish in Pi" warning, Cancel default and retained late
result correlation.
Original REDs, the rejected identity draft and subsequent logs accompany the
external review packet; old-source evidence is not relabelled. Existing threaded
producer fixtures
were updated for the intentional structure/action changes but are not yet rerun.
Heavy quick/native/80- and 40-column checks require a new owner grant and remain
pending behind the assigned workspace work. No merge, push, live install or model
request was performed.
