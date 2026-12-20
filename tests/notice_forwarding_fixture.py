"""Actual Python launch -> protected coordinator -> notifier -> dispatch, with real Rust forwarding metadata.

All native/storage effects are in-memory fixtures. No endpoint, subprocess,
installed session, credential or model is contacted by this script.
"""
import copy
import json
from pathlib import Path
import sys
import threading
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tests'), str(ROOT / 'extensions')]
from agent_fixture import FakeCore
from agent_launch import launch
from agent_notices import AgentNotices
from test_agent_notices_auto import AutoExt
from test_coordination_launch_notices import endpoint
from test_coordination_service import FakeExtension, CoordinationService

payload = json.loads(sys.argv[1])
policy_ext = FakeExtension()
call = policy_ext.vqro.call
clients = [{'actual_author': 'client:boot:pi', 'actor': 'extension:pi', 'author': 'ext:pi'},
           {'actual_author': 'client:boot:notices', 'actor': 'extension:agent-notices', 'author': 'ext:agent-notices'}]
policy_ext.vqro.call = lambda method, args=None: {'clients': clients} if method == 'client.list' else call(method, args)
policy = CoordinationService(policy_ext)


def invoke_policy(name, args, envelope, author):
    params = dict(copy.deepcopy(envelope), name=name, args=copy.deepcopy(args), author=author, caller=author)
    return policy.handle('command.invoke', params)


class Launcher(FakeCore):
    def __init__(self):
        super().__init__('pi')
        self.entries['doc/principals/owner']['value'] = 'p:owner'
        self.caller_record = payload['root']
        self.resources['r3'] = endpoint('r3', 'p:lead', 'r11')
        self.resources['r11'] = {'id': 'r11', 'kind': 'terminal', 'provider': 'backend', 'instance': 'backend-boot',
            'provider_generation': 1, 'incarnation': 'host-r11', 'principal': 'p:lead', 'available': True, 'state': 'live', 'bridge': True}
        self.providers['pi-r3'] = {'generation': 1, 'connected': True}
    def add_agent(self):
        self.resources['r2'] = endpoint('r2', 'p:child', 'r1')
        self.providers['pi-r2'] = {'generation': 1, 'connected': True}
        self.resources['r1'] = {'id': 'r1', 'kind': 'terminal', 'provider': 'backend', 'instance': 'backend-boot',
            'provider_generation': 1, 'incarnation': 'host-r1', 'principal': 'p:child', 'available': True, 'state': 'live', 'bridge': True}
    def call(self, method, args):
        result = super().call(method, args)
        if method == 'resource.spawn':
            result['resource'] = copy.deepcopy(self.resources[result['resource']['id']])
            result['effect'] = 'e:real-local-result'
        return result
    def invoke(self, name, args=None):
        if name.startswith('coordination.'):
            return invoke_policy(name, args or {}, payload['forwarded'], 'client:boot:pi')
        if name == 'agent-notices.setup':
            return notifier.auto.setup(args)
        return super().invoke(name, args)


launcher = Launcher()
policy_ext.entries, policy_ext.resources, policy_ext.providers = launcher.entries, launcher.resources, launcher.providers


class Notifier(AutoExt):
    def __init__(self):
        super().__init__()
        self.resources, self.entries, self.providers = launcher.resources, launcher.entries, launcher.providers
        self.context = payload['forwarded']
        self._command_context = threading.local()
        self._command_context.invocation = 'private-fixture-callback'
    def invoke(self, name, args):
        assert self._command_context.invocation is None, 'notifier must use its own verified identity'
        return invoke_policy(name, args, payload['notifier'], 'client:boot:notices')


notifier_ext = Notifier()
notifier = AgentNotices(notifier_ext)
# This fixture isolates notice forwarding, not automatic Helpers placement.
result = launch(launcher, {'bridge': True, 'argv': ['never-executed']}, brand='Pi', initialize_route=lambda _: None,
                placement_args={'placement': {'where': 'popup'}})
assert (result.get('notices') or {}).get('state') == 'armed', result
assert notifier_ext._command_context.invocation == 'private-fixture-callback'
receipts = policy.engine.launch_notices.listing({'children': ['r2']})['receipts']
assert len(receipts) == 1
record = receipts[0]
assert record['initiator'] == payload['root']['initiator']
assert record['launcher']['kind'] == ('owner' if payload['owner'] else 'agent')
assert record['effect'] == 'e:real-local-result'
assert not any(k.startswith('doc/agents/grants/') for k in launcher.entries)
native = launcher.resources['r2']['data']['agent']
native['settled'] = {'seq': 1, 'run': 'run1', 'session': native['session']['id'],
                      'reason': 'end_turn', 'state': 'idle', 'native': 'agent_settled'}
notifier.on_event('resource', copy.deepcopy(launcher.resources['r2']))
notifier.pump()
if payload['owner']:
    notifications = [args for method, args in policy_ext.vqro.calls if method == 'ui.notify']
    assert len(notifications) == 1
    assert 'every open window' in notifications[0]['text']
    assert not policy.engine.records()
else:
    pending = policy.engine.records()
    assert len(pending) == 1 and pending[0]['to']['agent'] == 'r3'
    assert 'r2 settled' in pending[0]['content'][0]['text']
    preview = policy.engine.scope_preview('workspace')
    epoch = policy.engine.window()['epoch']
    invoke_policy('coordination.scope', {'op': epoch + ':fixture-open', 'action': 'resume',
        'scope': 'workspace', 'expect': preview['expect']},
        {'actor': 'p:owner', 'principal': 'p:owner', 'initiator': 'p:owner'}, 'client:boot:owner')
    policy.engine.dispatch_one('r3')
    effects = [args for method, args in policy_ext.vqro.calls if method == 'resource.invoke']
    assert len(effects) == 1 and effects[0]['resource'] == 'r3'
    print('NATIVE_ARGS:' + json.dumps(effects[0]['args']))
print('PASS: forwarded launch -> protected receipt -> typed observation -> one native/workspace offer')
