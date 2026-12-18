# Interim agent pane history budget (2026-12-18)

The conversation budget is **960 KiB**, formerly 160 KiB. This is an interim longer tail, not hours of history,
complete history, or a bridge-retention change. The accepted synthetic tool-heavy measurement was about
31–42 minutes visible (previously 6–9), four-pane TUI RSS about 80–86 MiB, mean update redraw 40–50 ms,
and roughly 0.8 MiB republished per message per subscribed client. These are workload-specific observations,
not performance guarantees. Paging/on-demand older history remains separate work.

## Unchanged publication limits

| Stage | Bound and source |
| --- | --- |
| Conversation | 960 KiB encoded rows, newest blocks retained; startup and notice reserve is subtracted (`extensions/agent_transcript.py:42,1632–1642`). |
| Individual rows/groups | Markdown text 60 KiB, below the protocol's 64 KiB formatted-text bound; plain lines 4096 B; output lines 1024 B; tool copy/arguments 8 KiB; step details 24 KiB; Activity 64 KiB (`extensions/agent_transcript.py:25–35`; `docs/spec/core-protocol.md`, Formatted text). Tool tables remain independently 512 KiB (`extensions/agent_transcript.py:872`). Startup popups use the conversation budget minus their own wrapper reserve (`extensions/agent_transcript.py:1451,1491`); inline startup remains 64 KiB (`:1216`). |
| Panel wrapper | Conversation budget + 32 KiB = **992 KiB**, before binding notices; overflow drops old rows with the existing bounded-panel warning (`extensions/agents.py:2269–2280`). |
| Binding notices | Public `agents.bind` admits at most four notices / **4 KiB** (`extensions/agents.py:1347–1350`), appended after panel budgeting (`:2393–2398,2425–2438`). A saturated wrapper plus those notices is **996 KiB**, leaving 28 KiB for the encoded view identity/array overhead below 1 MiB. Arbitrary raw workspace writes are not a promise of bounded notices: final core admission still applies. |
| SDK / RPC | `Extension.publish` calls `view.publish` directly (`extensions/vqro_ext.py:720–723`). SDK methods are capped at 4 MiB (`:70,237`); core incoming methods and ordinary control backlog are 4 MiB (`src/rpc.rs:19–22`). Sub-1 MiB publication requests/events fit without changing either cap. |
| Core live content | **1 MiB per encoded `[view,content]`**, **8 MiB globally**, content depth 64 (`src/limits.rs:18–19,27`; `src/server.rs:857–884`). A rejected growth leaves the previous publication and event sequence unchanged. Four maximal panels fit; aliases/popups/other extensions share the same global pool and can still cause an honest `too_large` refusal. |
| Pi bridge | Unchanged: 60 KiB/entity, 512 entities, 512 KiB total (`src/bin/vqro-bridge-pi/state.rs:9–13,87`), 512 KiB native restore tail / 128 messages (`history.rs:5–8`). The panel raise cannot recover history already pruned or absent on restore. |

The existing “earlier conversation not shown here (pane limit)” and reported-tail coverage notes remain
unchanged (`extensions/agent_transcript.py:1876–1884`). No core, bridge, journal, transport or row cap was raised.

## Regression evidence

`tests/qa_limits.rs::maximal_agent_panel_fits_unchanged_live_limits` runs `tests/agent_panel_limit.py` against
an isolated real core via the production Python SDK. It projects overflowing conversation history, checks newest
retention and both notices, saturates the panel wrapper exactly, adds the full permitted binding-notice payload,
and admits four panels. It also checks recursive text-row limits, SDK request headroom, wrapper overflow by one
byte, exact 1 MiB core admission, atomic one-byte-over rejection, the exact 8 MiB global boundary, refusal beyond
that global boundary, and clearing. This is publication admission evidence, not a runtime attachment or UI timing grade.

RED-first: using a 1 MiB conversation budget made the maximal-panel publication fail with `too_large`; the old
160 KiB setting failed the requested-budget assertion. The 960 KiB setting passes. Existing truncation fixtures now
size their overflowing inputs from the current budget; fitting startup popup data is no longer required to truncate.
