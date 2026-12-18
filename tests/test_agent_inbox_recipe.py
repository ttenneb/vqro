"""Execute checked recipe command lines against public handlers, never a real core/runtime."""
import copy
import json
from pathlib import Path
import re
import shlex
import unittest

import test_coordination_service as fixture

DOCS = Path(__file__).resolve().parents[1] / 'docs' / 'recipes'


def examples(name):
    lines = []
    text = (DOCS / name).read_text()
    for block in re.findall(r'```sh\n(.*?)```', text, re.S):
        for line in block.splitlines():
            if line.startswith('vqro '):
                argv = shlex.split(line)
                if len(argv) != 4 or argv[1] not in ('call', 'run'):
                    raise AssertionError('unsupported recipe line: ' + line)
                lines.append((argv[1], argv[2], json.loads(argv[3])))
    return lines


class IdentityInboxRecipeTests(unittest.TestCase):
    def test_identity_and_read_only_examples_use_exact_public_commands(self):
        ext = fixture.FakeExtension()
        ext.resources['r2'] = dict(copy.deepcopy(ext.resources['r1']), id='r2', principal='p:worker')
        service = fixture.CoordinationService(ext)
        calls = examples('agent-identity-inbox.md')
        self.assertEqual(calls[0], ('run', 'agents.context', {}))  # Executed by test_agent_context.py.
        self.assertEqual(calls[1:4], [('call', 'hello', {}), ('call', 'resource.list', {'kind': 'agent'}),
                                    ('call', 'workspace.snapshot', {})])
        for kind, name, args in calls[4:]:
            self.assertEqual(kind, 'run')
            self.assertIn(name, ext.handlers)
            self.assertIn(name, ('coordination.inbox.list', 'coordination.inbox.get', 'coordination.inbox.op'))
            # Reading an empty/unknown inbox is also a valid observation, never a reason to resend.
            result = service.handle('command.invoke', {'name': name, 'args': args,
                'principal': 'p:worker', 'actor': 'p:worker', 'author': 'client:boot:2', 'initiator': 'p:worker'})
            self.assertIsInstance(result, dict)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in ext.vqro.calls))


class ReturnReportRecipeTests(unittest.TestCase):
    def setUp(self):
        self.ext = fixture.FakeExtension()
        self.ext.resources['r1']['principal'] = 'p:lead'
        self.ext.resources['r2'] = dict(copy.deepcopy(self.ext.resources['r1']), id='r2', principal='p:worker', incarnation='i2')
        self.ext.resources['r2']['data']['agent']['session']['id'] = 's2'
        for who, target in (('p:worker', 'r1'), ('p:lead', 'r2')):
            self.ext.entries['doc/agents/grants/' + target] = {'version': 1, 'value': {
                'who': who, 'can': ['send:start'], 'on': 'agent:' + target}}
        self.service = fixture.CoordinationService(self.ext)

    def invoke(self, name, args, principal='p:worker'):
        return self.service.handle('command.invoke', {'name': name, 'args': args,
            'principal': principal, 'actor': principal, 'author': 'client:boot:' + principal,
            'initiator': principal})

    def test_checked_report_edit_inspection_and_ack_round_trip(self):
        calls = examples('assigned-work-report.md')
        self.assertTrue(calls)
        epoch = self.invoke('coordination.inbox.window', {})['epoch']
        deliveries = {}
        for _, name, template in calls:
            if name == 'coordination.inbox.edit':
                revision = self.invoke('coordination.inbox.get', {'delivery': deliveries['d:report']})['revision']
            else:
                revision = 0
            encoded = json.dumps(template).replace('WINDOW:', epoch + ':')
            for placeholder, delivery in deliveries.items():
                encoded = encoded.replace(placeholder, delivery)
            args = json.loads(encoded)
            if args.get('expect') == 'REPORT_REV':
                args['expect'] = revision
            principal = 'p:lead' if str(args.get('op', '')).endswith(':ack') else 'p:worker'
            result = self.invoke(name, args, principal)
            if name == 'coordination.inbox.send':
                if principal == 'p:worker':
                    deliveries['d:report'] = result['delivery']
                else:
                    deliveries['d:ack'] = result['delivery']
        self.assertEqual(set(deliveries), {'d:report', 'd:ack'})
        report = self.invoke('coordination.inbox.get', {'delivery': deliveries['d:report']})
        ack = self.invoke('coordination.inbox.get', {'delivery': deliveries['d:ack']})
        self.assertEqual((report['from']['principal'], report['from']['kind'], report['to']['agent']), ('p:worker', 'agent', 'r1'))
        self.assertEqual((ack['from']['principal'], ack['to']['agent'], ack['reply_to']), ('p:lead', 'r2', report['delivery']))
        self.assertIn('ACK report-nonce', ack['content'][0]['text'])
        # Paused gates: records/ACK text are NOT native arrival. Release only this fixture, once.
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.ext.vqro.calls))
        preview = self.invoke('coordination.scope', {'action': 'inspect', 'scope': 'workspace'}, 'p:owner')
        self.invoke('coordination.scope', {'op': epoch + ':fixture-resume', 'action': 'resume',
            'scope': 'workspace', 'expect': preview['expect']}, 'p:owner')
        for agent in ('r1', 'r2'):
            self.service.engine.dispatch_one(agent)
        effects = [params for method, params in self.ext.vqro.calls if method == 'resource.invoke']
        self.assertEqual([effect['resource'] for effect in effects], ['r1', 'r2'])
        for delivery in deliveries.values():
            record = self.invoke('coordination.inbox.get', {'delivery': delivery})
            self.assertEqual(record['result']['native']['stage'], 'admitted')
        # No completion state is inferred from native admission or an ACK message.
        self.assertNotIn('completed', report)

    def test_pending_exists_is_inspected_and_edited_not_sent_again_in_another_mode(self):
        template = next(args for _, name, args in examples('assigned-work-report.md')
                        if name == 'coordination.inbox.send')
        epoch = self.invoke('coordination.inbox.window', {})['epoch']
        args = json.loads(json.dumps(template).replace('WINDOW:', epoch + ':'))
        sent = self.invoke('coordination.inbox.send', args)
        with self.assertRaises(fixture.PolicyError) as caught:
            self.invoke('coordination.inbox.send', dict(args, op=epoch + ':other', submission=epoch + ':other'))
        self.assertEqual(caught.exception.kind, 'pending_exists')
        self.assertEqual(len(self.service.engine.records()), 1)
        self.assertEqual(self.invoke('coordination.inbox.op', {'op': args['op']})['delivery'], sent['delivery'])


if __name__ == '__main__':
    unittest.main()
