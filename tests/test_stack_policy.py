"""Collections policy over public in-memory transactions; no core, clocks or sessions."""
import copy
from pathlib import Path
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(os.environ.get('VQRO_TEST_EXTENSIONS_DIR', Path(__file__).resolve().parents[1] / 'extensions'))))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_workspace_tabs import Core
from vqro_ext import VqroError, views_in
from vqro_views import resource_identity
from agent_collections import Collections
from collections_state import (COLLECTIONS, MEMBERS, PROFILE, PROFILE_DEFAULTS, SETTINGS,
                               endpoint_principal, parent_identity, prepare_launch, restore_membership_ops)


class PolicyCore(Core):
    def __init__(self):
        super().__init__()
        self.epoch = 'core-1'
        self.degraded = False
        self.who = 'human'
        self.notices = []
        self.protected = []
        self.apply([{'op': 'set', 'key': 'doc/principals/owner', 'value': 'human'}], 'owner')

    def caller(self):
        return {'principal': self.who, 'actor': self.who, 'initiator': self.who}

    def owner(self):
        return 'human'

    def notify(self, *args):
        self.notices.append(args)

    def invoke(self, name, args=None):
        if name == 'coordination.notice.list':
            return {'receipts': copy.deepcopy([row for row in self.protected if row['child']['id'] in args['children']])}
        return super().invoke(name, args)

    def call(self, method, params=None):
        if method == 'workspace.apply':
            for pre in params.get('preconditions', []):
                if self.version(pre['key']) != pre['expect']:
                    raise VqroError('authorization changed', 'conflict')
            return self.apply(params['ops'], params['note'])
        if method == 'workspace.get':
            return copy.deepcopy(self.entries.get(params['key']))
        if method == 'resource.list':
            return {'resources': [copy.deepcopy(row) for row in self.resources.values()
                                  if params.get('id', row['id']) == row['id']]}
        return super().call(method, params)

    def apply(self, ops, note, **kwargs):
        result = super().apply(ops, note, **kwargs)
        for change in result['changes']:
            change['version'] = self.version(change['key'])
        return result


def agent(rid, principal, native=None):
    return {'id': rid, 'name': rid, 'kind': 'agent', 'provider': 'runtime', 'instance': 'i',
            'incarnation': rid + '-inc', 'backend_ref': rid, 'principal': principal,
            'host': 'host-' + rid, 'available': True, 'state': 'live',
            'data': {'agent': {'epoch': rid + '-epoch', 'session': {'id': native or rid + '-session'}}}}


class StackPolicyTests(unittest.TestCase):
    def setUp(self):
        self.core = PolicyCore()
        self.service = Collections(self.core)
        self.parent = agent('parent', 'p:parent')
        self.child = agent('child', 'p:child')
        self.core.resources = {row['id']: row for row in (self.parent, self.child)}
        for resource in (self.parent, self.child):
            self.core.resources[resource['host']] = {'id':resource['host'],'kind':'terminal','bridge':True,
                'provider':'host','instance':'host-i','incarnation':'host-inc','state':'live','available':True,
                'principal':resource['principal']}
        from coordination_launch_notices import binding
        self.core.protected = [{'v':0,'receipt':'l:child','effect':'spawn-effect','extension':'pi','writer':'client:launcher',
            'core_epoch':self.core.epoch,'initiator':'p:parent','child':binding(self.core.resources, 'child'),
            'launcher':{'kind':'agent','agent':binding(self.core.resources, 'parent')}}]
        self.core.apply([
            {'op': 'set', 'key': 'view/parent', 'value': {'kind': 'panel', 'owner': 'agents', 'resource': 'parent'}},
            {'op': 'set', 'key': 'layout/main', 'value': {'tabs': [{'title': 'Parent', 'node': {'view': 'parent'}}], 'active': 0}},
            {'op': 'set', 'key': 'workspace/active', 'value': {'layout': 'main'}},
        ], 'fixture')
        self.receipt('child', 'agents-child')

    def receipt(self, rid, view):
        resource = self.core.resources[rid]
        record = {'resource': rid, 'host': resource['host'], 'runtime': 'pi',
                  'principal': resource['principal'], 'session': resource['data']['agent']['session']}
        self.core.apply([{'op': 'set', 'key': 'doc/agent-restore/views/' + view, 'value': record}], 'receipt')
        return record

    def observe(self, **kwargs):
        # Human can explicitly organize a receipt-qualified launch, but automatic Helpers
        # must resolve the actual SDK caller. Authorization is exercised separately below.
        self.core.who = 'p:parent'
        prepared = prepare_launch(self.core, {})
        self.core.who = 'human'
        return self.service.observe(dict(prepared, resource='child', view='agents-child', **kwargs))

    def stack(self):
        root = self.core.value('layout/main')
        def walk(node):
            if node.get('presentation') == 'stack':
                yield node
            for child in node.get('children', []):
                yield from walk(child)
            for tab in node.get('tabs', []):
                yield from walk(tab['node'])
        return next(walk(root))

    def target(self, **extra):
        stack = self.stack()
        entry = next(row for row in stack['tabs'] if row['node'].get('view') == 'agents-child')
        return dict(context={'layout': 'main', 'layout_version': self.core.version('layout/main'),
                             'stack_id': stack['id'], 'stack_entry_id': entry['id']}, **extra)

    def test_helpers_is_real_stack_layout_only_and_does_not_focus(self):
        result = self.observe()
        stack = self.stack()
        self.assertEqual(stack['title'], 'Helpers')
        self.assertEqual(views_in(stack), ['agents-child'])
        self.assertEqual(stack['tabs'][0]['size'], {'cells': 14})
        self.assertEqual(stack['profiles'][PROFILE], 'doc/collections/profiles/' + stack['id'])
        self.assertEqual(self.core.value(stack['profiles'][PROFILE]), {'values': PROFILE_DEFAULTS})
        self.assertNotIn('focus', result.get('client', {}))
        annotation = self.core.value(COLLECTIONS + stack['id'])
        self.assertNotIn('members', annotation)
        self.assertNotIn('children', annotation)
        self.assertNotIn('order', annotation)
        self.assertEqual(self.core.value('view/agents-child')['resource'], 'child')

    def test_parent_is_not_name_focus_environment_or_claimed_role(self):
        self.core.who = 'p:unbound'
        self.assertIsNone(parent_identity(self.core))
        self.assertNotIn('placement', prepare_launch(self.core, {}))
        self.core.who = 'p:parent'
        self.core.resources['another'] = agent('another', 'p:parent')
        with self.assertRaises(VqroError):
            parent_identity(self.core, required=True)
        self.core.resources.pop('another')
        with mock.patch.object(self.core, 'caller', return_value={'principal': 'p:parent', 'actor': 'extension:pi', 'initiator': 'p:parent'}):
            with self.assertRaises(VqroError):
                parent_identity(self.core, required=True)

    def test_pi_parent_uses_core_bridge_relation_not_native_process_namespace(self):
        self.parent.pop('principal')
        self.parent['data']['agent']['host'] = {'id':'boot.child','kind':'process','provider':'pi'}
        self.parent['data']['agent']['tool_principal'] = 'p:parent'
        self.core.resources['host-parent'] = {'id':'host-parent','kind':'terminal','bridge':True,
                                              'available':True,'state':'live','principal':'p:parent'}
        self.assertEqual(endpoint_principal(self.parent, self.core.resources), 'p:parent')
        self.core.who = 'p:parent'
        self.assertEqual(parent_identity(self.core)['identity']['resource'], 'parent')
        self.parent['data']['agent']['tool_principal'] = 'p:forged'
        self.assertIsNone(endpoint_principal(self.parent, self.core.resources))

    def test_layout_edits_need_no_membership_grants_but_parent_ownership_is_fenced(self):
        self.observe()
        self.core.who = 'p:parent'
        self.service.done(self.target())
        self.assertEqual(self.service.get(self.target())['children'][0]['work']['by'], 'p:parent')
        self.assertFalse(any(key.startswith('doc/agents/grants/') for key in self.core.entries))
        args = self.target(done=False)
        original = self.core.call
        def call(method, params=None):
            if method == 'workspace.apply':
                key = COLLECTIONS + self.stack()['id']
                changed = dict(self.core.value(key), owner={'principal':'someone-else'})
                self.core.apply([{'op':'set','key':key,'value':changed}], 'ownership change at barrier')
            return original(method, params)
        with mock.patch.object(self.core, 'call', side_effect=call), self.assertRaises(VqroError):
            self.service.done(args)
        self.assertIsNotNone(self.service.get(self.target())['children'][0]['work'])

    def test_ordinary_receipt_cannot_substitute_for_protected_launch_parent_proof(self):
        self.core.protected[0]['initiator'] = 'p:not-parent'
        with self.assertRaises(VqroError):
            self.observe()
        self.assertIsNone(self.core.value('view/agents-child'))
        self.assertFalse(any(key.startswith(MEMBERS) for key in self.core.entries))

    def test_generic_same_resource_redeclaration_preserves_only_the_same_binding(self):
        from vqro_views import redeclare_view
        original = {'kind':'terminal','resource':'shell','foreign':{'keep':True},
                    'collections_binding':{'resource':'shell','version':'opaque'}}
        self.core.apply([{'op':'set','key':'view/existing','value':original}], 'existing')
        same = redeclare_view(self.core, 'existing', {'kind':'terminal','resource':'shell','title':'Owned title'})
        self.assertEqual(same['foreign'], original['foreign'])
        self.assertEqual(same['collections_binding'], original['collections_binding'])
        for replacement in ({'kind':'terminal','resource':'different'}, {'kind':'panel','resource':'shell'}):
            changed = redeclare_view(self.core, 'existing', replacement)
            self.assertNotIn('foreign', changed)
            self.assertNotIn('collections_binding', changed)

    def assert_manual_organization(self, entry_id):
        def context(stack_id):
            return {'context':{'layout':'main','layout_version':self.core.version('layout/main'),
                               'stack_id':stack_id,'stack_entry_id':entry_id}}
        sid = self.stack()['id']
        resources = copy.deepcopy(self.core.resources)
        self.service.done(context(sid))
        self.service.archive(dict(context(sid), confirm=True))
        archive = next(row['node'] for row in self.stack()['tabs'] if row['node'].get('id') == sid + '-archived')
        self.service.unarchive(context(archive['id']))
        self.assertEqual(self.core.resources, resources)
        self.assertTrue(any(row['id'] == entry_id for row in self.stack()['tabs']))

    def test_manual_agent_survives_actual_publisher_then_done_archive_unarchive(self):
        self.observe()
        self.core.apply([{'op':'set','key':'view/agents-parent','value':{
            'kind':'panel','owner':'agents','resource':'parent','title':'Existing canonical', 'foreign':{'keep':True}}}], 'existing')
        added = self.service.add_existing({'resource':'parent','context':{'layout':'main',
            'layout_version':self.core.version('layout/main'),'stack_id':self.stack()['id']}})
        from agents import Agents
        publisher = Agents.__new__(Agents)
        publisher.ext = self.core
        publisher.supported = publisher.can_stop = publisher.has_settings = lambda *_: False
        expected = copy.deepcopy(self.core.value('view/agents-parent')['collections_binding'])
        with mock.patch.object(self.core, 'name', 'agents'):
            self.core.contribute(publisher.declarations([self.core.resources['parent']]))
        self.assertEqual(self.core.value('view/agents-parent')['collections_binding'], expected)
        self.assertEqual(self.core.value('view/agents-parent')['foreign'], {'keep':True})
        self.assert_manual_organization(added['entry_id'])

    def test_manual_terminal_survives_actual_tabs_navigation_then_organization(self):
        self.observe()
        self.core.resources['shell'] = {'id':'shell','kind':'terminal','state':'live','available':True,
                                         'provider':'host','instance':'i'}
        added = self.service.add_existing({'resource':'shell','context':{'layout':'main',
            'layout_version':self.core.version('layout/main'),'stack_id':self.stack()['id']}})
        expected = copy.deepcopy(self.core.value('view/term-shell')['collections_binding'])
        from test_workspace_tabs import load
        load(self.core, 'tabs')['tabs']['show_cmd']({'resource':'shell'})
        self.assertEqual(self.core.value('view/term-shell')['collections_binding'], expected)
        self.assert_manual_organization(added['entry_id'])

    def test_manual_terminal_add_existing_needs_no_launch_receipt_or_membership(self):
        self.observe()
        self.core.resources['shell'] = {'id':'shell','kind':'terminal','name':'Existing shell',
                                         'state':'live','available':True,'provider':'host','instance':'i'}
        self.core.who = 'p:other-workspace-writer'
        self.core.protected = []
        context = {'layout':'main','layout_version':self.core.version('layout/main'),'stack_id':self.stack()['id']}
        result = self.service.add_existing({'context':context,'resource':'shell'})
        self.assertEqual(self.core.value('view/term-shell')['resource'], 'shell')
        self.assertIn('term-shell', views_in(self.stack()))
        self.assertEqual(self.core.value(MEMBERS + result['entry_id'])['manual'], True)
        self.assertFalse(any(method in ('resource.spawn','resource.kill','resource.invoke') for method, _ in self.core.calls))
        self.assertFalse(any(key.startswith(('doc/agents/grants/','doc/agents/members/')) for key in self.core.entries))

    def test_protected_receipt_descriptor_cannot_follow_a_replaced_parent(self):
        self.core.protected[0]['launcher']['agent']['incarnation'] = 'an-old-parent'
        with self.assertRaises(VqroError):
            self.observe()
        self.assertNotIn('agents-child', views_in(self.core.value('layout/main')))

    def test_stale_occurrence_context_is_not_restamped(self):
        self.core.who = 'p:parent'
        with self.assertRaises(VqroError):
            prepare_launch(self.core, {'context':{'layout':'main','layout_version':0,'path':[0]}})

    def test_absent_helpers_service_keeps_ordinary_launch_placement(self):
        self.core.who = 'p:parent'
        self.core.handlers.pop('collections.observe')
        args = {'context': {'layout': 'main'}, '_helpers': {'claimed': True}, '_helpers_note': 'claimed'}
        original = copy.deepcopy(args)
        self.assertEqual(prepare_launch(self.core, args), {'context': {'layout': 'main'}})
        self.assertEqual(args, original, 'preparation must not mutate caller arguments')
        self.assertFalse(any(method == 'resource.spawn' for method, _ in self.core.calls))

    def test_unavailable_helpers_service_keeps_ordinary_launch_placement(self):
        self.core.who = 'p:parent'
        original_call = self.core.call
        def call(method, params=None):
            if method == 'command.list':
                self.assertEqual(params, {'paged': True, 'name': 'collections.observe', 'limit': 1, 'summary': True})
                return {'commands': [{'name': 'collections.observe', 'available': False}]}
            return original_call(method, params)
        with mock.patch.object(self.core, 'call', side_effect=call):
            self.assertEqual(prepare_launch(self.core, {}), {})

    def test_explicit_placement_is_not_overridden(self):
        self.core.who = 'p:parent'
        args = {'placement': {'where': 'right'}, 'context': {'layout': 'main', 'path': [0]}}
        self.assertEqual(prepare_launch(self.core, args)['placement'], args['placement'])

    def test_stale_parent_location_refuses_without_relaunch_or_partial_view(self):
        self.core.who = 'p:parent'
        args = prepare_launch(self.core, {})
        self.core.who = 'human'
        self.core.apply([{'op': 'set', 'key': 'layout/main', 'value': {'view': 'parent'}}], 'concurrent edit')
        with self.assertRaises(VqroError) as error:
            self.service.observe(dict(args, resource='child', view='agents-child'))
        self.assertEqual(error.exception.kind, 'conflict')
        self.assertIsNone(self.core.value('view/agents-child'))
        self.assertFalse(any(method == 'resource.spawn' for method, _ in self.core.calls))

    def test_receipt_mismatch_and_spoofed_parent_refuse(self):
        self.core.entries['doc/agent-restore/views/agents-child']['value']['resource'] = 'other'
        with self.assertRaises(VqroError):
            self.observe()
        self.assertFalse(any(key.startswith(MEMBERS) for key in self.core.entries))

    def test_layout_reorder_is_authoritative(self):
        self.observe()
        root = copy.deepcopy(self.core.value('layout/main'))
        stack = root['tabs'][0]['node']['children'][1]
        stack['tabs'].insert(0, {'id': 'ordinary', 'title': 'Parent again', 'node': {'view': 'parent'}})
        self.core.apply([{'op': 'set', 'key': 'layout/main', 'value': root}], 'generic writer')
        got = self.service.get({'context': {'layout': 'main', 'stack_id': stack['id']}})
        self.assertEqual([row['id'] for row in got['children']], ['ordinary', stack['tabs'][1]['id']])

    def test_done_is_explicit_named_actor_and_not_native_settled(self):
        self.observe()
        self.assertIsNone(self.service.get(self.target())['children'][0]['work'])
        self.service.done(self.target())
        work = self.service.get(self.target())['children'][0]['work']
        self.assertEqual(work['state'], 'done')
        self.assertEqual(work['by'], 'human')
        self.assertIn('done by human', self.stack()['tabs'][0]['title'])
        self.assertEqual(self.child['state'], 'live')

    def test_archive_requires_cancel_first_confirmation_and_keeps_references(self):
        self.observe()
        args = self.target()
        before = copy.deepcopy(self.core.value('layout/main'))
        result = self.service.archive(args)
        self.assertEqual(self.core.value('layout/main'), before)
        self.assertEqual(self.core.value('view/' + result['client']['popup']['view'])['kind'], 'panel')
        popup = self.core.live[result['client']['popup']['view']]
        actions = [row for row in popup['items'] if row.get('command')]
        self.assertEqual(actions[0]['text'], 'Cancel')
        self.assertIn('will not stop', str(popup))
        self.service.archive(dict(args, confirm=True))
        stack = self.stack()
        self.assertFalse(stack['tabs'][0]['expanded'])
        self.assertEqual(stack['tabs'][0]['title'], 'Archived')
        self.assertEqual(views_in(stack), ['agents-child'])
        self.assertIsNotNone(self.core.value('view/agents-child'))
        self.assertFalse(any(method in ('resource.kill', 'resource.forget', 'resource.spawn') for method, _ in self.core.calls))

    def test_observing_archived_worker_again_does_not_duplicate_it(self):
        self.observe()
        self.service.archive(self.target(confirm=True))
        before = copy.deepcopy(self.core.entries)
        self.observe()
        self.assertEqual(self.core.entries, before)
        self.assertEqual(views_in(self.stack()), ['agents-child'])

    def test_rebound_view_cannot_inherit_the_old_worker_annotation(self):
        self.observe()
        value = dict(self.core.value('view/agents-child'), resource='parent')
        self.core.apply([{'op':'set','key':'view/agents-child','value':value}], 'rebind exact view key')
        self.assertIsNone(self.service.get(self.target())['children'][0]['work'])
        with self.assertRaises(VqroError):
            self.service.done(self.target())

    def test_binding_version_survives_display_edits_but_not_a_new_binding(self):
        self.observe()
        value = self.core.value('view/agents-child')
        token = value['collections_binding']['version']
        self.core.apply([{'op':'set','key':'view/agents-child','value':dict(value, title='New display title')}], 'display only')
        self.service.done(self.target())
        self.assertEqual(self.core.value('view/agents-child')['collections_binding']['version'], token)
        value = self.core.value('view/agents-child')
        value['collections_binding']['version'] = 'new-explicit-binding'
        self.core.apply([{'op':'set','key':'view/agents-child','value':value}], 'new binding version')
        with self.assertRaises(VqroError):
            self.service.done(self.target(done=False))

    def test_view_binding_change_at_commit_conflicts_without_labelling_new_worker(self):
        self.observe()
        args = self.target()
        original = self.core.call
        def call(method, params=None):
            if method == 'workspace.apply':
                self.core.apply([{'op':'set','key':'view/agents-child','value':dict(
                    self.core.value('view/agents-child'), resource='parent')}], 'binding event barrier')
            return original(method, params)
        with mock.patch.object(self.core, 'call', side_effect=call), self.assertRaises(VqroError):
            self.service.done(args)
        self.assertNotIn('done by', self.stack()['tabs'][0]['title'])

    def test_annotation_id_collision_cannot_mark_an_unrelated_view_done(self):
        self.observe()
        root = self.core.value('layout/main')
        stack = root['tabs'][0]['node']['children'][1]
        stack['tabs'][0]['node'] = {'view':'parent'}
        self.core.apply([{'op':'set','key':'layout/main','value':root}], 'replace occurrence')
        with self.assertRaises(VqroError):
            self.service.done({'context':{'layout':'main','layout_version':self.core.version('layout/main'),
                                          'stack_id':stack['id'],'stack_entry_id':stack['tabs'][0]['id']}})
        self.assertNotIn('done by', self.stack()['tabs'][0]['title'])

    def test_archive_confirm_is_fenced_to_structure_and_binding(self):
        self.observe()
        args = self.target()
        self.service.archive(args)
        self.core.apply([{'op': 'set', 'key': 'layout/main', 'value': self.core.value('layout/main')}], 'concurrent resize')
        with self.assertRaises(VqroError):
            self.service.archive(dict(args, confirm=True))

    def test_preferences_only_change_future_bodies_until_explicit_apply(self):
        self.observe()
        self.service.configure({'expanded_tail_lines': 20})
        self.assertEqual(self.core.value(SETTINGS)['expanded_tail_lines'], 20)
        self.assertEqual(self.stack()['tabs'][0]['size'], {'cells': 14})
        self.service.apply_defaults({'context': {'layout': 'main', 'layout_version': self.core.version('layout/main'), 'stack_id': self.stack()['id']}})
        self.assertEqual(self.stack()['tabs'][0]['size'], {'cells': 24})
        for value in (0, 101, True, '10'):
            with self.assertRaises(VqroError):
                self.service.configure({'expanded_tail_lines': value})

    def test_shared_profile_is_one_document_and_has_no_execution_settings(self):
        self.observe()
        args = self.target()
        result = self.service.agent_view(args)
        self.assertIn('popup', result['client'])
        key = self.stack()['profiles'][PROFILE]
        self.service.agent_view(dict(args, axis='thinking', value='show', expect=self.core.version(key)))
        self.assertEqual(self.core.value(key)['values'], dict(PROFILE_DEFAULTS, thinking='show'))
        self.assertEqual(self.stack()['tabs'][0]['size'], {'cells': 14})
        for axis, value in (('model', 'new'), ('history', 'show')):
            with self.assertRaises(VqroError):
                self.service.agent_view(dict(args, axis=axis, value=value, expect=self.core.version(key)))
        self.assertFalse(any(method.startswith('agent.') for method, _ in self.core.calls))

    def test_unarchive_last_child_never_leaves_an_empty_nested_stack(self):
        self.observe()
        original_id = self.stack()['tabs'][0]['id']
        self.service.archive(self.target(confirm=True))
        archive = self.stack()['tabs'][0]['node']
        args = {'context': {'layout':'main', 'layout_version':self.core.version('layout/main'),
                            'stack_id':archive['id'], 'stack_entry_id':original_id}}
        self.service.unarchive(args)
        self.assertEqual([row['id'] for row in self.stack()['tabs']], [original_id])
        self.assertEqual(views_in(self.stack()), ['agents-child'])

    def test_archive_confirmation_does_not_follow_a_restored_binding(self):
        self.observe()
        result = self.service.archive(self.target())
        actions = self.core.live[result['client']['popup']['view']]['items']
        confirmation = next(row['args'] for row in actions if row.get('args', {}).get('confirm'))
        annotation_key = next(key for key in self.core.entries if key.startswith(MEMBERS))
        changed = dict(self.core.value(annotation_key), binding={'identity':{'resource':'another-run'}})
        self.core.apply([{'op':'set','key':annotation_key,'value':changed}], 'restore binding')
        with self.assertRaises(VqroError):
            self.service.archive(confirmation)
        self.assertEqual(self.stack()['tabs'][0]['node'], {'view':'agents-child'})

    def test_supervised_nested_launcher_envelope_lands_with_original_parent_attribution(self):
        self.core.who = 'p:parent'
        prepared = prepare_launch(self.core, {})
        envelope = {'author':'client:launcher','actor':'extension:pi','principal':'p:parent','initiator':'p:parent'}
        original_call = self.core.call
        def call(method, params=None):
            if method == 'client.list':
                return {'clients':[{'actual_author':'client:launcher','actor':'extension:pi','author':'ext:pi'}]}
            return original_call(method, params)
        with mock.patch.object(self.core, 'caller', return_value=envelope), mock.patch.object(self.core, 'call', side_effect=call):
            result = self.service.observe(dict(prepared, resource='child', view='agents-child'))
        self.assertEqual(result['state'], 'recorded')
        self.assertEqual(self.core.value(COLLECTIONS + self.stack()['id'])['owner']['principal'], 'p:parent')
        with mock.patch.object(self.core, 'caller', return_value=dict(envelope, author='client:impostor')), \
             mock.patch.object(self.core, 'call', side_effect=call), self.assertRaises(VqroError):
            self.service.done(self.target())

    def test_existing_helpers_honors_the_selected_repeated_parent_occurrence(self):
        self.observe()
        first_stack = self.stack()['id']
        root = self.core.value('layout/main')
        root['tabs'].append({'title':'Second parent occurrence','node':{'view':'parent'}})
        self.core.apply([{'op':'set','key':'layout/main','value':root}], 'repeat after Helpers')
        self.core.who = 'p:parent'
        with self.assertRaises(VqroError):
            prepare_launch(self.core, {})
        prepared = prepare_launch(self.core, {'context':{'layout':'main','layout_version':self.core.version('layout/main'),'path':[1]}})
        self.assertIsNone(prepared['_helpers']['stack_id'])
        self.assertEqual(prepared['_helpers']['path'], [1])
        first = prepare_launch(self.core, {'context':{'layout':'main','layout_version':self.core.version('layout/main'),'path':[0,0]}})
        self.assertEqual(first['_helpers']['stack_id'], first_stack)

    def test_restoring_another_parent_view_does_not_advance_helpers_owner(self):
        self.observe()
        self.core.apply([{'op':'set','key':'view/parent-alias','value':{'kind':'panel','owner':'agents','resource':'parent'}}], 'alias')
        original = self.receipt('parent', 'parent-alias')
        target = agent('parent-restored', 'p:parent', 'parent-session')
        self.core.resources[target['id']] = target
        restored = dict(original, resource=target['id'], host=target['host'])
        ops = restore_membership_ops(self.core, 'parent-alias', original, restored, resource=target)
        self.assertFalse(any(op['key'].startswith(COLLECTIONS) for op in ops))
        ops = restore_membership_ops(self.core, 'parent', original, restored, resource=target)
        owners = [op for op in ops if op['key'].startswith(COLLECTIONS)]
        self.assertEqual(len(owners), 1)
        self.assertEqual(owners[0]['value']['owner']['view'], 'parent')

    def test_parent_repeated_occurrence_requires_explicit_context(self):
        root = self.core.value('layout/main')
        root['tabs'].append({'title':'Same parent','node':{'view':'parent'}})
        self.core.apply([{'op':'set','key':'layout/main','value':root}], 'repeat')
        self.core.who = 'p:parent'
        with self.assertRaises(VqroError):
            prepare_launch(self.core, {})
        prepared = prepare_launch(self.core, {'context':{'layout':'main','path':[1]}})
        self.assertEqual(prepared['_helpers']['path'], [1])

    def test_nested_stack_edits_the_inherited_profile_not_a_child_copy(self):
        self.observe()
        self.service.archive(self.target(confirm=True))
        archive = self.stack()['tabs'][0]['node']
        args = {'context':{'layout':'main','stack_id':archive['id']}, 'axis':'tools','value':'show',
                'expect':self.core.version(self.stack()['profiles'][PROFILE])}
        self.service.agent_view(args)
        key = self.stack()['profiles'][PROFILE]
        self.assertEqual(self.core.value(key)['values']['tools'], 'show')
        self.assertIsNone(self.core.value('doc/collections/profiles/' + archive['id']))
        self.assertNotIn('profiles', self.stack()['tabs'][0]['node'])

    def test_restore_without_collection_references_does_not_stamp_policy_metadata(self):
        from agent_restore import Restore
        original = self.core.value('doc/agent-restore/views/agents-child')
        value = {'kind':'panel','owner':'agents','resource':'child','custom':{'keep':True}}
        self.core.apply([{'op':'set','key':'view/agents-child','value':value}], 'ordinary unrelated view')
        target = agent('child-restored', 'p:restored', 'child-session')
        self.core.resources[target['id']] = target
        restore = Restore.__new__(Restore)
        restore.ext = self.core
        restore.attempts = mock.Mock(get=lambda _: None)
        restore.commit_binding('agents-child', original, self.core.version('doc/agent-restore/views/agents-child'),
                               copy.deepcopy(self.core.entries['view/agents-child']),
                               {'resource':target['id'],'host':target['host']})
        self.assertEqual(self.core.value('view/agents-child'), dict(
            value, resource=target['id'], agent_binding=True, publication_paused=True))
        self.assertFalse(any(key.startswith((COLLECTIONS, MEMBERS)) for key in self.core.entries))

    def test_confirmed_restore_commits_view_and_annotation_atomically(self):
        from agent_restore import Restore
        self.observe()
        original = self.core.value('doc/agent-restore/views/agents-child')
        restored_resource = agent('child-restored', 'p:restored', 'child-session')
        self.core.resources[restored_resource['id']] = restored_resource
        restore = Restore.__new__(Restore)
        restore.ext = self.core
        restore.attempts = mock.Mock(get=lambda _: None)
        claim = copy.deepcopy(self.core.entries['view/agents-child'])
        version = self.core.version('doc/agent-restore/views/agents-child')
        before = copy.deepcopy(self.core.entries)
        original_apply = self.core.apply
        seen = []
        def apply(ops, note, **kwargs):
            seen.append(copy.deepcopy(ops))
            return original_apply(ops, note, **kwargs)
        with mock.patch.object(self.core, 'apply', side_effect=apply):
            restore.commit_binding('agents-child', original, version, claim,
                                   {'resource':'child-restored','host':restored_resource['host']})
        ops, = seen
        self.assertTrue(any(op['key'].startswith(MEMBERS) for op in ops))
        self.assertTrue(any(op['key'] == 'view/agents-child' for op in ops))
        self.assertEqual(self.core.value('view/agents-child')['resource'], 'child-restored')
        self.service.done(self.target())
        self.assertEqual(self.service.get(self.target())['children'][0]['work']['by'], 'human')
        # Restoring the transaction's prior values recovers organization only;
        # the already-observed restored runtime is not touched or replayed.
        self.core.entries = before
        self.assertEqual(self.core.value('view/agents-child')['resource'], 'child')
        self.assertIn('child-restored', self.core.resources)
        self.assertFalse(any(method == 'resource.spawn' for method, _ in self.core.calls))

    def test_restore_binding_follows_exact_receipt_not_a_name(self):
        self.observe()
        original = self.core.value('doc/agent-restore/views/agents-child')
        restored_resource = agent('child-restored', 'p:restored', 'child-session')
        self.core.resources[restored_resource['id']] = restored_resource
        restored = dict(original, resource='child-restored', host=restored_resource['host'], principal='p:restored')
        ops = restore_membership_ops(self.core, 'agents-child', original, restored, resource=restored_resource)
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0]['value']['binding']['identity']['resource'], 'child-restored')
        self.assertFalse(any(op['key'].startswith('layout/') for op in ops))
        wrong = dict(original, resource='unrelated')
        self.assertEqual(restore_membership_ops(self.core, 'agents-child', wrong, restored, resource=restored_resource), [])


if __name__ == '__main__':
    unittest.main()
