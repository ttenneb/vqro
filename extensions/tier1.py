#!/usr/bin/env python3
"""vqro extension: tier1. New Claude Code and Pi agents in a plain terminal, each with vqro's pull plugin wired for
that launch only (coordination-v0 section 7, tier 1). The human's own ~/.claude and ~/.pi are never read or written.

- Claude Code: `claude --settings <file>`; the file holds only vqro's hooks and lives in this extension's state.
- Pi: `pi -e <extensions dir>/tier1/vqro-pull.ts`.

A launch spawns `tier1_run.py` in a new backend terminal named `<runtime>-<nonce>`, with a fresh principal
(`VQRO_PRINCIPAL=p:<uuid>`) and the launch nonce. Then, in the owner's command, it records the endpoint's pull declaration (the plugin's own) with that
nonce in `doc/agents/terminals/<rN>`, grants the principal `receive` on `agent:<rN>`, and resumes its inbox gate (the
owner's click is the intent; a refusal leaves it paused and says why). The wrapper finds its own terminal by that name, waits
(bounded) for the declaration carrying its nonce and the grant, and execs the runtime with `VQRO_AGENT=rN`. For an agent the workspace owner starts (the
core's record of the caller, never args), the declaration's transaction also records its request route
`doc/agents/request-routes/<rN>` = `{route: "human"}` (coordination-v0 6.2).

Nothing else depends on this extension; with it off, launched terminals keep running as plain terminals.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vqro_ext import Extension, VqroError, command_payload
from pi_testing import testing_args, testing_environment, testing_enabled, require_testing_enabled, final_testing_check
from vqro_display import label
from vqro_process import background_kwargs
from account_credentials import choose as choose_account, environment as account_environment, provider_argv, fact as account_fact, require_fresh, snapshot as account_snapshot

HERE = Path(__file__).resolve().parent
RUN = HERE / "tier1_run.py"
# Installed: <extensions dir>/tier1/vqro-pull.ts (scripts/dev-install.sh). From a checkout: integrations/pi/.
PI_PLUGIN = next((path for path in (HERE / "tier1" / "vqro-pull.ts", HERE.parent / "integrations" / "pi" / "vqro-pull.ts")
                  if path.is_file()), HERE / "tier1" / "vqro-pull.ts")
SETTINGS = "doc/settings/tier1"
DEFAULTS = {"claude": ["claude"], "pi": ["pi"]}
TITLES = {"claude": "Claude", "pi": "Pi"}
ROUTES = "doc/agents/request-routes/"
RESTORE_CONFIRM_S = 10
PRE_SPAWN_REFUSED = 'restore_pre_spawn_refused'
PROVIDER_NOT_READY = 'restore_provider_not_ready'


def state_dir():
    """Private per-launch files beside the core's platform-specific state directory."""
    if sys.platform == "win32":
        default = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(
            os.path.expanduser("~"), "AppData", "Local"), "vqro", "state")
    else:
        default = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(
            os.path.expanduser("~"), ".local", "state"), "vqro")
    base = os.environ.get("VQRO_STATE_DIR") or default
    path = Path(base) / "tier1"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Windows chmod only controls the read-only bit, not owner-only ACLs.
    if sys.platform != "win32":
        os.chmod(path, 0o700)
    return path


def valid_argv(argv):
    return isinstance(argv, list) and 1 <= len(argv) <= 64 and all(
        isinstance(arg, str) and arg and "\0" not in arg and len(arg.encode()) <= 32768 for arg in argv)


def native_string(value):
    return isinstance(value, str) and bool(value) and len(value.encode()) <= 32768 and not any(ord(c) < 32 or ord(c) == 127 for c in value)


def validate_restore_argv(runtime, argv):
    """Only source-checked configuration flags; never guess whether an unknown token can start a turn.

    Claude: src/claude_code/launch.rs controlled profile. Pi: native cli/args.js.
    Session/fork, transport, positional prompts, @files and management options are intentionally absent.
    """
    if not valid_argv(argv):
        raise VqroError('recorded launcher argv is invalid', 'invalid')
    values = ({'--model', '--permission-mode', '--mcp-config', '--plugin-dir', '--add-dir', '--allowedTools',
               '--disallowedTools', '--tools', '--system-prompt', '--append-system-prompt', '--max-turns',
               '--max-budget-usd', '--effort', '--agent'} if runtime == 'claude' else
              {'--provider', '--model', '--models', '--tools', '-t', '--exclude-tools', '-xt', '--thinking',
               '--system-prompt', '--append-system-prompt', '--extension', '-e', '--skill', '--prompt-template', '--theme'})
    flags = ({'--dangerously-skip-permissions', '--allow-dangerously-skip-permissions', '--strict-mcp-config',
              '--disable-slash-commands'} if runtime == 'claude' else
             {'--no-tools', '-nt', '--no-builtin-tools', '-nbt', '--no-skills', '-ns', '--no-prompt-templates', '-np',
              '--no-themes', '--no-context-files', '-nc', '--verbose', '--approve', '-a', '--no-approve', '-na', '--offline'})
    at = 1
    while at < len(argv):
        option = argv[at]
        if option in values and at + 1 < len(argv) and not argv[at + 1].startswith('-'):
            at += 2
        elif option in flags:
            at += 1
        else:
            raise VqroError('recorded startup option or prompt is not supported for idle resume: ' + label(option, 80), 'unsupported')


def account_descriptor(ext, account):
    if account is None:
        return None
    rows, revision = account_snapshot(ext)
    if account not in rows:
        raise VqroError('selected account changed before launch', 'stale')
    return {**{key: account[key] for key in ('id', 'provider', 'native_provider', 'kind') if key in account},
            'revision': revision}


def find_hook(configured=None):
    """vqro-claude-hook: as configured, else beside the running core (its own binary), else on PATH."""
    if configured:
        return configured
    try:
        core = Path(os.readlink(f"/proc/{os.getppid()}/exe")).parent / "vqro-claude-hook"
        if core.is_file() and os.access(core, os.X_OK):
            return str(core)
    except OSError:
        pass
    return shutil.which("vqro-claude-hook")


def pi_declaration(source=None):
    """The Pi plugin's own declaration (`PULL_DECLARATION`, one JSON line in the plugin source)."""
    match = re.search(r"^export const PULL_DECLARATION = (.*);$", (source or PI_PLUGIN).read_text(encoding="utf-8"), re.M)
    if not match:
        raise VqroError("the installed Pi plugin declares no PULL_DECLARATION", "unavailable")
    return json.loads(match.group(1))["pull"]


class Tier1:
    def __init__(self, ext):
        self.ext = ext
        self.restore_attempted = set()
        self.restore_lock = threading.Lock()
        for runtime, title in (("claude", "New Claude agent"), ("pi", "New Pi agent (tier 1)")):
            handler = lambda args, runtime=runtime: self.launch(runtime, args)
            ext.command("tier1." + runtime, title + " (args: cwd)")(handler)
            ext.command("terminal-agents." + runtime, title + " (args: cwd)")(handler)
        if sys.platform != 'win32':
            handler = self.restore
            ext.command('tier1.restore', 'Resume a recorded terminal agent (internal; args: view, record)')(handler)
            ext.command('terminal-agents.restore', 'Resume a recorded terminal agent (internal; args: view, record)')(handler)
        ext.contribute({'view/accounts-choice-tier1-pi':{'kind':'panel','title':'Pi account','items':[]},
                        'view/accounts-choice-tier1-claude':{'kind':'panel','title':'Claude account','items':[]}})
        ext.on_event(self.changed)
        self.sweep()

    # -- launch -------------------------------------------------------------------------------------------------

    def launch(self, runtime, args):
        from vqro_placement import prepare, failed as placement_failed
        from agent_launch import pi_launch_settings, pi_launch_argv, pi_launch_observation, unsupported_launch_settings
        requested = pi_launch_settings(args) if runtime == 'pi' else {}
        if runtime != 'pi': unsupported_launch_settings(args, TITLES[runtime])
        args = prepare(self.ext, args, terminal=True)
        settings = self.ext.value(SETTINGS, DEFAULTS)
        argv = settings.get(runtime) if isinstance(settings, dict) else None
        argv = argv if valid_argv(argv) else DEFAULTS[runtime]
        if args.get('fresh') is True: require_fresh(runtime, argv)
        account, popup = choose_account(self.ext, args, runtime, 'tier1.'+runtime)
        if popup: return popup
        configured_argv = list(argv)
        descriptor = account_descriptor(self.ext, account)
        argv = provider_argv(argv, account)
        if runtime == 'pi':
            argv = pi_launch_argv(argv, requested)
            # Restore keeps the literal selected options, never a placement action.
            configured_argv = pi_launch_argv(configured_argv, requested)
        if runtime=='claude' and account is not None:
            raise VqroError('account choice is not available for this launcher yet','unsupported')
        cwd = args.get("cwd") or self.ext.layout_folder(args)
        result = self.spawn(runtime, argv, settings, cwd, account, launcher_argv=configured_argv, descriptor=descriptor)
        rid, principal, problems = result["resource"], result["principal"], result["problems"]
        # Reserve the known pane before tabs publishes it; no crash window with an unreserved visible pane.
        try:
            from agent_restore import tier1_record_launch
            if sys.platform != 'win32':
                tier1_record_launch(self.ext, result['spawn_resource'], 'term-' + rid, runtime, configured_argv, cwd,
                                    account=descriptor)
        except VqroError as error:
            problems.append(f"restore record not saved ({error.kind})")
        if result['granted']:
            try:
                preview = self.ext.invoke("coord.scope", {"action": "inspect", "scope": "agent:" + rid})
                self.coord("scope", {"action": "resume", "scope": "agent:" + rid, "expect": preview["expect"]})
            except VqroError as error:
                problems.append(f"inbox left paused ({label(str(error), 160)}; {error.kind})")
        shown = None
        try:
            shown = self.ext.invoke("tabs.show", dict({k: args[k] for k in ('placement', 'context') if k in args}, resource=rid))
        except VqroError as error:
            shown = placement_failed(self.ext, rid, error)
            problems.append("placement unavailable; open the existing resource from the sidebar; never replay launch")
        organization = {'state': 'normal placement', 'reason': 'terminal workers are not added to Helpers automatically; use Add existing'}
        if 'placement' not in args:
            self.ext.notify(organization['reason'] + '.', 'dim')
        name = TITLES[runtime]
        if problems:
            self.ext.notify(f"{name} agent {rid} started; " + "; ".join(problems) + ".", "warn")
        else:
            self.ext.notify(f"{name} agent {rid} started with its inbox open; no prompt sent.", "ok")
        return {"outcome": result["outcome"], "resource": rid, "principal": principal,
                **({'placement': shown['placement']} if shown and 'placement' in shown else {}),
                'organization': organization,
                **({'replaced': shown['replaced']} if shown and 'replaced' in shown else {}),
                **({'configuration': pi_launch_observation(self.ext, rid, requested, terminal=True)} if requested else {}),
                "client": (shown or {}).get("client", {})}

    def restore(self, args):
        from agent_restore import require_tier1_restore_platform
        require_tier1_restore_platform()  # before record reads, wiring/preflight or any spawn
        args = command_payload(args)
        if isinstance(args, dict) and set(args) == {'view', 'record', 'identity'}:
            return self.restore_identity(args)
        if not isinstance(args, dict) or set(args) != {'view', 'record'}:
            raise VqroError('tier1.restore needs a view and durable record', 'invalid')
        record, view = args['record'], args['view']
        if not isinstance(record, dict) or not isinstance(view, str) or not view or '/' in view:
            raise VqroError('tier1.restore needs a recorded launch and valid pane', 'invalid')
        from identity_restore import marked_record
        if marked_record(record):
            # Marker PRESENCE chooses negative authority, even malformed/null/new-version
            # references. Neither omission of the identity cut nor a missing integration
            # field can turn a durable package record into a managed full-plugin launch.
            raise VqroError('identity-only or unknown integration cannot use full-plugin restore', PRE_SPAWN_REFUSED)
        saved = self.ext.vqro.call('workspace.get', {'key': 'doc/agent-restore/views/' + view})
        if not saved or saved.get('value') != record:
            raise VqroError('durable tier-1 restore record changed', 'stale')
        runtime = {'tier1-pi': 'pi', 'tier1-claude': 'claude'}.get(record.get('runtime'))
        if runtime is None:
            raise VqroError('unsupported tier-1 runtime', PRE_SPAWN_REFUSED)
        if not native_string(record.get('resource')):
            raise VqroError('recorded source terminal is unavailable', PRE_SPAWN_REFUSED)
        argv = record.get('argv')
        try:
            validate_restore_argv(runtime, argv)
        except VqroError as error:
            raise VqroError(str(error), PRE_SPAWN_REFUSED) from None
        if record.get('account_unknown'):
            raise VqroError('tier-1 account binding is unknown', PRE_SPAWN_REFUSED)
        descriptor = record.get('account')
        account = None
        if descriptor is not None:
            if runtime != 'pi' or not isinstance(descriptor, dict) or not all(
                    key in descriptor for key in ('id', 'provider', 'native_provider', 'kind', 'revision')):
                raise VqroError('recorded named account lacks an exact native binding', PRE_SPAWN_REFUSED)
            try:
                account, popup = choose_account(self.ext, {'account': descriptor['id'], '_account_revision': descriptor['revision']},
                                                runtime, 'tier1.' + runtime)
                if popup or account_descriptor(self.ext, account) != descriptor:
                    raise VqroError('account binding changed', 'stale')
            except VqroError as error:
                raise VqroError('recorded Pi account ' + label(str(descriptor['id']), 80) + ' unavailable: ' + str(error), PRE_SPAWN_REFUSED) from None
        session = record.get('session')
        if not isinstance(session, dict) or not native_string(session.get('id')):
            raise VqroError('native session identity is unavailable', PRE_SPAWN_REFUSED)
        target = session.get('id') if runtime == 'claude' else session.get('file')
        if not native_string(target) or target.startswith('-'):
            raise VqroError('native resume target is unavailable', PRE_SPAWN_REFUSED)
        cwd = session.get('cwd') or record.get('cwd')
        if not native_string(cwd):
            raise VqroError('native session folder is unavailable', PRE_SPAWN_REFUSED)
        settings = self.ext.value(SETTINGS, DEFAULTS)
        if not native_string(record.get('provider')):
            raise VqroError('recorded backend is unavailable', PRE_SPAWN_REFUSED)
        attempt = (runtime, session['id'])
        with self.restore_lock:
            if attempt in self.restore_attempted:
                raise VqroError('native session restore already attempted; inspect outcome, never replay', 'conflict')
        from agent_restore import ElsewherePreDispatch
        try:
            artifact_root, _ = self.restore_context(record, session)
        except ElsewherePreDispatch as error:
            return {'outcome': 'could_not_resume', 'reason': str(error), 'refusal': error.data['refusal']}
        with self.restore_lock:
            if attempt in self.restore_attempted:
                raise VqroError('native session restore already attempted; inspect outcome, never replay', 'conflict')
            self.restore_attempted.add(attempt)  # only a ready provider can reach the native dispatch fence
        try:
            resumed_argv = [*provider_argv(argv, account), '--resume' if runtime == 'claude' else '--session', target]
        except VqroError as error:
            raise VqroError(str(error), PRE_SPAWN_REFUSED) from None
        testing_on = testing_enabled(self.ext) if runtime == 'pi' else False
        result = self.spawn(runtime, resumed_argv, settings, cwd, account, launcher_argv=argv, descriptor=descriptor,
                            restoring=True, provider=record['provider'], artifact_root=artifact_root,
                            saved_testing=testing_on and record.get('testing_enabled') is True)
        observed = self.confirm_restore(result['resource'], session['id'],
                                        bundle=result.get('bundle'), launch=result.get('launch'))
        notice = None
        if runtime == 'pi':
            if not testing_on:
                notice = 'Testing is off; hooks not restored'
            elif 'testing_enabled' not in record:
                notice = 'testing hooks not restored: original setting unknown'
        return {**observed, "resource": result['resource'], "principal": result['principal'],
                "cwd": observed.get('session', {}).get('cwd') or cwd,
                **({'notice': notice} if notice else {}),
                **({'problems': result['problems']} if result['problems'] else {})}

    def prepare_package_identity(self, cut, root, nonce):
        """Stage a sealed common adapter plan; no native process, principal or grant."""
        if cut['installed'].get('features', {}).get('testing', {}).get('admitted') is True:
            require_testing_enabled(self.ext)
        from identity_restore import runtime_registry
        from identity_restore_runtime import RestoreContext
        from identity_saved_file import validate, reference
        from agent_integrations_installed import restore_metadata
        from tier1_assets import stage_bundle
        value, session = cut['profile'], cut['selection']['session']
        saved = cut.get('native_saved_file')
        validate(saved, value, session)
        plan = runtime_registry().plan(RestoreContext(value, session, cut['installed']['native_tuple'], reference(saved)))
        metadata = restore_metadata(cut['installed'])
        metadata.update(native_saved_file=saved, native_resume={'argv': list(plan.argv), 'env': dict(plan.env), 'cwd': plan.cwd})
        names = ('tier1_run.py', 'vqro_transport.py', 'vqro_plugin.py', 'vqro_plugin_plan.py',
                 'native_executable_identity.py', 'tier1_assets.py', 'plugin_installed_backend.py',
                 'agent_integrations_files.py', 'identity_saved_file.py', 'identity_restore_runtime.py')
        bundle = stage_bundle(root, nonce, {name: HERE / name for name in names}, metadata=metadata)
        binding = cut['plugin_binding']
        selected = {'v': 1, 'source': 'installed', 'profile': binding['profile'], 'revision': binding['profile_revision'],
                    'package_id': binding['package_id'], 'asset_revision': binding['asset_revision']}
        env = dict(plan.env)
        env.update(VQRO_TIER1_LAUNCH=nonce, VQRO_TIER1_RESTORE='1', VQRO_IDENTITY_RESTORE='1',
                   VQRO_TIER1_MANIFEST=str(bundle['manifest']), VQRO_TIER1_MANIFEST_SHA256=bundle['manifest_sha256'],
                   VQRO_PLUGIN_SELECTION=json.dumps(selected, separators=(',', ':')))
        return bundle, {'argv': ['python3', str(bundle['paths']['tier1_run.py']), '--', *plan.argv],
                        'env': env, 'cwd': plan.cwd, 'observation': True}

    def restore_identity(self, args):
        """Metadata-only native resume; never call full-plugin prepare/spawn/grant paths."""
        from identity_restore import identity_record, unchanged
        from tier1_assets import stage_bundle
        from tier1_run import verify_bundle
        view, record, cut = args.get('view'), args.get('record'), args.get('identity')
        if (not isinstance(view, str) or not view or '/' in view or not identity_record(record)
                or not isinstance(cut, dict) or cut.get('resource') != record.get('resource')):
            raise VqroError('identity restore needs its exact durable record and decision', PRE_SPAWN_REFUSED)
        saved = self.ext.vqro.call('workspace.get', {'key': 'doc/agent-restore/views/' + view})
        if not saved or saved.get('value') != record:
            raise VqroError('identity restore reservation changed', PRE_SPAWN_REFUSED)
        binding = self.ext.vqro.call('workspace.get', {'key': 'view/' + view})
        if (not binding or not isinstance(binding.get('value'), dict)
                or binding['value'].get('kind') != 'terminal' or binding['value'].get('resource') != record['resource']):
            raise VqroError('identity restore pane changed', PRE_SPAWN_REFUSED)
        profile, native = cut.get('profile') or {}, cut.get('selection') or {}
        session = native.get('session') or {}
        target, cwd = session.get('file'), session.get('cwd')
        package = cut.get('v') == 2
        if (package and (record.get('plugin_contract') != 1 or record.get('plugin_binding') != cut.get('plugin_binding')
                         or record.get('plugin_native_tuple') != profile.get('installed_native_tuple'))):
            raise VqroError('durable package identity binding changed', PRE_SPAWN_REFUSED)
        if (profile != record.get('profile') or session != record.get('session')
                or not package and profile.get('family') != 'pi'
                or not native_string(session.get('id')) or not native_string(target) or not Path(target).is_absolute()
                or not native_string(cwd) or not native_string(record.get('provider'))):
            raise VqroError('approved native identity/profile target is unavailable', PRE_SPAWN_REFUSED)
        from agent_restore import ElsewherePreDispatch
        try:
            root, inventory = self.restore_context(record, session)
        except ElsewherePreDispatch as error:
            return {'outcome': 'could_not_resume', 'reason': str(error), 'refusal': error.data['refusal']}
        # Known observed identities count alongside full-plugin/structured sessions for exclusion.
        for resource in inventory.get('resources', []):
            if resource.get('state') == 'finished' or resource.get('kind') != 'terminal':
                continue
            # Unverified/ambiguous history may veto an effect, never authorize one or pick a winner.
            from urllib.parse import quote
            row = (inventory.get('entries') or {}).get('doc/agent-integrations/observations/' + quote(resource['id'], safe=''))
            value = row.get('value') if isinstance(row, dict) else None
            raw = value.get('candidates') if isinstance(value, dict) else {}
            if isinstance(raw, dict) and any(isinstance(item, dict) and item.get('family') == profile['family']
                    and isinstance(item.get('session'), dict) and item['session'].get('id') == session['id'] for item in raw.values()):
                raise VqroError('native identity is uncertain in another terminal', PRE_SPAWN_REFUSED)
            try:
                observed = self.ext.invoke('agent-integrations.observation.inspect', {'resource': resource['id']})
            except VqroError:
                continue
            candidate = observed.get('selection') if isinstance(observed, dict) else None
            if (isinstance(candidate, dict) and candidate.get('family') == profile['family']
                    and isinstance(candidate.get('session'), dict) and candidate['session'].get('id') == session['id']):
                raise VqroError('native session is observed in another terminal', PRE_SPAWN_REFUSED)
        attempt = (profile['family'], session['id'])
        with self.restore_lock:
            if attempt in self.restore_attempted:
                raise VqroError('native session restore already attempted; never replay', 'conflict')
        try:
            nonce = uuid.uuid4().hex[:24]
            if package:
                bundle, params = self.prepare_package_identity(cut, root, nonce)
                params.update(name=profile['runtime'] + '-' + nonce, provider=record['provider'])
            else:
                bundle = stage_bundle(root, nonce, {'tier1_run.py': RUN, 'vqro_transport.py': HERE / 'vqro_transport.py'})
                asset = cut['asset']
                params = {'argv': ['python3', str(bundle['paths']['tier1_run.py']), '--',
                                   *profile['executable_argv'], '--session', target],
                          'name': profile['runtime'] + '-' + nonce, 'cwd': cwd, 'provider': record['provider'],
                          'observation': True,
                          'env': {'PI_CODING_AGENT_DIR': profile['config_dir'], 'VQRO_TIER1_LAUNCH': nonce,
                                  'VQRO_TIER1_RESTORE': '1', 'VQRO_IDENTITY_RESTORE': '1',
                                  'VQRO_IDENTITY_ASSET': json.dumps(asset, separators=(',', ':')),
                                  'VQRO_TIER1_MANIFEST': str(bundle['manifest']),
                                  'VQRO_TIER1_MANIFEST_SHA256': bundle['manifest_sha256']}}
            verify_bundle(str(bundle['manifest']), bundle['manifest_sha256'], nonce)
            if (self.ext.vqro.call('workspace.get', {'key': 'doc/agent-restore/views/' + view}) != saved
                    or self.ext.vqro.call('workspace.get', {'key': 'view/' + view}) != binding):
                raise VqroError('identity restore reservation/pane changed during preparation', PRE_SPAWN_REFUSED)
            # Claim already exists. Re-read BOTH versions and exact selection AFTER preparation,
            # immediately before dispatch. No no-op writes, hidden native effect or future promise.
            unchanged(self.ext, cut, require_resume=True)
            if package and cut['installed'].get('features', {}).get('testing', {}).get('admitted') is True:
                require_testing_enabled(self.ext)
        except (VqroError, OSError, ValueError, KeyError, TypeError, ImportError, RuntimeError) as error:
            raise VqroError(str(error), PRE_SPAWN_REFUSED) from None
        with self.restore_lock:
            if attempt in self.restore_attempted:
                raise VqroError('native session restore already attempted; never replay', 'conflict')
            self.restore_attempted.add(attempt)
        try:
            result = self.ext.vqro.call('resource.spawn', params)  # the no-effect boundary ends BEFORE this call
        except VqroError as error:
            if error.kind in (PRE_SPAWN_REFUSED, PROVIDER_NOT_READY):
                raise VqroError(str(error), 'indeterminate', data={'outcome': 'indeterminate', 'native_kind': error.kind}) from None
            raise
        rid = result['resource']['id']
        try:
            self.ext.apply([{'op': 'set', 'key': 'doc/agents/terminals/' + rid, 'expect': 0,
                             'value': {'integration': 'identity-only', 'app': profile['family'], 'launch': nonce,
                                       **({'plugin_contract': 1, 'plugin_binding': cut['plugin_binding'],
                                           'plugin_native_tuple': profile['installed_native_tuple']} if package else {}),
                                       'restore_bundle': {'v': 1, 'resource': rid, 'launch': nonce,
                                                          'manifest_sha256': bundle['manifest_sha256']}}}],
                           'tier1: identity-only restore bundle custody (no pull or grant)')
        except VqroError:
            pass  # no replay; missing custody means cleanup cannot claim this directory
        observed = self.confirm_identity(rid, cut, bundle['manifest_sha256'], nonce)
        return {**observed, 'resource': rid, 'principal': None, 'cwd': cwd}

    def confirm_identity(self, rid, cut, bundle, launch):
        from identity_restore import decision
        expected = {'v': 1, 'launch': launch, 'bundle_sha256': bundle}
        end = time.monotonic() + RESTORE_CONFIRM_S
        while True:
            try:
                rows = self.ext.vqro.call('resource.list', {'id': rid}).get('resources', [])
                resource = next((row for row in rows if row.get('id') == rid), {})
                if resource.get('state') in ('finished', 'removed'):
                    return {'outcome': 'failed'}
                if resource.get('state') == 'live' and resource.get('available') is True:
                    try:
                        current = decision(self.ext, rid, require_resume=True)
                    except VqroError:
                        current = None
                    selected = (current or {}).get('selection') or {}
                    if (current and current['profile'] == cut['profile']
                            and selected.get('session') == cut['selection']['session']
                            and selected.get('artifacts') == expected):
                        return {'outcome': 'resumed', 'session': selected['session']}
            except VqroError:
                return {'outcome': 'unknown'}
            if time.monotonic() >= end:
                return {'outcome': 'unknown'}
            time.sleep(0.1)

    def restore_context(self, record, session):
        """Shared original-terminal/source guard for full and identity-only restoration."""
        artifact_root = self.require_restore_files(record)
        inventory = self.require_restore_provider(record['provider'])
        from agent_restore import elsewhere_refusal, ElsewherePreDispatch
        refusal = elsewhere_refusal(record, inventory.get('resources', []), inventory.get('entries'))
        if refusal:
            raise ElsewherePreDispatch(refusal)
        # Provider readiness and source/session exclusion use the SAME authoritative cut.
        for resource in inventory.get('resources', []):
            if resource.get('state') == 'finished':
                continue
            if resource.get('id') == record.get('resource'):
                raise VqroError('original tier-1 terminal may still be running', 'conflict')
            if resource.get('kind') == 'terminal':
                declaration = (inventory.get('entries') or {}).get('doc/agents/terminals/' + resource['id'])
                native = ((declaration or {}).get('value') or {}).get('session') or {}
            else:
                native = ((resource.get('data') or {}).get('agent') or {}).get('session') or {}
            if native.get('id') == session['id']:
                raise VqroError('native session may still be running elsewhere', 'conflict')
        source = next((row for row in inventory.get('resources', []) if row.get('id') == record['resource']), {})
        proof, machine = source.get('files_shared') or {}, source.get('machine') or {}
        provider = (inventory.get('providers') or {}).get(record['provider']) or {}
        generation = source.get('provider_generation')
        if (not isinstance(proof, dict) or not isinstance(machine, dict) or not isinstance(provider, dict)
                or source.get('kind') != 'terminal' or source.get('provider') != record['provider']
                or source.get('available') is not True or source.get('stale')
                or machine.get('os_family') != 'posix' or proof.get('state') != 'yes'
                or proof.get('root') != str(artifact_root) or proof.get('epoch') != inventory.get('epoch')
                or not isinstance(proof.get('connection'), str) or not proof['connection']
                or type(generation) is not int or generation < 1 or generation != provider.get('generation')):
            raise VqroError('tier-1 restore terminal has no current qualified POSIX shared-file context', PRE_SPAWN_REFUSED)
        return artifact_root, inventory

    def require_restore_files(self, record):
        """Consume the fresh D23 helper for THIS terminal; a sibling/provider name proves nothing."""
        observe = getattr(self.ext, 'files_shared_posix', None)
        if not callable(observe) or observe(record['resource']) != 'yes':
            raise VqroError('tier-1 restore requires fresh POSIX shared-file evidence for this terminal', PRE_SPAWN_REFUSED)
        root = (getattr(self.ext, 'info', None) or {}).get('state_dir')
        if not native_string(root):
            raise VqroError('tier-1 restore has no challenged state directory', PRE_SPAWN_REFUSED)
        path = Path(root)
        try:
            if not path.is_absolute() or path.resolve(strict=True) != path:
                raise ValueError('noncanonical root')
        except (OSError, ValueError, RuntimeError):
            raise VqroError('tier-1 restore state directory is not the challenged canonical root', PRE_SPAWN_REFUSED) from None
        return path

    def require_restore_provider(self, provider):
        """A fresh core snapshot, never the extension's cached provider map, admits dispatch."""
        readiness = {'provider': provider, 'epoch': None, 'connected': False, 'synced': False}
        try:
            snapshot = self.ext.vqro.call('workspace.snapshot', {})
        except VqroError as error:
            raise VqroError('restore provider readiness unavailable: ' + str(error), PROVIDER_NOT_READY,
                            data=readiness) from None
        providers = snapshot.get('providers')
        row = providers.get(provider) if isinstance(providers, dict) else None
        if isinstance(row, dict):
            readiness.update(connected=row.get('connected') is True, synced=row.get('synced') is True)
        readiness['epoch'] = snapshot.get('epoch')
        expected_epoch = getattr(self.ext, 'epoch', None)
        epoch_matches = not expected_epoch or readiness['epoch'] == expected_epoch
        if not readiness['connected'] or not readiness['synced'] or not epoch_matches:
            raise VqroError('restore provider ' + label(provider, 80) + ' is not connected and synced in the current epoch',
                            PROVIDER_NOT_READY, data=readiness)
        return snapshot

    def confirm_restore(self, rid, expected_session, *, bundle=None, launch=None):
        """A spawn is not a native resume. Unknown effects are never permission for a duplicate fallback."""
        expected_artifacts = ({'v': 1, 'launch': launch, 'bundle_sha256': bundle}
                              if isinstance(bundle, str) and re.fullmatch('[0-9a-f]{64}', bundle)
                              and isinstance(launch, str) and launch else None)
        end = time.monotonic() + RESTORE_CONFIRM_S
        while True:
            try:
                rows = self.ext.vqro.call('resource.list', {'id': rid}).get('resources', [])
                resource = next((row for row in rows if row.get('id') == rid), None)
                if resource and resource.get('state') in ('finished', 'removed'):
                    return {'outcome': 'failed'}
                if resource and resource.get('state') == 'live' and resource.get('available') is True:
                    entry = self.ext.vqro.call('workspace.get', {'key': 'doc/agents/terminals/' + rid})
                    session = ((entry or {}).get('value') or {}).get('session')
                    value = (entry or {}).get('value') or {}
                    evidence = value.get('artifacts') or {}
                    artifacts_ready = (expected_artifacts is not None and isinstance(evidence, dict)
                        and type(evidence.get('v')) is int and value.get('launch') == launch
                        and evidence == expected_artifacts)
                    if isinstance(session, dict) and session.get('id') == expected_session and artifacts_ready:
                        return {'outcome': 'resumed', 'session': session}
            except VqroError:
                return {'outcome': 'unknown'}
            if time.monotonic() >= end:
                return {'outcome': 'unknown'}
            time.sleep(0.1)

    def recheck_normal_package(self, runtime, argv, context):
        """Fresh policy/source cut after all preparation, before resource.spawn."""
        from plugin_launch_selection import select
        from agent_integrations_store import REGISTRY, Store
        from agent_integrations_assets import Assets
        selected = select(self.ext.vqro.call('workspace.get', {'key': REGISTRY}), runtime, argv)
        if selected != context['selection']:
            raise VqroError('plugin profile selection changed before launch', PRE_SPAWN_REFUSED)
        current = Assets(HERE).installed(context['profile'], Store(self.ext.info['state_dir']))
        if current != context['snapshot']:
            raise VqroError('installed package changed before launch', PRE_SPAWN_REFUSED)
        if context['testing_context'] is not None:
            require_testing_enabled(self.ext)
            from plugin_testing_context import capture
            if capture(self.ext, HERE) != context['testing_context']:
                raise VqroError('testing backend selection changed before launch', PRE_SPAWN_REFUSED)

    def prepare_normal_package(self, runtime, argv, cwd, account, provider, nonce, principal):
        """Installed-first normal preparation; exact matching, no native process/effect."""
        from plugin_launch_selection import select
        from agent_integrations_store import REGISTRY, Store
        from agent_integrations_assets import Assets
        from agent_integrations_installed import launch_metadata
        from tier1_assets import stage_bundle
        from tier1_run import verify_installed_launch
        try:
            registry = self.ext.vqro.call('workspace.get', {'key': REGISTRY})
            selected = select(registry, runtime, argv)
        except VqroError:
            selected = {'kind': 'plain', 'notice': 'vqro plugin profile registry is unavailable; starting plainly'}
        if selected['kind'] == 'legacy':
            return None
        value = selected.get('profile')
        notice = selected.get('notice')
        snapshot = None
        if value and selected['kind'] == 'package':
            try:
                snapshot = Assets(HERE).installed(value, Store(self.ext.info['state_dir']))
                if account and not snapshot['features']['accounts']['admitted']:
                    raise VqroError('the selected package does not admit the requested account', 'unsupported')
                if any(value['features'][name] and not snapshot['features'][name]['admitted'] for name in ('testing', 'accounts')):
                    snapshot = None
                    notice = 'vqro plugin client feature is not verified; starting plainly'
            except (ValueError, OSError, KeyError, TypeError):
                notice = 'vqro plugin package is unavailable or inactive; starting plainly'
        config_env = {'pi': 'PI_CODING_AGENT_DIR', 'claude': 'CLAUDE_CONFIG_DIR'}[runtime]
        if snapshot is None:
            if account:
                raise VqroError('cannot bind the requested account without one admitted package', 'unsupported')
            self.ext.notify(notice or 'vqro plugin selection is unknown; starting plainly', 'warn')
            env = {'VQRO_PLUGIN_PLAIN': '1', 'VQRO_PLUGIN_SELECTION': json.dumps({'v': 1, 'source': 'injected'})}
            if value: env[config_env] = value['config_dir']
            context = {'plain': True, 'selection': selected, 'inbox': False}
            params = {'argv': ['python3', str(RUN), '--', *argv], 'name': runtime + '-' + nonce,
                      'env': env, '_plugin_context': context}
            if cwd: params['cwd'] = cwd
            if provider: params['provider'] = provider
            return nonce, None, None, params
        testing = None
        env = account_environment(account, {'VQRO_PRINCIPAL': principal, 'VQRO_TIER1_LAUNCH': nonce,
                                            config_env: value['config_dir']})
        if snapshot['features']['testing']['admitted']:
            require_testing_enabled(self.ext)
            from plugin_testing_context import capture, SELECTORS
            testing = capture(self.ext, HERE)
            env.update(dict(zip(SELECTORS, (testing['extensions_dir'], testing['state_dir'], testing['socket']))))
        env[config_env] = value['config_dir']  # account helpers cannot redirect the approved native root
        metadata = launch_metadata(snapshot, testing)
        binding = snapshot['binding']
        env['VQRO_PLUGIN_SELECTION'] = json.dumps({'v': 1, 'source': 'installed', 'profile': binding['profile'],
            'revision': binding['profile_revision'], 'package_id': binding['package_id'], 'asset_revision': binding['asset_revision']})
        declaration = None
        if metadata['client_features']['inbox']:
            if runtime != 'pi':
                raise VqroError('installed Claude inbox is not implemented/qualified yet', 'unsupported')
            declaration = pi_declaration(Path(snapshot['bundle']['root']) / 'integrations/pi/vqro-pull.ts')
        if account:
            argv = [*argv, '--vqro-account', json.dumps({key: account[key] for key in ('id', 'label', 'provider', 'native_provider')}, separators=(',', ':'))]
        metadata['native_argv'] = list(argv)  # full argv, not just the approved executable prefix
        names = ('tier1_run.py', 'vqro_transport.py', 'vqro_plugin.py', 'vqro_plugin_plan.py', 'native_executable_identity.py',
                 'tier1_assets.py', 'plugin_installed_backend.py', 'agent_integrations_files.py', 'plugin_testing_context.py',
                 'plugin_launch_selection.py')
        bundle = stage_bundle(Store(self.ext.info['state_dir']).root.parent, nonce, {name: HERE / name for name in names},
                              metadata=metadata, purpose='installed-launch')
        env.update(VQRO_PLUGIN_LAUNCH_MANIFEST=str(bundle['manifest']), VQRO_PLUGIN_LAUNCH_SHA256=bundle['manifest_sha256'])
        verify_installed_launch(str(bundle['manifest']), bundle['manifest_sha256'], nonce)
        context = {'plain': False, 'selection': selected, 'profile': value, 'binding': binding,
                   'native_tuple': value['installed_native_tuple'], 'inbox': metadata['client_features']['inbox'],
                   'snapshot': snapshot, 'testing_context': testing}
        params = {'argv': ['python3', str(bundle['paths']['tier1_run.py']), '--', *argv], 'name': runtime + '-' + nonce,
                  'env': env, '_plugin_context': context, 'observation': True}
        if cwd: params['cwd'] = cwd
        if provider: params['provider'] = provider
        return nonce, principal, declaration, params

    def prepare_spawn(self, runtime, argv, settings, cwd, account, *, restoring=False, provider=None, artifact_root=None, saved_testing=None):
        """Build runtime wiring only. This function must never dispatch resource.spawn."""
        # herdr-core terminal names cap at 32 ASCII bytes; keep the full runtime prefix plus a fresh nonce.
        nonce, principal = uuid.uuid4().hex[:24], "p:" + uuid.uuid4().hex
        if restoring and artifact_root is None:
            raise VqroError('restore artifacts have no challenged root', PRE_SPAWN_REFUSED)
        if not restoring:
            package = self.prepare_normal_package(runtime, argv, cwd, account, provider, nonce, principal)
            if package is not None:
                return package
        hook, settings_path = None, None
        native_count = len(argv)
        testing_selected = []
        if runtime == "claude":
            hook = find_hook(settings.get("hook") if isinstance(settings, dict) else None)
            if not hook:
                raise VqroError("vqro-claude-hook not found beside vqro or on PATH; install it, or set "
                                + SETTINGS + ".hook", "unsupported" if restoring else "unavailable")
            try:
                declaration = json.loads(self.run([hook, "declaration"]))["pull"]
                target = str(artifact_root / 'tier1' / 'bundles' / nonce / 'hook') if restoring else hook
                hooks = json.loads(self.run([hook, "settings", target]))
            except (VqroError, ValueError, KeyError) as error:
                if restoring:
                    raise VqroError('native hook wiring unavailable before spawn: ' + str(error), 'unsupported') from None
                raise
            path = (artifact_root / f'.tier1-settings-{nonce}.json') if restoring else state_dir() / f"claude-{nonce}.json"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as file:
                    json.dump(hooks, file)
            except (OSError, ValueError):
                if restoring:
                    path.unlink(missing_ok=True)
                raise
            settings_path = path
            argv = [*argv, "--settings", str(path)]
        else:
            if not PI_PLUGIN.is_file():
                raise VqroError("the Pi plugin is not installed at " + str(PI_PLUGIN), "unsupported" if restoring else "unavailable")
            declaration = pi_declaration()
            if account:
                alias_plugin=HERE / 'pi_accounts' / 'index.mjs'
                if not alias_plugin.is_file():
                    raise VqroError('Pi native account extension unavailable; nothing launched',
                                    'unsupported' if restoring else 'unavailable')
                metadata={key:account[key] for key in ('id','label','provider','native_provider')}
                argv=[*argv,'-e',str(alias_plugin),'--vqro-account',
                      json.dumps(metadata,ensure_ascii=False,separators=(',',':'))]
            if testing_enabled(self.ext) and (not restoring or saved_testing is True):
                testing_selected = testing_args(HERE, self.ext)
            argv = [*argv, "-e", str(PI_PLUGIN), *testing_selected]
        params = {"argv": ["python3", str(RUN), "--", *argv], "name": runtime + "-" + nonce,
                  "env": account_environment(account, {"VQRO_PRINCIPAL": principal, "VQRO_TIER1_LAUNCH": nonce,
                                                       **(testing_environment(self.ext, HERE) if runtime == "pi" and testing_selected else {})})}
        # Internal preparation evidence only; spawn removes it before the wire.
        # No saved record, core field or policy state is introduced.
        if runtime == 'pi':
            params['_testing_selected'] = bool(testing_selected)
        if restoring:
            params['env']['VQRO_TIER1_RESTORE'] = '1'
        if cwd:
            params["cwd"] = cwd
        if provider:
            params['provider'] = provider
        if restoring:
            try:
                params = self.stage_restore_params(params, runtime, nonce, artifact_root, hook, settings_path, account, 3 + native_count, testing_selected)
            finally:
                if settings_path:
                    settings_path.unlink(missing_ok=True)
        return nonce, principal, declaration, params

    def stage_restore_params(self, params, runtime, nonce, root, hook, settings_path, account, controlled_from, testing_selected):
        from tier1_assets import stage_bundle
        files = {'tier1_run.py': RUN, 'vqro_transport.py': HERE / 'vqro_transport.py'}
        replacements = {str(RUN): 'tier1_run.py'}
        executable = []
        if runtime == 'claude':
            files.update(hook=Path(hook), **{'claude-settings.json': settings_path})
            replacements[str(settings_path)] = 'claude-settings.json'
            executable.append('hook')
        else:
            files['tier1/vqro-pull.ts'] = PI_PLUGIN
            replacements[str(PI_PLUGIN)] = 'tier1/vqro-pull.ts'
            if account:
                for name in ('index.mjs', 'provider.mjs', 'session.mjs'):
                    relative = 'pi_accounts/' + name
                    files[relative] = HERE / relative
                replacements[str(HERE / 'pi_accounts/index.mjs')] = 'pi_accounts/index.mjs'
            if testing_selected:
                plugin, skill = Path(testing_selected[1]), Path(testing_selected[3])
                files['tier1/vqro-testing.ts'] = plugin
                files['tier1/skills/vqro-setup-testing/SKILL.md'] = skill
                replacements.update({str(plugin): 'tier1/vqro-testing.ts',
                                     str(skill): 'tier1/skills/vqro-setup-testing/SKILL.md'})
                for name in ('testing_unit.py', 'testing_setup.py', 'vqro_testing.py', 'vqro_process.py', 'vqro_extension_names.py'):
                    files[name] = HERE / name
                # These are checker runtime bytes, not a snapshot of the setup under test.
                # Installed manifests/suites stay installed, independent of their cardinality.
        bundle = stage_bundle(root, nonce, files, executables=executable)
        params['argv'] = [str(bundle['paths'][replacements[arg]])
                          if (index == 1 or index >= controlled_from) and arg in replacements else arg
                          for index, arg in enumerate(params['argv'])]
        params['env'].update(VQRO_TIER1_MANIFEST=str(bundle['manifest']),
                             VQRO_TIER1_MANIFEST_SHA256=bundle['manifest_sha256'])
        if runtime == 'claude':
            params['env']['VQRO_CLAUDE_STATE'] = str(bundle['root'] / 'hook-state')
        return params

    def spawn(self, runtime, argv, settings, cwd, account, *, launcher_argv=None, descriptor=None, restoring=False, provider=None, artifact_root=None, saved_testing=None):
        """Shared one-shot launch; only preparation errors prove no terminal effect was attempted."""
        launcher = {'runtime': runtime, 'argv': list(launcher_argv if launcher_argv is not None else argv), 'cwd': cwd,
                    'account': descriptor}
        try:
            nonce, principal, declaration, params = self.prepare_spawn(runtime, argv, settings, cwd, account,
                                                                      restoring=restoring, provider=provider, artifact_root=artifact_root,
                                                                      saved_testing=saved_testing)
            plugin_context = params.pop('_plugin_context', None)
            selected_testing = params.pop('_testing_selected', False)
            if plugin_context and not plugin_context['plain']:
                self.recheck_normal_package(runtime, launcher['argv'], plugin_context)
            if plugin_context and plugin_context.get('profile'):
                launcher.update(plugin_contract=1, plugin_binding=plugin_context['binding'],
                                plugin_native_tuple=plugin_context['native_tuple'], profile=plugin_context['profile'])
            elif plugin_context and plugin_context.get('selection', {}).get('profile'):
                selected = plugin_context['selection']
                launcher.update(plugin_contract=1, plugin_binding=selected['binding'], profile=selected['profile'])
            if restoring:
                from tier1_run import verify_bundle
                # Catch already-observable local failures inside the no-dispatch refusal boundary.
                # This is not backend evidence: the wrapper must repeat the reads before native exec.
                verify_bundle(params['env']['VQRO_TIER1_MANIFEST'], params['env']['VQRO_TIER1_MANIFEST_SHA256'], nonce)
            if runtime == 'pi':
                final_testing_check(self.ext, selected_testing or bool(plugin_context and plugin_context.get('testing_context')))
        except (VqroError, OSError, ValueError, KeyError, ImportError, RuntimeError) as error:
            if restoring:
                raise VqroError(str(error), PRE_SPAWN_REFUSED) from None
            raise
        # The refusal boundary ends BEFORE dispatch: even unavailable/timeout here can be uncertain.
        try:
            result = self.ext.vqro.call("resource.spawn", params)  # exactly once, never retried
        except VqroError as error:
            # Providers may return arbitrary kinds. Only our preparation boundary can
            # assert this marker: a colliding dispatch reply is not no-effect evidence.
            if restoring and error.kind in (PRE_SPAWN_REFUSED, PROVIDER_NOT_READY):
                raise VqroError(str(error), 'indeterminate',
                                data={'outcome': 'indeterminate', 'native_kind': error.kind}) from None
            raise
        rid = result["resource"]["id"]
        problems = []
        # One ordinary attributed transaction initializes the new endpoint: its declaration (with the nonce the
        # wrapper waits for) and, for an agent the owner starts, its request route `human` (coordination-v0 6.2).
        # Both are creations (expect 0): an existing endpoint's configuration is never rewritten.
        ops = [{"op": "set", "key": "doc/agents/terminals/" + rid, "expect": 0,
                "value": {**({'pull': declaration} if declaration is not None else {}), "launch": nonce, "app": runtime, "launcher": launcher,
                          **({key: launcher[key] for key in ('plugin_contract', 'plugin_binding', 'plugin_native_tuple') if key in launcher}
                             if plugin_context else {}),
                          **({'account':account_fact(account)} if account else {}),
                          **({'restore_bundle': {'v': 1, 'resource': rid, 'launch': nonce,
                              'manifest_sha256': params['env']['VQRO_TIER1_MANIFEST_SHA256']}} if restoring else {})}}]
        caller, owner = self.ext.caller(), self.ext.owner()
        owner_started = not restoring and bool(caller) and owner is not None and caller.get("principal") == owner
        if owner_started:
            ops.append({"op": "set", "key": ROUTES + rid, "expect": 0, "value": {"route": "human"}})
        try:
            self.ext.apply(ops, "tier1: " + runtime + " endpoint")
        except VqroError as error:
            problems.append(f"declaration{' / request route' if owner_started else ''} not recorded ({error.kind});"
                            " the plugin stays inert")
        if not owner_started and not restoring:
            problems.append("request route not recorded (not started by the workspace owner; human, in effect)")
        granted = False
        if restoring:
            problems.append('inbox default-denied; owner Unpause must grant receive')
        elif plugin_context and not plugin_context.get('inbox'):
            problems.append('inbox inactive/unqualified; no receive grant created')
        else:
            try:
                self.coord("grants", {"id": "tier1-" + rid, "expect": 0,
                                      "value": {"who": principal, "on": "agent:" + rid, "can": ["receive"]}})
                granted = True
            except VqroError as error:
                problems.append(f"inbox grant not recorded ({label(str(error), 160)}; {error.kind})")
        return {"outcome": result["outcome"], "resource": rid, "principal": principal,
                "problems": problems, "granted": granted, "spawn_resource": result['resource'],
                "launch": nonce, "bundle": params['env'].get('VQRO_TIER1_MANIFEST_SHA256')}

    def coord(self, command, args):
        epoch = self.ext.invoke("coord.inbox.window", {})["epoch"]
        return self.ext.invoke("coord." + command, {"op": f"{epoch}:tier1:{uuid.uuid4().hex}", **args})

    @staticmethod
    def run(argv):
        try:
            return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", timeout=10, check=True, **background_kwargs()).stdout
        except (OSError, subprocess.SubprocessError) as error:
            raise VqroError(f"{argv[0]} failed: {error}", "unavailable") from None

    # -- per-launch files ---------------------------------------------------------------------------------------

    def changed(self, kind, data):
        if kind in ("resource", "resource.removed", "missed"):
            self.sweep()

    def sweep(self):
        """Remove a Claude settings file once no live terminal's declaration carries its nonce."""
        try:
            files = list(state_dir().glob("claude-*.json"))
        except OSError:
            return
        if not files:
            self.sweep_bundles()
            return
        live = set()
        for key, entry in list(self.ext.entries.items()) if hasattr(self.ext, "entries") else []:
            if key.startswith("doc/agents/terminals/"):
                rid = key[len("doc/agents/terminals/"):]
                resource = self.ext.resources.get(rid)
                value = entry.get("value") if isinstance(entry, dict) else None
                if resource and resource.get("state") not in ("finished", "removed") and isinstance(value, dict):
                    live.add(value.get("launch"))
        for path in files:
            nonce = path.stem[len("claude-"):]
            # Files younger than a minute may belong to a launch whose declaration is not recorded yet.
            if nonce not in live and path.stat().st_mtime < time.time() - 60:
                path.unlink(missing_ok=True)
        self.sweep_bundles()

    def sweep_bundles(self):
        root = (getattr(self.ext, 'info', None) or {}).get('state_dir')
        if not isinstance(root, str) or os.name != 'posix' or not shutil.rmtree.avoids_symlink_attacks:
            return
        root = Path(root)
        descriptors = []
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            if not root.is_absolute() or root.resolve(strict=True) != root:
                return
            # Anchor every ancestor without following symlinks; subsequent deletion uses this directory fd,
            # never a pathname that a replaced tier1/bundles ancestor could redirect elsewhere.
            descriptors.append(os.open(root.anchor, flags))
            for component in (*root.parts[1:], 'tier1', 'bundles'):
                descriptors.append(os.open(component, flags, dir_fd=descriptors[-1]))
            parent = descriptors[-1]
            for nonce in os.listdir(parent):
                if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,63}', nonce):
                    continue
                bundle_fd = None
                try:
                    bundle_fd = os.open(nonce, flags, dir_fd=parent)
                    fd = os.open('manifest.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=bundle_fd)
                    with os.fdopen(fd, 'rb') as file:
                        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                            continue
                        encoded = file.read(65537)
                    if len(encoded) > 65536:
                        continue
                    manifest = json.loads(encoded)
                    if not isinstance(manifest, dict) or type(manifest.get('v')) is not int or manifest['v'] != 1 or manifest.get('nonce') != nonce:
                        continue
                    digest = hashlib.sha256(encoded).hexdigest()
                    matches = []
                    for key, entry in self.ext.entries.items():
                        if not key.startswith('doc/agents/terminals/'):
                            continue
                        rid, value = key[len('doc/agents/terminals/'):], entry.get('value') or {}
                        if not isinstance(value, dict):
                            continue
                        marker, launcher = value.get('restore_bundle'), value.get('launcher')
                        expected = {'v': 1, 'resource': rid, 'launch': nonce, 'manifest_sha256': digest}
                        if (isinstance(marker, dict) and type(marker.get('v')) is int
                                and value.get('launch') == nonce and marker == expected
                                and value.get('app') in ('claude', 'pi') and isinstance(launcher, dict)
                                and launcher.get('runtime') == value['app']):
                            matches.append((rid, self.ext.resources.get(rid) or {}))
                    # Only our exact recorded launch/bundle binding can establish completion. A title,
                    # missing declaration/resource, unavailable inventory or unknown dispatch never can.
                    if matches and all(resource.get('id') == rid and resource.get('kind') == 'terminal'
                            and resource.get('state') == 'finished' and resource.get('available') is True
                            and not resource.get('stale') for rid, resource in matches):
                        from tier1_assets import clear_directory
                        # Custody stays with the inspected directory, even if its nonce name is rebound.
                        clear_directory(bundle_fd)
                        # Never recurse through the name again. A nonempty replacement cannot be removed.
                        os.rmdir(nonce, dir_fd=parent)
                except (OSError, ValueError, TypeError):
                    continue  # best-effort cleanup cannot turn an unknown bundle into a deletion candidate
                finally:
                    if bundle_fd is not None:
                        os.close(bundle_fd)
        except (OSError, ValueError, RuntimeError):
            return
        finally:
            for fd in reversed(descriptors):
                os.close(fd)


def main():
    ext = Extension("tier1", event_types=["entries", "resource", "resource.removed"])
    Tier1(ext)
    ext.run()


if __name__ == "__main__":
    main()
