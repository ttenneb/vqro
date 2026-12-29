"""One native endpoint predicate gates narrowed scopes and membership re-key."""
import copy
import unittest
from test_coordination_engine import open_gates

import test_coordination_engine as fixtures
from test_coordination_policy import entry
import test_coordination_membership_rekey as rekey
CALLER = rekey.CALLER
from coordination_policy import Policy, MEMBERS, GRANTS, TERMINALS
from coordination_engine import CoordinationError
from test_coordination_policy import grant

PULL = {'points': {'idle': {'precision': 'exact'}}, 'insert': 'context', 'evidence': 'none'}


class LiveEndpoint(unittest.TestCase):
    def fixture(self, state='live', available=True, declaration=True):
        resources = {'r1': {'id': 'r1', 'kind': 'terminal', 'state': state, 'available': available}}
        config = {TERMINALS + 'r1': entry({'pull': copy.deepcopy(PULL)})} if declaration else {}
        return config, resources

    def test_single_predicate_accepts_only_live_available_declared_endpoints(self):
        for changes, expected in (({}, True), ({'state': 'finished'}, False), ({'available': False}, False),
                                  ({'declaration': False}, False)):
            config, resources = self.fixture(**changes)
            with self.subTest(changes=changes):
                self.assertEqual(Policy(config, resources, now_ms=0).live_endpoint('r1'), expected)
        config, resources = self.fixture(declaration=False)
        resources['r1']['kind'] = 'agent'
        self.assertTrue(Policy(config, resources, now_ms=0).live_endpoint('r1'))
        for pull in (None, {}, {'points': []}, dict(PULL, points={'idle': {'precision': 'guessed'}}),
                     dict(PULL, insert='forged'), dict(PULL, evidence='assumed')):
            with self.subTest(pull=pull):
                config, resources = self.fixture()
                config[TERMINALS + 'r1']['value']['pull'] = pull
                self.assertFalse(Policy(config, resources, now_ms=0).live_endpoint('r1'))

    def test_scope_available_only_accepts_declared_terminal_but_not_ordinary_or_stale(self):
        for changes, expected in (({}, ['r1']), ({'state': 'finished'}, []), ({'available': False}, []),
                                  ({'declaration': False}, [])):
            with self.subTest(changes=changes):
                f = fixtures.EngineTests(); f.setUp()
                config, resources = self.fixture(**changes)
                f.resources.update(resources)
                f.config.update(config)
                f.config[MEMBERS + 'r1'] = entry({'project': 'p', 'reports_to': None})
                result = f.engine.scope({'op': f.op(), 'action': 'resume', 'scope': 'agent:r1',
                                        'available_only': True,
                                        'expect': f.engine.scope_preview('agent:r1')['expect']}, fixtures.OWNER)
                self.assertEqual(result['targets'], expected)
                self.assertEqual(open_gates(f.engine), set(expected))

    def test_rekey_destination_and_prior_reference_share_the_same_predicate(self):
        for position in ('destination', 'reference'):
            for changes, accepted in (({}, True), ({'state': 'finished'}, False), ({'available': False}, False),
                                      ({'declaration': False}, False)):
                with self.subTest(position=position, changes=changes):
                    fixture = rekey.RekeyEffects(); fixture.setUp()
                    f = fixture.f
                    if position == 'reference':
                        self.assertEqual(f.engine.config_action('membership', fixture.args(), CALLER)['state'], 'accepted')
                        f.resources['r12'] = dict(fixtures.resource('r12'), state='live')
                        f.config[MEMBERS + 'r2'] = entry({'project': 'p', 'reports_to': None})
                        f.config[GRANTS + 'source2'] = entry(grant(CALLER['principal'], ['membership.rekey'], 'agent:r2'))
                    config, resources = self.fixture(**changes)
                    f.resources['r11'] = dict(resources['r1'], id='r11')
                    if config:
                        f.config[TERMINALS + 'r11'] = config[TERMINALS + 'r1']
                    args = fixture.args()
                    if position == 'reference':
                        args.update(moves=[{'from': 'r2', 'to': 'r12'}], references=['r11'])
                    if accepted:
                        result = f.engine.config_action('membership', args, CALLER)
                        self.assertEqual(result['state'], 'accepted', result)
                    else:
                        with self.assertRaises(CoordinationError) as error:
                            f.engine.config_action('membership', args, CALLER)
                        self.assertEqual(error.exception.kind, 'unavailable')


if __name__ == '__main__':
    unittest.main()
