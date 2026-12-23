# Workspace Git facts on demand (relay-130)

The former workspace worker refreshed every saved repository and registered worktree every 20 seconds, including rows hidden by collapse, filtering or `+N more`. Read-only Git already disables optional locks; this change removes unnecessary reads rather than changing locking or durability.

## Mechanism and boundaries

- Discover topology at startup. Cache last-good presentation facts, including available live snapshot data after an extension restart; this adds no persistence or lifetime guarantee.
- Subscribe to the sidebar's published live content, not every panel. Schedule facts for its actual page/tree rows after collapse/filter/cuts, not the terminal's pixel viewport. New rows and reopening a repo refresh those rows; one worker coalesces requests. A row hidden during a scan is skipped before subsequent status/ahead reads.
- Existing workspace activation/switch/reselection schedules refresh. Sidebar layout/tab selection advances a transient `workspace_focus` value in its existing live projection so reselection works even when the selected layout does not change. There is no OS focus hook, client change or additional navigation transaction.
- Deduplicate status by canonical path, topology by common Git directory, and ahead comparisons by the tree's chosen reference. A cheap common-directory/worktrees stat tick notices topology changes; a five-minute deadline catches up visible facts. Ordinary badge publications do not schedule another scan.
- Explicit `workspaces.refresh` still reads all facts. Failed Git reads retain last-good fields; a changed membership version discards an in-flight presentation result and reschedules it.

**Presentation is not authority.** Membership and removal still read live membership/ownership and retain CAS fencing. Cached `changed_only` facts for hidden rows are deliberately allowed to be stale: showing a row or explicit full refresh updates it. No cached badge authorizes an effect.

## Add/open change-event correction

An unchanged full-gate sidebar-tree test exposed a catalog-only first publication after Add with no client.
New membership is now observed with its default-visible fact scope before that first publication; opening an
entry schedules the same scope even without a sidebar consumer. The existing filter/cut selector is shared
with the sidebar. Rows explicitly publish `checked: false` until applicable last-good observations exist;
`true` is not a freshness promise. See [the data contract](../spec/workspaces-data.md).

The measurements below describe the initial implementation. The correction leaves idle scheduling unchanged;
its startup/action counts are historical, not claims for the corrected change-event path.

## Evidence

Private fake-backend core; three repositories, 170 linked worktrees (173 initial checkouts), same restored fixture for both sides. Only workspaces/sidebar extensions enabled, no model/Pi, real sessions or network access. The qualified relay-120 core image is reused; this change is Python-only. The extension-source digests and image/harness digests are recorded with the receipts.

Each side observed **180 seconds idle** after warm-up. The baseline ran 2,816 Git commands (**938.666/min**); the candidate ran **zero**. Startup commands fell **352 → 57**. Wall/monotonic gaps were zero.

| Candidate action | Git commands | Status reads | Ahead reads |
| --- | ---: | ---: | ---: |
| Existing workspace switch | 36 | 15 | 12 |
| Repo expansion | 16 | 7 | 6 |
| `+N more` | 105 | 51 | 51 |
| External worktree addition | 150 | 72 | 69 |

The addition phase follows expansion, so it refreshes the larger, currently visible set. All observed candidate status/ahead paths belong to the final 72-row visible set; the newly added hidden worktree received neither read. The baseline action windows had zero reads because its periodic timer had not fired; they are not evidence of immediate baseline freshness. Raw windows explicitly flag possible timer overlap.

Light focused tests: **149 passed** (82 workspace, 67 sidebar), including 16 new cases for scope, restart/failure retention, triggers, expiry, mid-scan collapse and live authority. Native paired smoke is separate from the qualifying three-minute receipt. Core stop records passed and the enclosing systemd unit/cgroup was empty after exit. Exact-pin quick and standalone upgrade qualification are separate release gates, not claimed by this measurement.

Measurement receipts are attached to the offer, not committed.
