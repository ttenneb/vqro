#!/usr/bin/env python3
"""Claude headless route-1 launch policy; native TUI remains the separate claude extension.

No native profile/credential reads, login, inference prompt or input replay here. Execution
and native user settings remain in the backend-owned, explicit Claude executable.
"""
import json
from pathlib import Path
import sys
import threading
import uuid
sys.path.insert(0, str(Path(__file__).resolve().parent))
from vqro_ext import Extension, VqroError
from vqro_display import label
from account_credentials import snapshot as account_snapshot, choose as choose_account, environment as account_environment, runtime_environment, require_fresh, credential_backend
from agent_restore import launch_metadata
from agent_launch_wait import command_deadline, rpc_budget
from agent_launch import initialize_request_route, launch, launch_cwd, runtimes as validate_runtimes
SETTINGS = 'doc/settings/claude-code'
DEFAULTS = {'runtimes': [{'name': 'claude', 'argv': ['claude']}]}
_RESTORE_LAUNCH_LOCK = threading.Lock()


def runtimes(value):
    return validate_runtimes(value, brand='Claude Code')


def bridge_argv(runtime, principal, account=None):
    # Resolve execution-host paths, never helper argv supplied by a command caller.
    # Shared login needs no helper; named startup checks it only after backend authentication.
    helper = [str(Path(sys.executable).resolve()),
              str(Path(__file__).resolve().with_name('accounts_keychain_helper.py'))]
    initial = [] if account is None else ['--launch-credential', json.dumps(
        {'account': account['id'], 'ref': account['secret_ref'], 'host': account['host']},
        ensure_ascii=False, separators=(',', ':'))]
    return [*runtime.get('bridge_argv', ['vqro-bridge-claude']), '--endpoint-principal', principal,
            '--restart-helper', json.dumps(helper, ensure_ascii=False, separators=(',', ':')),
            *initial, '--', *runtime['argv']]


class ClaudeCode:
    def __init__(self, ext):
        from agent_launch_wait import install
        install(ext)
        self.ext = ext
        self._restore_attempts = set()
        for name, fn, title in [('new', self.new, 'New Claude Code agent (headless)'),
                                ('restore', self.restore, 'Restore exact Claude Code session (paused)'),
                                ('settings', self.settings, 'Claude Code headless runtime settings'),
                                ('configure', self.configure, 'Configure Claude Code executable/options')]:
            ext.command('claude-code.' + name, title, input='JSON list of {name, argv}' if name == 'configure' else None)(self.guarded(fn))
        def initialize():
            if not ext.version(SETTINGS):
                ext.apply([{'op': 'set', 'key': SETTINGS, 'expect': 0, 'value': DEFAULTS}], 'claude-code: default runtime')
        ext.retrying(initialize)
        ext.contribute({
            'view/accounts-choice-claude-code-new': {'kind': 'panel', 'title': 'Claude account', 'items': []},
            'view/claude-code-runtimes': {'kind': 'panel', 'title': 'Claude Code headless runtimes', 'items': []},
            'view/claude-code-settings': {'kind': 'panel', 'title': 'Claude Code headless runtime settings', 'items': []},
        })

    def guarded(self, fn):
        def command(args):
            try:
                return fn(args)
            except VqroError as error:
                self.ext.notify('Claude Code operation unconfirmed; no automatic retry.',
                                'warn' if error.kind in ('timeout', 'indeterminate') else 'error')
                raise
        return command

    def new(self, args):
        from vqro_placement import prepare, forwarded
        from agent_launch import unsupported_launch_settings
        unsupported_launch_settings(args, 'Claude Code')
        args = prepare(self.ext, args)
        entry = self.ext.vqro.call('workspace.get', {'key': SETTINGS})
        options = runtimes(entry['value'] if entry else DEFAULTS)
        selected = args.get('runtime') or args.get('value')
        cwd = launch_cwd(self.ext, args)
        if selected is None and len(options) > 1:
            self.ext.publish('claude-code-runtimes', {'title': 'New Claude Code agent: runtime', 'requires': ['menu'], 'items': [
                {'text': label(row['name']), 'command': 'claude-code.new',
                 'args': dict(forwarded(args), runtime=row['name'], **({'cwd': cwd} if cwd else {}))} for row in options]})
            return {'client': {'popup': {'view': 'claude-code-runtimes', 'width': 72}}}
        runtime = next((row for row in options if row['name'] == selected), None) if selected is not None else options[0]
        if runtime is None:
            raise VqroError('configured Claude Code runtime not found', 'invalid')
        if args.get('fresh') is True:
            require_fresh('claude', runtime['argv'])
        account, popup = choose_account(self.ext, dict(args, runtime=runtime['name'], **({'cwd': cwd} if cwd else {})), 'claude', 'claude-code.new')
        if popup:
            return popup
        if account is not None:
            if account['kind'] == 'api_key':
                raise VqroError('API-key accounts: launching is not available yet; the keychain entry is kept', 'unsupported')
            credential_backend(self.ext, account.get('host'))
        principal = 'p:' + uuid.uuid4().hex
        env = account_environment(account, runtime_environment('claude', runtime))
        env['VQRO_PRINCIPAL'] = principal
        params = {'bridge': True, 'name': 'claude-code-bridge-' + uuid.uuid4().hex[:12],
                  'argv': bridge_argv(runtime, principal, account),
                  'env': env}
        if account is not None:
            params['provider'] = account['host']  # exact backend; never fall back to the default
        if cwd:
            params['cwd'] = cwd
        result = launch(self.ext, params, brand='Claude',
                        initialize_route=lambda agent: initialize_request_route(self.ext, agent, brand='Claude'), expected_agents=1,
                        restore=launch_metadata(self.ext, runtime, account), placement_args=args)
        result['principal'] = principal
        return result

    def restore(self, args):
        deadline = command_deadline(self.ext)
        with rpc_budget(self.ext, deadline):
            return self._restore(args, deadline)

    def _restore(self, args, deadline):
        """One reboot attempt; never use cutover admission or open coordination permits."""
        host = None
        def failed(reason):
            return {'outcome': 'could_not_resume', 'reason': reason,
                    **({'host': host} if host else {})}
        try:
            view, record = args.get('view'), args.get('record')
            if not isinstance(view, str) or not view or '/' in view or not isinstance(record, dict):
                return failed('invalid restore record')
            entry = self.ext.vqro.call('workspace.get', {'key': 'doc/agent-restore/views/' + view})
            if not entry or entry.get('value') != record or record.get('runtime') != 'claude-code':
                return failed('durable restore record changed')
            if record.get('account_unknown'):
                return failed('cannot resume: account binding unknown after a switch')
            session = (record.get('session') or {}).get('id')
            if not isinstance(session, str) or not session or len(session) > 128 or session.startswith('-') or any(ord(c) < 32 for c in session):
                return failed('invalid exact native session')
            resources = self.ext.vqro.call('resource.list', {}).get('resources', [])
            from agent_restore import elsewhere_refusal
            refusal = elsewhere_refusal(record, resources)
            if refusal:
                with _RESTORE_LAUNCH_LOCK:
                    if session in getattr(self, '_restore_attempts', set()):
                        return failed('resume already attempted; inspect existing host, do not retry')
                return {**failed('Native session is running elsewhere; restore refused.'), 'refusal': refusal}
            for row in resources:
                data = row.get('data', {}).get('agent', {})
                if row.get('id') == record.get('host') and row.get('state') != 'finished':
                    return failed('original host may still be running elsewhere')
                if row.get('id') == record.get('resource') and not (
                        row.get('state') == 'finished' and data.get('lifecycle') == 'ended'):
                    return failed('original endpoint may still be running elsewhere')
                if row.get('kind') == 'agent' and (data.get('session') or {}).get('id') == session \
                        and not (row.get('state') == 'finished' and data.get('lifecycle') == 'ended'):
                    return failed('native session may still be running elsewhere')
            configured = self.ext.vqro.call('workspace.get', {'key': SETTINGS})
            options = runtimes(configured['value'] if configured else DEFAULTS)
            runtime = next((r for r in options if r['name'] == record.get('configuration')), None)
            if runtime is None:
                return failed('recorded runtime configuration unavailable')
            provider, cwd, principal = (record.get(k) for k in ('provider', 'cwd', 'principal'))
            if not all(isinstance(v, str) and v for v in (provider, cwd, principal)):
                return failed('recorded backend, cwd or principal missing')
            account = None
            binding = record.get('account')
            if binding is not None:
                rows, revision = account_snapshot(self.ext)
                account = next((r for r in rows if r['id'] == binding.get('account')), None)
                if account is None or revision != binding.get('revision') or binding.get('ref') != {'secret_ref': account.get('secret_ref'), 'host': account.get('host')}:
                    return failed('recorded account binding changed')
                if account['kind'] != 'subscription' or account.get('host') != provider:
                    return failed('recorded account/backend unsupported')
                credential_backend(self.ext, provider)
            env = account_environment(account, runtime_environment('claude', runtime))
            env['VQRO_PRINCIPAL'] = principal
            argv = bridge_argv(runtime, principal, account)
            at = argv.index('--')
            argv[at:at] = ['--restore-session', session]
            model = record.get('model') or {}
            for field, flag in (('id', '--model'), ('effort', '--effort')):
                if model.get(field):
                    argv.extend([flag, model[field]])
            # SDK direct commands run on separate threads. Reserve and dispatch together;
            # the reservation survives an uncertain spawn, and the lock is released on error.
            with _RESTORE_LAUNCH_LOCK:
                attempts = getattr(self, '_restore_attempts', set())
                self._restore_attempts = attempts
                if session in attempts:
                    return failed('resume already attempted; inspect existing host, do not retry')
                attempts.add(session)  # retained even if spawn/confirmation is uncertain
                result = self.ext.vqro.call('resource.spawn', {'bridge': True,
                    'name': 'claude-code-restore-' + uuid.uuid4().hex[:12], 'argv': argv,
                    'env': env, 'provider': provider, 'cwd': cwd})
            host = result.get('resource', {}).get('id')
            if not host:
                return failed('launch outcome unconfirmed; do not retry')
            # Fresh endpoints have no permit (coordination_engine Engine.permits starts empty).
            # Neither route initialization nor coord.scope resume is invoked here.
            def published(row):
                data = (row.get('data') or {}).get('agent') or {}
                return (row.get('kind') == 'agent' and row.get('available') and row.get('host') == host
                        and (data.get('session') or {}).get('id') == session)
            row = self.ext._agent_launches.wait_resource(published, timeout=12, deadline=deadline)
            if row is None:
                return failed('native resume not confirmed; no prompt sent; do not retry')
            return {'outcome': 'resumed', 'resource': row['id'], 'host': host}
        except VqroError as error:
            return failed(str(error) + '; no automatic retry')

    def settings(self, args):
        self.ext.fresh()
        value = self.ext.value(SETTINGS, DEFAULTS)
        text = json.dumps(value, ensure_ascii=False)
        detail = text if len(text) <= 8192 else 'Runtime details omitted: configuration exceeds panel bound.'
        self.ext.publish('claude-code-settings', {'title': 'Claude Code headless runtime', 'requires': ['input'], 'items': [
            {'type': 'text', 'text': 'Route 1 uses the vqro agent UI, not native-TUI parity. Native Claude owns login/settings. No prompt on launch.'},
            {'type': 'text', 'text': 'Native user settings remain enabled; no bare mode. Do not put credentials in workspace settings. Existing agents are unchanged.'},
            {'type': 'text', 'text': detail},
            {'text': 'Edit runtime executable/options JSON', 'input': 'JSON list of {name, argv, bridge_argv?, bridge_env?}', 'command': 'claude-code.configure'}]})
        return {'client': {'popup': {'view': 'claude-code-settings', 'width': 90}}}

    def configure(self, args):
        try:
            value = self.ext.value(SETTINGS, {})
            value = dict(value) if isinstance(value, dict) else {}
            value['runtimes'] = json.loads(args.get('text', ''))
        except (ValueError, TypeError):
            raise VqroError('enter a JSON runtime list', 'invalid') from None
        runtimes(value)
        def save():
            self.ext.apply([{'op': 'set', 'key': SETTINGS, 'value': value, 'expect': self.ext.version(SETTINGS)}], 'claude-code: runtimes')
        self.ext.retrying(save)
        self.ext.notify('Claude Code runtimes saved; existing agents unchanged.', 'ok')
        return {'client': {'close': True}}


def main():
    ext = Extension('claude-code', event_types=['entries', 'resource', 'resource.removed', 'provider'])
    ClaudeCode(ext)
    ext.run()


if __name__ == '__main__':
    main()
