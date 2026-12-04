# Fresh installed launch argv guard (source evidence, not native qualification)

Coordinator ruling379: v3 is **fresh only**. Native session/persistence selectors, loading/disabling overrides and mode overrides choose visible plain launch with no injected legacy extension/principal/receive grant. Other suffix arguments remain allowed and the **entire final argv** (including generated account arguments) is hashed inside the v3 manifest and exactly compared by the backend. V2 identity restore retains its separate saved-file/argv checks. Full Codex tier1 is not offered (§12); it remains plain regardless of selector syntax.

`plugin_launch_selection.fresh_argv` is a deliberately conservative token exclusion, NOT a recreation of any native parser. It checks all arguments after the executable, including approved prefix arguments, equals spellings and tokens after `--`. It never queries/imports a native CLI. Unknown/future versions still need qualification; these source facts do not qualify native loading, mode or foreground behavior.

## Pi / Pi1

Exact cached sources:
- Pi0.87: `~/.local/lib/node_modules/@earendil-works/pi-coding-agent/dist/cli/args.js`, SHA256 `342739b0da9f16d23ed3ad44cc467adc6c62389b014425ad0d7040101100078a`.
- Pi1.5.2: `~/.local/share/pi1/node_modules/@earendil-works/pi-coding-agent/dist/cli/args.js`, SHA256 `6c1a82465ba2e809068e84605c650cbe44cbff700ab691e79bfe390360817f35`.

P0/P1 lines: --mode40/41; --continue/-c46/57; --resume/-r49/60; --no-session76/87; --session79/90; --session-id82/93; --fork85/96; --session-dir88/99; --print/-p124/145; --extension/-e135/156; --no-extensions/-ne139/160. These all choose plain. Native `--` terminator is23/24. Native builtins do NOT normalize equals/short-attached forms (unknown-long/short handling217–236/241–260); equals spellings are nevertheless refused conservatively. No invented -s/-m alias. See private source audit `program/impl/pi-cli-argv-source-guard.md`.

## Claude2.1.329

Read-only mmap of the cached `@anthropic-ai/claude-code-linux-x64/claude` executable shipped within Claude Code2.1.329's npm dependency tree; previously independently measured SHA256 `30e2724e2aecb1bf5dc9f3130901afb71c5fa229051c190a6d7ad9aff6378d6d`. Embedded CLI declaration strings at byte offsets: `-c, --continue`157267804; `-r, --resume [value]`157267904; `--session-id <uuid>`157272748; `--settings <file-or-json>`157253336; `--managed-settings <json>`157253460; `-p, --print`157259052; input/output-format157262012/157260836. Embedded option table contains setting-sources154473076, resume-session-at154474524, resume-drops-turn adjacent, fork-session154475900 and no-session-persistence adjacent. These selectors/mode/settings overrides choose plain; short r/c/p attached forms are conservatively excluded too.

All `--plugin*` spellings choose plain. Cached public plugin CLI reference `plugins-cli-reference.md:943–958` (reviewed cached public source snapshot, titled “Plugin commands reference”) describes --plugin-dir/--plugin-url session-only loaders and precedence over installed copies; the exact binary's option table includes --plugin-url154474216. No CLI execution/version query occurred. A broad regex read-only audit timed out; bounded mmap literal reads supplied these source offsets instead.

## Codex0.170 (no full caller)

Cached source audit `program/impl/vqro-plugin-codex-inventory/native-cli/source-notes.md`: native29eb79e9 `cli_src_main.rs:365–389` resume UUID/NAME with --last/--all; `shared_options.rs:34–36` --profile/-p and67–68 --cd/-C; `config_override.rs:19–36` global --config/-c, tests9–24 cover equals/attached short. Clap+builder4.5.58 pinned; cached Arg docs1054–1063 describe value grammar. Internal tui resume_* fields are clap(skip), NOT public --session options. All Codex normal full calls remain unsupported/plain, not partially parsed/admitted by this guard. Source only; no parser or native execution.
