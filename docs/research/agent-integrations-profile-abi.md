# Identity-only integration profile interface (working draft)

This interface carry declares the upcoming `agent-integrations` provider manifest without enabling an extension,
installing observers or changing native configuration. The complete Settings implementation remains a separate
reviewed change. A declaration is not evidence that any profile is installed, observed or restorable. Consumers
must remain inert when the registry/profile is missing or disabled. This prototype interface is not frozen.

## Nonsecret registry

Settings alone writes ordinary attributed configuration at `doc/settings/agent-integrations`:

```
{v:1, profiles:[{
  v:1, id, revision, family:"claude-code"|"pi"|"codex", runtime:"claude"|"pi"|"pi1"|"codex",
  executable_argv:[literal words], config_dir:<explicit absolute directory>,
  integration:"identity-only", enabled:false|true, installed_asset_revision:<opaque revision>,
  native_mode:"tui", lifecycle_qualified:false|true, preferred_resume?:false|true
}]}
```

Profile ids are safe ASCII identifiers (1–64 bytes); revisions are positive integers through 2^53−1.
`installed_asset_revision` is empty before installation and otherwise a nonempty string through 256 UTF-8 bytes.
Do not put credentials, native settings, backups, prompt text or session-store contents in this document.
Private originals, journal, activation and receipts live under the selected state directory's `integrations/`.

Each runtime/config root is explicit. Default hand-typed profiles are TUI profiles; missing native mode is
unqualified, not an inferred TUI or RPC. Installation qualification and end/liveness qualification are separate.
`lifecycle_qualified` defaults false and requires matching owner-reviewed private-native start/end evidence for
the selected mode. RPC-only or fixture-only evidence must not qualify hand-typed TUI liveness. A user toggle or
an observed start cannot upgrade that proof. Multiple profiles sharing a config directory need an explicit
preferred resume profile, never alias/foreground/PID inference.

The approved version-query catalogue uses `["{executable}","--version"]` for a single executable. A loader/script
profile requires an exact `[absolute_loader,absolute_script]` row in `qualified_prefixes` and the template
`["{executable}","{script}","--version"]`. A template alone never authorizes arbitrary scripts or suffixes.
No prompt, authentication, session or subcommand flags belong in these profiles. No shell/alias expansion.

## Activation

`<selected state>/integrations/profiles/<id>/activation.json`, mode 0600 with private 0700 parents:

```
{v:1,id,revision,family,integration:"identity-only",enabled:false|true,installed_asset_revision}
```

Observers perform NO profile/activation filesystem I/O, at startup or shutdown. Legacy activation-path arguments
remain syntactically present but ignored; absent context is inert. The PUBLIC registry is authoritative: install
enables last after verified filesystem/receipt work; removal commits public disable/revision withdrawal first,
before filesystem/lock effects, and stops on an uncertain acknowledgement. Consumers reject disabled/stale facts
and withdraw old eligibility. Already-loaded revoked observers may still send local identity to core until exit;
it is discarded for selection, not prevented before the wire. Reinstall/asset changes need a new profile revision.
No forced agent reload or stop, input, inbox rights, receive grants or Unpause. Complete added runtime lifetime,
including lingering helpers, is bounded by200ms; no background filesystem work is started by observers.

## Observation status

The consumer publishes live content `agent-integrations-status`, never a workspace transaction for each event:

```
{v:1,profiles:{<id>:{revision,
 observation:"unobserved"|"observed"|"ambiguous"|"ended"|"revoked-loaded",
 unique_panes:<int>,ambiguous_panes:<int>,events_observed:["start","end"],reasons:[<fixed codes>]
}}}
```

Settings accepts only matching id/revision and bounded values. Absent/stale status remains unobserved/unknown.
Several unique panes are normal; ambiguity is per pane, not a global claim that every session conflicts. Start-only
observation is not end-hook coverage or Codex trust. Native `/hooks` approval remains a separate human action;
installation never synthesizes trust hashes. Revoked-loaded means previously observed code may remain cached,
not proof of a running OS process. Public events_observed is volatile verified-packet evidence, never persisted
flags carried through update/restart. Pi payload mode is native ctx.mode only; it must match qualified mode.
Claude/Codex report mode not-reported and require their separate normal-interactive qualification (no mode inference).
Inspect fresh-reads the registry and returns profile_registry_version plus record_version. Piece4 must fence BOTH
versions before acting: either changes -> recheck/unknown. Observation and configuration never guarantee future restoration.
