"""Close ends what it closes (human feedback batch 6): panes.close and tabs.close stop the programs they close, ask
first while something runs, and leave alone what another pane still shows or what has ended. No sockets."""
import unittest

from test_resource_views import load
from vqro_ext import VqroError


def kills(core):
    return [p["resource"] for m, p in core.calls if m == "resource.kill"]


def stops(core):
    return [a["resource"] for m, a in core.calls if m == "agents.stop"]


def mark_once(core, note):
    """Before the first write with `note`, another writer (the tabs extension marking an ended tab) changes the
    layout, so that write's expected version is stale once."""
    apply = core.apply
    def racing(ops, why, *rest, **kw):
        if why == note and not racing.done:
            racing.done = True
            apply([{"op": "set", "key": "layout/main", "value": core.value("layout/main")}], "tabs: ended")
        return apply(ops, why, *rest, **kw)
    racing.done = False
    core.apply = racing


class ClosePane(unittest.TestCase):
    def setUp(self):
        self.module, self.core = load("panes")
        self.core.resources = {
            "r1": {"id": "r1", "kind": "terminal", "argv": ["/usr/bin/zsh"], "state": "live"},
            "r3": {"id": "r3", "kind": "terminal", "argv": ["cargo", "test"], "state": "live"},
            "r4": {"id": "r4", "kind": "terminal", "argv": ["vim"], "state": "finished"},
            "r5": {"id": "r5", "kind": "agent", "name": "Pi", "state": "live", "status": {"state": "working"},
                   "data": {"agent": {"caps": {"agent.stop": {}}, "queue": [{"text": "a"}, {"text": "b"}]}}},
            "r6": {"id": "r6", "kind": "agent", "name": "Codex", "state": "live", "status": {"state": "idle"}, "data": {}},
        }
        views = {"term-r1": "r1", "term-r3": "r3", "term-r4": "r4"}
        self.core.apply([{"op": "set", "key": f"view/{v}", "value": {"kind": "terminal", "resource": r}} for v, r in views.items()]
                        + [{'op':'set','key':'view/agents-'+rid,'value':{'kind':'panel','owner':'agents','resource':rid}} for rid in ('r5','r6')]
                        + [{"op": "set", "key": "layout/main", "value": {"split": "h", "children": [
                            {"view": "term-r1"}, {"view": "term-r3"}, {"view": "term-r4"}, {"view": "agents-r5"}, {"view": "agents-r6"}]}}],
                       "fixture")

    def close(self, index, view, **args):
        ctx = {"layout": "main", "layout_version": self.core.version("layout/main"), "path": [index], "view": view}
        return self.module["close"](dict(args, context=ctx))

    def views(self):
        return [c["view"] for c in self.core.value("layout/main")["children"]]

    def test_a_plain_shell_stops_and_closes_without_asking(self):
        self.assertIsNone(self.close(0, "term-r1"))
        self.assertEqual(kills(self.core), ["r1"])
        self.assertNotIn("term-r1", self.views())

    def test_a_running_program_asks_first_then_each_choice_does_what_it_says(self):
        reply = self.close(1, "term-r3")
        self.assertEqual(reply, {"client": {"popup": {"view": "panes.close-confirm", "width": 64, "reveal": "close-cancel"}}})
        self.assertEqual((kills(self.core), self.views()[1]), ([], "term-r3"), "asking changes nothing")
        popup = self.core.live["panes.close-confirm"]
        self.assertEqual(popup["title"], "Close pane?")
        self.assertEqual(popup["items"][0]["text"], "cargo is still running.")
        choices = {i["text"]: i["args"] for i in popup["items"] if "command" in i}
        self.assertEqual(list(choices), ["Cancel", "Keep it running, close the pane", "Close and stop it"])
        self.assertTrue(all("input" not in i for i in popup["items"]), "mouse-only")
        self.assertEqual(self.close(1, "term-r3", **choices["Cancel"]), {"client": {"close": True}})
        self.assertEqual((kills(self.core), self.views()[1]), ([], "term-r3"))
        self.assertEqual(self.close(1, "term-r3", **choices["Keep it running, close the pane"]), {"client": {"close": True}})
        self.assertEqual(kills(self.core), [])
        self.assertNotIn("term-r3", self.views())

    def test_stop_and_close(self):
        self.close(1, "term-r3")
        self.assertEqual(self.close(1, "term-r3", stop=True), {"client": {"close": True}})
        self.assertEqual(kills(self.core), ["r3"])
        self.assertNotIn("term-r3", self.views())

    def test_a_layout_change_from_the_stop_itself_does_not_make_the_close_conflict(self):
        # Gate-found (e2e-agent-stop): killing the program makes the tabs extension mark its tab ended, a layout write
        # between the caller's version and this close.
        # The exit is seen later: the tabs extension's write lands between this close reading the layout and writing.
        mark_once(self.core, "panes: close")
        self.assertIsNone(self.close(0, "term-r1"))
        self.assertEqual(kills(self.core), ["r1"])
        self.assertNotIn("term-r1", self.views())

    def test_an_ended_program_just_closes(self):
        self.assertIsNone(self.close(2, "term-r4"))
        self.assertEqual(kills(self.core), [])
        self.assertNotIn("term-r4", self.views())

    def test_a_program_another_pane_shows_keeps_running(self):
        self.core.apply([{"op": "set", "key": "layout/other", "value": {"view": "term-r3"}}], "fixture")
        self.assertIsNone(self.close(1, "term-r3"), "no question: it stays shown elsewhere")
        self.assertEqual(kills(self.core), [])

    def test_busy_agents_ask_in_the_agreed_words_and_stop_through_the_agents_extension(self):
        # agent-standard-coord's wording; the human's choice (a): only busy agents ask.
        reply = self.close(3, "agents-r5")
        self.assertIn("popup", reply["client"])
        popup = self.core.live["panes.close-confirm"]
        self.assertEqual(popup["items"][0]["text"], "Pi r5 is working on a reply. Closing stops it; 2 queued messages will not be sent.")
        self.assertEqual([i["text"] for i in popup["items"] if "command" in i], ["Cancel", "Keep running, just close the pane", "Stop and close"])
        self.close(3, "agents-r5", stop=True)
        self.assertEqual([a for m, a in self.core.calls if m == "agents.stop"], [{"resource": "r5", "confirm": True, "how": "auto"}])
        # The human's choice (a): an idle agent stops and closes without asking.
        self.assertIsNone(self.close(3, "agents-r6"), "after r5's pane closed, r6's is the fourth")
        self.assertEqual(stops(self.core), ["r5", "r6"])
        self.core.resources["r6"]["status"]["state"] = "blocked"
        self.core.apply([{'op':'set','key':'view/agents-r6','value':{'kind':'panel','owner':'agents','resource':'r6'}},
                         {"op": "set", "key": "layout/main", "value": {"split": "h", "children": [{"view": "term-r1"}, {"view": "agents-r6"}]}}], "fixture")
        self.close(1, "agents-r6")
        self.assertEqual(self.core.live["panes.close-confirm"]["items"][0]["text"],
                         "Codex r6 is blocked. Closing stops it. vqro will kill its terminal.", "no graceful stop declared")

    def test_a_program_that_will_not_stop_keeps_its_pane_and_says_why(self):
        def refuse(name, args=None):
            self.core.calls.append((name, args))
            raise VqroError("no graceful stop", "unsupported")
        self.core.invoke = refuse
        reply = self.close(4, "agents-r6", stop=True)
        self.assertIn("popup", reply["client"])
        self.assertIn("agents-r6", self.views())
        items = self.core.live["panes.close-confirm"]["items"]
        self.assertEqual(items[0]["text"], "Couldn't stop it: no graceful stop")
        self.assertEqual([i["text"] for i in items if "command" in i], ["Cancel", "Keep running, just close the pane"])


class CloseTab(unittest.TestCase):
    def setUp(self):
        self.module, self.core = load("tabs")
        self.core.resources = {
            "r1": {"id": "r1", "kind": "terminal", "argv": ["bash"], "state": "live"},
            "r3": {"id": "r3", "kind": "terminal", "argv": ["cargo", "test"], "state": "live"},
            "r8": {"id": "r8", "kind": "terminal", "argv": ["bash"], "state": "live"},
        }
        self.core.apply([{"op": "set", "key": f"view/term-{r}", "value": {"kind": "terminal", "resource": r}} for r in ("r1", "r3", "r8")]
                        + [{"op": "set", "key": "layout/main", "value": {"tabs": [
                            {"title": "build", "node": {"split": "h", "children": [{"view": "term-r1"}, {"view": "term-r3"}]}},
                            {"title": "edit", "node": {"view": "term-r8"}}], "active": 0}}], "fixture")

    def close(self, **args):
        ctx = {"layout": "main", "layout_version": self.core.version("layout/main"), "tab_path": [], "tab_index": 0}
        return self.module["close_tab"](dict(args, context=ctx))

    def bridge_fixture(self, module_name='tabs', agent_layout='layout/main', paused=False):
        self.module, self.core = load(module_name)
        self.core.resources['r1']['argv'] = ['vqro-bridge-pi']
        self.core.resources['r2']['host'] = 'r1'
        self.core.apply([
            {'op': 'set', 'key': 'view/term-r1', 'value': {'kind': 'terminal', 'resource': 'r1'}},
            {'op': 'set', 'key': 'view/agents-r2', 'value': {
                'kind': 'panel', 'owner': 'agents', 'resource': 'r2', 'publication_paused': paused}},
            {'op': 'set', 'key': 'layout/main', 'value': {'tabs': [
                {'title': 'bridge', 'node': {'view': 'term-r1'}},
                {'title': 'agent', 'node': {'view': 'agents-r2' if agent_layout == 'layout/main' else 'other'}}], 'active': 0}},
        ], 'bridge fixture')
        if agent_layout != 'layout/main':
            self.core.apply([{'op': 'set', 'key': agent_layout, 'value': {'view': 'agents-r2'}}], 'other workspace')

    def test_bridge_tab_close_preserves_agent_shown_in_any_workspace(self):
        for layout in ('layout/main', 'layout/other'):
            for confirmed in (False, True):
                with self.subTest(layout=layout, confirmed=confirmed):
                    self.bridge_fixture(agent_layout=layout)
                    reply = self.close(stop=confirmed)
                    self.assertNotIn('popup', (reply or {}).get('client', {}))
                    self.assertEqual(kills(self.core), [])
                    self.assertEqual(stops(self.core), [])
                    self.assertEqual(len(self.core.value('layout/main')['tabs']), 1)

    def test_bridge_pane_close_preserves_visible_agent(self):
        self.bridge_fixture(module_name='panes', agent_layout='layout/other')
        reply = self.module['close']({'stop': True, 'context': {
            'layout': 'main', 'layout_version': self.core.version('layout/main'),
            'path': [0], 'view': 'term-r1'}})
        self.assertEqual(kills(self.core), [])
        self.assertEqual(stops(self.core), [])
        self.assertNotIn('popup', (reply or {}).get('client', {}))

    def test_bridge_close_hides_even_without_an_active_agent_panel(self):
        for name in ('tabs', 'panes'):
            for state in ('unplaced', 'paused', 'unavailable', 'finished'):
                with self.subTest(extension=name, state=state):
                    self.bridge_fixture(module_name=name, paused=state == 'paused')
                    if state == 'unplaced':
                        self.core.apply([{'op': 'delete', 'key': 'view/agents-r2'},
                            {'op': 'set', 'key': 'layout/main', 'value': {'tabs': [
                                {'title': 'bridge', 'node': {'view': 'term-r1'}},
                                {'title': 'other', 'node': {'view': 'other'}}], 'active': 0}}], 'unplace')
                    elif state == 'unavailable':
                        self.core.resources['r2']['available'] = False
                    elif state == 'finished':
                        self.core.resources['r2']['state'] = 'finished'
                    original_agent = self.core.resources['r2'].copy()
                    if name == 'tabs':
                        reply = self.close(stop=True)
                    else:
                        reply = self.module['close']({'stop': True, 'context': {
                            'layout': 'main', 'layout_version': self.core.version('layout/main'),
                            'path': [0], 'view': 'term-r1'}})
                    self.assertNotIn('popup', (reply or {}).get('client', {}))
                    self.assertEqual(kills(self.core), [])
                    self.assertEqual(stops(self.core), [])
                    self.assertEqual(self.core.resources['r2'], original_agent)
                    self.assertNotIn('term-r1', str(self.core.value('layout/main')))

    def test_bridge_pane_close_with_ask_still_only_hides(self):
        self.bridge_fixture(module_name='panes', agent_layout='layout/other')
        reply = self.module['close']({'ask': True, 'context': {
            'layout': 'main', 'layout_version': self.core.version('layout/main'),
            'path': [0], 'view': 'term-r1'}})
        self.assertNotIn('popup', (reply or {}).get('client', {}))
        self.assertEqual(kills(self.core), [])
        self.assertNotIn('term-r1', str(self.core.value('layout/main')))

    def test_explicit_bridge_marker_protects_host_before_agent_registration(self):
        self.bridge_fixture()
        self.core.resources.pop('r2')
        self.core.resources['r1']['bridge'] = True
        reply = self.close(stop=True)
        self.assertNotIn('popup', (reply or {}).get('client', {}))
        self.assertEqual(kills(self.core), [])

    def test_a_bridge_like_name_without_a_known_agent_is_an_ordinary_program(self):
        self.bridge_fixture()
        self.core.resources.pop('r2')
        self.assertIn('popup', self.close()['client'])
        self.close(stop=True)
        self.assertEqual(kills(self.core), ['r1'])

    def test_one_popup_lists_what_runs_and_stop_ends_every_program(self):
        reply = self.close()
        self.assertEqual(reply, {"client": {"popup": {"view": "tabs.close-confirm", "width": 64, "reveal": "close-cancel"}}})
        popup = self.core.live["tabs.close-confirm"]
        self.assertEqual(popup["title"], 'Close tab "build"?')
        text = [i['text'] for i in popup['items'] if 'command' not in i]
        self.assertIn('stop r1, r3', text[0])
        self.assertIn('Cancel keeps this tab', text[1])
        self.assertEqual(text[2:], ['cargo is still running.'])
        self.assertEqual(kills(self.core), [])
        self.close(stop=True)
        self.assertEqual(sorted(kills(self.core)), ["r1", "r3"])
        self.assertEqual([t["title"] for t in self.core.value("layout/main")["tabs"]], ["edit"])

    def test_a_layout_change_from_the_stops_does_not_make_the_close_conflict(self):
        mark_once(self.core, "tabs: close")
        self.close(stop=True)
        self.assertEqual([t["title"] for t in self.core.value("layout/main")["tabs"]], ["edit"])

    def test_a_single_running_program_uses_singular_actions_and_defaults_to_cancel(self):
        self.core.resources['r1']['state'] = 'finished'
        self.close()
        actions = [row['text'] for row in self.core.live['tabs.close-confirm']['items'] if 'command' in row]
        self.assertEqual(actions, ['Cancel', 'Keep it running, close the tab', 'Close and stop it'])

    def test_multiple_running_programs_use_plural_actions_and_default_to_cancel(self):
        self.close()
        actions = [row['text'] for row in self.core.live['tabs.close-confirm']['items'] if 'command' in row]
        self.assertEqual(actions, ['Cancel', 'Keep them running, close the tab', 'Close and stop them'])

    def test_keep_closes_the_tab_and_leaves_its_programs_running(self):
        self.close(keep=True)
        self.assertEqual(kills(self.core), [])
        self.assertEqual([t["title"] for t in self.core.value("layout/main")["tabs"]], ["edit"])

    def test_a_tab_of_plain_shells_asks_before_stopping_them(self):
        self.core.resources["r3"]["state"] = "finished"
        self.assertIn('popup', self.close()['client'])
        self.assertEqual(kills(self.core), [])
        self.close(stop=True)
        self.assertEqual(kills(self.core), ["r1"], "the ended program is left alone")


if __name__ == "__main__":
    unittest.main()
