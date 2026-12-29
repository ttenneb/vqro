"""Offline native-session restore policy; all resources, journals and effects are fake."""
import copy
import os
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(os.environ.get(
    'VQRO_TEST_EXTENSIONS_DIR', pathlib.Path(__file__).resolve().parents[1] / 'extensions'))))
from agent_restore import PREFIX, Restore, agent_restore_views, record_launch
from vqro_ext import VqroError, views_in


def panel_items(content):
    """Include explicitly collapsed recovery Details, not only root rows."""
    def walk(items):
        for item in items:
            yield item
            yield from walk(item.get('children', []))
    return walk((content or {}).get('items', []))


class Fake:
    def __init__(self):
        self.entries = {'view/agents-r2': {'version': 1, 'value': {'kind': 'panel', 'owner': 'agents', 'resource': 'r2'}}}
        self.resources = {}
        self.providers = {'fake': {'name': 'fake', 'role': 'backend', 'connected': True, 'synced': True,
                                   'generation': 1, 'identity_persistence': {'state': 'ok'}}}
        self.live = {}
        self.epoch = 'core-a'
        self.writes = []
        self.effects = []
        self.published = []
        self.vqro = self
        self.actor = 'p:owner'
        self.notices = []

    def caller(self):
        return {'principal': self.actor}

    def script_mode(self):
        return False  # This restore fixture models legacy interactive placement explicitly.

    def owner(self):
        return 'p:owner'

    def contribute(self, entries, exclusive=None):
        ops = [{'op': 'set', 'key': key, 'value': dict(value, owner='agent-restore')}
               for key, value in entries.items() if self.value(key) != dict(value, owner='agent-restore')]
        if ops:
            self.apply(ops, 'fake contribute')

    def value(self, key):
        return self.entries.get(key, {}).get('value')

    def version(self, key):
        return self.entries.get(key, {}).get('version', 0)

    def apply(self, ops, note, *, preconditions=None):
        for condition in preconditions or []:
            if condition['expect'] != self.version(condition['key']):
                raise VqroError('Read-only version fence conflict', 'conflict')
        for op in ops:
            if 'expect' in op and op['expect'] != self.version(op['key']):
                raise VqroError('Compare-and-set conflict', 'conflict')
        self.writes.extend(copy.deepcopy(ops))
        changes = []
        for op in ops:
            version = self.version(op['key']) + 1
            if op['op'] == 'delete':
                self.entries.pop(op['key'], None)
            else:
                self.entries[op['key']] = {'version': version, 'value': copy.deepcopy(op['value'])}
            changes.append({'key': op['key'], 'version': version})
        return {'changes': changes}

    def call(self, name, args):
        if name == 'workspace.snapshot':
            return {'epoch': self.epoch, 'entries': copy.deepcopy(self.entries),
                    'providers': copy.deepcopy(self.providers), 'resources': list(copy.deepcopy(self.resources).values())}
        if name == 'workspace.get':
            return copy.deepcopy(self.entries.get(args['key']))
        if name == 'resource.list':
            return {'resources': [copy.deepcopy(row) for key, row in self.resources.items()
                                  if not args.get('id') or key == args['id']]}
        self.effects.append((name, args))
        if name != 'resource.forget':
            raise AssertionError(name)
        return {'outcome': 'observed'}

    def publish(self, view, content):
        self.published.append((view, content))

    def notify(self, *args):
        self.notices.append(args)


class MemoryAttempts:
    def __init__(self):
        self.rows = {}

    def get(self, key):
        return copy.deepcopy(self.rows.get(key))

    def refresh(self, key):
        return self.get(key)

    def put(self, key, value):
        self.rows[key] = copy.deepcopy(value)

    def put_many(self, values):
        self.rows.update(copy.deepcopy(values))


def ended_source(ext, resource='r2', host='r1'):
    """Positive restore fixture: old agent AND host absent from a completed backend inventory."""
    ext.resources.pop(resource, None)
    ext.resources.pop(host, None)


class Tests(unittest.TestCase):
    def setUp(self):
        self.ext = Fake()
        self.agent = {'id': 'r2', 'host': 'r1', 'kind': 'agent', 'state': 'live', 'available': True, 'stale': False,
                      'name': 'Pi', 'cwd': '/work', 'data': {'agent': {
                          'session': {'id': 's1', 'native': {'file': '/native/history'},
                                      'model': {'id': 'm', 'effort': 'high'}}}}}
        self.ext.resources = {'r2': self.agent, 'r1': {'id': 'r1', 'kind': 'terminal',
                                                     'state': 'live', 'provider': 'fake', 'available': True,
                                                     'stale': False, 'provider_generation': 1}}
        record_launch(self.ext, self.agent, 'agents-r2', 'Pi')
        self.attempts = MemoryAttempts()
        self.ext.invoke = self.invoke
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.launches = []
        self.resumed = False
        self.pause_granted = True
        self.pauses = []
        self.resumes = []
        self.invokes = []
        self.scope_gates = {}

    def invoke(self, name, args):
        self.invokes.append((name, copy.deepcopy(args)))
        if name == 'coord.inbox.window':
            return {'epoch': 'w:fixture'}
        if name == 'tabs.show':
            return {'view': args['view']}
        if name == 'coord.status':
            return {'state': 'ready'}
        if name == 'coord.scope':
            if args.get('action') == 'pause':
                self.pauses.append(args)
                if not self.pause_granted:
                    raise VqroError('Pause grant missing', 'not_authorized')
                receipt = 'pause-' + str(len(self.pauses))
                rid = args['scope'].split(':',1)[1]
                self.scope_gates[rid] = {'open':False, 'reason':args.get('reason', 'pause'),
                                        'receipt':receipt, 'principal':'extension:agent-restore'}
                return {'state': 'accepted', 'receipt':receipt}
            if args.get('action') == 'resume':
                self.resumes.append(args)
                return {'state': 'accepted', 'targets': ['r3'], 'selected': 1}
            targets = [args['scope'].split(':',1)[1]] if args.get('scope','').startswith('agent:') else []
            return {'targets':targets, 'gates':{rid:self.scope_gates.get(rid, {'open':False, 'reason':'default_closed', 'receipt':None}) for rid in targets},
                    'expect': {'control_epoch': self.ext.epoch + ':owner'}}
        if name in ('pi.restore', 'codex.restore', 'claude-code.restore'):
            self.launches.append(args)
            if self.resumed:
                self.ext.resources.setdefault('r3', dict(copy.deepcopy(self.agent), id='r3', state='live', available=True, exit=None))
                return {'outcome': 'resumed', 'resource': 'r3', 'host': 'r4'}
            raise VqroError('not available', 'not_found')
        if name == 'agents.bind':
            key = 'view/' + args['view']
            value = copy.deepcopy(self.ext.value(key))
            if args.get('resource') is None:
                value['publication_paused'] = True
            else:
                value.update(resource=args['resource'], publication_paused=False, agent_binding=True,
                             agent_notice=args.get('notice_items', []))
            self.ext.apply([{'op': 'set', 'key': key, 'value': value,
                             'expect': args.get('expect', self.ext.version(key))}], 'fake bind')
            return {'bound': True, 'version': self.ext.version(key)}
        raise AssertionError(name)

    def done(self, **updates):
        self.ext.live['restore.pass'] = {'data': dict(epoch=self.ext.epoch, done=True, **updates)}

    def unrecorded(self, runtime='pi'):
        self.ext.entries.pop(PREFIX + 'agents-r2')
        self.ext.writes.clear()
        self.agent['provider'] = 'runtime-fixture'
        self.agent['principal'] = 'p:observed'
        self.ext.providers.update({'runtime-fixture': {'role': 'runtime', 'software': {
            'name': {'pi': 'vqro-bridge-pi', 'codex': 'vqro-bridge-codex',
                     'claude-code': 'vqro-bridge-claude'}[runtime]}}})

    def test_adopts_observed_runtime_once_across_extension_restart(self):
        for runtime in ('pi', 'codex', 'claude-code'):
            with self.subTest(runtime=runtime):
                self.setUp()
                expected = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2'))
                self.unrecorded(runtime)
                self.agent['name'] = 'not runtime evidence'
                self.policy.reconcile()
                rec = self.ext.value(PREFIX + 'agents-r2')
                self.assertIsNotNone(rec)
                self.assertTrue(rec['adopted'])
                self.assertEqual(rec['runtime'], runtime)
                for key in ('resource', 'host', 'session', 'cwd', 'provider', 'model'):
                    self.assertEqual(rec[key], expected[key])
                self.assertEqual(rec['principal'], 'p:observed')
                self.assertIsNone(rec['account'])
                self.policy.reconcile()
                Restore(self.ext, self.attempts, asynchronous=False).reconcile()
                self.assertEqual(len(self.ext.writes), 1)

    def test_adoption_requires_live_agent_view_session_and_runtime_provider(self):
        for invalid in ('terminal', 'session', 'finished', 'provider', 'view'):
            with self.subTest(invalid=invalid):
                self.setUp()
                self.unrecorded()
                if invalid == 'terminal': self.agent['kind'] = 'terminal'
                if invalid == 'session': self.agent['data']['agent']['session'] = {}
                if invalid == 'finished': self.agent['state'] = 'finished'
                if invalid == 'provider': self.ext.providers.clear()
                if invalid == 'view': self.ext.entries['view/agents-r2']['value']['owner'] = 'tier1'
                self.policy.reconcile()
                self.assertIsNone(self.ext.value(PREFIX + 'agents-r2'))
                self.assertFalse(self.launches)

    def test_existing_record_is_not_adopted_over(self):
        before = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2'))
        self.policy.reconcile()
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2'), before)
        self.assertEqual(len(self.ext.writes), 1)

    def test_new_live_view_adopted_after_epoch_pass(self):
        self.done()
        self.policy.reconcile()
        self.unrecorded()
        self.policy.reconcile('resource', {'id': 'r2'})
        self.assertTrue(self.ext.value(PREFIX + 'agents-r2')['adopted'])

    def test_adoption_configuration_requires_unique_exact_native_argv(self):
        for rows, argv, expected in (([{'name': 'chosen', 'argv': ['pi', '--mode', 'rpc']}],
                                      ['bridge', '--', 'pi', '--mode', 'rpc'], 'chosen'),
                                     ([{'name': 'only', 'argv': ['other']}], ['bridge', '--', 'pi'], None),
                                     ([{'name': 'a', 'argv': ['pi']}, {'name': 'b', 'argv': ['pi']}],
                                      ['bridge', '--', 'pi'], None),
                                     ([{'name': 'only', 'argv': ['pi']}], None, None)):
            with self.subTest(rows=rows, argv=argv):
                self.setUp()
                self.unrecorded()
                self.ext.entries['doc/settings/pi'] = {'version': 1, 'value': {'runtimes': rows}}
                self.ext.resources['r1']['argv'] = argv
                self.policy.reconcile()
                self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['configuration'], expected)

    def test_adopted_agent_uses_same_paused_restore_path(self):
        self.unrecorded()
        self.ext.entries['doc/settings/pi'] = {'version': 1, 'value': {
            'runtimes': [{'name': 'chosen', 'argv': ['pi']}]}}
        self.ext.resources['r1']['argv'] = ['bridge', '--', 'pi']
        self.policy.reconcile()
        ended_source(self.ext)
        self.ext.epoch = 'next-core'
        self.resumed = True
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['resource'], 'r3')
        self.assertEqual(len(self.pauses), 1)
        self.assertFalse(self.resumes)

    def test_unknown_adopted_configuration_requires_explicit_owner_choice(self):
        self.unrecorded()
        self.ext.entries['doc/settings/pi'] = {'version': 1, 'value': {
            'runtimes': [{'name': 'chosen', 'argv': ['pi']}]}}
        self.policy.reconcile()
        ended_source(self.ext)
        self.done()
        self.resumed = True
        self.policy.reconcile()
        self.assertFalse(self.launches)
        self.assertTrue(any('restart settings unknown for this adopted agent' in str(content)
                            for _, content in self.ext.published))
        self.ext.actor = 'not-owner'
        with self.assertRaises(VqroError):
            self.policy.configure({'view': 'agents-r2', 'configuration': 'chosen'})
        self.ext.actor = 'p:owner'
        result = self.policy.configure({'view': 'agents-r2', 'configuration': 'chosen'})
        self.assertEqual(result['state'], 'resumed')
        self.assertEqual(len(self.launches), 1)
        with self.assertRaises(VqroError):
            self.policy.configure({'view': 'agents-r2', 'configuration': 'chosen'})
        self.assertFalse(self.resumes)

    def test_adoption_preserves_record_created_after_cached_snapshot(self):
        saved = copy.deepcopy(self.ext.entries[PREFIX + 'agents-r2'])
        self.unrecorded()
        original = self.ext.call
        self.ext.call = lambda name, args: copy.deepcopy(saved) if name == 'workspace.get' \
            and args['key'] == PREFIX + 'agents-r2' else original(name, args)
        self.policy.reconcile()
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2'), saved['value'])
        self.assertFalse(self.ext.writes)

    def test_adoption_without_session_is_revisited_after_session_appears(self):
        self.unrecorded()
        native = self.agent['data']['agent']['session']
        self.agent['data']['agent']['session'] = {}
        self.policy.reconcile()
        self.assertIsNone(self.ext.value(PREFIX + 'agents-r2'))
        self.agent['data']['agent']['session'] = native
        self.policy.reconcile()
        self.assertTrue(self.ext.value(PREFIX + 'agents-r2')['adopted'])

    def test_one_unadoptable_view_does_not_block_startup_or_healthy_restore(self):
        # The recorded r2 remains a healthy restart candidate; r9 cannot fit.
        bad = copy.deepcopy(self.agent)
        bad.update(id='r9', provider='fixture')
        bad['data']['agent']['session']['native']['file'] = 'x' * 17000
        self.ext.providers['fixture'] = {'role': 'runtime', 'software': {'name': 'vqro-bridge-pi'}}
        self.ext.resources['r9'] = bad
        self.ext.entries['view/agents-r9'] = {'version': 1, 'value': {
            'kind': 'panel', 'owner': 'agents', 'resource': 'r9'}}
        ended_source(self.ext)
        self.resumed = True
        self.done()
        self.policy.reconcile()  # same initial call as main(), before ext.run()
        self.assertEqual(len(self.launches), 1)
        self.assertIsNone(self.ext.value(PREFIX + 'agents-r9'))
        notices = len(self.ext.notices)
        self.policy.reconcile()
        self.assertEqual(len(self.ext.notices), notices)
        self.assertTrue(any('adoption unconfirmed' in text for text, _ in self.ext.notices))

    def test_adoption_read_failure_isolated_and_revisited(self):
        self.unrecorded()
        original = self.ext.call
        self.ext.call = lambda name, args: (_ for _ in ()).throw(VqroError('storage busy', 'io')) \
            if name == 'workspace.get' and args['key'] == PREFIX + 'agents-r2' else original(name, args)
        self.policy.reconcile()
        self.assertIsNone(self.ext.value(PREFIX + 'agents-r2'))
        self.ext.call = original
        self.policy.reconcile()
        self.assertTrue(self.ext.value(PREFIX + 'agents-r2')['adopted'])

    def test_running_observer_receives_new_runtime_provider_before_adoption(self):
        from unittest.mock import patch
        from vqro_ext import Extension
        import agent_restore
        self.unrecorded()
        provider = self.ext.providers.pop('runtime-fixture')
        self.ext.seq = 0
        self.ext.command = lambda *_: lambda handler: handler
        self.ext.on_event = lambda listener: setattr(self.ext, 'listener', listener)
        subscription = []
        def extension(*args, **kwargs):
            subscription.extend(kwargs['event_types'])
            return self.ext
        def run():
            # The real SDK only sees provider notifications requested at main().
            # The runtime registered after the observer's initial snapshot.
            events = [('provider', {'name': 'runtime-fixture', 'state': provider}),
                      ('resource', copy.deepcopy(self.agent))]
            for seq, (kind, data) in enumerate(events, 1):
                if kind in subscription:
                    event = Extension._notification(self.ext, 'event', {
                        'epoch': self.ext.epoch, 'seq': seq, 'type': kind, 'data': data})
                    if event:
                        self.ext.listener(*event)
        self.ext.run = run
        with patch.object(agent_restore, 'Extension', side_effect=extension), \
                patch.object(agent_restore, 'Attempts', return_value=self.attempts):
            agent_restore.main()
        self.assertTrue(self.ext.value(PREFIX + 'agents-r2')['adopted'])
        self.assertIn('provider', subscription)

    def test_identical_model_and_status_only_observations_do_not_churn(self):
        record_launch(self.ext, self.agent, 'agents-r2', 'Pi')
        for i in range(20):
            self.agent['status'] = {'counter': i}
            self.policy.reconcile()
        self.assertEqual(len(self.ext.writes), 1)
        self.assertNotIn('launched_by', self.ext.value(PREFIX + 'agents-r2'))
        self.agent['data']['agent']['session']['id'] = 's2'
        self.policy.reconcile()
        self.policy.reconcile()
        self.assertEqual(len(self.ext.writes), 2)

    def test_delayed_session_fact_fills_incomplete_launch_record(self):
        self.agent['data']['agent']['session'] = {}
        record_launch(self.ext, self.agent, 'agents-r2', 'Pi')
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['session'], {})
        self.agent['data']['agent']['session'] = {'id': 'late', 'native': {'file': '/history/late'}}
        self.policy.reconcile('resource', {'id': 'r2'})
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['session']['id'], 'late')
        writes = len(self.ext.writes)
        self.policy.reconcile()
        self.assertEqual(len(self.ext.writes), writes)

    def test_missing_session_reference_never_calls_restore_launcher(self):
        for native in ({}, {'id': 's1'}):
            rec = dict(self.ext.value(PREFIX + 'agents-r2'), session=native)
            self.ext.entries[PREFIX + 'agents-r2']['value'] = rec
            ended_source(self.ext)
            self.ext.epoch += '-next'
            self.done()
            self.policy.reconcile()
        self.assertFalse(self.launches)

    def binding_case(self, runtime, ident, revision=1):
        if runtime == 'codex':
            reference = {'login_ref': {'sessionId': 'login-' + ident, 'accountId': 'workspace-' + ident}}
            account = {'id': ident, 'rev': revision, 'native': copy.deepcopy(reference)}
            native = {'account': account}
        elif runtime == 'claude-code':
            reference = {'secret_ref': ident * 32, 'host': 'fake'}
            native = {'account': {'id': ident}, '_claude': {'credential_binding': {
                'account': ident, 'host': 'fake', 'ref': ident * 32, 'epoch': 'native-1'}}}
        else:
            reference = {'native_provider': 'provider-' + ident}
            native = {'account': {'id': ident, 'provider': 'anthropic'}}
        registry = dict(id=ident, runtime='claude' if runtime == 'claude-code' else runtime, **reference)
        return reference, native, registry

    def test_in_place_codex_and_claude_cutovers_update_binding_without_session_change(self):
        for runtime in ('codex', 'claude-code'):
            with self.subTest(runtime=runtime):
                self.setUp()
                old_ref, old_native, old_row = self.binding_case(runtime, 'a')
                new_ref, new_native, new_row = self.binding_case(runtime, 'b', revision=2)
                self.ext.entries['doc/settings/accounts'] = {'version': 7, 'value': {'accounts': [old_row, new_row]}}
                self.agent['data']['agent'].update(old_native)
                record_launch(self.ext, self.agent, 'agents-r2', runtime, {'configuration': 'selected',
                    'account': {'account': 'a', 'ref': old_ref, 'revision': 6}})
                writes = len(self.ext.writes)
                self.agent['data']['agent'].update(new_native)
                self.policy.reconcile('resource', {'id': 'r2'})
                rec = self.ext.value(PREFIX + 'agents-r2')
                self.assertEqual(rec['session']['id'], 's1')
                self.assertEqual(rec['account'], {'account': 'b', 'ref': new_ref, 'revision': 7})
                self.assertEqual(rec['configuration'], 'selected')
                self.assertFalse(rec['account_unknown'])
                self.assertEqual(len(self.ext.writes), writes + 1)
                self.agent['data']['agent']['account']['label'] = 'label churn'
                if runtime == 'claude-code':
                    self.agent['data']['agent']['_claude']['credential_binding']['epoch'] = 'native-2'
                self.policy.reconcile()
                self.assertEqual(len(self.ext.writes), writes + 1)

    def test_each_runtime_missing_binding_after_switch_never_becomes_shared(self):
        for runtime in ('pi', 'codex', 'claude-code'):
            with self.subTest(runtime=runtime):
                self.setUp()
                reference, native, row = self.binding_case(runtime, 'a')
                self.agent['data']['agent'].update(native)
                record_launch(self.ext, self.agent, 'agents-r2', runtime, {'configuration': 'selected',
                    'account': {'account': 'a', 'ref': reference, 'revision': 1}})
                self.agent['data']['agent'].pop('account', None)
                self.agent['data']['agent'].pop('_claude', None)
                self.policy.reconcile()
                record = self.ext.value(PREFIX + 'agents-r2')
                self.assertEqual(record['account']['account'], 'a')
                self.assertTrue(record['account_unknown'])
                ended_source(self.ext)
                self.done()
                self.policy.reconcile()
                self.assertFalse(self.launches)
                self.assertTrue(any('account binding unknown after a switch' in content.get('data', {}).get('recovery_reason', '').lower()
                                    for _, content in self.ext.published if isinstance(content, dict)))

    def test_changed_reference_must_match_registry(self):
        for runtime in ('codex', 'claude-code'):
            with self.subTest(runtime=runtime):
                self.setUp()
                old_ref, old_native, old_row = self.binding_case(runtime, 'a')
                _, new_native, new_row = self.binding_case(runtime, 'b')
                self.ext.entries['doc/settings/accounts'] = {'version': 7, 'value': {'accounts': [old_row, new_row]}}
                self.agent['data']['agent'].update(old_native)
                record_launch(self.ext, self.agent, 'agents-r2', runtime, {'configuration': 'selected',
                    'account': {'account': 'a', 'ref': old_ref, 'revision': 6}})
                if runtime == 'codex':
                    new_native['account']['native']['login_ref']['sessionId'] = 'different'
                else:
                    new_native['_claude']['credential_binding']['ref'] = 'different'
                self.agent['data']['agent'].update(new_native)
                self.policy.reconcile()
                self.assertTrue(self.ext.value(PREFIX + 'agents-r2')['account_unknown'])

    def test_initial_same_id_conflicting_native_reference_is_unknown(self):
        for runtime in ('codex', 'claude-code'):
            with self.subTest(runtime=runtime):
                self.setUp()
                reference, native, _ = self.binding_case(runtime, 'a')
                if runtime == 'codex':
                    native['account']['native']['login_ref']['sessionId'] = 'different'
                else:
                    native['_claude']['credential_binding']['ref'] = 'b' * 32
                self.agent['data']['agent'].update(native)
                record_launch(self.ext, self.agent, 'agents-r2', runtime, {'configuration': 'selected',
                    'account': {'account': 'a', 'ref': reference, 'revision': 3}})
                self.assertTrue(self.ext.value(PREFIX + 'agents-r2')['account_unknown'])
                self.policy.reconcile()  # unchanged positive evidence must not stay known
                self.assertTrue(self.ext.value(PREFIX + 'agents-r2')['account_unknown'])
                ended_source(self.ext)
                self.done()
                self.policy.reconcile()
                self.assertFalse(self.launches)

    def test_delayed_first_credential_owner_must_match_validated_account(self):
        reference, native, row = self.binding_case('claude-code', 'a')
        record_launch(self.ext, self.agent, 'agents-r2', 'claude-code', {'configuration': 'selected',
            'account': {'account': 'a', 'ref': reference, 'revision': 3}})
        native['_claude']['credential_binding']['account'] = 'b'
        self.agent['data']['agent'].update(native)
        self.ext.entries['doc/settings/accounts'] = {'version': 3, 'value': {'accounts': [row]}}
        self.policy.reconcile()
        self.assertTrue(self.ext.value(PREFIX + 'agents-r2')['account_unknown'])

    def test_switch_without_recorded_configuration_remains_unknown(self):
        old_ref, old_native, old_row = self.binding_case('codex', 'a')
        _, new_native, new_row = self.binding_case('codex', 'b')
        self.ext.entries['doc/settings/accounts'] = {'version': 7, 'value': {'accounts': [old_row, new_row]}}
        self.agent['data']['agent'].update(old_native)
        record_launch(self.ext, self.agent, 'agents-r2', 'codex', {'configuration': None,
            'account': {'account': 'a', 'ref': old_ref, 'revision': 6}})
        self.agent['data']['agent'].update(new_native)
        self.policy.reconcile()
        self.assertTrue(self.ext.value(PREFIX + 'agents-r2')['account_unknown'])
        self.assertIsNone(self.ext.value(PREFIX + 'agents-r2')['configuration'])

    def test_delayed_first_pi_binding_preserves_validated_launcher_metadata(self):
        reference, native, _ = self.binding_case('pi', 'a')
        record_launch(self.ext, self.agent, 'agents-r2', 'pi', {'configuration': 'selected',
            'account': {'account': 'a', 'ref': reference, 'revision': 3}})
        self.agent['data']['agent'].update(native)
        self.policy.reconcile()
        record = self.ext.value(PREFIX + 'agents-r2')
        self.assertFalse(record['account_unknown'])
        self.assertEqual(record['account'], {'account': 'a', 'ref': reference, 'revision': 3})

    def test_waits_for_current_shell_pass(self):
        ended_source(self.ext)
        self.policy.reconcile()
        self.ext.live['restore.pass'] = {'data': {'epoch': 'old', 'done': True}}
        self.policy.reconcile()
        self.assertFalse(self.ext.published)
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.ext.published), 2)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.ext.effects, [])  # no old host remains in the authoritative inventory

    def test_restart_only_and_cleanup_after_card(self):
        self.done()
        self.agent.update(state='finished', exit={'reason': 'exited'})
        self.policy.reconcile()
        self.assertFalse(self.ext.published)
        self.ext.epoch = 'core-b'
        self.done()
        self.agent['exit']['reason'] = 'stopped_by_restart'
        self.resumed = True
        self.ext.resources['r1'].update(state='finished', exit={'reason': 'stopped_by_restart'})
        self.policy.reconcile()
        self.assertEqual(len(self.ext.published), 2)
        self.assertIsNone(self.ext.published[-1][1])
        self.assertEqual(self.ext.effects, [('resource.forget', {'resource': 'r1'})])
        self.assertEqual([a['text'] for item in self.ext.published[0][1]['items'] for a in item.get('actions', [])
                          if a.get('command') in ('agent-restore.unpause', 'agent-restore.close')], ['Unpause', 'Close'])

    def test_one_pass_per_epoch_and_disabled(self):
        ended_source(self.ext)
        self.ext.live['restore.pass'] = {'data': {'epoch': self.ext.epoch, 'enabled': False}}
        for _ in range(100):
            self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.ext.epoch = 'core-b'
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 2)

    def test_live_agent_never_card(self):
        self.done()
        self.policy.reconcile()
        self.assertFalse(self.ext.published)
        self.assertFalse(self.ext.effects)

    def test_skip_set(self):
        self.ext.entries['doc/agent-restore/views/custom'] = {'version': 1, 'value': {}}
        self.assertEqual(agent_restore_views(self.ext), {'agents-r2', 'custom'})

    def test_live_content_handoff_to_real_agents_bind_releases_first(self):
        from agents import Agents
        from agent_fixture import FakeCore
        core = FakeCore()
        core.add_agent()
        core.resources['r3'] = core.resources.pop('r2')
        core.resources['r3']['id'] = 'r3'
        self.ext.entries['view/agents-r2']['value']['owner'] = 'agents'
        self.ext.entries['layout/main'] = {'version': 1, 'value': {'tabs': [{'node': {'view': 'agents-r2'}}]}}
        core.entries = self.ext.entries
        self.ext.resources = core.resources
        ended_source(self.ext)
        owners = {}
        publications = []

        def publish(author, view, content):
            owner = owners.get(view)
            if owner is not None and owner != author:
                raise VqroError('Live content belongs to another author', 'conflict')
            if content is None:
                owners.pop(view, None)
            else:
                owners[view] = author
            publications.append((author, view, content))

        core.publish = lambda view, content: publish('agents', view, content)
        controller = Agents(core)
        self.ext.publish = lambda view, content: publish('agent-restore', view, content)
        old_invoke = self.ext.invoke

        def invoke(name, args):
            if name == 'agents.bind':
                return controller.bind(args)
            return old_invoke(name, args)

        self.ext.invoke = invoke
        self.resumed = True
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(owners['agents-r2'], 'agents')
        self.assertEqual(self.attempts.get('agents-r2')['state'], 'resumed')
        release = next(i for i, (author, view, content) in enumerate(publications)
                       if author == 'agent-restore' and view == 'agents-r2' and content is None)
        # Agents may have shown its ordinary gone fallback before restore began.
        # The replacement adoption must follow the restore author's release.
        adopted = next(i for i, (author, view, content) in enumerate(publications)
                       if i > release and author == 'agents' and view == 'agents-r2' and content is not None)
        self.assertLess(release, adopted)
        notice = publications[adopted][2]['items'][-1]
        self.assertEqual(notice['text'], 'Restored after restart')
        self.assertEqual(notice['hint'], 'Subagents unpause separately.')
        self.assertEqual(notice['chips'][0], {'text': 'Unpause', 'command': 'agent-restore.unpause',
                                            'args': {'view': 'agents-r2'}})
        self.assertEqual(self.ext.value('menu/agent-restore.unpause.agents-r2')['when'], {'view': 'agents-r2'})

    def test_pause_grant_refusal_keeps_default_denied_and_never_relaunches(self):
        ended_source(self.ext)
        self.resumed = True
        self.pause_granted = False
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.pauses), 1)
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['pause_reason'], 'restart')
        self.assertTrue(any('pause could not be recorded' in content.get('data', {}).get('recovery_reason', '')
                            for _, content in self.ext.published if isinstance(content, dict)))
        Restore(self.ext, self.attempts, asynchronous=False).reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertFalse(self.ext.effects)

    def test_extension_restart_never_replays_claim(self):
        ended_source(self.ext)
        self.done()
        self.policy.reconcile()
        Restore(self.ext, self.attempts, asynchronous=False).reconcile()
        self.assertEqual(len(self.launches), 1)

    def test_duplicate_sessions_only_launch_once(self):
        rec = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2'))
        self.ext.entries[PREFIX + 'duplicate'] = {'version': 1, 'value': rec}
        self.ext.entries['view/duplicate'] = {'version': 1, 'value': {'kind': 'panel', 'owner': 'agents', 'resource': 'r2'}}
        ended_source(self.ext)
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertTrue(any('reserved' in content.get('data', {}).get('recovery_reason', '')
                            for _, content in self.ext.published if isinstance(content, dict)))

    def test_two_hundred_agents_visible_first_serial(self):
        rec = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2'))
        self.ext.entries.pop(PREFIX + 'agents-r2')
        ended_source(self.ext)
        for i in range(200):
            view = 'pane-' + str(i)
            value = dict(rec, session={'id': 's' + str(i), 'native': {'file': '/history/' + str(i)}})
            self.ext.entries[PREFIX + view] = {'version': 1, 'value': value}
            self.ext.entries['view/' + view] = {'version': 1, 'value': {'kind': 'panel', 'owner': 'agents', 'resource': 'r2'}}
        self.ext.entries['workspace/active'] = {'version': 1, 'value': {'layout': 'main'}}
        self.ext.entries['layout/main'] = {'version': 1, 'value': {'view': 'pane-199'}}
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 200)
        self.assertEqual(self.launches[0]['view'], 'pane-199')
        self.assertEqual(len(self.attempts.rows), 201)

    def public_binding_harness(self):
        from agents import Agents
        from agent_fixture import FakeCore
        self.agent.update(state='finished', available=False, exit={'reason': 'stopped_by_restart'})
        self.ext.resources.pop('r1')  # positive host absence, retaining the old finished agent row
        human = dict(copy.deepcopy(self.agent), id='r8', host='r9', state='live', available=True, exit=None)
        self.ext.resources['r9'] = {'id': 'r9', 'kind': 'terminal', 'state': 'live', 'provider': 'fake',
                                    'available': True, 'stale': False, 'provider_generation': 1}
        human['data']['agent']['session'] = {'id': 'human-session', 'native': {'file': '/human/history'}}
        self.ext.resources['r8'] = human
        record_launch(self.ext, human, 'agents-r8', 'pi', {'configuration': 'selected', 'account': None})
        core = FakeCore()
        core.entries, core.resources = self.ext.entries, self.ext.resources
        owners = {}
        def publish(author, view, content):
            if owners.get(view) not in (None, author):
                raise VqroError('Live content owned by another publisher', 'conflict')
            if content is None:
                owners.pop(view, None)
                core.live.pop(view, None)
            else:
                owners[view] = author
                core.live[view] = content
        core.publish = lambda view, content: publish('agents', view, content)
        controller = Agents(core)
        self.ext.publish = lambda view, content: publish('restore', view, content)
        original = self.ext.invoke
        def invoke(name, args):
            if name == 'agents.bind':
                return controller.bind(args)
            return original(name, args)
        self.ext.invoke = invoke
        return controller, core

    def human_rebind(self, controller):
        try:
            controller.bind({'view': 'agents-r2', 'resource': 'r8'})
        except VqroError as error:
            # A live author can still own the card while the persisted bind has
            # already committed. Supersession must yield it, not overwrite it.
            self.assertEqual(error.kind, 'conflict')
        self.assertEqual(self.ext.value('view/agents-r2')['resource'], 'r8')

    def assert_human_binding_preserved(self, core):
        self.assertEqual(self.ext.value('view/agents-r2')['resource'], 'r8')
        self.assertFalse(self.ext.value('view/agents-r2')['publication_paused'])
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['resource'], 'r8')
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['session']['id'], 'human-session')
        self.assertEqual(core.live['agents-r2'], core.live['agents-r8'])
        self.assertFalse(self.ext.effects)
        self.assertTrue(all(row['scope'] != 'agent:r8' for row in self.pauses))
        self.assertTrue(any('this pane now shows another agent; restore skipped' in row[0] for row in self.ext.notices))

    def test_public_bind_before_pass_follows_current_agent_without_launch(self):
        controller, core = self.public_binding_harness()
        self.human_rebind(controller)
        self.done()
        self.policy.reconcile()
        self.assertFalse(self.launches)
        self.assert_human_binding_preserved(core)

    def test_public_bind_after_claim_before_dispatch_prevents_launch(self):
        controller, core = self.public_binding_harness()
        original = self.attempts.put
        def put(key, value):
            original(key, value)
            if key == 'agents-r2' and value.get('reason') == 'Restore attempted; no automatic replay.':
                self.human_rebind(controller)
        self.attempts.put = put
        self.done()
        self.policy.reconcile()
        self.assertFalse(self.launches)
        self.assert_human_binding_preserved(core)

    def test_newer_public_bind_then_null_stays_suspended_before_and_during_restore(self):
        for when in ('before', 'inflight'):
            with self.subTest(when=when):
                self.setUp()
                controller, core = self.public_binding_harness()
                def suspend():
                    self.human_rebind(controller)
                    controller.bind({'view': 'agents-r2', 'resource': None})
                    self.assertTrue(core.value('view/agents-r2')['publication_paused'])
                if when == 'before':
                    suspend()
                else:
                    self.resumed = True
                    original = self.ext.invoke
                    def invoke(name, args):
                        if name == 'pi.restore':
                            suspend()
                        return original(name, args)
                    self.ext.invoke = invoke
                self.done()
                self.policy.reconcile()
                self.assertEqual(core.value('view/agents-r2')['resource'], 'r8')
                self.assertTrue(core.value('view/agents-r2')['publication_paused'])
                self.assertNotIn('agents-r2', core.live)
                self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['resource'], 'r8')
                self.assertFalse(any(row['scope'] == 'agent:r8' for row in self.pauses))

    def test_public_bind_during_pending_launch_does_not_replace_live_human_agent(self):
        controller, core = self.public_binding_harness()
        self.resumed = True
        original = self.ext.invoke
        def invoke(name, args):
            if name == 'pi.restore':
                self.human_rebind(controller)
                return original(name, args)
            return original(name, args)
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)  # already in flight; never replayed
        self.assertEqual(self.attempts.get('agents-r2')['state'], 'superseded')
        self.assert_human_binding_preserved(core)
        # Rescue declaration and visible placement now commit together, not a
        # separate tabs.show that can lose a CAS and leave a hidden runtime.
        rescues = [view for view in agent_restore_views(self.ext) if view.startswith('restored-')]
        self.assertEqual(len(rescues), 1)
        rescued = rescues[0]
        self.assertIn(rescued, views_in(self.ext.value('layout/main')))
        self.assertNotEqual(rescued, 'agents-r2')
        self.assertEqual(self.ext.value('view/' + rescued)['resource'], 'r3')
        self.assertEqual(self.ext.value(PREFIX + rescued)['resource'], 'r3')
        self.assertEqual(self.attempts.get(rescued)['state'], 'resumed')
        self.assertTrue(any(item.get('text') == 'restored here: the original pane now shows another agent'
                            for item in core.live[rescued]['items']))
        self.assertEqual([row['scope'] for row in self.pauses], ['agent:r3'])

    def test_atomic_final_record_and_view_cas_loses_to_public_bind(self):
        controller, core = self.public_binding_harness()
        self.resumed = True
        original = self.ext.apply
        def apply(ops, note, **kwargs):
            if note == 'agent-restore: commit observed runtime and view binding':
                self.human_rebind(controller)
            return original(ops, note, **kwargs)
        self.ext.apply = apply
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.attempts.get('agents-r2')['state'], 'superseded')
        self.assert_human_binding_preserved(core)

    def test_real_coordination_engine_accepts_window_qualified_pause_and_unpause(self):
        from coordination_engine import Coordinator, CoordinationError
        from coordination_store import MemoryStore
        # Keep this installed suite independent of repository-only engine tests.
        OWNER = {'principal': 'p:owner', 'actor': 'p:owner', 'author': 'client:boot:1', 'kind': 'human'}
        self.agent.update(state='finished', available=False, exit={'reason': 'stopped_by_restart'})
        self.ext.resources['r1'].update(state='finished', exit={'reason': 'stopped_by_restart'})
        self.ext.entries['doc/principals/owner'] = {'version': 1, 'value': 'p:owner'}
        self.ext.entries['doc/agents/grants/restore-r3'] = {'version': 1, 'value': {
            'who': 'extension:agent-restore', 'can': ['pause'], 'on': 'agent:r3'}}
        ledger = []
        engine = Coordinator(MemoryStore(), config=lambda: copy.deepcopy(self.ext.entries),
            resources=lambda: copy.deepcopy(self.ext.resources), core_epoch=self.ext.epoch,
            owner_incarnation='private-fixture', invoke=lambda *args: ledger.append(args))
        self.ext.actor = 'extension:agent-restore'
        self.resumed = True
        original = self.ext.invoke
        operations = []
        def invoke(name, args):
            if name == 'coord.inbox.window':
                return engine.window()
            if name == 'coord.status':
                return {'state': 'ready'}
            if name == 'coord.scope':
                if args['action'] == 'inspect':
                    return engine.scope_preview(args['scope'])
                operations.append(copy.deepcopy(args))
                context = dict(OWNER, principal=self.ext.actor, actor=self.ext.actor)
                try:
                    return engine.scope(args, context)
                except CoordinationError as error:
                    raise VqroError(str(error), error.kind) from error
            if name == 'pi.restore':
                row = {'id': 'r3', 'kind': 'agent', 'incarnation': 'i1', 'available': True,
                       'state': 'live', 'host': 'r4', 'data': {'agent': {
                           'v': 0, 'state': 'idle', 'lifecycle': 'live', 'epoch': 'e1',
                           'caps': {'rev': 1, 'agent.send': {'modes': {'start': {'busy': 'reject'}},
                               'origin': [{'as': 'attributed_user', 'role': 'user', 'frame': 'sender_header'}]}}}}}
                row['data']['agent']['session'] = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2')['session'])
                self.ext.resources['r3'] = row
            return original(name, args)
        self.ext.invoke = invoke
        self.done()
        self.policy.reconcile()
        self.assertEqual(self.attempts.get('agents-r2')['state'], 'resumed')
        self.assertEqual(self.ext.value('view/agents-r2')['resource'], 'r3')
        self.assertFalse(self.ext.value('view/agents-r2')['publication_paused'])
        self.assertEqual(self.ext.effects, [('resource.forget', {'resource': 'r1'})])
        control = engine.store.get('control')['value']
        self.assertNotIn('r3', {rid for rid in control['gates'] if engine.gate_open(rid, control=control)})
        op = engine.window()['epoch'] + ':queued-private-fixture'
        sent = engine.send({'op': op, 'submission': op, 'to': 'r3', 'mode': 'start',
                            'content': [{'type': 'text', 'text': 'private fake only'}]}, OWNER)
        self.assertIsNone(engine.dispatch_one())
        self.assertFalse(ledger)
        self.assertEqual(engine.get(sent['delivery'])['state'], 'held')
        self.ext.actor = 'p:owner'
        result = self.policy.unpause({'view': 'agents-r2'})
        self.assertEqual(result['state'], 'accepted')
        control = engine.store.get('control')['value']
        self.assertEqual({rid for rid in control['gates'] if engine.gate_open(rid, control=control)}, {'r3'})
        self.assertEqual([row['action'] for row in operations], ['pause', 'resume'])
        self.assertTrue(all(row['op'].startswith('w:') and ':agent-restore-' in row['op'] for row in operations))
        self.assertFalse(ledger)

    def test_restart_recovers_mapping_after_completed_attempt_before_map_write(self):
        self.agent.update(state='finished', available=False, exit={'reason':'stopped_by_restart'})
        self.ext.resources.pop('r1')  # original host ended in authoritative backend inventory
        self.resumed = True
        self.done()
        def crash(*args, **kwargs):
            raise SystemExit('crash after completed attempt before mapping')
        self.policy.remember_restore = crash
        with self.assertRaises(SystemExit):
            self.policy.reconcile()
        self.assertIsNone(self.attempts.get('membership'))
        self.assertEqual(self.attempts.get('agents-r2')['state'], 'resumed')
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.policy.reconcile()
        claim = self.policy.restored_claims()['r3']
        self.assertEqual((claim['source'], claim['session']), ('r2','s1'))
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.pauses), 1)

    def test_restart_recovers_rescue_mapping_outside_frozen_plan(self):
        controller, core = self.public_binding_harness()
        self.resumed = True
        original = self.ext.invoke
        def invoke(name, args):
            if name == 'pi.restore':
                self.human_rebind(controller)
            return original(name, args)
        self.ext.invoke = invoke
        self.done()
        self.policy.remember_restore = lambda *args, **kwargs: (_ for _ in ()).throw(SystemExit('rescue map gap'))
        with self.assertRaises(SystemExit):
            self.policy.reconcile()
        self.assertIsNone(self.attempts.get('membership'))
        rescued = next(view for view in agent_restore_views(self.ext) if view.startswith('restored-'))
        self.assertNotIn(rescued, self.attempts.get('pass')['views'])
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.policy.reconcile()
        self.assertEqual(self.policy.restored_claims()['r3']['view'], rescued)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.pauses), 1)
        self.assert_human_binding_preserved(core)

    def test_restart_recovers_rescue_mapping_with_empty_observation_plan(self):
        controller, core = self.public_binding_harness()
        self.resumed = True
        original = self.ext.invoke
        def invoke(name, args):
            if name == 'pi.restore':
                self.human_rebind(controller)
            return original(name, args)
        self.ext.invoke = invoke
        self.done()
        self.policy.remember_restore = lambda *args, **kwargs: (_ for _ in ()).throw(SystemExit('rescue map gap'))
        with self.assertRaises(SystemExit):
            self.policy.reconcile()
        rescued = next(view for view in agent_restore_views(self.ext) if view.startswith('restored-'))
        self.attempts.put('pass', {'epoch': self.ext.epoch, 'views': [], 'sources': {}})
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.policy.reconcile()
        self.assertEqual(self.policy.restored_claims()['r3']['view'], rescued)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.pauses), 1)
        self.assert_human_binding_preserved(core)

    def test_confirmed_pause_failure_republishes_own_card_on_restart(self):
        self.agent.update(state='finished', available=False, exit={'reason':'stopped_by_restart'})
        self.ext.resources.pop('r1')  # original host ended in authoritative backend inventory
        self.resumed = True; self.pause_granted = False; self.done()
        self.policy.reconcile()
        self.assertTrue(self.attempts.get('agents-r2')['confirmed_restore'])
        self.ext.published.clear()
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.policy.reconcile()
        self.assertTrue(any(view=='agents-r2' and content for view,content in self.ext.published))
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.pauses), 1)

    def confirmed_restored_agent(self):
        record = self.ext.value(PREFIX + 'agents-r2')
        record.update(resource='r3', pause_reason='restart')
        self.ext.resources['r3'] = dict(copy.deepcopy(self.agent), id='r3', available=True)
        self.ext.entries['view/agents-r2']['value'].update(resource='r3', agent_binding=True)
        self.attempts.put('agents-r2', {'epoch': self.ext.epoch, 'resource': 'r3', 'session':'s1', 'state': 'resumed'})

    def test_visible_unpause_resumes_only_confirmed_agent_with_owner_authority(self):
        self.confirmed_restored_agent()
        self.policy.menu('agents-r2', True)
        self.assertEqual(self.ext.value('menu/agent-restore.unpause.agents-r2')['command'], 'agent-restore.unpause')
        notices = self.policy.notice_items('agents-r2')
        self.assertEqual(notices[0]['text'], 'Restored after restart')
        self.assertEqual(notices[0]['hint'], 'Subagents unpause separately.')
        action = notices[0]['chips'][0]
        self.assertEqual(action['command'], 'agent-restore.unpause')
        expected_binding = self.ext.version('view/agents-r2')
        result = self.policy.unpause(action['args'])
        self.assertEqual(result['state'], 'accepted')
        self.assertEqual([row['scope'] for row in self.resumes], ['agent:r3'])
        self.assertTrue(all(args['scope'] == 'agent:r3' for name, args in self.invokes if name == 'coord.scope'))
        self.assertEqual(self.attempts.get('agents-r2')['state'], 'unpaused')
        self.assertIsNone(self.ext.value('menu/agent-restore.unpause.agents-r2'))
        self.assertIn(('agents.bind', {'view': 'agents-r2', 'resource': 'r3', 'expect': expected_binding, 'notice_items': []}), self.invokes)
        self.assertFalse(self.launches + self.pauses + self.ext.effects)

    def test_non_owner_unpause_does_not_invoke_coordination_or_launch(self):
        self.confirmed_restored_agent()
        self.ext.actor = 'p:another-agent'
        with self.assertRaisesRegex(VqroError, 'workspace owner'):
            self.policy.unpause({'view': 'agents-r2'})
        self.assertFalse(self.invokes + self.launches + self.resumes)

    def test_unpause_rejects_fresh_binding_even_if_local_cache_is_stale(self):
        from types import SimpleNamespace
        self.confirmed_restored_agent()
        row = copy.deepcopy(self.ext.entries['view/agents-r2'])
        row['version'] += 1
        row['value']['resource'] = 'r8'
        original = self.ext.call
        def call(name, args):
            if name == 'workspace.get' and args.get('key') == 'view/agents-r2':
                return copy.deepcopy(row)
            return original(name, args)
        self.ext.vqro = SimpleNamespace(call=call)
        with self.assertRaisesRegex(VqroError, 'binding changed'):
            self.policy.unpause({'view': 'agents-r2'})
        self.assertFalse(self.resumes + self.launches)

    def test_unpause_inflight_scope_preserves_a_new_public_binding(self):
        self.confirmed_restored_agent()
        human = dict(copy.deepcopy(self.agent), id='r8', state='live', available=True)
        human['data']['agent']['session'] = {'id': 'human-session', 'native': {'file': '/human/history'}}
        self.ext.resources['r8'] = human
        record_launch(self.ext, human, 'agents-r8', 'pi', {'configuration': 'selected', 'account': None})
        original = self.ext.invoke
        def invoke(name, args):
            result = original(name, args)
            if name == 'coord.scope' and args.get('action') == 'resume':
                entry = dict(self.ext.value('view/agents-r2'), resource='r8', agent_binding=True, publication_paused=False)
                self.ext.apply([{'op': 'set', 'key': 'view/agents-r2', 'value': entry}], 'concurrent public bind')
            return result
        self.ext.invoke = invoke
        result = self.policy.unpause({'view': 'agents-r2'})
        self.assertEqual(result['state'], 'accepted')
        self.assertEqual([row['scope'] for row in self.resumes], ['agent:r3'])
        self.assertEqual(self.ext.value('view/agents-r2')['resource'], 'r8')
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['resource'], 'r8')
        self.assertFalse(self.launches)
        self.assertTrue(any('previous agent' in notice[0] for notice in self.ext.notices))

    def test_accepted_unpause_preserves_new_public_bind_then_null(self):
        self.confirmed_restored_agent()
        controller, core = self.public_binding_harness()
        original = self.ext.invoke
        def invoke(name, args):
            result = original(name, args)
            if name == 'coord.scope' and args.get('action') == 'resume':
                self.human_rebind(controller)
                controller.bind({'view': 'agents-r2', 'resource': None})
            return result
        self.ext.invoke = invoke
        self.assertEqual(self.policy.unpause({'view': 'agents-r2'})['state'], 'accepted')
        self.assertEqual([row['scope'] for row in self.resumes], ['agent:r3'])
        self.assertEqual(core.value('view/agents-r2')['resource'], 'r8')
        self.assertTrue(core.value('view/agents-r2')['publication_paused'])
        self.assertNotIn('agents-r2', core.live)
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['resource'], 'r8')
        self.assertFalse(self.launches)

    def test_unpause_refused_or_uncertain_scope_is_not_retried(self):
        self.confirmed_restored_agent()
        original = self.ext.invoke
        def uncertain(name, args):
            if name == 'coord.scope' and args.get('action') == 'resume':
                self.resumes.append(args)
                raise VqroError('Unpause outcome unknown', 'timeout')
            return original(name, args)
        self.ext.invoke = uncertain
        with self.assertRaisesRegex(VqroError, 'outcome unknown'):
            self.policy.unpause({'view': 'agents-r2'})
        self.assertEqual(len(self.resumes), 1)
        self.assertEqual(self.attempts.get('agents-r2')['state'], 'resumed')
        self.assertFalse(self.launches + self.pauses)

    def test_unpause_unknown_binding_or_changed_view_refuses(self):
        self.confirmed_restored_agent()
        self.ext.value(PREFIX + 'agents-r2')['account_unknown'] = True
        with self.assertRaisesRegex(VqroError, 'account binding unknown'):
            self.policy.unpause({'view': 'agents-r2'})
        self.ext.value(PREFIX + 'agents-r2')['account_unknown'] = False
        self.ext.value('view/agents-r2')['resource'] = 'another-agent'
        with self.assertRaisesRegex(VqroError, 'binding changed'):
            self.policy.unpause({'view': 'agents-r2'})
        self.assertFalse(self.resumes + self.launches)

    def test_unpause_without_confirmed_runtime_refuses(self):
        with self.assertRaisesRegex(VqroError, 'No confirmed restored runtime'):
            self.policy.unpause({'view': 'agents-r2'})
        self.assertFalse(self.resumes + self.launches)
        self.assertFalse(hasattr(self.policy, 'fresh'), 'unimplemented fresh is not a command')


class RecordValidation(unittest.TestCase):
    def test_record_size_and_count_refuse_before_mutation(self):
        import agent_restore as policy
        from unittest.mock import patch
        ext = Fake()
        for record in ({'title': 'x' * policy.MAX_BYTES}, {'title': 'é' * policy.MAX_BYTES}):
            with self.subTest(record_bytes=len(record['title'].encode())):
                with self.assertRaises(VqroError) as error:
                    policy.put_record(ext, 'oversize', record)
                self.assertEqual(error.exception.kind, 'too_large')
                self.assertFalse(ext.writes)
        with patch.object(policy, 'MAX_RECORDS', 1):
            policy.put_record(ext, 'first', {'resource': 'r1'}, create=True)
            before = copy.deepcopy(ext.entries)
            with self.assertRaises(VqroError) as error:
                policy.put_record(ext, 'second', {'resource': 'r2'}, create=True)
            self.assertEqual(error.exception.kind, 'too_large')
            self.assertEqual(ext.entries, before)
            policy.put_record(ext, 'first', {'resource': 'r3'})  # updates still fit

    def test_record_copy_no_churn_and_stale_version_fails_closed(self):
        from agent_restore import put_record
        ext = Fake()
        record = {'session': {'id': 'saved'}}
        put_record(ext, 'pane', record, create=True)
        record['session']['id'] = 'changed outside'
        self.assertEqual(ext.value(PREFIX + 'pane')['session']['id'], 'saved')
        put_record(ext, 'pane', {'session': {'id': 'saved'}})
        self.assertEqual(len(ext.writes), 1)
        with self.assertRaises(VqroError) as error:
            put_record(ext, 'pane', record, expected=0)
        self.assertEqual(error.exception.kind, 'conflict')
        self.assertEqual(ext.value(PREFIX + 'pane')['session']['id'], 'saved')

    def test_elsewhere_evidence_requires_live_exact_session_and_explicit_terminal_declaration(self):
        from agent_restore import elsewhere_refusal, refusal_matches
        record = {'resource': 'source', 'runtime': 'pi', 'session': {'id': 'saved'}}
        agent = {'id': 'other', 'kind': 'agent', 'state': 'live', 'available': True,
                 'data': {'agent': {'lifecycle': 'live', 'session': {'id': 'saved'}}}}
        refusal = elsewhere_refusal(record, [agent, agent])
        self.assertEqual(refusal['resources'], ['other'])
        self.assertTrue(refusal_matches(refusal, record))
        for invalid in (dict(agent, id='source'), dict(agent, available=False),
                        dict(agent, state='finished'), dict(agent, data={'agent': {'session': []}}),
                        dict(agent, data={'agent': {'session': {'id': 'different'}}}),
                        dict(agent, data={'agent': {'lifecycle': 'unknown', 'session': {'id': 'saved'}}})):
            with self.subTest(resource=invalid):
                self.assertIsNone(elsewhere_refusal(record, [invalid]))
        terminal = dict(agent, kind='terminal', name='saved', argv=['saved'])
        self.assertIsNone(elsewhere_refusal(record, [terminal]))
        entries = {'doc/agents/terminals/other': {'value': {'session': {'id': 'saved'}}}}
        self.assertEqual(elsewhere_refusal(record, [terminal], entries), refusal)

    def test_elsewhere_metadata_bounds_do_not_truncate_targets(self):
        from agent_restore import elsewhere_refusal
        record = {'resource': 'source', 'runtime': 'pi', 'session': {'id': 'saved'}}
        row = {'id': 'other', 'kind': 'agent', 'state': 'live', 'available': True,
               'data': {'agent': {'session': {'id': 'saved'}}}}
        rows = [dict(row, id=f'r{i:02}') for i in range(32)]
        self.assertEqual(len(elsewhere_refusal(record, rows)['resources']), 32)
        self.assertIsNone(elsewhere_refusal(record, rows + [row]))
        for invalid in ('', 'x' * 129, 'é' * 65, 'line\nbreak'):
            with self.subTest(identifier=invalid):
                self.assertIsNone(elsewhere_refusal(record, [dict(row, id=invalid)]))
                self.assertIsNone(elsewhere_refusal(dict(record, runtime=invalid), [row]))
        self.assertIsNone(elsewhere_refusal(record, {}))

    def test_forged_refusal_envelopes_do_not_authorize_actions(self):
        from agent_restore import refusal_matches
        record = {'resource': 'source', 'runtime': 'pi', 'session': {'id': 'saved'}}
        refusal = {'v': 1, 'kind': 'running_elsewhere', 'phase': 'pre_dispatch',
                   'source': 'source', 'runtime': 'pi', 'session': 'saved', 'resources': ['a', 'b']}
        self.assertTrue(refusal_matches(refusal, record))
        for changes in ({'v': True}, {'phase': 'post_dispatch'}, {'source': 'other'},
                        {'runtime': 'codex'}, {'session': 'different'}, {'extra': 'untrusted'},
                        {'resources': []}, {'resources': ['b', 'a']}, {'resources': ['a', 'a']},
                        {'resources': ['source']}, {'resources': ['é' * 65]}, {'resources': ['x\ny']}):
            with self.subTest(changes=changes):
                self.assertFalse(refusal_matches(dict(refusal, **changes), record))
        self.assertFalse(refusal_matches(None, record))


if __name__ == '__main__':
    unittest.main()
