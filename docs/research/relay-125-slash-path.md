# relay-125: leading paths and retained queue rows

## Native evidence (22 Dec 2026)

`tests/pi_path_send_real.py` is an opt-in real Pi **1.5.2** + real Rust bridge regression. It runs in a
private user/process/network namespace with private HOME/agent directory, no inherited Herdr identity,
no credentials and an offline provider through Pi's public provider API. The receipt records the exact
CLI path/version and bridge/harness hashes. It exercises actual composer submission, native RPC events,
exact user-message correlation, `/quit` refusal, Retry and the Edit popup.

The direct RPC controls deliver both `/srv/private/x.zip please look` and
`/unknown-private-word please look` unchanged as native user messages. Pi does not swallow unknown
leading slash text. In the pre-fix whole bridge, neither string reaches native `prompt`: the bridge's
conservative unknown-namespace rule refuses first, while the agents ledger incorrectly classifies
core `outcome:rejected` without the SDK-local `sent:false` flag as Not confirmed.

Local baseline evidence and the committed regression's RED run against the predecessor bridge (first
leading-path send refused) are private receipts on the development host, named in the relay-125 offer;
they are not portable fixtures or installed-state claims.

Verified immediate workaround: **start with a word, e.g. `File: /srv/…`**. A word-prefixed path passes
through the real bridge unchanged. Retrying the unchanged leading path on the old bridge repeats its refusal.
No inspection or mutation of the human's live queue/session was performed: these controls establish the
cause of this exact refusal, not proof about every historical row. Restarting the agents extension clears
its live ledger without replay; it does not undo any native effect.

## Approved boundary and implementation

- Use the current complete native command inventory, including with extensions loaded. A declared
  command/template/skill invocation stays on the explicit command path or is refused as non-literal by
  `agent.send`; other slash-leading text is passed unchanged. A missing/incomplete inventory refuses before
  native dispatch; composer loading/refused-command guidance stays at the input, not in a queue row/chip.
- This is **best effort**, not a permanently closed namespace. Pi's `registerCommand` accepts any nonempty
  string and can be called after the inventory snapshot without a change event. RPC `prompt` does not
  expose `expandPromptTemplates:false` (Pi 1.5.2 `dist/modes/rpc/rpc-mode.js:314–337`); native lookup reads
  the current command map (`dist/core/agent-session.js:1782–1805`). A later registration can still expand
  or handle text exactly as in Pi. Keep `literal:none` and receipt `may_transform:"unknown"`; never silently
  prepend or escape the human's input. Agents-owner approved this adjustment for relay-125.
- Explicit core/provider `outcome:rejected` proves no effect without requiring a redundant local `sent` flag.
  Error kinds, missing ACKs and negative native replies alone still do not prove that no effect occurred.
- Retry and Edit Send keep one visible queue-row identity but mint a fresh native delivery id and retire
  the preceding retained lookup. The previous attempt may still arrive; replacement is not cancellation.
  A stale replacement id refuses rather than creating another entry. Edit uses an existing public popup
  composer, prefilled with the retained text and focused at its end, and never changes the main draft.
  Save is available only for locally held Waiting-for-mode messages and sends nothing. Already handed-off
  entries have no Edit; failed/unconfirmed entries offer Send again with the duplicate-risk warning. A late
  delivery/state change refuses with a next step and leaves the edited draft in the popup. Fresh empty popup
  history is used; no new client API is added.

Changed-path real-Pi and native Rust 80/40-column captures are GREEN (private receipt named in the
offer). Captures include both Waiting/Save and
Not confirmed/Send again editors; `.ansi` captures verify the reversed-cell software cursor at the literal
text's end (Rust paints it in `src/tui/panel.rs`, not the terminal hardware cursor).
The follow-up native keyboard check is GREEN (private receipt named in the offer):
it clears the draft, types `/` into the focused popup (not the advertised filter), then types a path and presses
Enter in both Save and Send again variants, with 80/40-column `*-path-*` captures. Save makes no native prompt;
Send again produces the exact native user message.

Protected review caught an added refresh before recipient capture. It was removed: the original displayed
resource and native identity fences are admitted before any refresh; a subsequent alias rebind refuses even
when the two agents have equal epoch/capability/session pins. The existing
`test_agent_send_queue_review.QueueReview.test_alias_rebinding_with_equal_native_pins_never_retargets_literal_or_slash`
is part of the complete send/queue focused set (277 related tests, including pane/identity/session/restart).

The native queue test fault-injects a malformed input transform in a private extension to obtain a real
negative Pi preflight ACK, then explicitly retries and edits that retained row. It does not claim that such
an extension fault caused the reported path failure.
