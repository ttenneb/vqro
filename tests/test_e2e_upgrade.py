"""Cheap guards for the full-only real-install upgrade harness; no live processes."""
import copy
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import e2e_upgrade as upgrade


class UpgradeTests(unittest.TestCase):
    def test_working_capture_reads_colour_per_label_cell_without_palette_guesses(self):
        capture = '\x1b[1;38;2;1;2;3mThinking\x1b[22;48;5;0m Tool Use'
        self.assertEqual(upgrade.ansi_label_foregrounds(capture, 'Thinking'), [((2, 1, 2, 3), (1,))] * 8)
        self.assertEqual(upgrade.ansi_label_foregrounds(capture, 'Tool Use'), [((2, 1, 2, 3), ())] * 8)
        reset = '\x1b[38;5;7mThinking\x1b[0m Tool Use'
        self.assertEqual(upgrade.ansi_label_foregrounds(reset, 'Thinking'), [((5, 7), ())] * 8)
        self.assertEqual(upgrade.ansi_label_foregrounds(reset, 'Tool Use'), [(('default',), ())] * 8)

    def test_working_capture_detects_midlabel_style_changes_and_rejects_bad_frames(self):
        colours = upgrade.ansi_label_foregrounds('Thin\x1b[31mking', 'Thinking')
        self.assertEqual(len(set(colours)), 2)
        for capture in ('Thinking Thinking', '\x1b[38;2;1mThinking', '\x1b[2JThinking'):
            with self.subTest(capture=capture), self.assertRaises(AssertionError):
                upgrade.ansi_label_foregrounds(capture, 'Thinking')

    def test_row_scoped_label_matching_retains_prior_lines_sgr_and_rejects_same_row_duplicates(self):
        capture = '\x1b[38;5;7mThinking\nThinking'
        self.assertEqual(upgrade.ansi_label_foregrounds(capture, 'Thinking', row=0), [((5, 7), ())] * 8)
        self.assertEqual(upgrade.ansi_label_foregrounds(capture, 'Thinking', row=1), [((5, 7), ())] * 8)
        for row in (None, 2):
            with self.assertRaises(AssertionError): upgrade.ansi_label_foregrounds(capture, 'Thinking', row=row)
        with self.assertRaises(AssertionError): upgrade.ansi_label_foregrounds('Thinking Thinking', 'Thinking', row=0)

    def test_working_fixture_registers_view_atomically_and_restores_public_entries(self):
        name = 'upgrade-working-animation'
        view_key, layout_key = 'view/' + name, 'layout/' + name
        for existing in (False, True):
            for fail_launch in (False, True):
                with self.subTest(existing=existing, fail_launch=fail_launch), tempfile.TemporaryDirectory() as directory:
                    entries = ({view_key: {'value': {'kind': 'panel', 'items': [{'text': 'old definition'}]}},
                                layout_key: {'value': {'view': name}}} if existing else {})
                    live = {name: {'kind': 'panel', 'items': [{'text': 'old live content'}]}} if existing else {}
                    before_entries, before_live = copy.deepcopy(entries), copy.deepcopy(live)
                    fixture = object.__new__(upgrade.Upgrade)
                    fixture.root = fixture.evidence = fixture.bin = Path(directory)
                    fixture.env, fixture.tools = {'VQRO_SOCKET': '/private/fixture.sock'}, {'tmux': '/unused/tmux'}
                    fixture.snapshot = lambda: {'entries': copy.deepcopy(entries), 'live': copy.deepcopy(live)}
                    operations = []
                    def apply(ops):
                        operations.append(copy.deepcopy(ops))
                        candidate = copy.deepcopy(entries)
                        for op in ops:
                            self.assertIn(op['op'], ('set', 'delete'), 'public transaction spelling; never del')
                            if op['op'] == 'set':
                                candidate[op['key']] = {'value': copy.deepcopy(op['value'])}
                            else:
                                candidate.pop(op['key'], None)
                        if layout_key in candidate:
                            self.assertIn('view/' + candidate[layout_key]['value']['view'], candidate)
                        entries.clear(); entries.update(candidate)
                    fixture.apply = apply
                    def publish(method, params):
                        self.assertEqual(method, 'view.publish')
                        self.assertIn(view_key, entries, 'publish follows registered view/layout transaction')
                        if params['content'] is None:
                            live.pop(name, None)
                        else:
                            live[name] = copy.deepcopy(params['content'])
                    publisher = Mock()
                    publisher.call.side_effect = publish
                    fixture.call = Mock(side_effect=AssertionError('one-shot publication would disappear on disconnect'))
                    glyphs, current, width = itertools.cycle(('X', 'Y', 'Z')), ['X'], [80]  # fake tokens, not native evidence
                    def rendered():
                        activity = live[name]['items'][3]['text']
                        return 'Pi'.ljust(width[0]) + '\nThinking\nTool Use\n' + current[0] + ' ' + activity + '\nMessage'
                    def screen():
                        self.assertIn(name, live, 'published content is retained while the publisher stays connected')
                        self.assertEqual(publisher.close.call_count, 0)
                        current[0] = next(glyphs)
                        return rendered()
                    fixture.screen = screen
                    def tmux(command, *args, **kwargs):
                        if command == 'new-session' and fail_launch:
                            raise RuntimeError('injected launch failure')
                        if command in ('new-session', 'resize-window'): width[0] = int(args[args.index('-x') + 1])
                        return SimpleNamespace(stdout=rendered())
                    fixture.tmux = tmux
                    fixture.check = Mock()
                    with patch.object(upgrade, 'SandboxClient', return_value=publisher) as connect:
                        fixture.rust_working_animation()
                    connect.assert_called_once_with('/private/fixture.sock', Path(directory))
                    fixture.call.assert_not_called()
                    publisher.close.assert_called_once()
                    self.assertEqual({op['key'] for op in operations[0]}, {view_key, layout_key})
                    self.assertEqual(entries, before_entries)
                    self.assertEqual(live, before_live)
                    failures = [call for call in fixture.check.call_args_list if not call.args[1]]
                    self.assertEqual(len(failures), int(fail_launch))
                    if fail_launch:
                        self.assertIn('injected launch failure', str(failures[0]))
                    else:
                        self.assertEqual(len(fixture.check.call_args_list), 100)
                        self.assertEqual(len([call for call in fixture.check.call_args_list if call.args[0].startswith('rust working')]), 7)
                        frames = json.loads((Path(directory) / 'rust-working-frames.json').read_text())
                        self.assertEqual(len(frames), 30)
                        self.assertEqual({(row['state'], row['width']) for row in frames},
                                         {(state, width) for state in ('working', 'tool', 'thinking', 'writing', 'compacting') for width in (80, 40)})

    def test_composed_tail_fixture_keeps_publisher_through_both_widths_and_restores_entries(self):
        for fail_launch in (False, True):
            with self.subTest(fail_launch=fail_launch), tempfile.TemporaryDirectory() as directory:
                fixture = object.__new__(upgrade.Upgrade)
                fixture.root = fixture.evidence = fixture.bin = Path(directory)
                fixture.env, fixture.tools = {'VQRO_SOCKET': '/private/fixture.sock'}, {'tmux': '/unused/tmux'}
                entries, live, operations, widths = {}, {}, [], []
                fixture.snapshot = lambda: {'entries': copy.deepcopy(entries), 'live': copy.deepcopy(live)}
                def validate_items(items):
                    for row in items:
                        self.assertIsInstance(row.get('text'), str, 'core requires text even on view references and composers')
                        validate_items(row.get('children', []))
                def apply(ops):
                    operations.append(copy.deepcopy(ops))
                    for op in ops:
                        self.assertIn(op['op'], ('set', 'delete'))
                        if op['op'] == 'set':
                            if op['key'].startswith('view/'): validate_items(op['value'].get('items', []))
                            entries[op['key']] = {'value': copy.deepcopy(op['value'])}
                        else: entries.pop(op['key'], None)
                    for key, entry in entries.items():
                        if key.startswith('layout/'): self.assertIn('view/' + entry['value']['view'], entries)
                fixture.apply = apply
                publisher = Mock()
                def publish(method, params):
                    self.assertEqual(method, 'view.publish')
                    self.assertIn('view/' + params['view'], entries)
                    if params['content'] is None: live.pop(params['view'], None)
                    else:
                        validate_items(params['content'].get('items', []))
                        live[params['view']] = copy.deepcopy(params['content'])
                publisher.call.side_effect = publish
                text = 'NEWEST REPLY\n' + '\n'.join(f'Queued {i}' for i in range(1, 6)) + '\nMessage'
                def screen():
                    self.assertEqual(publisher.close.call_count, 0)
                    self.assertEqual(len(live['upgrade-composed-tail-history']['items']), 2101)
                    self.assertEqual(len(live['upgrade-composed-tail-queued']['items']), 5)
                    return text
                fixture.screen = screen
                def tmux(command, *args, **kwargs):
                    if command == 'new-session':
                        widths.append(int(args[args.index('-x') + 1]))
                        if fail_launch: raise RuntimeError('injected tail launch failure')
                    return SimpleNamespace(stdout=text)
                fixture.tmux, fixture.check = tmux, Mock()
                fixture.call = Mock(side_effect=AssertionError('must not use one-shot publication'))
                with patch.object(upgrade, 'SandboxClient', return_value=publisher): fixture.rust_composed_tail()
                self.assertEqual(widths, [80, 40])
                self.assertEqual(len(operations[0]), 4)
                self.assertEqual(entries, {}); self.assertEqual(live, {})
                fixture.call.assert_not_called(); publisher.close.assert_called_once()
                failures = [call for call in fixture.check.call_args_list if not call.args[1]]
                self.assertEqual(len(failures), 2 if fail_launch else 0)
                self.assertEqual(len(fixture.check.call_args_list), 2 if fail_launch else 4)

    def test_opentui_matrix_default_and_environment(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(upgrade.argument_parser().parse_args(['--receipt', '/private/r']).opentui_matrix, 'smoke')
        with patch.dict(os.environ, {'VQRO_UPGRADE_OPENTUI_MATRIX': 'full'}):
            self.assertEqual(upgrade.argument_parser().parse_args(['--receipt', '/private/r']).opentui_matrix, 'full')
            self.assertEqual(upgrade.argument_parser().parse_args(
                ['--receipt', '/private/r', '--opentui-matrix', 'smoke']).opentui_matrix, 'smoke')

    def test_opentui_matrix_unknown_values_are_argparse_errors(self):
        with patch.dict(os.environ, {}, clear=True), patch('sys.stderr'):
            with self.assertRaises(SystemExit) as refused:
                upgrade.argument_parser().parse_args(['--receipt', '/private/r', '--opentui-matrix', 'other'])
            self.assertEqual(refused.exception.code, 2)
        with patch.dict(os.environ, {'VQRO_UPGRADE_OPENTUI_MATRIX': 'other'}), patch('sys.stderr'):
            with self.assertRaises(SystemExit) as refused:
                upgrade.argument_parser().parse_args(['--receipt', '/private/r'])
            self.assertEqual(refused.exception.code, 2)

    def test_opentui_matrix_smoke_is_one_and_full_preserves_every_legacy_case(self):
        def cases(selection):
            return [(width, height, key, spec['name'], index)
                    for width, height in selection['sizes']
                    for key, spec, indices in selection['workspaces'] for index in indices]
        legacy = [(width, height, key, spec['name'], index)
                  for width, height in ((160, 45), (120, 35))
                  for key, spec in zip(('e', 's'), upgrade.FIXTURE['layouts']) for index in spec['agents']]
        self.assertEqual(cases(upgrade.client_matrix('opentui', 'full')), legacy)
        self.assertEqual(len(legacy), 30)
        self.assertEqual(cases(upgrade.client_matrix('opentui', 'smoke')), [legacy[0]])
        for mode in ('smoke', 'full'):
            self.assertEqual(upgrade.client_matrix('opentui', mode)['check_prefix'], 'opentui ' + mode)
            self.assertEqual(cases(upgrade.client_matrix('rust', mode)), legacy)
            self.assertEqual(upgrade.client_matrix('rust', mode)['check_prefix'], 'rust')

    def test_receipt_records_default_smoke_and_explicit_full_matrix(self):
        with tempfile.TemporaryDirectory(prefix='matrix-receipt-') as directory:
            path = Path(directory) / 'receipt.json'
            args = SimpleNamespace(base='base', candidate='candidate', receipt=path)
            fake = SimpleNamespace(args=args, installs=[], rows=[], history_evidence=[], started=0)
            with patch.object(upgrade.time, 'monotonic', return_value=1):
                upgrade.Upgrade.receipt(fake)
                self.assertEqual(json.loads(path.read_text()).get('opentui_matrix'), 'smoke')
                args.opentui_matrix = 'full'
                upgrade.Upgrade.receipt(fake)
                self.assertEqual(json.loads(path.read_text()).get('opentui_matrix'), 'full')

    def test_environment_is_constructed_and_private_not_inherited(self):
        with patch.dict(os.environ, {'HERDR_PANE_ID': 'real-pane', 'HERDR_SOCKET_PATH': '/real/socket',
                                     'AWS_SECRET_ACCESS_KEY': 'never-copy', 'VQRO_SOCKET': '/real/vqro'}):
            env = upgrade.clean_environment(Path('/private'), Path('/target'),
                                            {'cargo': '/tools/cargo', 'hc': '/tools/hc', 'zig': '/tools/zig'})
        self.assertEqual(env['HOME'], '/private/home')
        self.assertEqual(env['VQRO_STATE_DIR'], '/private/state')
        self.assertEqual(env['VQRO_SOCKET'], '/private/p')
        self.assertEqual(env['HC_SOCKET'], '/private/h')
        self.assertEqual(json.loads(env['VQRO_HERDR']), ['/tools/hc', 'connect'])
        self.assertFalse(any(key.startswith(('HERDR_', 'AWS_')) for key in env))
        self.assertNotIn('VQRO_SOCKET_SOURCE', env)
        self.assertNotIn('VQRO_HOST_CONTEXT', env)

    def test_scratch_root_too_long_for_the_hc_holder_socket_is_refused_up_front(self):
        tools = {'cargo': '/tools/cargo', 'hc': '/tools/hc', 'zig': '/tools/zig'}
        self.assertEqual(upgrade.HC_HOLDER_SUFFIX, 21)
        # 86-byte root (the failing gate): HC_SOCKET 88 passes the old check, the holder needs 109.
        long_root = Path('/' + 'x' * 85)
        self.assertEqual(len(str(long_root)), 86)
        with self.assertRaises(SystemExit) as refused:
            upgrade.clean_environment(long_root, Path('/target'), tools)
        self.assertIn('VQRO_UPGRADE_SCRATCH', str(refused.exception))
        self.assertIn('HC_SOCKET holder', str(refused.exception))
        # 68-byte root (the passing rerun) still works: holder 70 + 21 = 91.
        ok_root = Path('/' + 'y' * 67)
        env = upgrade.clean_environment(ok_root, Path('/target'), tools)
        self.assertEqual(env['HC_SOCKET'], str(ok_root / 'h'))

    def test_live_shaped_seed_preserves_ordinary_nested_tabs_and_sidebar_geometry(self):
        agents = [f'r{i}' for i in range(upgrade.FIXTURE['agents'])]
        terminals = ['term-a', 'term-b', 'term-c']
        layouts = [upgrade.workspace_layout(spec, agents, terminals) for spec in upgrade.FIXTURE['layouts']]
        self.assertGreaterEqual(len(agents), 12)
        self.assertGreaterEqual(len(layouts), 2)
        self.assertGreaterEqual(upgrade.FIXTURE['history_lines'], 100)
        self.assertEqual(layouts[0]['sizes'][0], {'cells': 38})
        text = json.dumps(layouts)
        self.assertNotIn('presentation', text)
        for rid in agents:
            self.assertIn('"agents-' + rid + '"', text)
        nested = layouts[0]['children'][1]['tabs'][1]['node']
        self.assertEqual(nested['split'], 'h')
        self.assertEqual(len(nested['children'][1]['tabs']), 12)

    def test_relay115_shape_has_five_children_and_explicit_legacy_migration_choices(self):
        agents = [f'r{i}' for i in range(upgrade.FIXTURE['agents'])]
        spec = upgrade.FIXTURE['agent_beside_collection']
        layout = upgrade.agent_beside_collection_layout(spec, agents)
        self.assertEqual((spec['columns'], spec['rows'], spec['agent_cells']), (124, 48, 62))
        self.assertEqual(layout['sizes'], [{'cells': 62}, 1])
        ordinary, collection = layout['children']
        self.assertEqual(ordinary, {'view': 'agents-' + agents[spec['agent']]})
        self.assertEqual(collection['presentation'], 'stack')
        self.assertEqual(len(collection['tabs']), 5)
        self.assertEqual([child['expanded'] for child in collection['tabs']], [True,False,True,False,False])
        self.assertTrue(all(child['expanded'] is False for child in
                            upgrade.collapsed_stack_defaults(layout)['children'][1]['tabs']))
        self.assertTrue(all(child['size'] == {'cells':14} and child['min_rows'] == 6 for child in collection['tabs']))
        self.assertEqual([child['node']['view'] for child in collection['tabs']],
                         ['agents-' + agents[index] for index in spec['children']])

    def test_ordinary_menu_proof_targets_its_occurrence_when_agent_is_also_in_stack(self):
        name = upgrade.FIXTURE['layouts'][0]['name']
        snapshot = {'entries': {
            'layout/' + name: {'version': 7, 'value': {'view': 'agents-r0'}},
            'layout/' + upgrade.FIXTURE['agent_beside_collection']['name']: {
                'version': 8, 'value': {'presentation': 'stack', 'tabs': [
                    {'id': 'child', 'node': {'view': 'agents-r0'}}]}}},
            'live': {'agents-r0': {'items': [
                {'id': 'thinking:m'}, {'id': 'g:0', 'children': [{'id': 'pager:0'}]},
                {'text': 'UPGRADE FINAL REPLY'}]},
                'agents-pane-r0': {'items': [{'args': {'set': axis}, 'options': [
                    {'value': value} for value in ('show', 'summary', 'hide')]}
                    for axis in ('thinking', 'tools', 'system')]}}}
        calls = []
        fake = SimpleNamespace(agents=['r0'], snapshot=lambda: snapshot,
            capture_public_history=lambda phase: None,
            call=lambda method, params: calls.append((method, params)),
            check=lambda *args: None)
        upgrade.Upgrade.view_modes(fake, 'test')
        self.assertEqual(calls[-1][0], 'command.invoke')
        self.assertEqual(calls[-1][1]['args'].get('context'), {
            'layout': name, 'layout_version': 7, 'path': [], 'view': 'agents-r0'})

    def test_ordinary_menu_contexts_cover_all_agents_without_selecting_the_new_stack(self):
        agents = [f'r{i}' for i in range(upgrade.FIXTURE['agents'])]
        snapshot = {'entries': {'layout/' + spec['name']: {'version': 4,
            'value': upgrade.workspace_layout(spec, agents, ['term-a', 'term-b', 'term-c'])}
            for spec in upgrade.FIXTURE['layouts']}}
        beside = upgrade.FIXTURE['agent_beside_collection']
        snapshot['entries']['layout/' + beside['name']] = {'version': 5,
            'value': upgrade.agent_beside_collection_layout(beside, agents)}
        for rid in agents:
            context = upgrade.ordinary_agent_context(snapshot, 'agents-' + rid)
            self.assertNotEqual(context['layout'], beside['name'])
            self.assertEqual(context['layout_version'], 4)
        self.assertEqual(upgrade.ordinary_agent_context(snapshot, 'agents-r0')['path'], [1, 1, 0])
        self.assertEqual(upgrade.ordinary_agent_context(snapshot, 'agents-r3')['path'], [1, 1, 1, 2])
        self.assertEqual(upgrade.ordinary_agent_context(snapshot, 'agents-r14')['path'], [1, 1, 1])

    def test_health_fails_crashes_stops_and_manifest_errors_but_not_intentional_off(self):
        class Fake:
            def call(self, method):
                return {'extensions': self.rows}
            def check(self, name, condition, detail):
                return condition
        fake = Fake()
        fake.capture_health_failure = Mock()
        fake.rows = {'good': {'enabled': True, 'running': True, 'crashes_total': 0},
                     'off': {'enabled': False, 'running': False}}
        with patch.object(upgrade, 'wait', side_effect=lambda predicate, _: predicate() or (_ for _ in ()).throw(AssertionError())):
            self.assertTrue(upgrade.Upgrade.health(fake, 'test'))
            for field, value in [('crashes_total', 1), ('running', False), ('manifest_error', 'bad'), ('failure', 'bad')]:
                with self.subTest(field=field):
                    broken = copy.deepcopy(fake.rows)
                    fake.rows['good'][field] = value
                    self.assertFalse(upgrade.Upgrade.health(fake, 'test'))
                    fake.rows = broken

    def test_additive_profile_adoption_preserves_existing_user_preferences(self):
        original = {'view': {'tools': 'summary', 'thinking': 'hide'}}
        current = {**original, 'values': {'tools': 'summary', 'thinking': 'hide', 'history': 'show'}}
        self.assertTrue(upgrade.settings_preserved(current, original))
        current['values']['thinking'] = 'show'
        self.assertFalse(upgrade.settings_preserved(current, original))
        self.assertFalse(upgrade.settings_preserved({'view': {}}, original))

    def test_second_restart_health_follows_the_composer_barrier(self):
        order = []
        class Fake:
            agents = ['r1']
            env = {'VQRO_SOCKET': '/nonexistent'}
            bin = Path('/nonexistent')
            evidence = Path(tempfile.mkdtemp())
            children = []
            def stable_entries(self):
                return {}
            def call(self, method, *args, **kwargs):
                order.append(method)
            def snapshot(self):
                order.append('snapshot')
                return {'resources': [{'id': 'r1', 'available': True}],
                        'live': {'agents-r1': {'items': [{'type': 'composer'}]}}}
            def health(self, phase):
                order.append('health')
                return True
            def check(self, name, condition, detail=''):
                order.append(('check', name, bool(condition)))
                return condition
            def view_modes(self, phase):
                order.append('view_modes')
        def fake_wait(predicate, timeout):
            value = predicate()
            if not value:
                raise AssertionError('timeout')
            return value
        with patch.object(upgrade, 'wait', side_effect=fake_wait), \
             patch.object(upgrade.Path, 'exists', side_effect=[False, True]), \
             patch.object(upgrade.subprocess, 'Popen', return_value=Mock()):
            upgrade.Upgrade.restart(Fake())
        self.assertLess(order.index('snapshot'), order.index('health'),
                        'second-restart health must sample panels only after the composer barrier')
        self.assertIn(('check', 'second restart: every existing agent returns with its composer', True), order)

    def test_spawn_running_without_production_panels_is_not_startup_success(self):
        class Fake:
            agents = ['r1']
            live = {}
            def snapshot(self):
                return {'live': self.live}
            def call(self, method):
                return {'extensions': {'agents': {'enabled': True, 'running': True, 'crashes_total': 0}}}
            def check(self, name, condition, detail):
                return condition
        fake = Fake()
        fake.capture_health_failure = Mock()
        with patch.object(upgrade, 'wait', side_effect=lambda predicate, _: predicate() or (_ for _ in ()).throw(AssertionError())):
            self.assertFalse(upgrade.Upgrade.health(fake, 'test'))
            fake.live = {'agents-r1': {'items': [{'type': 'composer'}]}}
            self.assertTrue(upgrade.Upgrade.health(fake, 'test'))

    def test_startup_blocks_requires_agents_and_the_identity_row(self):
        class Fake:
            agents, live = [], {}
            def snapshot(self):
                return {'live': self.live}
            def check(self, name, condition, detail):
                return condition
        fake = Fake()
        with patch.object(upgrade, 'wait', side_effect=lambda predicate, _: predicate() or (_ for _ in ()).throw(AssertionError())):
            self.assertFalse(upgrade.Upgrade.startup_blocks(fake, 'test'), 'no agents is not a pass')
            fake.agents = ['r1']
            fake.live = {'agents-r1': {'items': [{'id': 'startup:skills'}]}}
            self.assertFalse(upgrade.Upgrade.startup_blocks(fake, 'test'), 'a category row without identity')
            fake.live = {'agents-r1': {'items': [{'id': 'startup:identity', 'requires_absent': ['adaptive_panel@1']}]}}
            self.assertFalse(upgrade.Upgrade.startup_blocks(fake, 'test'), 'hidden from adaptive clients')
            fake.live = {'agents-r1': {'items': [{'id': 'startup:identity'}]}}
            self.assertTrue(upgrade.Upgrade.startup_blocks(fake, 'test'))

    def test_thought_and_tool_events_are_injected_only_after_successful_candidate_install(self):
        source = (upgrade.REPO / 'tests/e2e_upgrade.py').read_text()
        self.assertIn("if healthy and rc == 0:", source)
        installed = source.index("rc = test.install(candidate, 'candidate')")
        injected = source.index('test.inject_view_events()')
        self.assertLess(installed, injected)
        self.assertLess(injected, source.index("test.view_modes('upgrade')"))
        self.assertIn("'--history-events-pipe', str(gate)", source)

    def test_fixture_event_barrier_is_one_nonblocking_write_and_always_closed(self):
        fake = SimpleNamespace(view_event_pipes=[Path('/private/pipe')])
        with patch.object(upgrade.os, 'open', return_value=101) as opened, \
             patch.object(upgrade.os, 'write', return_value=8) as written, \
             patch.object(upgrade.os, 'close') as closed:
            upgrade.Upgrade.inject_view_events(fake)
        opened.assert_called_once_with(Path('/private/pipe'), os.O_WRONLY | os.O_NONBLOCK)
        written.assert_called_once_with(101, b'publish\n')
        closed.assert_called_once_with(101)
        with patch.object(upgrade.os, 'open', side_effect=OSError('peer died')) as opened:
            with self.assertRaises(OSError):
                upgrade.Upgrade.inject_view_events(fake)
        self.assertEqual(opened.call_count, 1, 'a failed fixture edge is never replayed')

    def test_shared_target_discards_only_own_package_before_each_real_install(self):
        source = (upgrade.REPO / 'tests/e2e_upgrade.py').read_text()
        self.assertIn("['cargo', 'clean', '--release', '--package', 'vqro']", source)
        self.assertLess(source.index("['cargo', 'clean'"), source.index("str(checkout / 'scripts/dev-install.sh')"))
        self.assertIn('release package compiled from the requested checkout', source)

    def test_checkouts_never_run_git_against_the_shared_repository(self):
        # A killed `git worktree add/remove` on the shared repository left its index.lock behind
        # three times (10:57, 11:46, 16:56 on 22 Dec) and blocked merges. Base/candidate checkouts
        # are private shared-object clones; nothing writes to REPO's index, worktree list or refs.
        with tempfile.TemporaryDirectory(prefix='upgrade-checkout-') as temporary:
            test = upgrade.Upgrade.__new__(upgrade.Upgrade)
            test.root, test.checkouts = Path(temporary), []
            with patch.object(upgrade.subprocess, 'run',
                              return_value=subprocess.CompletedProcess([], 0)) as commands:
                path = test.checkout('0123abcd', 'base')
            self.assertEqual(path, Path(temporary) / 'base')
            self.assertEqual(test.checkouts, [path])
            argvs = [call.args[0] for call in commands.call_args_list]
            self.assertTrue(argvs and all(argv[0] == 'git' for argv in argvs), argvs)
            self.assertFalse(any('worktree' in argv for argv in argvs), argvs)
            self.assertFalse(any(argv[1:3] == ['-C', str(upgrade.REPO)] for argv in argvs), argvs)
            self.assertEqual(argvs[0][:4], ['git', 'clone', '--shared', '--no-checkout'])
            self.assertEqual(argvs[0][-2:], [str(upgrade.REPO), str(path)])
            self.assertEqual(argvs[-1][:3], ['git', '-C', str(path)])
            self.assertIn('0123abcd', argvs[-1])

    def test_native_stop_and_reap_timeouts_do_not_skip_forced_cleanup_or_worktrees(self):
        for fault in ('tmux', 'backend', 'interruption', 'worktree'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory(prefix='upgrade-cleanup-') as temporary:
                root = Path(temporary)
                (root / 'h').touch()
                checkouts = [root / 'other', root / 'bad']
                for path in checkouts:
                    path.mkdir()
                    path.chmod(0o500)
                test = upgrade.Upgrade.__new__(upgrade.Upgrade)
                test.root, test.rows, test.installs, test.started = root, [], [], 0
                test.history_evidence = []
                test.args = SimpleNamespace(base='base', candidate='candidate', receipt=root / 'receipt.json')
                test.env, test.tools, test.checkouts = {'HC_SOCKET': str(root / 'h')}, {'hc': 'fake-hc'}, checkouts
                child = Mock(pid=987654321)
                child.poll.return_value = None
                child.wait.side_effect = [subprocess.TimeoutExpired('child reap wait', 3), 0]
                test.children = [child]
                test.call = Mock(return_value={})
                test.tmux = Mock()
                if fault == 'tmux':
                    test.tmux.side_effect = subprocess.TimeoutExpired('tmux', 10)
                elif fault == 'interruption':
                    test.tmux.side_effect = KeyboardInterrupt()
                alive = [True]
                def observed(_):
                    return {str(child.pid): {'start': 'birth'}} if alive[0] else {}
                def signaled(pid, sig):
                    self.assertEqual(int(pid), child.pid)
                    if sig == upgrade.signal.SIGKILL:
                        alive[0] = False
                def run(argv, **kwargs):
                    if argv[0] == 'fake-hc' and fault == 'backend':
                        raise subprocess.TimeoutExpired(argv, 15)
                    return subprocess.CompletedProcess(argv, 0)
                removals = []
                def remove(path):
                    removals.append(str(path))
                    if fault == 'worktree' and str(path) == str(checkouts[-1]):
                        raise OSError('checkout removal failed')
                ticks = iter(range(0, 10000, 10))
                with patch.object(upgrade, 'owned_processes', side_effect=observed) as scan, \
                     patch.object(upgrade, 'identity', side_effect=lambda pid: 'birth' if alive[0] else None), \
                     patch.object(upgrade.os, 'kill', side_effect=signaled) as kill, \
                     patch.object(upgrade.os, 'killpg', side_effect=signaled) as killpg, \
                     patch.object(upgrade.os, 'getpgid', return_value=child.pid), \
                     patch.object(upgrade.time, 'monotonic', side_effect=lambda: next(ticks)), \
                     patch.object(upgrade.shutil, 'rmtree', side_effect=remove), \
                     patch.object(upgrade.subprocess, 'run', side_effect=run) as commands:
                    test.cleanup()
                self.assertGreaterEqual(scan.call_count, 4)
                self.assertTrue(kill.called)
                killpg.assert_any_call(child.pid, upgrade.signal.SIGKILL)
                child.kill.assert_called_once()
                self.assertEqual(child.wait.call_count, 2)
                self.assertFalse([call for call in commands.call_args_list if call.args[0][0] == 'git'])
                self.assertEqual(removals, list(map(str, reversed(checkouts))))
                self.assertTrue(all(path.stat().st_mode & 0o700 == 0o700 for path in checkouts))
                receipt = json.loads(test.args.receipt.read_text())
                errors = next(row for row in receipt['checks'] if row['name'].endswith('without errors'))
                self.assertEqual(errors['status'], 'FAIL')
                self.assertIn('child reap', errors['detail'])
                self.assertIn({'tmux': 'tmux stop', 'backend': 'backend stop', 'interruption': 'KeyboardInterrupt',
                               'worktree': 'checkout removal'}[fault], errors['detail'])
                self.assertEqual(next(row['status'] for row in receipt['checks']
                                      if row['name'] == 'cleanup: no owned processes survive'), 'PASS')

    def test_installer_sigterm_wait_timeout_keeps_the_child_registered_for_cleanup(self):
        with tempfile.TemporaryDirectory(prefix='upgrade-installer-timeout-') as temporary:
            root = Path(temporary)
            test = upgrade.Upgrade.__new__(upgrade.Upgrade)
            test.evidence, test.env, test.children = root, {}, []
            process = Mock(pid=987654321)
            process.wait.side_effect = [subprocess.TimeoutExpired('installer', 540),
                                        subprocess.TimeoutExpired('installer SIGTERM wait', 15)]
            test.logs, test.cleanup, test.receipt = Mock(), Mock(), Mock()
            with patch.object(upgrade.subprocess, 'run'), \
                 patch.object(upgrade.subprocess, 'Popen', return_value=process), \
                 patch.object(upgrade.os, 'killpg') as killpg:
                try:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        test.install(root, 'candidate')
                finally:
                    upgrade.finish(test)
            self.assertEqual(test.children, [process])
            killpg.assert_called_once_with(process.pid, upgrade.signal.SIGTERM)
            test.cleanup.assert_called_once()
            test.receipt.assert_called_once()

    def test_final_receipt_is_attempted_after_log_and_cleanup_errors(self):
        test = Mock()
        test.logs.side_effect = subprocess.TimeoutExpired('logs', 1)
        test.cleanup.side_effect = RuntimeError('cleanup failed')
        upgrade.finish(test)
        self.assertEqual([call[0] for call in test.mock_calls], ['logs', 'cleanup', 'check', 'check', 'logs', 'check', 'receipt'])
        test.logs.assert_any_call('post-stop')
        self.assertEqual([call.args[1] for call in test.check.call_args_list], [False, False, False])

    def test_scratch_root_defaults_to_repository_and_guards_explicit_override(self):
        with tempfile.TemporaryDirectory(prefix='upgrade-root-') as temporary:
            repo, explicit = Path(temporary) / 'repo', Path(temporary) / 'explicit'
            with patch.object(upgrade, 'REPO', repo), patch.dict(os.environ, {}, clear=True), \
                 patch.object(upgrade.shutil, 'disk_usage', return_value=SimpleNamespace(free=30 * 1024**3)) as space:
                self.assertEqual(upgrade.scratch_root(), repo / '.run')
                space.assert_called_once_with(repo / '.run')
            with patch.dict(os.environ, {'VQRO_UPGRADE_SCRATCH': str(explicit)}, clear=True), \
                 patch.object(upgrade.shutil, 'disk_usage', return_value=SimpleNamespace(free=29 * 1024**3)) as space:
                with self.assertRaisesRegex(AssertionError, 'less than 30 GiB'):
                    upgrade.scratch_root()
                space.assert_called_once_with(explicit)
            self.assertTrue(explicit.is_dir())
        source = (upgrade.REPO / 'scripts/check.sh').read_text()
        self.assertIn('VQRO_UPGRADE_SCRATCH="${VQRO_UPGRADE_SCRATCH:-}"', source)
        self.assertIn('"VQRO_UPGRADE_SCRATCH"', (upgrade.REPO / 'scripts/check_lifetime.py').read_text())

    def test_fake_session_ids_opt_in_and_preserve_default_and_new_sessions(self):
        commands = '\n'.join(json.dumps({'id': str(i), 'type': kind}) for i, kind in enumerate(
            ('get_state', 'new_session', 'get_state', 'get_session_stats'))) + '\n'
        with tempfile.TemporaryDirectory(prefix='upgrade-session-') as temporary:
            observed = []
            for prefix in (None, 'upgrade-agent-00', 'upgrade-agent-01'):
                argv = [sys.executable, str(upgrade.REPO / 'tests/fixtures/fake_pi.py')]
                if prefix:
                    argv += ['--session-id-prefix', prefix]
                result = subprocess.run(argv, input=commands, text=True, capture_output=True,
                    env={'HOME': temporary, 'PATH': '/usr/bin:/bin'}, check=True, timeout=5)
                replies = [json.loads(line) for line in result.stdout.splitlines()]
                ids = [row['data']['sessionId'] for row in replies if 'sessionId' in row.get('data', {})]
                self.assertEqual(ids, [f'{prefix or "fixture"}-1', f'{prefix or "fixture"}-2', f'{prefix or "fixture"}-2'])
                observed.append(ids[0])
            self.assertEqual(len(set(observed)), 3)

    def test_upgrade_seed_configures_a_distinct_native_session_prefix_per_agent(self):
        obj = upgrade.Upgrade.__new__(upgrade.Upgrade)
        with tempfile.TemporaryDirectory(prefix='upgrade-seed-') as temporary:
            obj.root, obj.env, obj.step = Path(temporary), {'PATH': '/usr/bin:/bin'}, {}
            obj.apply = Mock()
            obj.call = Mock(return_value={'commands': [{'name': name, 'available': True}
                for name in ('pi.new', 'tabs.open', 'agents.show')]})
            obj.launch_agent = Mock(side_effect=StopIteration('configuration captured'))
            with self.assertRaises(StopIteration), patch.object(upgrade, 'wait', side_effect=lambda fn, _: fn()):
                obj.seed()
            runtimes = obj.apply.call_args_list[1].args[0][0]['value']['runtimes']
            self.assertTrue(all('--session-id-prefix' in row['argv'] for row in runtimes))
            prefixes = [row['argv'][row['argv'].index('--session-id-prefix') + 1] for row in runtimes]
            self.assertEqual(len(prefixes), upgrade.FIXTURE['agents'])
            self.assertEqual(len(set(prefixes)), len(prefixes))

    def test_failed_health_retains_only_bounded_binding_live_and_attempt_metadata(self):
        from harness_evidence import Trace
        obj = upgrade.Upgrade.__new__(upgrade.Upgrade)
        obj.agents, obj.trace = ['r13'], Trace()
        secret = 'DO_NOT_RETAIN_NATIVE_PAYLOAD'
        snapshot = {'entries': {'view/agents-r13': {'version': 9, 'value': {
            'resource': 'r13', 'publication_paused': True, 'items': [{'text': secret}]}}},
            'live': {'agents-r13': {'items': [{'type': 'text', 'text': secret}]}}}
        obj.snapshot = Mock(return_value=snapshot)
        calls = []
        def call(method, params=None, **kwargs):
            calls.append((method, params))
            if method == 'extension.list':
                return {'extensions': {'agents': {'running': True}}}
            self.assertEqual(method, 'operational.get')
            return {'entry': {'version': 4, 'value': {'state': 'blocked_elsewhere',
                'refusal': {'kind': 'running_elsewhere', 'resources': ['r19'], 'message': secret},
                'record': {'prompt': secret}, 'argv': [secret]}}}
        obj.call = call
        obj.check = lambda name, condition, detail: condition
        with patch.object(upgrade, 'wait', side_effect=AssertionError('not settled')):
            self.assertFalse(obj.health('second restart'))
        self.assertEqual(len(obj.trace.health_failures), 1)
        row = obj.trace.health_failures[0]['agents'][0]
        self.assertTrue(row['binding']['publication_paused'])
        self.assertEqual(row['binding']['resource'], 'r13')
        self.assertEqual(row['live']['types'], {'text': 1})
        self.assertFalse(row['live']['has_composer'])
        self.assertEqual(row['attempts']['attempt']['fields']['state'], 'blocked_elsewhere')
        self.assertEqual([params['key'] for method, params in calls if method == 'operational.get'],
            ['operational/agent-restore/agents-r13', 'operational/agent-restore/handback/agents-r13',
             'operational/agent-restore/pass'])
        with tempfile.TemporaryDirectory(prefix='upgrade-health-') as temporary:
            root = Path(temporary)
            (root / 'state').mkdir()
            obj.trace.capture(root, root / 'evidence', 'pre-cleanup')
            text = (root / 'evidence/pre-cleanup/health-failures.json').read_text()
            self.assertNotIn(secret, text)
            self.assertLessEqual(len(text.encode()), 65536)
            self.assertEqual(len(json.loads(text)['failures']), 1)

    def test_health_capture_names_first_ended_snapshot_and_pass_even_without_attempt(self):
        from harness_evidence import Trace
        obj = upgrade.Upgrade.__new__(upgrade.Upgrade)
        obj.trace = Trace()
        snapshot = {'epoch': 'core-a', 'entries': {'doc/agent-restore/views/agents-r13': {
            'value': {'resource': 'r13', 'provider': 'backend', 'host': 'r12'}}},
            'resources': [{'id': 'r12', 'kind': 'terminal', 'state': 'finished', 'available': True,
                'stale': False, 'provider': 'backend', 'provider_generation': 7, 'exit': {'reason': 'exited'}}],
            'providers': {'backend': {'role': 'backend', 'connected': True, 'synced': True,
                'generation': 7, 'identity_persistence': {'state': 'ok'}}}}
        obj.call = lambda method, args, **kwargs: {'entry': {'value': {'epoch': 'core-a',
            'views': ['agents-r13']}}} if args['key'].endswith('/pass') else {'entry': None}
        obj.capture_health_failure('upgrade', ['r13'], snapshot)
        failure = obj.trace.health_failures[0]
        self.assertEqual(failure['restore_pass']['views'], ['agents-r13'])
        row = failure['agents'][0]
        self.assertEqual(row['attempts']['attempt'], {'present': False})
        self.assertEqual(row['lifecycle']['host']['exit']['reason'], 'exited')
        self.assertEqual(row['lifecycle']['candidate_snapshot_guard_state'], 'ended')
        self.assertFalse(failure['observations_are_atomic'])

    def test_fake_pi_reports_retained_synthetic_history_without_model_or_config(self):
        with tempfile.TemporaryDirectory(prefix='upgrade-unit-') as temporary:
            root = Path(temporary)
            history = [{'role': 'assistant', 'content': [{'type': 'text', 'text': 'retained line\n' * 100}]}]
            path = root / 'history.json'
            path.write_text(json.dumps(history))
            result = subprocess.run([sys.executable, str(upgrade.REPO / 'tests/fixtures/fake_pi.py'),
                                     '--history-file', str(path)],
                                    input='{"id":"get","type":"get_messages"}\n', text=True, capture_output=True,
                                    env={'HOME': str(root), 'PATH': '/usr/bin:/bin'}, check=True, timeout=5)
            reply = json.loads(result.stdout)
            self.assertEqual(reply['data']['messages'], history)
            self.assertFalse((root / '.pi').exists())

    def test_registration_is_full_only_serial_and_preserves_base_across_supervisor(self):
        source = (upgrade.REPO / 'scripts/check.sh').read_text()
        registration = source.index('  step e2e-upgrade ')
        self.assertLess(source.index('if [ "$MODE" = full ]; then', source.index('step opentui-model')), registration)
        sensitive = source[source.index('sensitive() {'):source.index('\nBUILD_STEP=')]
        for name in ('e2e-upgrade', 'e2e-upgrade-opentui-matrix'):
            self.assertTrue(any(name in line.split(')')[0].strip().split('|')
                                for line in sensitive.splitlines() if ') return 0' in line), name)
        self.assertIn('VQRO_UPGRADE_BASE="${VQRO_UPGRADE_BASE:-}"', source)
        self.assertIn('"VQRO_UPGRADE_BASE"', (upgrade.REPO / 'scripts/check_lifetime.py').read_text())


if __name__ == '__main__':
    unittest.main()
