"""Receipt/cache separation and actual launcher subscription regressions."""
import copy
import importlib
import threading
import types
import unittest
from unittest.mock import patch

from test_agent_launch_events import EventCore
from codex import Codex
import agent_launch_wait as waiting
from vqro_ext import Extension, VqroError


class LifecycleTests(unittest.TestCase):
    def test_delayed_delete_events_do_not_resurrect_confirmed_membership(self):
        with patch.object(waiting, 'LIMIT', 2):
            core = EventCore()
            Codex(core)
            manager = core._agent_launches
            store, deleted = {}, threading.Event()
            original_apply, original_call, original_invoke = core.apply, core.call, core.invoke
            def apply(ops, note, **kwargs):
                if not all(op['key'].startswith(waiting.PREFIX) for op in ops):
                    return original_apply(ops, note, **kwargs)
                for op in ops:
                    key = op['key']
                    if op['op'] == 'set':
                        original_apply([op], note, **kwargs)
                        store[key] = copy.deepcopy(core.entries[key])
                    else:
                        row = store.get(key)
                        if row is None or row['version'] != op['expect']:
                            raise VqroError('stale deletion CAS', 'conflict')
                        store.pop(key)
                        deleted.set()
                        # Successful write receipt, but DELIBERATELY no cache
                        # mutation/event until this test's explicit release.
                return {}
            def call(method, args=None):
                if method == 'workspace.get' and (args or {}).get('key', '').startswith(waiting.PREFIX):
                    return copy.deepcopy(store.get(args['key']))
                return original_call(method, args)
            def invoke(name, args=None, **kwargs):
                if name == 'coord.request_route' and args.get('action') == 'initialize':
                    if not core.index_published.wait(5):
                        raise AssertionError('publication barrier was not released')
                return original_invoke(name, args, **kwargs)
            with patch.object(core, 'apply', side_effect=apply), patch.object(core, 'call', side_effect=call), \
                 patch.object(core, 'invoke', side_effect=invoke):
                core.before_spawn_reply = core.register_agent
                for index in range(6):
                    host = 'late-delete-' + str(index)
                    core.host.update(id=host, backend_ref=host, incarnation='inc-' + str(index))
                    core.agent_id = 'agent-' + str(index)
                    core.index_published.clear()
                    deleted.clear()
                    answer = core.handlers['codex.new']({})
                    self.assertTrue(answer['ready'], answer)
                    self.assertTrue(deleted.wait(5))
                    with manager.changed:
                        self.assertTrue(manager.changed.wait_for(lambda: host not in manager.retiring, 5))
                    self.assertIn(waiting.PREFIX + host, core.entries, 'cache still precedes the deletion event')
                    manager.reconcile()  # unrelated wake while the old locator is still cached
                    core.emit('entries', {'changes': [{'key': waiting.PREFIX + host, 'value': None}]})
                    manager.reconcile()
                    for name in ('records', 'completed', 'tickets', 'retiring', 'index_pending', 'index_confirmed', 'index_gone'):
                        self.assertLessEqual(len(getattr(manager, name)), 2, name)
                self.assertEqual(manager.index_confirmed, set())
                self.assertEqual(store, {})

    def test_hint_dispatch_precedes_publication_and_late_locator_is_cleaned(self):
        core = EventCore()
        Codex(core)
        manager = core._agent_launches
        entered, release = threading.Event(), threading.Event()
        original_apply, original_invoke = core.apply, core.invoke
        key = waiting.PREFIX + 'r1'
        def apply(ops, note, **kwargs):
            if any(op['key'] == key and op['op'] == 'set' for op in ops):
                entered.set()
                if not release.wait(5):
                    raise AssertionError('publication release barrier was not opened')
            return original_apply(ops, note, **kwargs)
        def invoke(name, args=None, **kwargs):
            if name == 'codex.finish_launch':
                self.assertIsNone(core.value(key), 'dispatch must work before the locator is published')
                self.assertEqual(kwargs.get('owner'), 'ext:codex')
                release.set()
            return original_invoke(name, args, **kwargs)
        with patch.object(core, 'apply', side_effect=apply), patch.object(core, 'invoke', side_effect=invoke):
            core.command_deadline = lambda **_: waiting.time.monotonic() + 5
            starting = core.handlers['codex.new']({})
            del core.command_deadline
            self.assertEqual(starting['state'], 'starting')
            self.assertTrue(entered.wait(5))
            core.register_agent()
            try:
                finished = waiting.finish(core, starting['finish_launch']['args'])
                self.assertTrue(finished['ready'], finished)
            finally:
                release.set()
            with manager.changed:
                self.assertTrue(manager.changed.wait_for(lambda: 'r1' not in manager.retiring, 5))
            self.assertIsNone(core.value(key))
            sessions = [args for method, args in core.calls if method == 'resource.invoke' and args.get('op') == 'agent.session']
            self.assertEqual(len(sessions), 1)

    def test_delayed_starting_notice_is_labeled_as_a_reply_observation(self):
        core = EventCore()
        Codex(core)
        entered, release, delivered = threading.Event(), threading.Event(), threading.Event()
        original_notify = core.notify
        def notify(text, style=None):
            if 'starting:' in text and threading.current_thread() is not threading.main_thread():
                entered.set()
                if not release.wait(5):
                    raise AssertionError('delayed notification release barrier was not opened')
                original_notify(text, style)
                delivered.set()
            else:
                original_notify(text, style)
        with patch.object(core, 'notify', side_effect=notify):
            core.command_deadline = lambda **_: waiting.time.monotonic() + 5
            starting = core.handlers['codex.new']({})
            del core.command_deadline
            self.assertTrue(entered.wait(5), 'notification reply is withheld, not the command reply')
            core.register_agent()
            try:
                finished = waiting.finish(core, starting['finish_launch']['args'])
                self.assertTrue(finished['ready'], finished)
            finally:
                release.set()
            self.assertTrue(delivered.wait(5))
            notices = [text for text, _ in core.notices if 'starting:' in text]
            self.assertTrue(notices and all(text.startswith('Launch reply observation: ') for text in notices), notices)

    def test_real_launcher_subscriptions_deliver_positive_inventory_evidence(self):
        class Subscribed(Exception): pass
        for name, module_name in (('pi', 'pi'), ('codex', 'codex'), ('claude-code', 'claude_code')):
            with self.subTest(launcher=name):
                core, captured = EventCore(), {}
                core.name = name
                host = dict(core.host)
                key = waiting.PREFIX + host['id']
                core.entries[key] = {'version': 1, 'value': {'host': waiting.identity(host),
                    'launcher': name, 'command': name + '.finish_launch'}}
                core.providers['fixture'] = {'connected': True, 'synced': False}
                original = core.call
                def call(method, args=None):
                    if method == 'command.register':
                        return {}
                    if method == 'events.subscribe':
                        captured.update(args)
                        raise Subscribed()
                    return original(method, args)
                def extension(actual_name, *, event_types=None, **kwargs):
                    self.assertEqual(actual_name, name)
                    core.event_types, core.view_content = event_types, None
                    core.run = types.MethodType(Extension.run, core)
                    return core
                module = importlib.import_module(module_name)
                with patch.object(core, 'call', side_effect=call), patch.object(module, 'Extension', side_effect=extension):
                    with self.assertRaises(Subscribed):
                        module.main()
                manager = core._agent_launches
                manager.reconcile()  # unknown inventory must retain the old row
                self.assertIsNotNone(core.value(key))
                # Deliver only what the REAL Extension.run() subscribed to.
                if 'provider' in captured.get('types', []):
                    core.emit('provider', {'name': 'fixture', 'state': {'connected': True, 'synced': True}})
                self.assertTrue(core.index_deleted.wait(5), (name, captured))
                self.assertIsNone(core.value(key))
                self.assertFalse(any(method in ('resource.spawn', 'resource.invoke') for method, _ in core.calls))


if __name__ == '__main__':
    unittest.main()
