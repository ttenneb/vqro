# Pi terminal commands: source-qualified viewer guidance

Relay-47, 4 December 2026. This is UI classification for a refusal, NOT new native-command, login,
account-isolation or authentication qualification. No native runtime/login was executed for this change.

## Evidence

Read-only inspection of the published `@earendil-works/pi-coding-agent` packages named below (each package's
`package.json` supplies its exact version and repository `https://github.com/earendil-works/pi.git`):

| Version | Public registry artifact | SHA-256 |
|---|---|---|
| 0.87.0 | `dist/core/slash-commands.js:2–27` | `3c4b7576c59d81e39e7dff4a847fdb51021fbea544a7880746018866a599f1e6` |
| 1.5.2 | `dist/core/slash-commands.js:2–27` | `093860b01a21d07ee53457e566f46f238d80f51634092713fae832184e7dbb88` |

Both `BUILTIN_SLASH_COMMANDS` registries have the same 24 names: settings, model, tree, thinking, scoped-models,
export, import, share, bug, copy, name, session, changelog, hotkeys, fork, clone, trust, login, logout, new,
compact, resume, reload, quit. Private/unlisted interactive shortcuts are deliberately not inferred as public names.

- 0.87.0 `docs/rpc.md`, **get_commands**, line 853 explicitly says built-in TUI commands are excluded, handled only
  in interactive mode, and would not execute through `prompt`.
- 1.5.2 `dist/modes/rpc/rpc-mode.js:562–588` builds `get_commands` only from registered extension commands,
  prompt templates and skills. It does not import the TUI built-in registry.
- 1.5.2 `dist/modes/interactive/interactive-mode.js:2653–2783` handles the public commands in its interactive editor,
  including model selection (2663), login (2741) and logout (2747). Public names come from the canonical registry,
  not a guessed list of all private handlers.
- Existing vqro Pi send preflight is in `src/bin/vqro-bridge-pi/main.rs` (`send`): with extensions loaded, a leading
  slash namespace is unknown and the literal-send contract refuses before the native RPC. This is not native login.
- Existing composer failure keeps the draft: `src/tui/mod.rs`, `send_composer`/`invoke_then`; only a successful reply
  produces `Msg::ComposerSent`. Guidance therefore raises the ordinary unsupported error, not a success/popup ACK.

## Boundary

Only the composer UI intercepts an unadvertised public name when CURRENT retained startup facts report `Pi` and
an exact inspected version above. Positively advertised extension/template commands keep existing dispatch precedence.
Unknown names, unqualified versions/runtimes and the public literal `agents.send` API retain existing behavior.
No input is sent to Pi for the new refusal. A derived, bounded notice exposes the existing `accounts.show` action;
it never selects credentials, invokes `accounts.sign_in`, opens a terminal, or replays the refused command.
Only the bounded public command name and current inventory/capability fence are retained, never draft arguments.
A changed inventory/capability or a new attempt invalidates the notice. Accounts is optional; its failure never
turns the refusal into a native send.
