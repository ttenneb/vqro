#!/usr/bin/env python3
"""Codex launch/settings policy; the backend-owned Rust A2 bridge owns execution.

Authentication belongs to Codex: this extension never opens a native home, config
or credential file. Optional profile paths are passed literally on the terminal host.
"""
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vqro_ext import Extension, VqroError
from vqro_display import label
from account_credentials import choose as choose_account, environment as account_environment, runtime_environment, require_fresh, snapshot, fact, selection_problem
from codex_cutover import Cutover
from agent_restore import launch_metadata
from agent_launch_wait import command_deadline, identity, rpc_budget
from codex_restore import Restore
from agent_launch import initialize_request_route, launch, launch_cwd, runtimes as validate_runtimes

SETTINGS = 'doc/settings/codex'
DEFAULTS = {'runtimes': [{'name': 'codex', 'argv': ['codex', 'app-server', '--stdio'], 'setup_id': 'shared'}]}


def runtimes(value):
    rows = validate_runtimes(value, brand='Codex')
    for row in rows:
        setup = row.get('setup_id')
        if 'setup_id' in row and (not isinstance(setup,str) or not 1 <= len(setup) <= 64
                or any(not (c.isascii() and (c.isalnum() or c in '_.-')) for c in setup)):
            raise VqroError('setup_id must be 1–64 safe ASCII characters', 'invalid')
        for name in ('codex_home', 'home'):
            if name in row and (not isinstance(row[name], str) or not row[name].strip() or '\0' in row[name]):
                raise VqroError(name + ' must be a nonempty literal path on the terminal host', 'invalid')
    return rows


class Codex:
    def __init__(self, ext):
        from agent_launch_wait import install
        install(ext)
        self.ext = ext
        self.cutover = Cutover(ext)
        self.restorer = Restore(self)
        ext.command('codex.restore', 'Restore exact Codex session after restart')(self.restorer.restore)
        for name, fn, title in [('new', self.new, 'New Codex agent'), ('settings', self.settings, 'Codex runtime settings'),
                                ('configure', self.configure, 'Configure Codex runtime argv/profile')]:
            ext.command('codex.' + name, title, input='JSON list of {name, argv}' if name == 'configure' else None)(self.guarded(fn))
        def initialize():
            if not ext.version(SETTINGS):
                ext.apply([{'op': 'set', 'key': SETTINGS, 'expect': 0, 'value': DEFAULTS}], 'codex: default runtimes')
        ext.retrying(initialize)
        ext.contribute({
            'view/accounts-choice-codex-new': {'kind':'panel','title':'Codex account','items':[]},
            'view/codex-cutover-settings': {'kind':'panel','title':'Codex shared-login consent','items':[]},
            'view/codex-runtimes': {'kind': 'panel', 'title': 'Codex runtimes', 'items': []},
            'view/codex-settings': {'kind': 'panel', 'title': 'Codex runtime settings', 'items': []},
        })

    def guarded(self, fn):
        def command(args):
            try: return fn(args)
            except VqroError as error:
                self.ext.notify(label(f'Codex: {error} ({error.kind}); no automatic retry.'),
                                'warn' if error.kind in ('timeout', 'indeterminate') else 'error')
                raise
        return command

    def new(self, args):
        with self.cutover.admission:
            return self._new(args)

    def _new(self, args):
        from vqro_placement import prepare, forwarded
        from agent_launch import unsupported_launch_settings
        unsupported_launch_settings(args, 'Codex')
        args = prepare(self.ext, args)
        entry = self.ext.vqro.call('workspace.get', {'key': SETTINGS})
        options = runtimes(entry['value'] if entry else DEFAULTS)
        selected = args.get('runtime') or args.get('value')
        cwd = launch_cwd(self.ext, args)
        if selected is None and len(options) > 1:
            self.ext.publish('codex-runtimes', {'title': 'New Codex agent: runtime', 'requires': ['menu'], 'items': [
                {'text': label(row['name']), 'description': label(' '.join(row['argv'])), 'command': 'codex.new',
                 'args': dict(forwarded(args), runtime=row['name'], **({'cwd': cwd} if cwd else {}))} for row in options]})
            return {'client': {'popup': {'view': 'codex-runtimes', 'width': 72}}}
        runtime = next((row for row in options if row['name'] == selected), None) if selected is not None else options[0]
        if runtime is None: raise VqroError('configured Codex runtime not found', 'invalid')
        if args.get('fresh') is True: require_fresh('codex', runtime['argv'])
        account, popup = choose_account(self.ext, dict(args, runtime=runtime['name'], **({'cwd':cwd} if cwd else {})), 'codex', 'codex.new')
        if popup: return popup
        principal = 'p:' + uuid.uuid4().hex
        # Shared with native sign-in: profile selectors match without reading a profile.
        env = account_environment(account, runtime_environment('codex', runtime))
        env.pop('VQRO_CODEX_SETUP', None)
        env.pop('VQRO_CODEX_LOGIN_REF', None)
        if runtime.get('setup_id'): env['VQRO_CODEX_SETUP'] = runtime['setup_id']
        if account: env['VQRO_CODEX_LOGIN_REF'] = json.dumps(account['login_ref'],separators=(',',':'))
        env['VQRO_PRINCIPAL'] = principal  # never inherit or accept a configured owner/other agent
        params = {'bridge': True, 'name': 'codex-bridge-' + uuid.uuid4().hex[:12],
                  'argv': [*runtime.get('bridge_argv', ['vqro-bridge-codex']), '--slots', '1', '--endpoint-principal', principal,
                           '--', *runtime['argv']], 'env': env}
        if cwd: params['cwd'] = cwd
        session = {}
        def prepare(agent):
            route = initialize_request_route(self.ext, agent, brand='Codex')
            self.bind_current_account(agent,account)
            session.update(self.initialize_session(agent, cwd))
            return route
        result = launch(self.ext, params, brand='Codex', initialize_route=prepare, expected_agents=1,
                        restore=launch_metadata(self.ext, runtime, account), placement_args=args,
                        setup_fields=lambda: {'session': dict(session)})
        result['principal'] = principal
        if session: result['session'] = session
        return result

    def bind_current_account(self,agent,selected):
        records,_ = snapshot(self.ext)
        candidates = [r for r in records if r['runtime']=='codex' and r['kind']=='subscription' and not selection_problem(r)]
        if not candidates:return
        def invoke(name,args):
            value = self.ext.vqro.call('resource.invoke',{'resource':agent,'op':'agent.command','args':{'v':0,'name':name,'args':args},'deadline_ms':5000})
            if not isinstance(value,dict) or value.get('outcome')!='observed':
                message = ((value or {}).get('error') or {}).get('message') if isinstance(value,dict) else None
                raise VqroError(message or 'native account verification unavailable; do not replay launch','unavailable')
            return value.get('data') or {}
        logins = invoke('_account.list',{}).get('logins')
        active = [r for r in logins if isinstance(r,dict) and r.get('active') is True] if isinstance(logins,list) else []
        if len(active)!=1:raise VqroError('native active login unavailable; account attribution remains unknown','unavailable')
        reference = {k:active[0].get(k) for k in ('sessionId','accountId')}
        if selected and selected['login_ref']!=reference:
            raise VqroError('Codex agents share one login; switch the group instead','invalid')
        account = selected or next((r for r in candidates if r['login_ref']==reference),None)
        if account and invoke('_account.bind',{'login_ref':reference,'account':fact(account)}).get('account_confirmed') is not True:
            raise VqroError('native account binding unconfirmed; attribution remains unknown','indeterminate')

    def initialize_session(self, agent, cwd):
        # A2 intentionally starts with an empty slot. One explicit empty session
        # makes this daily launch usable; thread/start is not a user prompt.
        deadline = command_deadline(self.ext)
        try:
            with rpc_budget(self.ext, deadline):
                return self._initialize_session(agent, cwd, deadline)
        except VqroError as error:
            try:
                with rpc_budget(self.ext, deadline):
                    self.ext.notify('Codex agent ' + agent + ' exists; native session setup unconfirmed (' + error.kind
                                    + '). Do not replay this launch or session creation.', 'warn')
            except VqroError:
                pass  # an exhausted callback cannot spend more time reporting
            return {'confirmed': False}

    def _initialize_session(self, agent, cwd, deadline):
        rows = self.ext.vqro.call('resource.list', {'id': agent}).get('resources', [])
        initial = next((row for row in rows if row.get('id') == agent), {})
        native = (initial.get('data') or {}).get('agent') or {}
        if isinstance(native.get('session'), dict) and native['session'].get('id'):
            return {'confirmed': True, 'created': False}
        caps = native.get('caps') or {}
        if native.get('v') != 0 or not isinstance(native.get('epoch'), str) or type(caps.get('rev')) is not int \
                or 'new' not in caps.get('agent.session', {}).get('actions', []):
            raise VqroError('native new-session declaration unavailable', 'unavailable')
        args = {'v': 0, 'epoch': native['epoch'], 'caps_rev': caps['rev'], 'action': 'new'}
        if cwd: args['cwd'] = cwd
        result = self.ext.vqro.call('resource.invoke', {'resource': agent, 'op': 'agent.session', 'args': args, 'deadline_ms': 8000})
        if not isinstance(result, dict) or result.get('outcome') not in ('observed', 'accepted', 'dispatched'):
            raise VqroError('native session outcome unconfirmed', 'indeterminate')
        expected = ((result.get('data') or {}).get('session') or {}).get('id')
        def published(row):
            session = ((row.get('data') or {}).get('agent') or {}).get('session') or {}
            return (row.get('kind') == 'agent' and identity(row) == identity(initial) and row.get('host') == initial.get('host')
                    and row.get('available') and isinstance(session.get('id'), str) and session['id']
                    and (expected is None or session['id'] == expected))
        if self.ext._agent_launches.wait_resource(published, timeout=3, deadline=deadline) is None:
            raise VqroError('native session observation unavailable', 'unavailable')
        return {'confirmed': True, 'created': True}

    def settings(self, args):
        self.ext.fresh()
        value = self.ext.value(SETTINGS, DEFAULTS)
        self.ext.publish('codex-settings', {'title': 'Codex runtime argv/profile', 'requires': ['input'], 'items': [
            {'type': 'text', 'text': 'Codex owns login/config. No vqro credential reads/copies or profile writes. No prompt is sent on launch.'},
            {'type': 'text', 'text': 'Optional codex_home and home are literal terminal-host paths; absent means native defaults. Never put credentials in settings.'},
            {'type': 'text', 'text': label(json.dumps(value.get('runtimes', value) if isinstance(value, dict) else value, ensure_ascii=False), 8192)},
            {'text': 'Automatic shared-login switching consent', 'command':'codex.cutover.settings'},
            {'text': 'Edit Codex runtimes JSON list', 'input': 'JSON list of {name, argv, codex_home?, home?}', 'command': 'codex.configure'}]})
        return {'client': {'popup': {'view': 'codex-settings', 'width': 90}}}

    def configure(self, args):
        try:
            value = self.ext.value(SETTINGS, {})
            value = dict(value) if isinstance(value, dict) else {}
            value['runtimes'] = json.loads(args.get('text', ''))
        except (ValueError, TypeError):
            raise VqroError('enter a JSON list of {name, argv, codex_home?, home?}', 'invalid') from None
        runtimes(value)
        def save():
            self.ext.apply([{'op': 'set', 'key': SETTINGS, 'value': value, 'expect': self.ext.version(SETTINGS)}], 'codex: runtimes')
        self.ext.retrying(save)
        self.ext.notify('Codex runtimes saved; existing agents unchanged.', 'ok')
        return {'client': {'close': True}}


def main():
    ext = Extension('codex', event_types=['entries', 'resource', 'resource.removed', 'provider'])
    Codex(ext)
    ext.run()


if __name__ == '__main__': main()
