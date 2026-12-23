"""Membership plans commit against the exact list snapshot, never a later cache version.

The plan-before-save injection is adapted from rev-cli/workspace_probes.py. It forwards
snapshot-fence kwargs and exercises the real retry loop, including strict only_this.
"""
import copy
import inspect
import json
import types
import unittest
from unittest import mock

import test_workspace_remove as fixture
from test_workspace_tabs import VqroError, vqro_ext


class WorkspaceListFence(unittest.TestCase):
    def setUp(self):
        fixture.WorkspaceRemove.setUp(self)
        # Exercise the real conflict/reload/recompute loop, not Core's one-call stand-in.
        self.core.retrying = types.MethodType(vqro_ext.Extension.retrying, self.core)

    git = fixture.WorkspaceRemove.git
    scan = fixture.WorkspaceRemove.scan
    layouts = fixture.WorkspaceRemove.layouts
    remove = fixture.WorkspaceRemove.remove

    def inject_before_save(self, concurrent_items):
        namespace = self.core.handlers["workspaces.remove"].__globals__
        save = namespace["save"]
        injected = []

        def save_after_new_listing(items, note, extra=(), **kwargs):
            if not injected:
                injected.append(True)
                self.core.apply([{"op": "set", "key": self.ws["LIST"],
                                  "value": {"items": concurrent_items}}], "concurrent membership")
            return save(items, note, extra, **kwargs)
        return mock.patch.dict(namespace, {"save": save_after_new_listing}), injected

    def test_new_remaining_owner_after_plan_preserves_its_listing_and_all_layouts(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        before = copy.deepcopy(self.core.entries)
        patch, injected = self.inject_before_save([{"path": str(self.repo)}, {"path": str(self.node)}])
        with patch:
            self.remove(self.repo, confirm=True)
        self.assertTrue(injected)
        self.assertEqual(self.core.value(self.ws["LIST"])["items"], [{"path": str(self.node)}])
        for key, value in before.items():
            if key.startswith(("layout/", "doc/layout/", "view/")):
                self.assertEqual(self.core.entries.get(key), value, key)

    def test_guarded_only_this_never_loses_a_concurrent_other_listing(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.core._command_context.interaction = 'script'
        with self.assertRaises(VqroError) as refusal:
            self.remove(self.repo)
        alternative = json.loads(refusal.exception.data['next']['argv'][-1])
        self.assertTrue(alternative['only_this'])
        before = copy.deepcopy(self.core.entries)
        resources = copy.deepcopy(self.core.resources)
        concurrent = [{'path':str(self.repo)}, {'path':str(self.node)}]
        patch, injected = self.inject_before_save(concurrent)
        caught = None
        with patch:
            try:
                self.core.handlers['workspaces.remove'](alternative)
            except VqroError as error:
                caught = error
        self.assertTrue(injected)
        self.assertEqual(self.core.value(self.ws['LIST'])['items'], concurrent)
        self.assertIsNotNone(caught, 'observed alternative must refuse the changed membership')
        self.assertEqual(caught.kind, 'conflict')
        self.assertEqual(self.core.resources, resources)
        for key, entry in before.items():
            if key != self.ws['LIST']:
                self.assertEqual(self.core.entries.get(key), entry, key)

    def test_observed_confirmation_refuses_after_a_membership_race_without_any_deletes(self):
        self.scan(self.repo)
        self.layouts(self.repo, self.node, self.models)
        self.remove(self.repo)
        confirmed = self.core.live[self.ws["REMOVE_CONFIRM"]]["items"][-1]["args"]
        before = copy.deepcopy(self.core.entries)
        patch, injected = self.inject_before_save([{"path": str(self.repo)}, {"path": str(self.node)}])
        with patch, self.assertRaises(VqroError) as caught:
            self.core.handlers["workspaces.remove"](confirmed)
        self.assertTrue(injected)
        self.assertEqual(caught.exception.kind, "conflict")
        self.assertEqual(str(caught.exception), "the workspace list changed; nothing removed — next: try again")
        for key, value in before.items():
            if key != self.ws["LIST"]:
                self.assertEqual(self.core.entries.get(key), value, key)
        self.assertEqual(self.core.value(self.ws["LIST"])["items"], [
            {"path": str(self.repo)}, {"path": str(self.node)}])

    def test_add_preserves_a_concurrently_added_other_listing(self):
        self.scan(self.repo)
        incoming, other = self.root / "incoming", self.root / "other"
        incoming.mkdir()
        other.mkdir()
        patch, injected = self.inject_before_save([{"path": str(self.repo)}, {"path": str(other)}])
        with patch:
            self.core.handlers["workspaces.add"]({"path": str(incoming)})
        self.assertTrue(injected)
        self.assertEqual(self.core.value(self.ws["LIST"])["items"], [
            {"path": str(self.repo)}, {"path": str(other)}, {"path": str(incoming)}])

    def test_save_requires_explicit_snapshot_expect_without_a_late_version_lookup(self):
        self.scan(self.repo)
        items, version = self.ws["membership_snapshot"]()
        parameter = inspect.signature(self.ws["save"]).parameters["expect"]
        self.assertEqual(parameter.kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertIs(parameter.default, inspect.Parameter.empty)
        with self.assertRaises(TypeError):
            self.ws["save"](items, "missing fence")
        for invalid in (None, True, -1, "1"):
            with self.subTest(expect=invalid), self.assertRaises(TypeError):
                self.ws["save"](items, "invalid fence", expect=invalid)
        with mock.patch.object(self.core, "version", side_effect=AssertionError("late version lookup")):
            self.ws["save"](items, "explicit fence", expect=version)

    def test_snapshot_is_a_deep_copy_and_stale_save_cannot_overwrite_new_membership(self):
        self.scan(self.repo)
        before = copy.deepcopy(self.core.value(self.ws["LIST"]))
        items, version = self.ws["membership_snapshot"]()
        items[0]["name"] = "local edit"
        self.assertEqual(self.core.value(self.ws["LIST"]), before)
        newer = [{"path": str(self.repo)}, {"path": str(self.node)}]
        self.core.apply([{"op": "set", "key": self.ws["LIST"], "value": {"items": newer}}], "new owner")
        with self.assertRaises(VqroError) as caught:
            self.ws["save"](items, "stale plan", expect=version)
        self.assertEqual(caught.exception.kind, "conflict")
        self.assertEqual(self.core.value(self.ws["LIST"]), {"items": newer})


if __name__ == "__main__":
    unittest.main()
