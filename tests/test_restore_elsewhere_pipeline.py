"""Real restore presenter methods over fake native replies; admission remains the existing path."""
import copy
import hashlib
import json
import unittest
from test_restore_elsewhere_actions import ElsewhereActions
from test_restore_elsewhere import live
from agent_restore import PREFIX, restore_key, elsewhere_refusal
from vqro_ext import VqroError


class Pipeline(ElsewhereActions):
    def setUp(self):
        super().setUp()
        self.record['session']['native'] = {'file': '/native/saved'}
        self.record.update(host='ended-original-host', provider='fake')
        self.ext.entries[PREFIX+self.view]['value'] = copy.deepcopy(self.record)
        self.native, self.admitted = [], []
        self.policy.pause_resource = lambda rid: {'receipt': 'restart-pause'}
        self.policy.remember_restore = lambda *args: None
        self.policy.rekey_memberships = lambda: None
        self.policy.coordination_ready = lambda: True
        self.original_unpause = self.policy.unpause_restored
        self.policy.unpause_restored = lambda args: self.admitted.append(args) or {'state': 'unpaused'}
        self.native_outcome = 'resumed'
        self.native_sid = 'native'
        call = self.ext.call
        def command_list(name, args=None):
            if name == 'command.list': return {'commands': [{'name': 'tier1.restore'}]}
            if name == 'workspace.snapshot':
                value = call(name, args)
                value['providers'] = copy.deepcopy(self.ext.providers)  # positive completed old-host inventory
                return value
            return call(name, args)
        self.ext.call = command_list
        self.ext.invoke = self.invoke

    def invoke(self, name, args):
        self.calls.append((name, copy.deepcopy(args)))
        if name == 'agents.bind':
            key = 'view/' + args['view']
            value = copy.deepcopy(self.ext.value(key))
            value.update(resource=args.get('resource'), publication_paused=args.get('resource') is None)
            self.ext.apply([{'op': 'set', 'key': key, 'expect': args['expect'], 'value': value}], 'fake bind')
            return {'bound': args.get('resource') is not None, 'version': self.ext.version(key)}
        if name in ('pi.restore', 'tier1.restore'):
            self.native.append(name)
            if self.native_outcome == 'unknown':
                return {'outcome': 'could_not_resume', 'reason': 'native outcome unknown'}
            kind = 'terminal' if name == 'tier1.restore' else 'agent'
            self.ext.resources['new'] = live('new', self.native_sid, kind)
            return {'outcome': 'resumed', 'resource': 'new', 'host': 'new-host', 'principal': 'p:new'}
        raise AssertionError(name)

    def test_rich_actual_presenter_retries_once_and_calls_existing_unpause(self):
        self.block(); self.other['state'] = 'finished'; self.other['data']['agent']['lifecycle'] = 'ended'
        result = self.policy.unpause({'view': self.view})
        self.assertEqual(result['state'], 'unpaused')
        self.assertEqual(self.native, ['pi.restore'])
        self.assertEqual(len(self.admitted), 1)
        self.assertEqual(self.attempts.get(self.view)['state'], 'resumed')
        self.assertEqual(self.ext.value(PREFIX+self.view)['resource'], 'new')
        self.assertFalse(self.ext.value('view/here')['publication_paused'])

    def test_actual_unknown_reply_keeps_consumed_claim_across_click_and_epoch(self):
        self.block(); self.other['state'] = 'finished'; self.other['data']['agent']['lifecycle'] = 'ended'; self.native_outcome = 'unknown'
        self.policy.unpause({'view': self.view})
        self.assertEqual(self.native, ['pi.restore'])
        self.assertFalse(self.admitted)
        self.ext.epoch = 'next-core'
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.policy.restore_view(self.view, self.record, 1, self.ext.entries['view/here'], {'epoch': self.ext.epoch}, set())
        self.assertEqual(self.native, ['pi.restore'])

    def test_existing_admission_rejects_wrong_native_readback_even_after_resumed_reply(self):
        self.block(); self.other['state'] = 'finished'; self.other['data']['agent']['lifecycle'] = 'ended'; self.native_sid = 'wrong'
        self.policy.unpause_restored = self.original_unpause
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertEqual(self.native, ['pi.restore'])
        self.assertFalse(any(name.startswith('coord.') for name, _ in self.calls))

    def prepare_terminal(self):
        self.record.update(runtime='tier1-pi', provider='remote', argv=['pi'], cwd='/work',
                           session={'id': 'native', 'file': '/native/session'})
        self.ext.entries[PREFIX+self.view]['value'] = copy.deepcopy(self.record)
        original = {'kind': 'terminal', 'resource': 'old', 'custom': 'preserved'}
        self.ext.entries['view/here']['value'] = original
        self.other['kind'] = 'terminal'
        self.ext.entries['doc/agents/terminals/other'] = {'version': 1, 'value': {'session': {'id': 'native'}}}
        key = 'session-' + hashlib.sha256(json.dumps(restore_key(self.record)).encode()).hexdigest()
        self.attempts.put(key, {'epoch': self.ext.epoch, 'view': self.view, 'source': 'old', 'state': 'claimed'})
        self.policy.record_elsewhere(self.view, self.record, 1, self.claim,
            elsewhere_refusal(self.record, [self.other], self.ext.entries), session_claim=key)
        self.other.update(state='finished', exit={'exit_code': 0})
        self.policy.terminal_inventory = lambda: {'providers': {'remote': {'connected': True, 'synced': True}}, 'resources': {}}
        return original

    def test_tier1_actual_presenter_restores_terminal_then_unpauses_without_fresh_shell(self):
        original = self.prepare_terminal()
        self.policy.unpause({'view': self.view})
        self.assertEqual(self.native, ['tier1.restore'])
        self.assertEqual(len(self.admitted), 1)
        self.assertEqual(self.ext.value('view/here'), dict(original, resource='new'))
        self.assertFalse(any(name == 'resource.spawn' for name, _ in self.ext.effects))

    def test_post_dispatch_wire_error_cannot_relabel_consumed_retry_as_no_effect(self):
        self.prepare_terminal()
        refusal = copy.deepcopy(self.attempts.get(self.view)['refusal'])
        invoke = self.ext.invoke
        def hostile(name, args):
            if name == 'tier1.restore':
                self.native.append(name)
                raise VqroError('backend chose reserved-looking kind after dispatch', 'restore_running_elsewhere',
                                data={'refusal': refusal})
            return invoke(name, args)
        self.ext.invoke = hostile
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertEqual(self.attempts.get(self.view)['state'], 'retry_dispatched')
        with self.assertRaises(VqroError): self.policy.unpause({'view': self.view})
        self.assertEqual(self.native, ['tier1.restore'])
        self.assertFalse(self.admitted)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(Pipeline(name) for name in Pipeline.__dict__ if name.startswith('test_'))


if __name__ == '__main__': unittest.main()
