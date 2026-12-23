# Bottom-only Working activity (relay-133)

## Cause and policy

`0ede83990b9e4ec35cb3ed59956975eda4bd4b6a` replaced the bottom Working row with phase/header spinner targeting and a post-fit heading fallback. It also promoted active phase labels to plain styling while completed labels were dim. The Rust ticker changes the spinner glyph; no Rust ticker parity defect or exact original flicker cadence was established.

`ece15ca6` restores one selectable, unpinned `working:<boundary>` row after the fitted transcript, above the composer. It is dim, nonessential and `compact:omit` in presentation mode; it never becomes required input context. Phase/message/agent headings do not own general activity. Scrolling away can hide the tail; End/follow sees it. The existing nonessential/context safety guard is retained.

Activity truth still comes from confirmed native lifecycle/state, scoped child activity, incompleteness and actual pending requests. The activity projection does not invent work from an unfinished message or completed tool. Uniform dim phase-label and column styles no longer change with activity publications; semantic palette rendering remains unchanged.

**Intentional visible change:** the old ` · Writing` sender-header suffix is removed along with heading activity. General work is represented by the bottom Working row instead. The real ` · Waiting` header for an observed wait remains.

## Byte fitting

`extensions/agent_transcript.py::rows` retains the existing 1024-byte coverage/separator allowance and separately reserves the exact encoded Working tail plus its separator before fitting blocks. Presentation metadata (`compact`, `group`) exists before this measurement, so the final presentation pass does not grow that row. Activity is not made essential to survive fitting.

Permanent producer tests pin the actual fitter budget in both presentation modes, bounded large-turn output, latest-turn/scoped activity, waits/completion, phase style invariance and native entity immutability. The Rust regression `working_bottom_only_and_phase_label_colour_stable_across_timer_and_full_frames` checks four successive glyph frames, timer-only painting and forced full-publication redraws, complete label cells/styles, both focus states and Thinking summary/message forms. The upgrade harness also checks three real Rust frames and actual emitted SGR foreground/intensity.

## Qualification evidence and limits

- Focused Rust: 422 passed, two existing ignored, including the explicitly listed new multi-frame test. The initial Python run retained three stale expectations and one new ANSI-parser error; all were fixed. A nice-priority, isolated retry against the unchanged hash-pinned debug core passed all 178 tests in the five producer/panel/harness modules.
- Changed-producer proof used actual Pi **1.5.2**, its real bridge and the actual agent panel. A public `agent_start` hook never resolved before the first model request. Public native `get_state` reported `isStreaming:true`, `isCompacting:false`; a transparent byte-for-byte RPC tee retained only bounded safe status fields, never inserted events. The canonical running resource drove the changed producer's Working row.
- Short history rows were **explicitly synthetic**, created by the installed Pi `SessionManager` API and then loaded by real Pi/bridge. They were neither model-generated nor taken from a human session. Native runtime activity was real, not an injected busy fact or an unrelated idle smoke.
- Three successive observed animated Rust frames at widths 120/121/120 included fresh viewport/border witnesses. Only the bottom Working glyph animated above Message; Thinking and Tool Use foreground/intensity stayed identical. This establishes candidate behaviour, not the historical flicker's cadence or physical display presentation time.
- The private user/network/PID namespace differed from its parent, contained only loopback and no routes, and all network counters stayed zero before/after. The guarded model function was never called. The owned native Pi was birth-checked and killed without releasing the hook; complete private cleanup passed. No human settings, sessions, credentials or live service were used.

The successful native receipt is `p133-w78oe_zb/receipt.json`, with native status reads, canonical resource/publication, three text/raw-ANSI captures and frame metadata. The harness hash recorded there is `bf5aedf95e921a5b560c95a75144848e019663bbb872d5abbf33a0e6a6c4ae05`. Earlier isolation-guard (empty route table) and capture-fixture (Show lacks a literal Thinking heading) failures remain under `p133-a42apc8f` and `p133-wid73sdg`; neither is reported as a qualification pass.

Exact final-pin quick and upgrade Gate C results belong to the release offer and their receipts; the preceding focused/native evidence is not a substitute for them. This stream does not merge, install or publish the candidate.
