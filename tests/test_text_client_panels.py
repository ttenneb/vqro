"""The text client's panel listing: facet/sort lines, columns and their commands (no socket, no core)."""
import os
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extensions", "clients"))
sys.path.insert(1, os.path.join(ROOT, "extensions"))
import text  # noqa: E402
import vqro_client_model as model  # noqa: E402


def client(panel):
    c = text.TextClient.__new__(text.TextClient)
    c.out, c.lock, c.state, c.popup, c.focus = None, __import__("threading").RLock(), {}, None, 0
    c.ws, c.window, c.shown, c.listed, c.menu = model.Workspace(), model.Window(), None, [], []
    c.ws.entries["view/p"] = dict(panel, kind="panel")
    c.composers = {}
    return c


PANEL = {"title": "Provides", "facets": [{"key": "kind", "label": "Show"}], "sorts": [{"key": "name", "label": "name"}],
         "columns": [{"label": "kind", "width": 8}, {"label": "name", "width": "fill"}],
         "items": [{"text": "command · b", "columns": ["command", "b.cmd"], "facets": {"kind": "command"}, "sort": {"name": "b"}, "command": "x"},
                   {"text": "view · a", "columns": ["view", "a-*"], "facets": {"kind": "view"}, "sort": {"name": "a"}, "command": "x"}]}


class TextPanels(unittest.TestCase):
    def test_multi_line_cells_stay_on_their_row(self):
        # relay-146: a multi-line command in a cell is one line (⏎), never a stray unaligned row.
        panel = dict(PANEL, items=[dict(PANEL["items"][0], columns=["bash", "ls ~/x\r\nauth.json\n"]), PANEL["items"][1]])
        lines = client(panel).view_lines("p")
        self.assertTrue(any("ls ~/x⏎auth.json" in line and "bash" in line for line in lines), lines)
        self.assertFalse(any(line.strip().startswith("auth.json") for line in lines), lines)
        self.assertEqual(model.cell_text("a\tb\x1bc\n"), "a b c")

    def test_status_heading_has_actions_and_legacy_keeps_inline_rows(self):
        import json
        with open(os.path.join(ROOT, 'tests/fixtures/client/status-chip.json'), encoding='utf-8') as stream:
            f = json.load(stream)
        self.assertEqual([i['id'] for i in model.status_items(f['panel'])], f['order'])
        self.assertEqual([r['id'] for r in model.rows(f['panel'])], f['legacy'])
        c = client(f['panel'])
        output = '\n'.join(c.view_lines('p'))
        self.assertIn('status:', output)
        self.assertIn('Open', output)
        self.assertIn('do ', output)
        self.assertNotIn('display_hint', output)

    def test_status_heading_requires_the_advertised_feature(self):
        from unittest.mock import patch
        panel = {'items': [{'id': 'condition', 'text': 'Send not confirmed', 'style': 'warn',
                            'display_hint': 'status', 'command': 'fixture.open', 'args': {'target': 'one'},
                            'children': [{'type': 'text', 'text': 'Evidence only'}]}]}
        c = client(panel)
        old_features = [f for f in text.FEATURES if f not in ('status_chip@1', 'vqro.status_chip@1')]
        with patch.object(text, 'FEATURES', old_features):
            output = '\n'.join(c.view_lines('p'))
            self.assertNotIn('status:', output, 'old clients keep only the ordinary inline item')
            self.assertEqual([r['id'] for r in c.listed], ['condition'])
            calls = []
            c.invoke = lambda name, args, ctx: calls.append((name, args)) or ['activated']
            self.assertEqual(c.handle('do 1'), ['activated'])
            self.assertEqual(calls, [('fixture.open', {'target': 'one'})])

    def test_status_contract_headings_follow_scoped_fallbacks(self):
        import json
        with open(os.path.join(ROOT, 'tests/fixtures/client/status-fallbacks.json'), encoding='utf-8') as stream:
            fixture = json.load(stream)
        for case in fixture['cases']:
            with self.subTest(case=case['name']):
                c = client(case['panel'])
                output = '\n'.join(c.view_lines('p'))
                self.assertEqual(output.count('status: '), len(case['lifted']))
                for headline in case['lifted'] + case['inline']:
                    self.assertIn(headline, output)
                self.assertEqual(len(c.listed), len(case['lifted']) + len(case['inline']))

    def test_real_unattributed_source_has_quiet_caption_without_a_history_setting_or_notice(self):
        import json
        with open(os.path.join(ROOT, 'tests/fixtures/client/agent-adaptive.json'), encoding='utf-8') as stream:
            panel = json.load(stream)
        self.assertNotIn('presentation', panel, 'producer applies modes, all clients share the same rows')
        self.assertEqual(panel['view_modes']['values'], {'tools': 'summary', 'thinking': 'hide', 'system': 'show'})
        c = client(panel)
        output = '\n'.join(c.view_lines('p'))
        self.assertNotIn('You', output)
        question = next(row for row in c.listed if row['id'] == 'm:question')
        self.assertEqual(question['item']['text'], '')
        self.assertEqual(question['item']['style'], 'you')
        self.assertIn('Please inspect', output, 'original body stays visible')
        self.assertIn('Sender details', output)
        number, details = next((i, row) for i, row in enumerate(c.listed, 1) if row['id'] == 'sender:question')
        self.assertFalse(details['expanded'])
        self.assertIn('Sender not recorded', '\n'.join(c.handle(f'expand {number}')))
        self.assertNotIn('retained history', output)
        self.assertNotIn('Earlier messages not shown', output)
        self.assertNotIn('History label', output)

    def test_real_queue_actions_are_listed_and_activated_by_the_text_client(self):
        from test_agent_send_queue import SendQueueTests
        fixture = SendQueueTests(); fixture.setUp()
        for stage, labels in [('rejected', ('Send again…', 'Edit')), ('unknown', ('Send again…', 'Edit')),
                              ('choosing', ('Prompt', 'Steer (timing unknown)', 'Edit', 'Cancel'))]:
            with self.subTest(stage=stage):
                record = fixture.agents.send_queue.admit(fixture.resource, 'text action fixture', 'auto')
                fixture.agents.send_queue.update(record, stage)
                panel = fixture.agents.panel(fixture.resource)
                c = client(panel)
                lines = '\n'.join(c.view_lines('p'))
                self.assertIn('Queue ·', lines)
                # relay-142 UI-owner addendum: waiting rows start visible in
                # the expanded, bounded Queue; the user can still fold it.
                self.assertIn('text action fixture', lines, 'Queue starts expanded')
                group = next(i for i, row in enumerate(c.listed, 1) if row['item'].get('id') == 'send-queue')
                lines = '\n'.join(c.handle(f'collapse {group}'))
                self.assertNotIn('text action fixture', lines, 'explicit folding hides the waiting rows')
                lines = '\n'.join(c.handle(f'expand {group}'))
                self.assertIn('text action fixture', lines)
                number, detail = next((i, row) for i, row in enumerate(c.listed, 1)
                                      if row['item'].get('id') == 'send:' + record['delivery'])
                self.assertTrue(detail['has_children'], 'every queue row retains collapsed Details')
                self.assertFalse(detail['expanded'])
                lines = '\n'.join(c.handle(f'expand {number}'))
                self.assertIn('Edit opens this locally held message.' if stage == 'choosing' else
                              'sending again may duplicate an earlier attempt.', lines)
                for label in labels:
                    self.assertIn(label, lines)
                chips = [(i, row) for i, row in enumerate(c.listed, 1) if row['item'].get('type') == 'chips'
                         and any(chip.get('command', '').startswith('agents.send_') for chip in row['item'].get('chips', []))]
                self.assertTrue(chips)
                calls = []
                c.invoke = lambda name, args, ctx: calls.append((name, args)) or ['activated']
                number, _row = chips[-1]
                if labels[0] == 'Send again…':
                    # The first action of an unconfirmed or failed send is Send again…: it asks first,
                    # with "Don't send again" as the first (default) choice, and sends nothing yet.
                    prompt = c.handle(f'do {number}.1')
                    self.assertIn("1) Don't send again", ' '.join(prompt))
                    self.assertEqual(calls, [])
                    self.assertEqual(c.handle(f'do {number}.2'), ['activated'])
                else:
                    self.assertEqual(c.handle(f'do {number}.1'), ['activated'])
                self.assertTrue(calls[0][0].startswith('agents.send_'))

    def test_status_action_is_reachable_by_clients_without_status_chips(self):
        from test_agent_send_queue import SendQueueTests
        fixture = SendQueueTests(); fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        record = fixture.agents.send_queue.admit(fixture.resource, 'private status fixture', 'auto')
        fixture.agents.send_queue.update(record, 'unknown')
        c = client({'items': fixture.agents.send_queue.status_rows('r2')})
        old_features = [feature for feature in text.FEATURES if feature not in ('status_chip@1', 'vqro.status_chip@1')]
        with patch.object(text, 'FEATURES', old_features):
            self.assertIn('1 send not confirmed', '\n'.join(c.view_lines('p')))
            self.assertEqual(len(c.listed), 1, 'inline status must remain keyboard-focusable')
            calls = []
            c.invoke = lambda name, args, ctx: calls.append((name, args)) or ['activated']
            self.assertEqual(c.handle('do 1'), ['activated'])
            self.assertEqual(calls, [('agents.send_queue', {'resource': 'r2'})])

    def test_review_hidden_history_occurrence_never_mutates_another_draft(self):
        from test_text_client_stack import stack_client
        c = stack_client(); c.ws.entries['layout/main']['tabs'][0]['node'] = {'view': 'p'}
        c.handle('view 1'); first = c.composer(c.listed[0])
        first['composer'].record_submission('FIRST HISTORY'); first['editor'].insert('FIRST DRAFT')
        c.handle('view 2'); second = c.composer(c.listed[0])
        second['composer'].record_submission('SECOND HISTORY'); second['editor'].insert('SECOND DRAFT')
        c.ws.entries['layout/main']['tabs'][1]['expanded'] = False; c.settle_window()
        result = c.handle('history 1 up')
        self.assertEqual(first['editor'].string(), 'FIRST DRAFT')
        self.assertEqual(second['editor'].string(), 'SECOND DRAFT')
        self.assertIn('hidden', ' '.join(result))

    def test_review_oversized_prefill_never_invokes_or_records(self):
        c = client({'items': [{'type': 'composer', 'id': 'c', 'command': 'fixture.send',
                              'max_bytes': 65536, 'prefill': 'x' * 70000}]})
        c.view_lines('p'); c.ctx = lambda: {}
        c.invoke = lambda *_: self.fail('oversized submission must not invoke')
        state = c.composer(c.listed[0]); c.compose(c.listed[0], '')
        self.assertEqual(state['composer'].history, [])
        self.assertEqual(state['editor'].string(), 'x' * 70000)

    def test_history_commands_restore_exact_draft_without_invoking_or_crossing_inputs(self):
        c = client({'items': [{'type': 'composer', 'id': 'c', 'prefill': ' draft '},
                              {'type': 'composer', 'id': 'd'}]})
        c.view_lines('p'); c.ctx = lambda: {}
        c.invoke = lambda *_: self.fail('history must not invoke a command')
        state = c.composer(c.listed[0])
        state['composer'].record_submission(' old ')
        self.assertIn('old', ' '.join(c.handle('history 1 up')))
        self.assertEqual(state['editor'].string(), 'old')
        self.assertEqual(state['editor'].cursor, 0)
        c.handle('history 2 up')
        self.assertEqual(c.composer(c.listed[1])['editor'].string(), '')
        c.handle('history 1 down')
        self.assertEqual(state['editor'].string(), ' draft ')
        self.assertEqual(state['editor'].cursor, 7)
        self.assertIn('history <row>', c.handle('history 0 up')[0])

    def test_submission_recovery_is_per_attempt_and_released_only_after_its_admission(self):
        from vqro_ext import VqroError
        panel = {'items': [{'type': 'composer', 'id': 'c', 'command': 'fixture.queue', 'clear_on_submit': True}]}
        c = client(panel); c.view_lines('p'); c.ctx = lambda: {}
        class Wire:
            count = 0
            def call(self, *_):
                self.count += 1
                if self.count == 1:
                    raise VqroError('A not admitted', 'overloaded')
                return {'outcome': 'recorded'}
        c.vqro = Wire()
        c.compose(c.listed[0], 'A'); c.compose(c.listed[0], 'B')
        state = c.composers[('p', 'c')]
        self.assertEqual([r['text'] for r in state['recoveries']], ['A'])
        result = c.client_command('client.composer', {'panel': 'p', 'row': 'c', 'action': 'recover',
                                                      'submission': state['recoveries'][0]['id']}, {})
        self.assertIn('ready', ' '.join(result))
        self.assertEqual(state['editor'].string(), 'A')

    def test_input_removal_retires_text_draft_and_recovery_before_same_id_recreation(self):
        import io
        c = client({'items': [{'type': 'composer', 'id': 'c'}]})
        c.out = io.StringIO(); c.settle_window = lambda: None
        c.view_lines('p')
        c.client_command('client.composer', {'panel': 'p', 'row': 'c', 'action': 'edit', 'text': 'old'}, {})
        c.on_message('event', {'epoch': c.ws.epoch, 'seq': c.ws.seq + 1, 'type': 'entries',
                               'data': {'changes': [{'key': 'view/p', 'value': None}]}})
        self.assertNotIn(('p', 'c'), c.composers)
        self.assertEqual(c.listed, [])
        c.ws.entries['view/p'] = {'kind': 'panel', 'items': [{'type': 'composer', 'id': 'c'}]}
        self.assertIn('ready', ' '.join(c.client_command('client.composer',
            {'panel': 'p', 'row': 'c', 'action': 'edit', 'text': 'new'}, {})))
        self.assertEqual(c.composers[('p', 'c')]['editor'].string(), 'new')

    def test_cross_panel_edit_rebuilds_the_list_for_the_actual_target_input(self):
        c = client({'items': [{'type': 'composer', 'id': 'p'}]})
        c.ws.entries['view/q'] = {'kind': 'panel', 'items': [{'type': 'composer', 'id': 'q'}]}
        c.view_lines('p')
        c.client_command('client.composer', {'panel': 'q', 'row': 'q', 'action': 'edit', 'text': 'target'}, {})
        self.assertEqual(c.shown, 'q')
        self.assertEqual(c.listed[0]['id'], 'q')

    def test_queue_edit_preserves_a_newer_draft_and_clear_happens_before_invoke(self):
        panel = {'items': [{'type': 'composer', 'id': 'c', 'command': 'fixture.queue', 'clear_on_submit': True}]}
        c = client(panel)
        c.handle('view p')
        c.ctx = lambda: {'panel': 'p'}
        self.assertIn('ready', ' '.join(c.client_command('client.composer',
            {'action': 'edit', 'panel': 'p', 'row': 'c', 'text': 'edited'}, {})))
        self.assertIn('newer draft', ' '.join(c.client_command('client.composer',
            {'action': 'edit', 'panel': 'p', 'row': 'c', 'text': 'replace'}, {})))
        observed = []
        c.invoke = lambda *_: observed.append(c.composers[('p', 'c')]['editor'].string()) or ['queued']
        self.assertEqual(c.compose(c.listed[0], ''), ['queued'])
        self.assertEqual(observed, [''])

    def test_compact_hints_and_sort_default_degrade_to_ordinary_readable_controls(self):
        import copy
        panel=copy.deepcopy(PANEL)
        panel.update(compact_header={"title":"Compact catalogue"},compact_facets=True,list_footer=False,
                     list_detail={"requires":["list_detail"]})
        panel["sorts"][0]["default"]=True
        panel["items"][0]["detail_panel"]={"title":"b","title_right":"off","items":[{"text":"More","expanded":False,"children":[{"text":"Compatibility"}]}]}
        c=client(panel)
        lines=c.handle("view p")
        self.assertTrue(any("Show (kind):" in line for line in lines))
        self.assertTrue(any("sort:" in line for line in lines))
        self.assertTrue(any("command  b.cmd" in line for line in lines))
        self.assertNotIn("cannot show","\n".join(lines))
        self.assertEqual(c.listed[0]["item"]["command"],"x")

    def test_spinner_is_an_optional_static_text_fallback(self):
        c = client({'items': [{'text': 'Pi', 'spinner': True, 'badges': [{'text': 'Working', 'spinner': True}]}]})
        lines = '\n'.join(c.handle('view p'))
        self.assertIn('Pi', lines)
        self.assertIn('Working', lines)
        self.assertNotIn('⠋', lines)

    def test_transcript_activity_is_a_selectable_bottom_row_before_input(self):
        import agent_transcript as transcript
        names = transcript.Names({'r': {'name': 'Pi', 'data': {'agent': {
            'lifecycle': 'live', 'state': 'running'}}}}, 'r')
        entities = {('message', 'reply'): (1, {'position': 1, 'role': 'assistant',
                    'final': False, 'content': [{'type': 'text', 'text': 'Newest output'}]})}
        rows = transcript.rows(entities, names)
        c = client({'follow': True, 'items': [
            {'id': 'compose', 'type': 'composer', 'pin': 'bottom', 'placeholder': 'Message Pi',
             'command': 'agents.send'}, *rows]})
        lines = '\n'.join(c.handle('view p'))
        self.assertEqual(lines.count('Writing'), 1)
        self.assertNotIn('Working', lines)
        self.assertLess(lines.index('Newest output'), lines.index('Writing'))
        self.assertLess(lines.index('Writing'), lines.index('Message Pi'))
        listed = [row for row in c.listed if not row.get('bottom')]
        working = [row['item'] for row in listed if row.get('item', {}).get('id', '').startswith('working:')]
        self.assertEqual(len(working), 1, 'the unpinned tail remains a selectable ordinary row')
        self.assertFalse(working[0].get('essential'))

    def test_current_row_has_a_text_marker_without_a_current_badge(self):
        c = client({"items": [
            {"text": "vqro", "style": "bold", "current_when": {"layout": "main"}, "badges": [{"text": "main"}]},
            {"text": "other", "current_when": {"layout": "other"}}]})
        c.ws.entries["layout/main"] = {"view": "p"}
        lines = "\n".join(c.handle("view p"))
        self.assertIn("* vqro  [main]", lines)
        self.assertNotIn("[current]", lines)
        self.assertIn("other", lines)
        self.assertNotIn("* other", lines)
        active = next(line for line in lines.splitlines() if "vqro" in line)
        other = next(line for line in lines.splitlines() if "other" in line)
        self.assertEqual(active.index("vqro"), other.index("other"), "reserved marker cells keep labels stable")

    def test_terminal_command_fallback_is_unknown_not_empty(self):
        c = client({})
        c.ws.entries["view/t"] = {"kind": "terminal", "resource": "r1"}
        for r in ({"argv": None}, {}, {"argv": []}):
            c.ws.resources["r1"] = dict(r, id="r1", state="live")
            expected = "default shell" if r.get("argv") == [] else "unknown command"
            self.assertEqual(c.view_title("t"), expected)
            self.assertIn(expected, c.view_lines("t")[0])

    def test_optional_child_table_keeps_readable_conversation_fallback(self):
        c = client({"title": "Pi", "items": [
            {"type": "text", "text": "Pi · 14:00"},
            {"text": "Activity · 1 tool", "expanded": True,
             "child_table": {"columns": [{"width": 12}, {"width": "fill"}], "max_width": 80},
             "children": [{"text": "✓ read   src/main.rs", "columns": ["read", "src/main.rs"],
                           "copy": "result", "menu": [{"label": "Copy output", "command": "client.copy"}]}]},
            {"type": "text", "text": "Done."}]})
        lines = "\n".join(c.handle("view p"))
        self.assertIn("Pi · 14:00", lines)
        self.assertIn("Activity · 1 tool", lines)
        self.assertIn("✓ read   src/main.rs", lines)
        self.assertIn("Done.", lines)
        self.assertNotIn("cannot show", lines)
        self.assertEqual(next(r for r in c.listed if r["item"].get("copy"))["item"]["copy"], "result")

    def test_facets_sort_and_columns(self):
        c = client(PANEL)
        lines = c.handle("view p")
        self.assertIn("Show (kind): [All 2]*  [command 1]  [view 1]   (facet kind <value|all>)", lines)
        self.assertIn("sort: [0:given]*  [1:name]   (sort <n>)", lines)
        self.assertIn("       kind     name", lines)
        self.assertTrue(any(l.startswith("  1. command  b.cmd") for l in lines), lines)
        lines = c.handle("facet kind view")
        self.assertIn("Show (kind): [All 2]  [command 1]  [view 1]*   (facet kind <value|all>)", lines)
        self.assertEqual([l for l in lines if l.startswith("  1.")], ["  1. view     a-*"])
        c.handle("facet kind all")
        lines = c.handle("sort 1")
        self.assertEqual([l[:12] for l in lines if l[2:4] in ("1.", "2.")], ["  1. view   ", "  2. command"])
        self.assertEqual(c.handle("sort 9"), ["sort 0-1 (0: given order)"])
        self.assertEqual(c.handle("facet nope x"), ["facets here: kind"])


class Cards(unittest.TestCase):
    def test_a_card_is_its_sender_line_and_body_and_keeps_a_frame_only_when_asked(self):
        c = client({"title": "Pi", "items": [
            {"type": "message", "id": "u", "text": "User · 16:42", "body": "hello", "look": "card"},
            {"type": "message", "id": "o", "text": "coord · 16:43", "body": "hi", "look": "card", "frame": True},
            {"type": "message", "id": "f", "text": "framed", "body": "today"}]})
        lines = "\n".join(c.handle("view p")).split("\n")
        self.assertIn("  1. User · 16:42", lines)
        self.assertIn("     hello", lines)
        self.assertIn("  2. ┏━ coord · 16:43", lines)
        self.assertIn("     ┃ hi", lines)
        self.assertIn("  3. ┏━ framed", lines)
        self.assertEqual(sum(l.strip() == "┗━" for l in lines), 2, lines)


class PopupAfterReply(unittest.TestCase):
    def test_a_popup_shows_what_its_command_published_even_before_the_event_arrives(self):
        """settings.open publishes fresh content, then replies with a popup; the view.content event can arrive
        after the reply (and is applied only after the command line). The popup must show the fresh content."""
        c = client({"title": "Settings", "items": [{"text": "stale row", "command": "x"}]})
        c.ws.epoch, c.ws.seq = "e", 5
        c.window = model.Window()
        fresh = {"epoch": "e", "seq": 7, "entries": {"view/p": {"version": 2, "value": {"kind": "panel", "title": "Settings", "items": []}}},
                 "live": {"p": {"items": [{"text": "fresh row", "command": "x"}]}}, "resources": []}
        calls = []

        class Core:
            def call(self, method, params=None):
                calls.append(method)
                if method == "command.invoke":
                    return {"client": {"popup": {"view": "p"}}}
                if method == "workspace.snapshot":
                    return fresh
                raise AssertionError(method)
        c.vqro, c.safe_selected, c.info = Core(), set(), {}
        lines = c.handle("run settings.open")
        self.assertTrue(any("fresh row" in l for l in lines), lines)
        self.assertFalse(any("stale row" in l for l in lines), lines)
        self.assertEqual(calls, ["command.invoke", "workspace.snapshot"])
        # The event that carried the same content arrives late: already covered by the snapshot, so ignored.
        self.assertEqual(c.ws.apply({"epoch": "e", "seq": 6, "type": "view.content", "data": {"view": "p", "content": {"items": [{"text": "stale row"}]}}}), [])
        self.assertEqual(c.ws.live["p"]["items"][0]["text"], "fresh row")

    def test_an_older_snapshot_never_replaces_a_newer_one(self):
        """A background resync's snapshot (seq 6) that returns after a command's refresh (seq 8) is dropped, so the
        popup's fresh content stays (found by the secondary lead's shadow review)."""
        started, release = threading.Event(), threading.Event()

        def snap(seq, label):
            return {"epoch": "e", "seq": seq, "entries": {"view/p": {"version": seq, "value": {"kind": "panel", "items": []}}},
                    "live": {"p": {"items": [{"text": label, "command": "x"}]}}, "resources": []}

        class Core:
            def call(self, method, params=None):
                if method == "command.invoke":
                    return {"client": {"popup": {"view": "p"}}}
                if method == "workspace.snapshot":
                    if threading.current_thread().name == "old-resync":
                        started.set()
                        self_test.assertTrue(release.wait(5))
                        return snap(6, "older resync content")
                    return snap(8, "fresh post-command content")
                if method == "events.subscribe":
                    return {}
                raise AssertionError(method)
        self_test = self
        c = client({"title": "Settings", "items": [{"text": "initial", "command": "x"}]})
        c.ws.epoch, c.ws.seq = "e", 5
        c.vqro, c.safe_selected, c.info = Core(), set(), {}
        old = threading.Thread(target=c.resync, name="old-resync")
        old.start()
        self.assertTrue(started.wait(5))
        try:
            lines = c.handle("run settings.open")
        finally:
            release.set()
        old.join(5)
        self.assertFalse(old.is_alive())
        self.assertTrue(any("fresh post-command content" in l for l in lines), lines)
        self.assertEqual((c.ws.seq, c.ws.live["p"]["items"][0]["text"]), (8, "fresh post-command content"))
        # A newer epoch (a restarted core) always replaces the cache, whatever its seq.
        c.vqro.call = lambda method, params=None: {"epoch": "f", "seq": 1, "entries": {}, "live": {}, "resources": []}
        c.load_snapshot()
        self.assertEqual((c.ws.epoch, c.ws.seq), ("f", 1))


if __name__ == "__main__":
    unittest.main()
