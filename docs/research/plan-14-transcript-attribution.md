# Plan-14: own-send transcript display attribution

## Finding

The relay-152 real frame already labelled the affected turn **You**. Its body contained `Message from unknown sender (unverified)` because the native bridge had actually sent that preface; this was not merely a `Names.sender` label.

**Separate prompt-path question for vqro-lead, not changed here:** an owner-bound CLI send with claimed `origin.kind=participant` has `owner_proven=true` and therefore `sender_name=None` (`src/bin/vqro-bridge-pi/main.rs:397-402`), but fails the owner/human-kind plain-body condition (`contract.rs:172-177`), so `provider_client/agent.rs:83-87` emits the unknown-sender preface despite its bound owner principal.

## Producer-only treatment

- Known recorded owner/uniquely launcher-bound agent origins remain authoritative. A native `user` role alone no longer guesses **You**. Per ui-owner's explicit call, origin-less turns have no sender caption: only reported time in normal user-turn styling, with **Sender not recorded (typed in the Pi pane or from before vqro recorded senders).** under collapsed Sender details (generic **the agent pane** unless Pi is actually reported). Old history uses the same quiet caption. Any missing/ambiguous attribution stays time-only. A unique complete-text match may name the actual sender, with **Matched to your send at 13:28 by its exact text (no delivery id recorded).** in collapsed Details (the bound agent name replaces **your** for agent sends). The note uses the actual recorded dispatch time and does not downgrade an already authoritative native origin.
- Otherwise, one bounded existing send ledger supplies display labels through one shared full candidate graph: same resource, epoch, session and incarnation; mutually unique delivery ID first, else exact complete final single-text-block content and reported native timestamp within 60 seconds of dispatch. No fallback from a present different ID. No inferred insertion, receipt, stage or permission.
- Private lifetime-bounded ambiguity witnesses prevent disappearing duplicate rows or retired competing reports from upgrading a former guess. They are capped at two witnesses per retained delivery (at most 32 reports); a later exact ID may resolve ambiguity. An echoed report is never recycled for unidentified new text.
- Only matching delivery + receipt/origin + declared `attributed_user`/`sender_header` proof permits moving the exact bridge-generated unknown-sender preface from visible body to collapsed **Sender details**. Non-owner/human kind is required because owner/human paths can be literal even with that rendering name. The resolved sender remains visible; source copy, canonical entities and original preface remain intact.
- Unknown/custom framing, missing or contradictory receipts, plain/owner/human renderings and literal look-alikes remain untouched. Only one proved outer preface moves; literal inner text remains visible.
- Queue lines use **waiting for Pi** and the unmatched shape **From this pane · earlier · state · preview**; known sender/time replace those fields.

## Evidence and remaining qualification

`tests/test_plan14_attribution.py` exercises the actual pane/SendQueue publication path and asserts publication does not mutate canonical entities or send records or invoke native effects. RED logs precede implementation, including additional disappearing-ambiguity and ui-owner quiet-caption RED cases before their guards. Existing producer fixtures are regenerated through `tests/agent_view_fixture.py`.

Qualification receipts are supplied separately. Protected/copy review, corrected offline fixture proof, the one requested real 80/40 capture, quick and standalone trio remain qualification steps; this note is not a release receipt. No bridge/native prompt mutation is proposed here.
