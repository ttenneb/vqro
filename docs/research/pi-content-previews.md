# Pi content previews (relay-74)

## Problem and representation

A synthetic reproduction of the reported shape is an assistant message containing about 95 KiB of thinking followed
by a small tool call. The old Pi bridge replaced the whole message when its encoded entity exceeded 60 KiB. This
was a display/storage limit, not filtering by the agent or model. The bridge must preserve independently useful
parts even when one part is large.

Keep **one message entity**, with its existing ordered `content` list. This preserves the message identity, origin,
native timestamps, typed-delta indices and transcript model. Splitting every part into a new entity would change
all of those concerns unnecessarily. The fitter reserves compact tool-call representations first, then text, other
content and finally thinking. Allocation priority never changes the published native order.

- An oversized part keeps a grapheme-safe beginning and a plain note describing its original UTF-8 byte size,
  displayed prefix size and that Pi has the full text. A preview prefix is at most 48 KiB; escaped JSON plus the note
  must also fit the remaining entity budget. Small complete parts stay unchanged.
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

`extensions/agent_transcript.py` renders only preview **notes**, outside independently bounded thinking/text folds.
Tool calls still render through their separate tool entities in Activity, never duplicated in the message body.
The old whole-message replacement did not affect those independently projected tool entities. A note hidden past
the transcript's own hidden-row byte limit would not be a visible explanation of the cut. Clients unaware of the
optional byte-count fields still have the plain note in the block's text; no new core primitive is needed.

## Retention and shared paths

Live messages and the read-only `history.rs` loader converge on the same projection/fitter. Displayed historical
custom messages and native `notify` text use the same single-text fitter. A restored tool result reserves its
small, unambiguously joined tool input before refitting output. No native history/RPC replay is introduced.

The 60 KiB entity envelope, `ENTITY_TOTAL`, entity count, journal record/log limits and history loader's byte/count
window remain unchanged. Old history can still fall out of the normal bounded tail; this change is not a full-history
or full-tool-output retention promise. Existing tool execution-result omission handling is otherwise unchanged.

## Regression evidence

- `tests/pi_content_parts.rs`: live and file-restored reproduction, text/thinking priority without reordering,
  200 large tool calls, a single huge call, exact counted pathological overflow, multi-byte/combining/ZWJ and
  escaped prefixes, custom/notify notes, repeated-message journal limits, old-jargon absence and deltas after clipping.
- `tests/test_pi_content_previews.py`: thinking/text/tool-argument cut notes outside folds without duplicating
  Activity, custom/notify cut notes outside the notice line limit, invalid UTF-8 byte offsets ignored.
- Existing Pi state/history/custom-message suites guard correlation, native time witnesses, joined inputs and
  history-window behavior.
