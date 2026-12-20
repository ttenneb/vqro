"""Codex launch uses the same one-time, rights-checked caller seed as Pi."""
import copy
import unittest
from unittest.mock import patch
from test_codex_launcher import Core
from codex import Codex
from coordination_policy import Policy
from coordination_requests import inspect_route


class CodexLaunchMembershipTests(unittest.TestCase):
    def test_launch_seeds_exact_caller_once_only_with_both_membership_rights(self):
        for rights in (('r2',), ('r9',), ('r2', 'r9')):
            with self.subTest(membership=rights):
                core = Core()
                core.caller_record.update(principal='p:launcher', actor='p:launcher')
                core.resources['r9'] = {'id': 'r9', 'kind': 'agent', 'available': True,
                    'data': {'agent': {'v': 0, 'principal': 'p:launcher', 'lifecycle': 'live'}}}
                core.apply([{'op': 'set', 'key': 'doc/agents/members/r9',
                             'value': {'project': 'project', 'reports_to': None}},
                            {'op': 'set', 'key': 'doc/agents/grants/configure',
                             'value': {'who': 'p:launcher', 'on': '*', 'can': ['configure', 'answer']}},
                            *[{'op': 'set', 'key': 'doc/agents/grants/member-' + rid,
                               'value': {'who': 'p:launcher', 'on': 'agent:' + rid, 'can': ['membership']}}
                              for rid in rights]], 'caller fixture')
                original = core.invoke
                initialized = []
                def invoke(name, args=None):
                    if name != 'coord.request_route': return original(name, args)
                    if args.get('action') == 'initialize':
                        initialized.append(copy.deepcopy(args))
                        ops = Policy(core.entries, core.resources, now_ms=1000).request_route_ops('p:launcher', args)
                        core.apply(ops, 'real shared request-route policy')
                        return {'state': 'accepted'}
                    return inspect_route(Policy(core.entries, core.resources, now_ms=1000), args['agent'])
                launcher = Codex(core)
                with patch.object(core, 'invoke', side_effect=invoke):
                    result = launcher.new({'account': 'normal', 'reports_to': 'forged-pane-name',
                                           'placement': {'where': 'popup'}})
                self.assertEqual(result['agent'], 'r2')
                self.assertEqual(len(initialized), 1)
                self.assertEqual(initialized[0]['agent'], 'r2')
                member = core.value('doc/agents/members/r2')
                self.assertEqual(member, {'project': 'project', 'reports_to': 'r9'} if len(rights) == 2 else None)
                self.assertFalse(any('forged-pane-name' in str(t) for t in core.transactions))


if __name__ == '__main__': unittest.main()
