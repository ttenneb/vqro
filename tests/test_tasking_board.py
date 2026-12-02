"""Generic board content only; canonical authority and native runtime remain separate."""
import copy
import types
import unittest
import test_tasking_lifecycle as lifecycle
from tasking_board import TaskBoard, json_rows, literal
import test_tasking_service as glue


class BoardExtension:
    def __init__(self):
        self.handlers, self.contributions, self.published, self.listeners, self.logs = {}, [], [], [], []
    def command(self, name, title):
        def register(callback):
            self.handlers[name] = callback
            return callback
        return register
    def on_event(self, callback):
        self.listeners.append(callback)
    def contribute(self, values):
        self.contributions.append(copy.deepcopy(values))
    def publish(self, view, values):
        self.published.append((view, copy.deepcopy(values)))
    def log(self, *values):
        self.logs.append(values)


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.w = lifecycle.LifecycleTests()
        self.w.setUp()
        self.ext = BoardExtension()
        self.service = types.SimpleNamespace(ext=self.ext, model=self.w.tasks,
            dispatch=lambda command, args: self.w.engine.status() if command == "status" else self.w.tasks.inspect(args["id"]))
        self.board = TaskBoard(self.service)

    @staticmethod
    def task_rows(content):
        return [item for item in content["items"] if str(item.get("id", "")).startswith("task/")]

    def test_registration_has_no_writes_and_ui_uses_public_owned_view(self):
        self.assertEqual(set(self.ext.handlers), {"tasking.open", "tasking.inspect"})
        self.assertEqual(self.ext.contributions, [])
        self.assertEqual(self.ext.published, [])
        self.board.install()
        self.assertTrue(self.board.ready)
        self.assertEqual(set(self.ext.contributions[0]), {"view/tasking", "view/tasking-detail", "menu/tasking"})
        result = self.board.open({})
        self.assertEqual(result["client"]["popup"]["view"], "tasking")

    def test_render_is_read_only_and_rendered_intent_is_stable_not_retried(self):
        self.w.create("one")
        before = self.w.engine.store.view()
        first, second = self.board.content(), self.board.content()
        args = self.task_rows(first)[0]["menu"][0]["args"]
        self.assertEqual(args, self.task_rows(second)[0]["menu"][0]["args"])
        self.assertEqual(self.w.engine.store.view(), before)
        # An independent explicit claim wins first; an old rendered click must
        # conflict, not mint a new op/token or reassign a live worker.
        self.w.action("claim")
        task_before = copy.deepcopy(self.w.row("one"))
        self.w.rejects("conflict", self.w.tasks.run, "claim", args, lifecycle.WORKER)
        self.assertEqual(self.w.row("one"), task_before)

    def test_native_references_do_not_accept_and_exact_reports_are_visible(self):
        self.w.create("one", native_refs=[{"provenance": "asserted", "state": "completed"}])
        before = self.w.engine.store.view()
        content = literal(self.board.content())
        self.assertIn("not completion", content)
        self.assertIn("Exact reports/artifact manifests", content)
        self.assertEqual(self.w.row("one")["value"]["state"], "open")
        self.assertEqual(self.w.engine.store.view(), before)

    def test_history_warning_preserves_accepted_state_and_exact_accept_action(self):
        self.w.complete("one")
        self.w.create("consumer", blocked_by=["one"])
        self.w.action("claim", "consumer")
        self.w.submit("consumer")
        row = next(row for row in self.task_rows(self.board.content()) if row["id"].endswith(lifecycle.digest("consumer")))
        accept = next(action for action in row["menu"] if action["command"] == "tasking.decide")
        self.assertEqual(accept["args"]["candidate"], self.w.row("consumer")["value"]["candidate"])
        self.assertNotIn("override", accept["args"])
        self.w.action("decide", "consumer", lifecycle.REVIEWER, action="accept", reason="Reviewed exact source")
        self.w.action("close", who=lifecycle.OWNER, action="reopen", reason="Explicit new upstream work")
        before = self.w.engine.store.view()
        self.assertIn('historical_dependency_warning', literal(self.board.content()))
        self.assertEqual(self.w.row("consumer")["value"]["state"], "accepted")
        self.assertEqual(self.w.engine.store.view(), before)

    def test_pagination_and_stale_revision_never_become_false_empty(self):
        for n in range(10):
            self.w.create("task-" + str(n))
        content = self.board.content()
        next_row = next(item for item in content["items"] if item.get("text") == "Next bounded page (not all-clear)")
        self.assertEqual(len(self.task_rows(content)), 8)
        self.board.query = next_row["args"]
        self.w.create("new")
        stale = self.board.content()
        self.assertIn("Page unavailable/stale", literal(stale))
        self.assertNotIn("No matching rows", literal(stale))
        self.assertLess(len(literal(stale).encode()), 200 * 1024)

    def test_plain_client_inspection_is_exact_and_stale_inspection_offers_no_actions(self):
        self.w.create("one")
        version = self.w.row("one")["version"]
        result = self.board.inspect({"id": "one", "expect": version})
        self.assertEqual(result["client"]["popup"]["view"], "tasking-detail")
        self.assertIn("Canonical JSON", literal(self.ext.published[-1]))
        self.w.action("claim")
        self.board.inspect({"id": "one", "expect": version})
        content = self.ext.published[-1][1]
        self.assertIn("unavailable/changed", content["title"])
        self.assertFalse(any(item.get("type") == "chips" for item in content["items"]))

    def test_canonical_json_is_segmented_below_client_text_bound_without_loss(self):
        value = {"untrusted": chr(27) + "é" * 5000}
        rows = json_rows("Exact JSON", value)
        self.assertTrue(all(len(row["text"]) < 8192 for row in rows))
        restored = "".join(row["text"].split(": ", 1)[1] for row in rows)
        self.assertEqual(restored, literal(value))
        self.assertNotIn(chr(27), restored)

    def test_failure_of_board_cannot_prevent_canonical_task_commands(self):
        f = glue.ServiceTests()
        f.setUp()
        f.service.board = types.SimpleNamespace(refresh=lambda: (_ for _ in ()).throw(RuntimeError("broken view")), ready=False, error="broken")
        f.service.bootstrap()
        self.assertTrue(f.callback("status", {})["available"])
        self.assertFalse(f.callback("status", {})["board"]["ready"])
        self.assertTrue(f.ext.logs)
        f.ext.vqro._command_context.invocation = "private-live-proof"
        status = f.callback("status", {})
        result = f.callback("create", {"op": status["epoch"] + ":create", "submission": status["epoch"] + ":submission",
                 "project": "p", "id": "one", "title": "Still usable", "owner": "p:owner", "reviewer": "p:owner", "graph": status["graph"]})
        self.assertEqual(result["state"], "open")
        self.assertIsNotNone(f.callback("get", {"id": "one"})["entry"])


if __name__ == "__main__":
    unittest.main()
