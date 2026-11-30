import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'extensions'))
from agent_restore import PREFIX, Restore, agent_restore_views, record_launch
from vqro_ext import VqroError


class Fake:
    def __init__(self):
        self.entries = {'view/agents-r2': {'version': 1, 'value': {'kind': 'panel'}}}
        self.resources = {}
        self.live = {}
        self.epoch = 'core-a'
        self.writes = []
        self.effects = []
        self.published = []
        self.vqro = self

    def caller(self):
        return {'principal': 'p:parent'}

    def value(self, key):
        return self.entries.get(key, {}).get('value')

    def version(self, key):
        return self.entries.get(key, {}).get('version', 0)

    def apply(self, ops, note):
        self.writes.extend(copy.deepcopy(ops))
        changes = []
        for op in ops:
            version = self.version(op['key']) + 1
            self.entries[op['key']] = {'version': version, 'value': copy.deepcopy(op['value'])}
            changes.append({'key': op['key'], 'version': version})
        return {'changes': changes}

    def call(self, name, args):
        self.effects.append((name, args))
        if name != 'resource.forget':
            raise AssertionError(name)
        return {'outcome': 'observed'}

    def publish(self, view, content):
        self.published.append((view, content))

    def notify(self, *_):
        pass


class MemoryAttempts:
    def __init__(self):
        self.rows = {}

    def get(self, key):
        return copy.deepcopy(self.rows.get(key))

    def put(self, key, value):
        self.rows[key] = copy.deepcopy(value)


class Tests(unittest.TestCase):
    def setUp(self):
        self.ext = Fake()
        self.agent = {'id': 'r2', 'host': 'r1', 'kind': 'agent', 'state': 'live',
                      'name': 'Pi', 'cwd': '/work', 'data': {'agent': {
                          'session': {'id': 's1', 'native': {'file': '/native/history'},
                                      'model': {'id': 'm', 'effort': 'high'}}}}}
        self.ext.resources = {'r2': self.agent, 'r1': {'id': 'r1', 'kind': 'terminal',
                                                     'state': 'live', 'provider': 'fake'}}
        record_launch(self.ext, self.agent, 'agents-r2', 'Pi')
        self.attempts = MemoryAttempts()
        self.ext.invoke = self.invoke
        self.policy = Restore(self.ext, self.attempts, asynchronous=False)
        self.launches = []
        self.resumed = False
        self.pause_granted = True
        self.pauses = []

    def invoke(self, name, args):
        if name == 'coord.status':
            return {'state': 'ready'}
        if name == 'coord.scope':
            if args.get('action') == 'pause':
                self.pauses.append(args)
                if not self.pause_granted:
                    raise VqroError('Pause grant missing', 'not_authorized')
                return {'state': 'accepted'}
            return {'expect': {'control_epoch': self.ext.epoch + ':owner'}}
        if name == 'pi.restore':
            self.launches.append(args)
            if self.resumed:
                return {'outcome': 'resumed', 'resource': 'r3', 'host': 'r4'}
            raise VqroError('not available', 'not_found')
        if name == 'agents.bind':
            return {'bound': True}
        raise AssertionError(name)

    def done(self, **updates):
        self.ext.live['restore.pass'] = {'data': dict(epoch=self.ext.epoch, done=True, **updates)}

    def test_record_once_and_no_churn(self):
        record_launch(self.ext, self.agent, 'agents-r2', 'Pi')
        for i in range(20):
            self.agent['status'] = {'counter': i}
            self.agent['data']['agent']['session']['model']['effort'] = str(i)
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
            self.ext.resources.pop('r2', None)
            self.ext.epoch += '-next'
            self.done()
            self.policy.reconcile()
        self.assertFalse(self.launches)

    def test_waits_for_current_shell_pass(self):
        self.ext.resources.pop('r2')
        self.policy.reconcile()
        self.ext.live['restore.pass'] = {'data': {'epoch': 'old', 'done': True}}
        self.policy.reconcile()
        self.assertFalse(self.ext.published)
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.ext.published), 2)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.ext.effects, [])  # never removes the live host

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
        self.assertEqual([i['text'] for i in self.ext.published[0][1]['items'][-3:]],
                         ['Unpause', 'Start fresh', 'Close'])

    def test_one_pass_per_epoch_and_disabled(self):
        self.ext.resources.pop('r2')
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

    def test_pause_grant_refusal_keeps_default_denied_and_never_relaunches(self):
        self.ext.resources.pop('r2')
        self.resumed = True
        self.pause_granted = False
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(len(self.pauses), 1)
        self.assertEqual(self.ext.value(PREFIX + 'agents-r2')['pause_reason'], 'restart')
        self.assertTrue(any('pause could not be recorded' in item.get('text', '')
                            for _, content in self.ext.published for item in (content or {}).get('items', [])))
        Restore(self.ext, self.attempts, asynchronous=False).reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertFalse(self.ext.effects)

    def test_extension_restart_never_replays_claim(self):
        self.ext.resources.pop('r2')
        self.done()
        self.policy.reconcile()
        Restore(self.ext, self.attempts, asynchronous=False).reconcile()
        self.assertEqual(len(self.launches), 1)

    def test_duplicate_sessions_only_launch_once(self):
        rec = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2'))
        self.ext.entries[PREFIX + 'duplicate'] = {'version': 1, 'value': rec}
        self.ext.entries['view/duplicate'] = {'version': 1, 'value': {'kind': 'panel'}}
        self.ext.resources.pop('r2')
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 1)
        self.assertTrue(any('reserved' in item.get('text', '') for _, content in self.ext.published
                            for item in (content or {}).get('items', [])))

    def test_two_hundred_agents_visible_first_serial(self):
        rec = copy.deepcopy(self.ext.value(PREFIX + 'agents-r2'))
        self.ext.entries.pop(PREFIX + 'agents-r2')
        self.ext.resources.pop('r2')
        for i in range(200):
            view = 'pane-' + str(i)
            value = dict(rec, session={'id': 's' + str(i), 'native': {'file': '/history/' + str(i)}})
            self.ext.entries[PREFIX + view] = {'version': 1, 'value': value}
            self.ext.entries['view/' + view] = {'version': 1, 'value': {'kind': 'panel'}}
        self.ext.entries['workspace/active'] = {'version': 1, 'value': {'layout': 'main'}}
        self.ext.entries['layout/main'] = {'version': 1, 'value': {'view': 'pane-199'}}
        self.done()
        self.policy.reconcile()
        self.assertEqual(len(self.launches), 200)
        self.assertEqual(self.launches[0]['view'], 'pane-199')
        self.assertEqual(len(self.attempts.rows), 201)

    def test_no_runtime_actions(self):
        for handler in (self.policy.unpause, self.policy.fresh):
            with self.assertRaisesRegex(VqroError, 'not available yet'):
                handler({'view': 'agents-r2'})
        self.assertFalse(self.ext.effects)


if __name__ == '__main__':
    unittest.main()
