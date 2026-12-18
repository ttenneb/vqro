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
        self.assertEqual(calls[:3], [('call', 'hello', {}), ('call', 'resource.list', {'kind': 'agent'}),
                                    ('call', 'workspace.snapshot', {})])
        for kind, name, args in calls[3:]:
            self.assertEqual(kind, 'run')
            self.assertIn(name, ext.handlers)
            self.assertIn(name, ('coordination.inbox.list', 'coordination.inbox.get', 'coordination.inbox.op'))
            # Reading an empty/unknown inbox is also a valid observation, never a reason to resend.
            result = service.handle('command.invoke', {'name': name, 'args': args,
                'principal': 'p:worker', 'actor': 'p:worker', 'author': 'client:boot:2', 'initiator': 'p:worker'})
            self.assertIsInstance(result, dict)
        self.assertFalse(any(method == 'resource.invoke' for method, _ in ext.vqro.calls))


if __name__ == '__main__':
    unittest.main()
