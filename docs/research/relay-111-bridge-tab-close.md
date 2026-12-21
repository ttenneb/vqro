# relay-111: closing diagnostic bridge views

## Reproduction and cause

A private core, real Python Pi bridge, fake Pi native process and real Rust TUI reproduce the reported
symptom: closing its diagnostic tab leaves it visible with `opening tabs.close-confirm…`.
The command has published the confirmation's live content, but never declared its panel view.
No backend kill refusal is involved in this reproduction. It does not inspect or diagnose live user state.

- `extensions/agents.py:1458-1480`: **Bridge terminal** delegates to `tabs.show` on the agent's terminal host.
- At pre-fix `9e51fbe2`, `extensions/tabs.py:276-311` and `extensions/panes.py:97-154` treat that terminal as
  a running program and request the shared close confirmation.
- At that pin, `extensions/vqro_views.py:205-215` publishes content and returns a popup hint, without a
  `view/tabs.close-confirm` or `view/panes.close-confirm` declaration.
- `src/tui/mod.rs:830-838` and `extensions/clients/opentui/src/app.ts:317-337` require a declared view kind.
  Live content alone cannot supply it. Both actual clients reproduce this defect in the new PTY control.
- The unconfirmed command has not dispatched a stop. Supplying `stop:true` to the old terminal-close path
  would instead reach `resource.kill` (`vqro_views.py:147-155` at the old pin).

### Introducing commit and the client history

`79bd350518dbeb559a2d5efbaa5f561a966cfa17`, **2026-11-22 16:44 EST**, introduced these close confirmations
without declarations. Its parent closed views without this confirmation path. The two suggested suspects,
`f4a0e2c0` and `b3830949`, neither removed declarations nor introduced the client requirement.

The client-side wait wording is earlier: `15f79d7b6ef58d071f5c02314e4b2b508a0a3786`,
**2026-11-20 04:57 EST**, introduced the pending `opening …` path in both clients to handle a declaration event
arriving after a reply. Its parent already refused an undeclared popup. The initial Rust client
`198d2e7c` also resolved view kinds from persisted view declarations. At `79bd3505` itself, `view_kind` still
reads the declaration, not live content. Thus source history does **not** support a later client regression
making previously valid close confirmations invalid. The report that closing worked after that commit remains
unexplained by the available evidence; it is not silently promoted into a verified historical runtime result.

The historical path was reconstructed with `79bd3505` tabs/panes against the current private client and an
unchanged `confirm_popup` body; newer unrelated shared helpers were retained for current fake-agent fixture imports.
It reproduces the same missing popup. This is not an entire historical-build qualification.

Why the tests missed it: `test_close_kill.py` asserted FakeCore's live content and returned popup hint, but its
fake publisher did not require a declaration. The earlier real-core `e2e_agent_stop.py::close_last` used
`keep:true` for tabs and a plain shell for default pane close; both skip the running-program confirmation.
Neither test opened and clicked this confirmation in a rendering client.

## Fix

- Declare both close panels on extension activation; keep changing text in live content. Cancel is the first
  selectable action, then Keep, then Stop, so a fresh Enter only dismisses the confirmation in both clients.
  Tab wording uses it/them according to the number of programs the close would stop.
- A terminal's explicit `bridge:true` marker or association as a known agent's host makes its tab/pane close
  presentation-only. Names, argv, busy state and agent-panel placement are not used to guess bridge identity.
  `stop:true` cannot turn this close into a bridge kill. **Stop agent…** remains the explicit stop surface.
- Known unavailable/ended endpoints remain protected; removing or pausing the agent panel does not grant kill
  authority. A bridge-only close needs no popup and leaves its agent pane alone.
- Repair the other same-class popup omissions listed below, separately from the close-view repair.

## Today's one-line workaround (no tab coordinates)

From a checkout containing the helper, run:

```sh
python3 scripts/hide-agent-bridge-tabs.py r205
```

Only the agent ID is supplied. The helper reads `vqro call workspace.snapshot`, prints the discovered bridge
tabs/panes, then invokes **only** `tabs.close keep:true` or, inside a mixed tab, `panes.close keep:true`.
The latter preserves the other panes. Each effect gets a fresh layout version and the existing close-binding
guard. Targets are processed in descending layout-path order; changed identity/selection or an unknown effect
stops the script without replay. Stack child references are not ordinary tab/pane targets and remain untouched;
no enclosing ordinary tab is promoted to a whole-tab close if its subtree contains a Stack. Ordinary bridge
siblings can still be removed without changing the nested Stack.
Closing a last tab/pane retains the existing replacement-shell policy. `--vqro` selects an explicit executable;
normal endpoint selection is unchanged. This is a human-invoked workaround, never an automatic recovery action.

Private proof on the original pre-fix close implementation: three bridge-only tabs in two layouts and one
bridge pane in a mixed tab were removed. Other tab/pane nodes were checked against their original values;
the agent pane, live host and same fake-native PID survived. No Stop command or terminal kill was issued by
the helper. The original reproduction's private services had already been stopped, so this used a fresh
reconstruction of that setup rather than replaying its old coordinates or resource IDs.

## Popup caller audit

Scope: all bundled Python extension-produced `client.popup` hints, shared `confirm_popup` users, and dynamic
publications those hints name. Live-only composition data is not required to be a standalone panel. Forwarded
hints keep their original declaration owner. Client-local recovery popups use built-in declarations.

| Hint producer(s) | Declaration path / result |
|---|---|
| `vqro_views.py:217-227`; tabs/panes close | **Fixed:** startup contributions in `tabs.py` and `panes.py`; these are the only `confirm_popup` callers. |
| `panes.py:393` | **Fixed:** `panes.move-to` startup declaration. |
| `tabs.py:600` | **Fixed:** generated workspace/group/Stack-child move picker variants, including whole-group variants, declared at startup. |
| `tabs.py:188,824`; `tab_stacks.py:137` | Existing declarations for new-group, settings and migrate-stack panels. |
| `entry_inspector.py:84` | **Fixed:** dynamic inspector declares its panel before publishing; target entry values are not persisted in it. |
| `agent_launch.py:233` | **Fixed:** dynamic observed-worker placement-recovery panel declares before publishing; native launch is never replayed. |
| `agent_restore.py:810` | **Fixed:** dynamic conflict panel declares before publishing; no new stop/resume authority. |
| `agent_collections.py:251,353,419,450,493` | **Fixed:** static add/settings/profile-picker/agent-view declarations and dynamic archive confirmation; main reconciliation includes static panels. |
| `agent_integrations.py:250,375,418` | **Fixed:** direct Settings-page popup declaration; preview already declared in its constructor. |
| `agents.py:1486,1518,1570,1606,1643,2200,2368,2579,2623,2693,2746,3103,3218,3397` | Existing per-agent declarations in `Agents.declarations` (`3440-3459`); agent list declared in initialization (`837`). |
| `agent_restart.py:219,876` | Existing confirmation/details/report declarations in constructor (`48-53`). |
| `vqro_placement.py:109` | Caller-supplied declaration is applied before popup placement (`102-108`), or an existing declared view is reused. |
| `workspaces.py:543` | Existing switch panel startup declaration (`577`). |
| `sidebar.py:1162,1326` | Existing view/search panel startup declarations (`1344-1345`). |
| `settings.py:735,819` | Existing main declaration (`900`); dynamic detail declaration (`802`). |
| `logs.py:141` | Existing `logs.tail` declaration and `logs.rows` panel fallback (`170-171`). |
| `tmux_server.py:165,174` | Existing panel declaration in constructor/reconciliation (`107,127`). |
| `tasking_board.py:68,89` | Existing board/detail declarations in constructor (`46-48`). |
| `testing_unit.py:572,583`; `testing_integration.py:287`; `testing_perf.py:645` | Existing report declarations in startup paths (`611`, `289`, `647`). |
| `pi.py:83,240`; `codex.py:87,188`; `claude_code.py:85,219` | Existing runtime chooser/settings declarations in launcher constructors (`pi:56-58`, `codex:55-58`, `claude_code:57-59`). |
| `account_credentials.py:329` | **Fixed in review:** the shared account chooser declares its command-derived panel before publication; finite launcher declarations alone do not cover this dynamic emitter. |
| `accounts.py:193,384,403`; `accounts_form.py:196`; `accounts_codex_logins.py:57` | Existing declarations in Accounts constructor (`55-60`). |
| `codex_cutover.py:69` | Existing declaration in Codex constructor (`56`). |
| `agent_launch.py:378`; `agents.py:2020,2638`; `tabs.py:179`; text client `580` | Forwarding/consuming existing hints, not new popup-view authors. |

## Regression coverage and qualification

- `tests/test_close_confirm.py`: actual tab/pane extension startup declarations, then live confirmation publication.
- `tests/test_close_kill.py`: known bridge tab/pane default and stop-confirmed closes; missing/paused/unavailable/ended
  agent panels; explicit bridge marker; ordinary-program controls. All new behavioral cases have pre-fix RED controls.
- `tests/test_popup_declarations.py` and additions to existing collection/restore/plugin tests cover the other omissions.
- `tests/popup_contract.py` / `test_popup_contract.py`: one generic static declaration contract over all bundled
  source, resolving actual contribution/set/declaration paths, aliases, finite loops and dynamic prefix patterns,
  not a list of view names. Declaration patterns must cover the entire emitted pattern, not merely overlap it;
  a literal declaration cannot satisfy a dynamic emitter. Popup dictionary aliases are resolved, and unresolved
  popup objects fail explicitly. It checks 70 popup patterns in about two seconds. An archived pre-fix tree fails
  with 21 missing declarations under the stricter review controls. A synthetic untested popup, including a new agents-prefixed name alongside
  the entire current source tree, also fails. The earlier runtime observer was discarded: it repeated unrelated
  suites and reported incomplete mock startup fixtures. The retained static guard catches untested additions.
- `tests/e2e_close_confirm.py`: real private core/backend and real PTY clients; both Stop and Keep are clicked for
  tab and pane confirmations, with host-state/layout readback. Fresh Enter is tested first in each case: it only
  dismisses the confirmation, preserving the tab/pane and live program. Both clients also hide a real Pi bridge/fake native
  without removing the agent pane or ending the native PID. An unrelated sentinel tab survives every case.
  Existing matching OpenTUI dependencies are borrowed read-only; no install is performed. Private Bun cleanup
  uses the same executable/HOME/socket scoping as the established OpenTUI harness, including TERM/KILL escalation.
- Gate integration: generic popup guard in quick/full; both actual client probes in full. Missing optional
  OpenTUI dependencies report SKIP, never PASS. This task runs targeted probes, not a release gate or installation.

No live sessions, profiles or credentials were used. No merge, push or install is authorized by this evidence.
