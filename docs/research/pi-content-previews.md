# Pi content previews (relay-74)

## Problem and representation

A synthetic reproduction of the reported shape is an assistant message containing about 95 KiB of thinking followed
by a small tool call. The old Pi bridge replaced the whole message when its encoded entity exceeded 60 KiB. This
was a display/storage limit, not filtering by the agent or model. The bridge must preserve independently useful
parts even when one part is large.

Keep **one message entity**, with its existing ordered `content` list. This preserves the message identity, origin,
native timestamps and transcript model. Typed native indices belong to a separately bounded working draft, not
its fitted display list (which can omit slots in the pathological case). Splitting every part into a new entity
would change the item model unnecessarily. The fitter reserves compact tool-call representations first, then text, other
content and finally thinking. Allocation priority never changes the published native order.

- An oversized part keeps a grapheme-safe beginning and a plain note. Thinking uses exact original/shown UTF-8
  byte counts: `This thinking is no longer retained here: N of M bytes kept`, not a promise of a native full copy.
  Other part notes retain their size/open-in-Pi wording. A preview prefix is at most 48 KiB; escaped JSON plus the
  note must also fit the remaining entity budget. Small complete parts stay unchanged. Metadata-only refitting
  does not generate a cut suffix or preview counters when every text byte survived; a complete draft prefix still
  accepts later deltas rather than switching to count-only updates because opaque metadata was discarded.
- Large tool arguments are explicitly labelled **previews**, with `arguments: null`, never partially parsed or
  invented argument objects. The call's name, id and any reported status remain. A compact minimum form fits as
  much of the argument beginning as its budget permits (at most a few dozen bytes for a crowded message).
- The parent-approved pathological exception: if even minimum call representations cannot fit, keep the calls
  that fit in native order and append an exact counted note: `N more tool calls in this message are not shown here;
  see Pi.` No continuation entities. This exception is necessary to keep finite entity/journal limits; it does not
  claim unbounded retention. Other excess content parts likewise get a counted note.
- Large native metadata does not crowd out content. Only bounded identity/time witnesses survive when metadata
  itself is too large. Correlated origin/delivery fields are reserved before fitting content.
- `_preview_bytes` and `_preview_shown` are adapter-derived display byte counts on shortened blocks, not native
  usage facts. Displayed custom/notify notices carry the same offsets on their own `text`. The suffix in `text` is
  always the ordinary-language note. Typed deltas count unseen bytes without
  appending that note to the content or retaining another unbounded native document. Native end content can replace
  the preview with a freshly fitted prefix.
- Only the current started assistant has a native working draft: at most 512 KiB encoded and 4096 native slots.
  It retains native order/indices and prefix plus byte-count records, never generated display notes. Prefixes can
  shrink further under draft byte pressure; native identities/slots are never silently flattened. Beyond either
  cap, the draft freezes and the projection explicitly says `This message is too large to keep updating here;
  see Pi.` The refusal note is reserved before other display parts. End, observed terminal settlement (including
  abort), a new assistant start, epoch change or native exit clears the draft. Late typed deltas after settlement
  are dropped, counted diagnostically and reported once in a plain visible notice until the next native start.
  A full native end still projects its own observed message, not the frozen draft.
- A **core reconnect deliberately keeps the draft**: Pi's process and continuously observed message stream have
  not restarted. The actual core re-registration hook cancels unverifiable dialogs, not the native assistant
  witness. A delta after that hook continues the same entity and epoch. Only native lifecycle/session boundaries
  revoke it; a core-link reconnect alone never loses an otherwise live message.

`extensions/agent_transcript.py` keeps non-thinking preview notes outside independently bounded text folds.
Thinking notes never appear inline in the conversation: only witnessed exact byte loss gets a plain note inside
its Thinking row, before its bounded body details. A fully lost thought still has that row, with no fabricated
copy payload. Legacy rounded notes with equal original/shown bytes are suppressed, not mistaken for loss.
Tool calls still render through their separate tool entities in Activity, never duplicated in the message body.
Clients unaware of the optional byte-count fields still have the plain note in the block's text; no new core
primitive, chunk store, history loader, limit increase or full-thinking retention promise is added by relay-101(a).

## Retention and shared paths

Live messages and the read-only `history.rs` loader converge on the same projection/fitter. Displayed historical
custom messages and native `notify` text use the same single-text fitter. A restored tool result reserves its
small, unambiguously joined tool input before refitting output. No native history/RPC replay is introduced.

The 60 KiB entity envelope, `ENTITY_TOTAL`, entity count, journal record/log limits and history loader's byte/count
window remain unchanged. The working draft has the independent finite cap above; it is not a retained history
mirror, and generated counts/suffixes never re-enter native delta input. Old history can still fall out of the normal bounded tail; this change is not a full-history
or full-tool-output retention promise. Existing tool execution-result omission handling is otherwise unchanged.

## Regression evidence

- `tests/pi_content_parts.rs`: live and file-restored reproduction, text/thinking priority without reordering,
  200 large tool calls, a single huge call, exact counted pathological overflow, multi-byte/combining/ZWJ and
  escaped prefixes, exact escaped notice budgets after metadata removal, custom/notify notes, repeated-message
  journal limits, old-jargon absence, deltas after clipping, live cumulative call overflow, native draft caps/clear,
  terminal settled/aborted messages without an end, late-delta refusal once, and core-reconnect continuity.
- `tests/test_pi_content_previews.py` and `tests/test_thinking_notice.py`: thinking loss inside its row only;
  text/tool-argument notes outside folds without duplicating Activity; complete 17,000-byte legacy previews,
  exact UTF-8 counts, zero-kept thinking, invalid counters, all Thinking modes/table and canonical immutability;
  exactly-once text/thinking/notice rendering, custom/notify cut notes outside the notice line limit,
  generated overflow/capacity notes outside folds, and invalid UTF-8 byte offsets ignored.
- `tests/pi_resumed_bridge_history.rs` additionally launches the actual production bridge against a private
  provider-wire peer and a Python Pi fixture. A harmless native configuration response emits a synthetic message
  with exactly 95 KiB of thinking and a read call/result; the actual item stream passes through Python ItemView,
  transcript and Activity rendering. It asserts one completed Activity row with `fixture.txt`, the thinking prefix
  (including folded content), and the exact byte-loss note only inside its Thinking row. No real core, runtime/session,
  model, credentials or tool execution is involved; the child's environment is allowlisted without Herdr identity.
- Relay-78 qualification: `main` at `45f92aa4` includes the original fitter `f771eed0` and settlement follow-up
  `afcaf577` (the main equivalent of the offered `c7ab5373`, not that branch's literal commit id). The Pi bridge
  sources and part tests match the offered pin. The private negative control restores the pre-fix whole-message
  omission shape only in a scratch copy of the fitter: the bridge smoke fails on the missing transcript preview
  note, while the independent Activity row still exists. Unmodified production passes the smoke and all 20
  part-test cases. This is current-source/build evidence, **not installed-image qualification**.
- Existing Pi state/history/custom-message suites guard correlation, native time witnesses, joined inputs and
  history-window behavior.
