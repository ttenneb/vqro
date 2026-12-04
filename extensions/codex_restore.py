"""Reboot restore alongside (not through) account cutover admission."""
import json
import threading
import uuid

from account_credentials import environment, runtime_environment, choose, require_fresh
from agent_launch import launch, initialize_request_route
from vqro_ext import VqroError


class Restore:
    def __init__(self, launcher):
        self.launcher = launcher
        self.ext = launcher.ext
        self.lock = threading.Lock()
        self.attempted = set()

    def restore(self, args):
        # The pass bounds aggregate concurrency. Also serialize this launcher's
        # check/spawn window; uncertain launches are never tried again here.
        with self.lock, self.launcher.cutover.admission:
            try:
                return self._restore(args)
            except VqroError as error:
                return {'outcome': 'could_not_resume', 'reason': str(error)}

    def _restore(self, args):
        from codex import SETTINGS, DEFAULTS, runtimes
        view, record = args.get('view'), args.get('record')
        if not isinstance(view, str) or not view or not isinstance(record, dict):
            raise VqroError('restore view and durable record required', 'invalid')
        durable = self.ext.vqro.call('workspace.get', {'key': 'doc/agent-restore/views/' + view})
        if not durable or durable.get('value') != record or record.get('runtime') != 'codex':
            raise VqroError('restore record changed or runtime mismatch', 'stale')
        if record.get('account_unknown'):
            raise VqroError('cannot resume: account binding unknown after a switch', 'unavailable')
        session = (record.get('session') or {}).get('id')
        principal = record.get('principal')
        if not isinstance(session, str) or not session or not isinstance(principal, str) or not principal:
            raise VqroError('exact native session and principal required', 'invalid')
        if session in self.attempted:
            raise VqroError('restore already attempted; do not replay uncertain launch', 'conflict')
        resources = self.ext.vqro.call('resource.list', {}).get('resources', [])
        from agent_restore import elsewhere_refusal
        refusal = elsewhere_refusal(record, resources)
        if refusal:
            return {'outcome': 'could_not_resume', 'reason': 'Native session is running elsewhere; restore refused.',
                    'refusal': refusal}
        for row in resources:
            facts = (row.get('data') or {}).get('agent') or {}
            if row.get('id') == record.get('host') and row.get('state') != 'finished':
                raise VqroError('original execution host has not observably ended', 'conflict')
            matches = (row.get('id') == record.get('resource') or
                       (facts.get('session') or {}).get('id') == session)
            # Disconnect/retirement is not native death evidence. An unavailable
            # writer can reconnect, so do not bind a second writer to its session.
            ended = facts.get('lifecycle') == 'ended' or row.get('state') == 'finished'
            if matches and not ended:
                raise VqroError('session may still be running elsewhere', 'conflict')
        entry = self.ext.vqro.call('workspace.get', {'key': SETTINGS})
        runtime = next((r for r in runtimes(entry['value'] if entry else DEFAULTS)
                        if r['name'] == record.get('configuration')), None)
        if runtime is None:
            raise VqroError('recorded runtime configuration unavailable', 'unavailable')
        # Reboot must be inert even if the named configuration changed since
        # recording. Literal argv validation alone does not reject exec PROMPT.
        require_fresh('codex', runtime['argv'])
        binding = record.get('account')
        account, _ = choose(self.ext, {'account': binding['account'], '_account_revision': binding['revision']}
                            if binding else {'account': 'normal'}, 'codex', 'codex.restore')
        if binding and binding.get('ref') != {'login_ref': account.get('login_ref')}:
            raise VqroError('recorded credential reference changed', 'stale')
        provider = record.get('provider')
        with self.ext.cache_lock:
            backend = dict(self.ext.providers.get(provider) or {})
        spawn = (backend.get('capabilities') or {}).get('terminal.spawn')
        if backend.get('connected') is not True or not isinstance(spawn, dict) or spawn.get('env') is False:
            raise VqroError('recorded execution backend unavailable', 'unavailable')
        env = environment(account, runtime_environment('codex', runtime))
        env.pop('VQRO_CODEX_SETUP', None)
        env.pop('VQRO_CODEX_LOGIN_REF', None)
        if runtime.get('setup_id'): env['VQRO_CODEX_SETUP'] = runtime['setup_id']
        if account: env['VQRO_CODEX_LOGIN_REF'] = json.dumps(account['login_ref'], separators=(',', ':'))
        env['VQRO_PRINCIPAL'] = principal
        params = {'bridge': True, 'provider': provider, 'name': 'codex-restore-' + uuid.uuid4().hex[:12],
                  'argv': [*runtime.get('bridge_argv', ['vqro-bridge-codex']), '--slots', '1',
                           '--endpoint-principal', principal, '--', *runtime['argv']], 'env': env}
        if record.get('cwd'): params['cwd'] = record['cwd']
        observed = {}
        def prepare(agent):
            observed['resource'] = agent
            rows = self.ext.vqro.call('resource.list', {'id': agent}).get('resources', [])
            if len(rows) == 1: observed['host'] = rows[0].get('host')
            self.launcher.bind_current_account(agent, account)
            native = ((rows[0].get('data') or {}).get('agent') or {}) if len(rows) == 1 else {}
            caps = native.get('caps') or {}
            request = {'v': 0, 'epoch': native.get('epoch'), 'caps_rev': caps.get('rev'),
                       'action': 'resume', 'session': session}
            result = self.ext.vqro.call('resource.invoke', {'resource': agent, 'op': 'agent.session',
                                                         'args': request, 'deadline_ms': 12000})
            if not isinstance(result, dict) or result.get('outcome') != 'observed':
                raise VqroError('native exact-session resume unconfirmed; no automatic retry', 'indeterminate')
            actual = (result.get('data') or {}).get('session') or {}
            if actual.get('id') != session:
                raise VqroError('native resumed session did not match record', 'indeterminate')
            model = record.get('model') or (record.get('session') or {}).get('model') or {}
            if any((actual.get('model') or {}).get(key) != model[key] for key in ('id', 'effort') if key in model):
                raise VqroError('native resumed model/effort did not match record; endpoint retained for recovery', 'indeterminate')
            return initialize_request_route(self.ext, agent, brand='Codex restore')
        self.attempted.add(session)
        try:
            result = launch(self.ext, params, brand='Codex restore', initialize_route=prepare,
                            expected_agents=1, show_agent=lambda rid: {}, show_terminal=lambda rid: {})
        except VqroError as error:
            return {'outcome': 'could_not_resume', **observed, 'reason': str(error)}
        if not result.get('agent'):
            return {'outcome': 'could_not_resume', 'host': result.get('host'), 'reason': 'bridge observation unavailable; do not replay'}
        # A fresh endpoint is absent from coordination's live permits set. Only
        # explicit Unpause adds it; neither native resume nor route init does.
        return {'outcome': 'resumed', 'resource': result['agent'], 'host': result['host']}
