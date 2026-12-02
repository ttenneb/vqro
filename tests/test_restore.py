"""Shell restore policy: fake public surface only, no terminal input or external effects."""
import copy
import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

EXT = Path(os.environ.get("VQRO_TEST_EXTENSIONS_DIR", Path(__file__).resolve().parents[1] / "extensions"))
sys.path.insert(0, str(EXT))
from vqro_ext import VqroError
from agent_fixture import FakeCore

SOURCE = Path(os.environ.get("RESTORE_SOURCE", str(EXT / "restore.py")))
spec = importlib.util.spec_from_file_location("restore_policy", SOURCE)
restore = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore)


class MemoryRecords:
    def __init__(self):
        self.rows, self.writes = {}, []

    def get(self, view):
        return copy.deepcopy(self.rows.get(restore.PREFIX + view, {}).get("value", {}))

    def put_many(self, changes):
        self.writes.append(copy.deepcopy(changes))
        for view, value in changes.items():
            key = restore.PREFIX + view
            if value is None:
                self.rows.pop(key, None)
            else:
                self.rows[key] = {"version": self.rows.get(key, {}).get("version", 0) + 1, "value": copy.deepcopy(value)}


class Core(FakeCore):
    def __init__(self):
        super().__init__("restore")
        self.epoch, self.degraded = "boot-1", False
        self.providers = {"h": {"name": "h", "role": "backend", "instance": "backend-1", "generation": 1,
                                "connected": True, "synced": True,
                                "capabilities": {"terminal.spawn": {}, "resource.forget": {}}}}
        self.fail_spawn = self.fail_apply = None
        self.spawn_errors = []
        self.before_apply = None
        self.sequence = 20

    def pane(self, view="v", rid="r1", **resource):
        self.entries["view/" + view] = {"version": 1, "value": {"kind": "terminal", "resource": rid, "title": "my pane"}}
        layout = self.entries.setdefault("layout/main", {"version": 1, "value": {"tabs": []}})["value"]
        layout["tabs"].append({"node": {"view": view}})
        self.resources[rid] = dict(id=rid, kind="terminal", provider="h", instance="backend-1", available=True,
                                   state="live", incarnation="born-1", argv=["vim", "file"], cwd=str(Path.home()), data={}, **resource)

    def call(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "resource.spawn":
            if self.spawn_errors:
                raise self.spawn_errors.pop(0)
            if self.fail_spawn:
                raise VqroError("lost reply", self.fail_spawn)
            self.sequence += 1
            rid = "r" + str(self.sequence)
            resource = dict(id=rid, kind="terminal", provider=params.get("provider", "h"), instance="backend-1", available=True,
                            state="live", incarnation="born-" + rid, cwd=params.get("cwd"), argv=["sh"], data={"keep": params.get("keep", False)})
            self.resources[rid] = resource
            return {"outcome": "observed", "resource": copy.deepcopy(resource)}
        if method == "resource.forget":
            self.resources.pop(params["resource"], None)
            return {"outcome": "observed"}
        if method == "workspace.get":
            return copy.deepcopy(self.entries.get(params["key"]))
        if method == "resource.invoke":
            return {"outcome": "observed"}
        raise AssertionError(method)

    def apply(self, ops, note):
        if self.before_apply:
            self.before_apply(self, ops)
        if self.fail_apply:
            raise VqroError("apply refused", self.fail_apply)
        return super().apply(ops, note)


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.ext, self.records, self.now = Core(), MemoryRecords(), 0
        self.ext.pane()
        self.policy = restore.Restore(self.ext, self.records, clock=lambda: self.now)

    def run_pass(self):
        self.policy.pass_once()
        self.now += 2

    def methods(self, method):
        return [p for m, p in self.ext.calls if m == method]

    def end_restart(self):
        self.ext.resources["r1"].update(state="finished", exit={"reason": "stopped_by_restart"})

    def test_finished_by_restart_repoints_once_then_forgets_and_keeps_layout(self):
        self.run_pass()
        layout = copy.deepcopy(self.ext.entries["layout/main"])
        self.end_restart()
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 1)
        self.assertNotIn("argv", self.methods("resource.spawn")[0])
        self.assertEqual(self.ext.value("view/v")["resource"], "r21")
        self.assertEqual(self.ext.value("view/v")["title"], "my pane")
        self.assertEqual(self.ext.entries["layout/main"], layout)
        self.assertEqual(self.methods("resource.forget"), [{"resource": "r1"}])
        self.assertNotIn("v", self.ext.live)
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 1)
        self.assertFalse(any(m.startswith("stream.") for m, _ in self.ext.calls))

    def test_cleanup_failure_after_adoption_stays_quiet(self):
        self.end_restart()
        call = self.ext.call

        def fail_cleanup(method, params):
            if method == "resource.forget":
                raise VqroError("cleanup unknown", "timeout")
            return call(method, params)

        with patch.object(self.ext, "call", side_effect=fail_cleanup):
            self.run_pass()
        self.assertEqual(self.ext.value("view/v")["resource"], "r21")
        self.assertIn("r1", self.ext.resources)
        self.assertFalse(self.records.get("v")["uncertain"])
        self.assertNotIn("v", self.ext.live)

    def test_legacy_success_note_observations_are_discarded(self):
        self.run_pass()
        legacy = self.records.rows[restore.PREFIX + "v"]["value"]
        for field in ("execution", "root_process", "restart", "keep", "argv", "name"):
            legacy[field] = "old observation"
        self.run_pass()
        for field in ("execution", "root_process", "restart", "keep", "argv", "name"):
            self.assertNotIn(field, self.records.get("v"))
        self.assertNotIn("v", self.ext.live)

    def test_user_coded_exit_and_kill_stay_finished(self):
        for reason in ("exited", "killed", "unknown"):
            self.ext.resources["r1"].update(state="finished", exit={"reason": reason})
            self.run_pass()
        self.assertFalse(self.methods("resource.spawn"))
        self.assertEqual(self.ext.value("view/v")["resource"], "r1")

    def test_kept_restart_same_resource_no_notice_and_no_spawn(self):
        self.ext.resources["r1"]["data"] = {"keep": True, "execution": "e1"}
        self.run_pass()
        self.ext.resources["r1"]["data"] = {"keep": True, "execution": "e2", "restart": {"id": "a", "previous_argv": ["vim"]}}
        self.run_pass()
        self.assertFalse(self.methods("resource.spawn"))
        self.assertNotIn("v", self.ext.live)
        self.assertEqual(self.ext.value("view/v")["resource"], "r1")

    def test_execution_change_without_event_stays_quiet(self):
        self.ext.resources["r1"]["data"] = {"keep": True, "execution": "e1"}
        self.run_pass()
        self.ext.resources["r1"]["data"]["execution"] = "e2"
        self.ext.epoch = "boot-2"
        self.run_pass()
        self.assertNotIn("v", self.ext.live)
        self.assertNotIn("execution", self.records.get("v"))

    def test_native_root_process_difference_stays_quiet(self):
        self.ext.resources["r1"]["data"] = {"keep": True, "root_process": "hc-root-process-v1:31"}
        self.run_pass()
        self.ext.epoch = "boot-2"
        self.run_pass()
        self.assertNotIn("v", self.ext.live, "equal process identifier never claims survival or replacement")
        self.ext.resources["r1"]["data"]["root_process"] = "hc-root-process-v1:32"
        self.run_pass()
        self.assertNotIn("v", self.ext.live)
        self.assertNotIn("root_process", self.records.get("v"))

    def test_live_kept_repoint_starts_identity_baseline_without_false_program_end(self):
        for observation, before, after in (("root_process", "hc-root-process-v1:31", "hc-root-process-v1:32"),
                                           ("execution", "e1", "e2")):
            with self.subTest(observation=observation):
                self.setUp()
                self.ext.resources["r1"]["data"] = {"keep": True, observation: before}
                self.run_pass()
                self.ext.resources["r2"] = dict(self.ext.resources["r1"], id="r2", incarnation="born-2", argv=["bash"],
                                                data={"keep": True, observation: after})
                self.ext.apply([{"op": "set", "key": "view/v", "expect": self.ext.version("view/v"),
                                 "value": dict(self.ext.value("view/v"), resource="r2")}], "user repoints to an existing live terminal")
                with patch.object(restore, "MAX_PANES", 1):
                    self.run_pass()
                    self.run_pass()
                self.assertEqual(self.ext.resources["r1"]["state"], "live")
                self.assertEqual(self.ext.resources["r1"]["argv"], ["vim", "file"])
                self.assertNotIn("v", self.ext.live, "a view repoint is neither program exit nor restart evidence")
                self.assertFalse(self.methods("resource.spawn"))
                self.assertEqual(self.records.get("v")["resource"], "r2")
                self.assertEqual(self.records.get("v")["incarnation"], "born-2")
                self.assertNotIn(observation, self.records.get("v"))
                self.assertNotIn("argv", self.records.get("v"))
                self.assertEqual(len(self.records.rows), 1, "existing pane still consumes one record at the bound")

    def test_unknown_recorded_incarnation_starts_fresh_observations(self):
        self.ext.resources["r1"]["data"] = {"keep": True, "root_process": "hc-root-process-v1:31"}
        self.run_pass()
        self.records.rows[restore.PREFIX + "v"]["value"].pop("incarnation")
        self.ext.resources["r1"]["data"]["root_process"] = "hc-root-process-v1:32"
        self.run_pass()
        self.run_pass()
        self.assertNotIn("v", self.ext.live, "without an incarnation the historical observation is not comparable")
        self.assertNotIn("root_process", self.records.get("v"))

    def test_unknown_recorded_incarnation_never_erases_an_uncertain_attempt(self):
        self.run_pass()
        old = self.records.rows[restore.PREFIX + "v"]["value"]
        old.pop("incarnation")
        old["uncertain"] = True
        self.end_restart()
        self.run_pass()
        self.assertFalse(self.methods("resource.spawn"))
        self.assertTrue(self.records.get("v")["uncertain"])

    def test_old_local_execution_format_does_not_compare_to_native_root_process(self):
        self.ext.resources["r1"]["data"] = {"keep": True, "execution": "hc-execution-v1:boot:31:22"}
        self.run_pass()
        self.ext.resources["r1"]["data"] = {"keep": True, "root_process": "hc-root-process-v1:31"}
        self.run_pass()
        self.assertNotIn("v", self.ext.live, "first native observation establishes baseline, not an upgrade notice")

    def test_missing_execution_does_not_invent_restart(self):
        self.ext.resources["r1"]["data"] = {"keep": True}
        self.run_pass()
        self.ext.epoch = "boot-2"
        self.run_pass()
        self.assertNotIn("v", self.ext.live)

    def test_keep_applies_existing_shell_but_not_a_user_native_keep_when_off(self):
        self.ext.providers["h"]["capabilities"]["terminal.keep"] = {}
        self.run_pass()
        self.assertEqual(self.methods("resource.invoke")[0]["args"], {"on": True})
        self.ext.entries[restore.SETTINGS] = {"version": 1, "value": {"enabled": False}}
        self.run_pass()
        self.assertEqual(self.methods("resource.invoke")[-1]["args"], {"on": False})
        self.assertFalse(self.ext.live[restore.PASS_VIEW]["data"]["enabled"])

    def test_backend_wait_clears_when_live_kept_terminal_becomes_agent_owned(self):
        for marker in ("doc/agents/terminals/r1", "doc/agent-restore/views/v"):
            for managed in (False, True):
                with self.subTest(marker=marker, managed=managed):
                    self.setUp()
                    self.ext.providers["h"]["capabilities"]["terminal.keep"] = {}
                    self.ext.resources["r1"]["data"]["keep"] = not managed
                    self.run_pass()
                    self.end_restart()
                    self.ext.providers["h"]["connected"] = False
                    self.run_pass()
                    self.now += 61
                    self.run_pass()
                    self.assertEqual(self.ext.live["v"]["notice"]["text"], "waiting for h")
                    self.ext.providers["h"]["connected"] = True
                    self.ext.resources["r1"].update(state="live", data={"keep": True})
                    self.ext.entries[marker] = {"version": 1, "value": {}}
                    self.run_pass()
                    self.run_pass()
                    self.assertIsNone(self.ext.live["v"]["notice"])
                    self.assertNotIn("v", self.policy.waiting)
                    expected = [{"on": True}, {"on": False}] if managed else []
                    self.assertEqual([call["args"] for call in self.methods("resource.invoke")], expected)
                    self.assertFalse(self.methods("resource.spawn") + self.methods("resource.forget"))

    def test_relinquishing_wait_preserves_failure_notices_and_unknown_fences(self):
        for mode in ("tier1", "reservation", "disabled", "hidden", "panel"):
            for failure in (False, True):
                with self.subTest(mode=mode, failure=failure):
                    self.setUp()
                    self.end_restart()
                    self.ext.fail_spawn = "timeout"
                    self.run_pass()
                    attempts = copy.deepcopy(self.records.get("v")["attempts"])
                    self.policy.waiting["v"] = self.now
                    text = "Restore outcome is unknown; no automatic retry" if failure else "waiting for h"
                    self.policy.note("v", text, True)
                    if mode == "tier1":
                        self.ext.entries["doc/agents/terminals/r1"] = {"version": 1, "value": {}}
                    elif mode == "reservation":
                        self.ext.entries["doc/agent-restore/views/v"] = {"version": 1, "value": {}}
                    elif mode == "disabled":
                        self.ext.entries[restore.SETTINGS] = {"version": 1, "value": {"enabled": False}}
                    elif mode == "hidden":
                        self.ext.entries["layout/main"]["value"] = {"tabs": []}
                    else:
                        self.ext.entries["view/v"]["value"] = {"kind": "panel"}
                    self.run_pass()
                    if failure:
                        self.assertEqual(self.ext.live["v"]["notice"]["text"], text)
                    else:
                        self.assertIsNone(self.ext.live["v"]["notice"])
                    self.assertNotIn("v", self.policy.waiting)
                    self.assertEqual(self.records.get("v")["attempts"], attempts)
                    self.assertEqual(len(self.methods("resource.spawn")), 1, "UNKNOWN effect is never replayed")

    def test_managed_keep_hands_off_once_to_new_agent_ownership(self):
        for marker in ("doc/agents/terminals/r1", "doc/agent-restore/views/v"):
            with self.subTest(marker=marker):
                self.setUp()
                self.ext.providers["h"]["capabilities"]["terminal.keep"] = {}
                self.run_pass()
                self.assertTrue(self.records.get("v")["managed_keep"])
                self.ext.resources["r1"]["data"]["keep"] = True
                self.ext.entries[marker] = {"version": 1, "value": {}}
                self.run_pass()
                self.run_pass()
                self.ext.epoch = "boot-2"
                self.run_pass()
                self.assertEqual([call["args"] for call in self.methods("resource.invoke")], [{"on": True}, {"on": False}])
                self.assertFalse(self.records.get("v")["managed_keep"])
                self.assertEqual(self.records.get("v")["kind"], "agent")
                self.end_restart()
                self.run_pass()
                self.assertFalse(self.methods("resource.spawn") + self.methods("resource.forget"))
                self.assertNotIn("v", self.ext.live)

    def test_agent_handoff_never_changes_keep_restore_did_not_set(self):
        for marker in ("doc/agents/terminals/r1", "doc/agent-restore/views/v"):
            with self.subTest(marker=marker):
                self.setUp()
                self.ext.providers["h"]["capabilities"]["terminal.keep"] = {}
                self.ext.resources["r1"]["data"]["keep"] = True
                self.run_pass()
                self.ext.entries[marker] = {"version": 1, "value": {}}
                self.run_pass()
                self.run_pass()
                self.assertFalse(self.methods("resource.invoke"))
                self.assertFalse(self.records.get("v").get("managed_keep"))

    def test_keep_handoff_failure_is_reported_once_without_retry(self):
        self.ext.providers["h"]["capabilities"]["terminal.keep"] = {}
        self.run_pass()
        self.ext.entries["doc/agents/terminals/r1"] = {"version": 1, "value": {}}
        with patch.object(self.ext, "call", side_effect=VqroError("unknown", "timeout")) as invoke:
            self.run_pass()
            self.run_pass()
            invoke.assert_called_once_with("resource.invoke", {"resource": "r1", "op": "terminal.keep", "args": {"on": False}})
        self.assertEqual(self.ext.live["v"]["notice"]["text"], "Could not change native keep (timeout); no automatic retry")
        self.assertFalse(self.records.get("v")["managed_keep"])
        self.assertEqual(self.records.get("v")["kind"], "agent")
        self.now += 31
        self.run_pass()
        self.assertIsNone(self.ext.live["v"]["notice"])

    def test_keep_handoff_rechecks_current_shown_pane(self):
        self.ext.providers["h"]["capabilities"]["terminal.keep"] = {}
        self.run_pass()
        self.ext.entries["doc/agents/terminals/r1"] = {"version": 1, "value": {}}
        put = self.records.put_many

        def after_claim(changes):
            put(changes)
            if changes.get("v", {}).get("keep_attempt", [])[-1:] == [False]:
                self.ext.entries["layout/main"]["value"] = {"tabs": []}

        with patch.object(self.records, "put_many", side_effect=after_claim):
            self.run_pass()
        self.assertEqual([call["args"] for call in self.methods("resource.invoke")], [{"on": True}])

    def test_agent_seams_never_touch_pane_or_bridge_even_without_facts(self):
        markers = [lambda: self.ext.resources.update(a={"kind": "agent", "host": "r1"}),
                   lambda: self.ext.entries.update({"doc/agents/terminals/r1": {"version": 1, "value": {}}}),
                   lambda: self.ext.live.update({"agents.terminal_status": {"data": {"r1": {"app": "pi"}}}}),
                   lambda: self.ext.entries["view/v"]["value"].update(bridge={"instance": "a", "ref": "agent"}),
                   lambda: self.ext.resources["r1"].update(bridge=True)]
        for mark in markers:
            with self.subTest(mark=mark):
                self.setUp()
                mark()
                self.ext.providers["h"]["capabilities"]["terminal.keep"] = {}
                self.run_pass()
                self.end_restart()
                self.run_pass()
                self.assertFalse(self.methods("resource.spawn") + self.methods("resource.forget") + self.methods("resource.invoke"))
                self.assertEqual(self.records.get("v")["kind"], "agent")
                del self.ext.resources["r1"]
                self.ext.epoch = "boot-2"
                self.run_pass()
                self.assertFalse(self.methods("resource.spawn"))

    def test_slice_three_lookup_is_an_independent_agent_guard(self):
        with patch.object(restore, "agent_restore_views", return_value={"v"}):
            self.end_restart()
            self.run_pass()
        self.assertEqual(self.records.get("v")["kind"], "agent")
        self.assertFalse(self.methods("resource.spawn"))

    def test_durable_agent_view_family_skips_shell_restore_without_live_facts(self):
        self.ext.entries['doc/agent-restore/views/v'] = {'version': 1, 'value': {}}
        self.ext.entries['doc/agent-restore/other'] = {'version': 1, 'value': {}}
        self.assertEqual(restore.agent_restore_views(self.ext), {'v'})
        self.end_restart()
        self.run_pass()
        self.assertEqual(self.records.get('v')['kind'], 'agent')
        self.assertFalse(self.methods('resource.spawn'))
        self.assertFalse(self.methods('resource.forget'))

    def test_plain_osc_status_is_not_agent_ownership(self):
        self.ext.resources["r1"]["status"] = {"app": "build", "state": "working"}
        self.end_restart()
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 1)

    def test_tmux_gone_only_restores_after_provider_restart(self):
        self.run_pass()
        del self.ext.resources["r1"]
        self.run_pass()
        self.assertFalse(self.methods("resource.spawn"))
        self.ext.providers["h"].update(instance="backend-2", generation=2)
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 1)

    def test_known_native_user_end_stays_gone_across_core_restart(self):
        self.run_pass()
        self.policy.removed({"id": "r1", "native_reason": {"reason": "exited"}})
        del self.ext.resources["r1"]
        self.run_pass()
        self.ext.epoch = "boot-2"
        self.run_pass()
        self.assertFalse(self.methods("resource.spawn"))

    def test_backend_late_is_bounded_then_observed_connection_restores(self):
        self.run_pass()
        self.end_restart()
        self.ext.providers["h"]["connected"] = False
        self.run_pass()
        self.assertFalse(self.ext.live[restore.PASS_VIEW]["data"]["done"])
        self.now += 61
        self.run_pass()
        self.assertIn("waiting for h", self.ext.live["v"]["notice"]["text"])
        self.assertTrue(self.ext.live[restore.PASS_VIEW]["data"]["done"])
        self.ext.providers["h"]["connected"] = True
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 1)
        self.assertIsNone(self.ext.live["v"]["notice"], "backend wait note clears after restoration")

    def test_removed_provider_falls_back_only_after_bound(self):
        self.run_pass()
        del self.ext.resources["r1"]
        self.ext.providers.pop("h")
        self.ext.providers["default"] = {"name": "default", "role": "backend", "instance": "default-1", "generation": 2,
                                         "connected": True, "synced": True, "capabilities": {"terminal.spawn": {}}}
        self.ext.epoch = "boot-2"
        self.run_pass()
        self.assertFalse(self.methods("resource.spawn"))
        self.now += 61
        self.run_pass()
        self.assertEqual(self.methods("resource.spawn")[0]["provider"], "default")
        self.assertNotIn("v", self.ext.live)

    def test_another_backend_generation_may_restore_once_not_repeatedly(self):
        self.end_restart()
        self.run_pass()
        self.ext.resources["r21"].update(state="finished", exit={"reason": "holder_lost"})
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 1)
        self.ext.providers["h"]["generation"] = 2
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 2)
        self.ext.resources["r22"].update(state="finished", exit={"reason": "holder_lost"})
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 2)

    def test_opaque_cwd_never_probes_extension_host(self):
        for cwd in (r"C:\Users\remote-user\Project With Spaces", "/remote-only/project", None, ""):
            with self.subTest(cwd=cwd):
                self.setUp()
                self.ext.resources["r1"]["cwd"] = cwd
                self.end_restart()
                with patch.object(Path, "is_dir", side_effect=AssertionError("local probe")), patch.object(Path, "home", side_effect=AssertionError("local home")):
                    self.run_pass()
                spawn = self.methods("resource.spawn")[0]
                self.assertEqual(spawn.get("cwd"), cwd or None)
                if not cwd:
                    self.assertNotIn("cwd", spawn)

    def test_cross_backend_fallback_keeps_host_path_opaque(self):
        cwd = r"C:\Users\remote-user\project"
        self.ext.resources["r1"]["cwd"] = cwd
        self.run_pass()
        del self.ext.resources["r1"]
        self.ext.providers.pop("h")
        self.ext.providers["other"] = {"name": "other", "role": "backend", "connected": True, "synced": True,
                                        "instance": "other-1", "generation": 2, "capabilities": {"terminal.spawn": {}}}
        self.ext.epoch = "boot-2"
        self.run_pass()
        self.now += 61
        with patch.object(Path, "is_dir", side_effect=AssertionError("local probe")):
            self.run_pass()
        self.assertEqual(self.methods("resource.spawn")[0]["cwd"], cwd)
        self.assertEqual(self.methods("resource.spawn")[0]["provider"], "other")

    def test_generic_or_quoted_executable_refusal_never_spawns_again_or_claims_folder_missing(self):
        for message in ("invalid cwd or executable", "invalid working directory or executable",
                        'cannot start "invalid cwd": executable not found',
                        'cannot start "invalid working directory": executable not found'):
            with self.subTest(message=message):
                self.setUp()
                cwd = "/valid-remote/project"
                self.ext.resources["r1"]["cwd"] = cwd
                original = copy.deepcopy(self.ext.entries["view/v"])
                self.ext.spawn_errors = [VqroError(message, "spawn_failed", data={"outcome": "rejected"})]
                self.end_restart()
                self.run_pass()
                self.ext.epoch = "boot-2"
                self.policy = restore.Restore(self.ext, self.records, clock=lambda: self.now)
                self.run_pass()
                self.assertEqual(self.methods("resource.spawn"), [{"provider": "h", "cwd": cwd, "observation": True}])
                self.assertEqual(self.ext.entries["view/v"], original)
                self.assertFalse(self.methods("resource.forget"))
                self.assertTrue(self.records.get("v")["uncertain"])
                self.assertNotIn("default_folder_attempt", self.records.get("v"))
                note = self.ext.live["v"]["notice"]["text"]
                self.assertIn("no automatic retry", note)
                self.assertNotIn("no longer exists", note)
                self.assertNotIn("default folder", note)

    def test_unimplemented_structured_cwd_kind_also_keeps_the_pane_unchanged(self):
        for kind in ("cwd_not_found", "invalid_cwd"):
            with self.subTest(kind=kind):
                self.setUp()
                self.ext.spawn_errors = [VqroError("cwd does not exist", kind, data={"outcome": "rejected"})]
                original = copy.deepcopy(self.ext.entries["view/v"])
                self.end_restart()
                self.run_pass()
                self.run_pass()
                self.assertEqual(len(self.methods("resource.spawn")), 1)
                self.assertEqual(self.ext.entries["view/v"], original)
                self.assertNotIn("no longer exists", self.ext.live["v"]["notice"]["text"])
                self.assertNotIn("default folder", self.ext.live["v"]["notice"]["text"])

    def test_ambiguous_or_indeterminate_cwd_error_never_retries(self):
        for error in (VqroError("check program name and cwd", "backend", data={"outcome": "rejected"}),
                      VqroError("cwd does not exist", "cwd_not_found", data={"outcome": "indeterminate"}),
                      VqroError("cwd does not exist", "timeout")):
            with self.subTest(error=error):
                self.setUp()
                self.ext.spawn_errors = [error]
                self.end_restart()
                self.run_pass()
                self.ext.epoch = "boot-2"
                self.policy = restore.Restore(self.ext, self.records, clock=lambda: self.now)
                self.run_pass()
                self.assertEqual(len(self.methods("resource.spawn")), 1)
                self.assertTrue(self.records.get("v")["uncertain"])

    def test_indeterminate_spawn_is_durably_fenced_even_after_process_core_restart(self):
        self.end_restart()
        self.ext.fail_spawn = "timeout"
        self.run_pass()
        self.assertTrue(self.records.get("v")["uncertain"])
        self.ext.epoch = "boot-2"
        self.policy = restore.Restore(self.ext, self.records, clock=lambda: self.now)
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 1)

    def test_unknown_spawn_fence_survives_repoint_back_and_extension_restart(self):
        for returning_epoch in ("boot-1", "boot-2"):
            with self.subTest(returning_epoch=returning_epoch):
                self.setUp()
                self.end_restart()
                self.ext.fail_spawn = "timeout"
                self.run_pass()
                self.assertEqual(len(self.methods("resource.spawn")), 1)
                self.ext.resources["r2"] = dict(self.ext.resources["r1"], id="r2", incarnation="born-2", state="live",
                                                exit={}, argv=["bash"], data={"keep": True, "root_process": "hc-root-process-v1:32"})
                def repoint(rid):
                    self.ext.apply([{"op": "set", "key": "view/v", "expect": self.ext.version("view/v"),
                                     "value": dict(self.ext.value("view/v"), resource=rid)}], "user repoints existing pane")
                with patch.object(restore, "MAX_PANES", 1):
                    repoint("r2")
                    self.run_pass()
                    self.assertEqual(self.records.get("v")["resource"], "r2")
                    self.assertEqual(len(self.records.get("v")["attempts"]), 1)
                    self.ext.epoch = returning_epoch
                    self.policy = restore.Restore(self.ext, self.records, clock=lambda: self.now)
                    repoint("r1")
                    self.run_pass()
                    self.run_pass()
                self.assertEqual(self.ext.resources["r1"]["state"], "finished")
                self.assertEqual(self.ext.value("view/v")["resource"], "r1")
                self.assertEqual(len(self.methods("resource.spawn")), 1, "UNKNOWN on the original target is never replayed")
                self.assertIn("unknown", self.ext.live["v"]["notice"]["text"])
                attempt = next(iter(self.records.get("v")["attempts"].values()))
                self.assertEqual((attempt["resource"], attempt["incarnation"], attempt["epoch"]), ("r1", "born-1", "boot-1"))
                self.assertTrue(attempt["uncertain"])
                self.assertEqual(len(self.records.rows), 1)

    def test_unknown_fence_survives_close_or_unshow_prune_and_layout_restore(self):
        for mode in ("unshow", "close", "legacy_close", "core_unshow", "core_close"):
            with self.subTest(mode=mode):
                self.setUp()
                self.ext.pane(view="w", rid="r2")
                self.ext.resources["r2"]["data"] = {"keep": True}
                self.end_restart()
                self.ext.fail_spawn = "timeout"
                self.run_pass()
                saved_layout = self.ext.value("layout/main")
                saved_view = self.ext.value("view/v")
                if mode == "legacy_close":
                    self.records.rows[restore.PREFIX + "v"]["value"].pop("attempts")
                hide = [{"op": "set", "key": "layout/main", "expect": self.ext.version("layout/main"),
                         "value": {"tabs": [{"node": {"view": "w"}}]}}]
                if "close" in mode:
                    hide.append({"op": "delete", "key": "view/v", "expect": self.ext.version("view/v")})
                self.ext.apply(hide, "user closes or unshows pane")
                self.run_pass()
                tombstone = self.records.get("v")
                self.assertEqual(set(tombstone), {"attempts"}, "retain claims only, not old cwd/program observations")
                self.assertEqual(set(tombstone["attempts"]), {'["r1","born-1","boot-1"]'})
                self.assertIn(restore.PREFIX + "v", self.records.rows, "view scopes the enclosing tombstone record")
                self.assertTrue(next(iter(tombstone["attempts"].values()))["uncertain"])
                if mode.startswith("core_"):
                    self.ext.epoch = "boot-2"
                self.policy = restore.Restore(self.ext, self.records, clock=lambda: self.now)
                self.run_pass()  # another prune after extension/core replacement must retain custody
                undo = [{"op": "set", "key": "layout/main", "expect": self.ext.version("layout/main"), "value": saved_layout}]
                if "close" in mode:
                    undo.insert(0, {"op": "set", "key": "view/v", "expect": 0, "value": saved_view})
                self.ext.apply(undo, "user restores previous layout")
                self.run_pass()
                self.run_pass()
                self.assertEqual(len(self.methods("resource.spawn")), 1)
                self.assertEqual(self.ext.value("view/v")["resource"], "r1")
                self.assertEqual(self.ext.resources["r1"]["state"], "finished")
                self.assertIn("unknown", self.ext.live["v"]["notice"]["text"])

    def test_unknown_tombstones_count_against_record_admission(self):
        self.ext.pane(view="w", rid="r2")
        self.ext.resources["r2"]["data"] = {"keep": True}
        self.end_restart()
        self.ext.fail_spawn = "timeout"
        self.run_pass()
        self.ext.apply([{"op": "set", "key": "layout/main", "expect": self.ext.version("layout/main"),
                         "value": {"tabs": [{"node": {"view": "w"}}]}}], "user unshows pane")
        self.run_pass()
        self.ext.pane(view="x", rid="r3")
        self.ext.resources["r3"].update(state="finished", exit={"reason": "host_shutdown"})
        self.ext.epoch = "boot-2"
        self.policy = restore.Restore(self.ext, self.records, clock=lambda: self.now)
        with patch.object(restore, "MAX_PANES", 2):
            self.run_pass()
            self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 1, "a retained UNKNOWN must not be evicted for a new pane")
        self.assertEqual(len(self.records.rows), 2)
        self.assertEqual(set(self.records.get("v")), {"attempts"})
        self.assertTrue(next(iter(self.records.get("v")["attempts"].values()))["uncertain"])
        self.assertFalse(self.records.get("x"))
        self.assertIn("record limit", self.ext.live["x"]["notice"]["text"])

    def test_claim_free_and_completed_hidden_records_are_pruned(self):
        for completed in (False, True):
            with self.subTest(completed=completed):
                self.setUp()
                self.ext.pane(view="w", rid="r2")
                if completed:
                    self.end_restart()
                self.run_pass()
                self.ext.apply([{"op": "set", "key": "layout/main", "expect": self.ext.version("layout/main"),
                                 "value": {"tabs": [{"node": {"view": "w"}}]}}], "user unshows settled pane")
                self.run_pass()
                self.assertFalse(self.records.get("v"))
                self.assertNotIn(restore.PREFIX + "v", self.records.rows)
                self.assertEqual(len(self.records.rows), 1)

    def test_unknown_spawn_fence_is_scoped_to_its_view(self):
        self.end_restart()
        self.ext.fail_spawn = "timeout"
        self.run_pass()
        self.ext.entries["view/w"] = {"version": 1, "value": {"kind": "terminal", "resource": "r1"}}
        self.ext.entries["layout/main"]["value"]["tabs"].append({"node": {"view": "w"}})
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 2, "a different pane has its own claim scope")
        for view in ("v", "w"):
            self.assertEqual(len(self.records.get(view)["attempts"]), 1)

    def test_attempt_bound_never_evicts_unknowns_to_admit_another_spawn(self):
        self.end_restart()
        original = copy.deepcopy(self.ext.resources["r1"])
        self.ext.fail_spawn = "timeout"
        with patch.object(restore, "MAX_ATTEMPTS", 2):
            for number in (1, 2, 3):
                rid = "r" + str(number)
                self.ext.resources[rid] = dict(original, id=rid, incarnation="born-" + str(number))
                self.ext.apply([{"op": "set", "key": "view/v", "expect": self.ext.version("view/v"),
                                 "value": dict(self.ext.value("view/v"), resource=rid)}], "user repoints to another ended terminal")
                self.run_pass()
            self.assertEqual(len(self.methods("resource.spawn")), 2)
            self.assertIn("history is full", self.ext.live["v"]["notice"]["text"])
            self.policy = restore.Restore(self.ext, self.records, clock=lambda: self.now)
            self.run_pass()
        attempts = self.records.get("v")["attempts"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual({a["resource"] for a in attempts.values()}, {"r1", "r2"})
        self.assertTrue(all(a["uncertain"] for a in attempts.values()))
        self.assertEqual(len(self.methods("resource.spawn")), 2)

    def test_completed_attempt_expires_on_a_new_core_epoch(self):
        self.end_restart()
        self.run_pass()
        attempts = self.records.get("v")["attempts"]
        self.assertEqual(len(attempts), 1)
        self.assertFalse(next(iter(attempts.values()))["uncertain"], "observed adoption settles the fence")
        self.ext.epoch = "boot-2"
        self.ext.resources["r21"].update(state="finished", exit={"reason": "holder_lost"})
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 2)
        self.assertTrue(all(a["epoch"] == "boot-2" for a in self.records.get("v")["attempts"].values()))

    def test_conflict_does_not_forget_old_or_replay_observed_spawn(self):
        self.end_restart()
        self.ext.fail_apply = "conflict"
        self.run_pass()
        self.run_pass()
        self.assertEqual(len(self.methods("resource.spawn")), 1)
        self.assertFalse(self.methods("resource.forget"))
        self.assertIn("r21", self.ext.resources)

    def test_claim_reply_rechecks_changed_or_hidden_pane_before_spawn(self):
        for change in ("deleted", "repointed", "hidden", "degraded"):
            with self.subTest(change=change):
                self.setUp()
                self.end_restart()
                put = self.records.put_many

                def after_claim(changes):
                    put(changes)
                    if changes.get("v", {}).get("uncertain"):
                        if change == "deleted":
                            self.ext.entries.pop("view/v", None)
                        elif change == "repointed":
                            self.ext.entries["view/v"] = {"version": 2, "value": {"kind": "terminal", "resource": "agent-host"}}
                            self.ext.resources["agent"] = {"kind": "agent", "host": "agent-host"}
                        elif change == "hidden":
                            self.ext.entries["layout/main"]["value"] = {"tabs": []}
                        else:
                            self.ext.degraded = True

                with patch.object(self.records, "put_many", side_effect=after_claim):
                    self.run_pass()
                self.assertFalse(self.methods("resource.spawn"))
                self.assertTrue(self.records.get("v")["uncertain"], "unstarted attempt remains fenced, never replayed")

    def test_keep_claim_reply_rechecks_current_shown_view(self):
        self.ext.providers["h"]["capabilities"]["terminal.keep"] = {}
        put = self.records.put_many

        def after_claim(changes):
            put(changes)
            if changes.get("v", {}).get("keep_attempt"):
                self.ext.entries["layout/main"]["value"] = {"tabs": []}

        with patch.object(self.records, "put_many", side_effect=after_claim):
            self.run_pass()
        self.assertFalse(self.methods("resource.invoke"))

    def test_fresh_cleanup_rechecks_agent_claim_phase_and_identity(self):
        for change in ("tier1", "agent", "bridge", "bridge_view", "durable_view", "live", "user_end", "identity", "degraded"):
            with self.subTest(change=change):
                self.setUp()
                self.end_restart()

                def fresh():
                    if change == "tier1":
                        self.ext.entries["doc/agents/terminals/r1"] = {"version": 1, "value": {}}
                    elif change == "agent":
                        self.ext.resources["a"] = {"kind": "agent", "host": "r1"}
                    elif change == "bridge":
                        self.ext.resources["r1"]["bridge"] = True
                    elif change == "bridge_view":
                        self.ext.entries["view/hidden"] = {"version": 1, "value": {"kind": "terminal", "resource": "r1", "bridge": True}}
                    elif change == "live":
                        self.ext.resources["r1"]["state"] = "live"
                    elif change == "user_end":
                        self.ext.resources["r1"]["exit"] = {"reason": "exited"}
                    elif change == "identity":
                        self.ext.resources["r1"]["incarnation"] = "other"
                    elif change == "degraded":
                        self.ext.degraded = True

                def owned(_ext):
                    return {"v"} if change == "durable_view" and self.ext.entries["view/v"]["value"]["resource"] != "r1" else set()

                with patch.object(self.ext, "fresh", side_effect=fresh), patch.object(restore, "agent_restore_views", side_effect=owned):
                    self.run_pass()
                self.assertEqual(len(self.methods("resource.spawn")), 1)
                self.assertFalse(self.methods("resource.forget"))
                self.assertIn("r1", self.ext.resources)

    def test_rate_and_flap_guards(self):
        self.end_restart()
        for i in range(2, 20):
            self.ext.pane(view="v" + str(i), rid="r" + str(i))
            self.ext.resources["r" + str(i)].update(state="finished", exit={"reason": "holder_lost"})
        self.policy.pass_once()
        self.assertLessEqual(len(self.methods("resource.spawn")), restore.RATE // 2)
        self.assertGreater(self.ext.live[restore.PASS_VIEW]["data"]["pending"], 0)
        self.ext.providers["h"]["generation"] = 2
        for resource in self.ext.resources.values():
            resource.update(state="finished", exit={"reason": "holder_lost"})
        self.policy.pass_once()
        self.assertLessEqual(len(self.methods("resource.spawn")), restore.RATE // 2)

    def test_degraded_and_off_have_no_automatic_effects(self):
        self.end_restart()
        self.ext.degraded = True
        self.run_pass()
        self.ext.degraded = False
        self.ext.entries[restore.SETTINGS] = {"value": {"enabled": False}, "version": 1}
        self.run_pass()
        self.assertFalse(self.methods("resource.spawn"))


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.rows, self.calls, self.revision, self.lose_reply = {}, [], 0, False

    def call(self, method, params):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "operational.register":
            return {}
        if method == "operational.snapshot":
            return {"entries": copy.deepcopy(self.rows)}
        if method == "operational.apply":
            self.revision += 1
            changes = []
            for op in params["ops"]:
                self.assertEqual(op["expect"], self.rows.get(op["key"], {}).get("version", 0))
                if op["op"] == "delete":
                    self.rows.pop(op["key"], None)
                else:
                    self.rows[op["key"]] = {"version": self.revision, "value": copy.deepcopy(op["value"])}
                changes.append({"key": op["key"], "version": self.revision if op["op"] == "set" else None})
            if self.lose_reply:
                raise VqroError("adopted without confirmation", "durability_unconfirmed")
            return {"changes": changes}
        self.fail(method)

    def test_changed_records_only_batched_and_cas_pruned(self):
        records = restore.Records(self.call)
        values = {str(i): {"cwd": "/folder", "kind": "shell"} for i in range(130)}
        records.put_many(values)
        applies = [p for m, p in self.calls if m == "operational.apply"]
        self.assertEqual([len(p["ops"]) for p in applies], [64, 64, 2])
        count = len(self.calls)
        records.put_many(values)
        self.assertEqual(len(self.calls), count)
        records.put_many({"0": None})
        self.assertEqual(records.get("0"), {})

    def test_uncertain_claim_reconciles_but_does_not_authorize_effect(self):
        records = restore.Records(self.call)
        self.lose_reply = True
        with self.assertRaises(VqroError):
            records.put_many({"pane": {"uncertain": True}})
        self.assertTrue(records.get("pane")["uncertain"])
        self.assertEqual(self.calls[-1][0], "operational.snapshot")

    def test_oversized_record_is_refused_before_write(self):
        records = restore.Records(self.call)
        with self.assertRaises(VqroError):
            records.put_many({"pane": {"cwd": "x" * 17000}})
        self.assertFalse([p for m, p in self.calls if m == "operational.apply"])


if __name__ == "__main__":
    unittest.main()
