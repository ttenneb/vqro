"""Model-free acceptance controls for setup identity and completion evidence."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extensions"))
import testing_setup as setup
import testing_unit as unit
import vqro_testing as shared

CORE_PROGRAM = shared.core_program


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="tfg-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ext, self.state = self.root / "ext", self.root / "state"
        self.ext.mkdir()
        self.state.mkdir()
        self.image = self.root / "python-fixture"
        self.image.write_text("#!/bin/sh\nexit 0\n")
        self.image.chmod(0o700)
        (self.ext / "sample.py").write_text("# installed extension\n")
        (self.ext / "manifests").mkdir()
        (self.ext / "manifests/sample.json").write_text('{"name":"sample"}')
        self.snapshot = {"epoch": "private-instance", "seq": 1, "extensions": {"test-unit": {"enabled": True, "display_status": "running"}}, "entries": {
            "extension/sample": {"version": 1, "value": {"argv": [str(self.image), "sample.py"], "enabled": True}},
            setup.POLICY_KEY: {"version": 1, "value": True},
            "doc/principals/owner": {"version": 1, "value": "human"}}}
        self.hello = {"server": "vqro", "version": "fixture", "epoch": "private-instance",
                      "socket": str(self.root / "private.sock"), "state_dir": str(self.state)}
        self.facts = {"sample": {"enabled": True, "display_status": "running", "crashes": 0,
                                 "manifest": {"name": "sample"}, "dependencies": {"status": "ok"}}}
        self.client = Mock()
        self.client.call.side_effect = self.call
        self.store = setup.SetupStore(self.state)
        home = self.root / "home"
        self.core_image = home / ".local" / "bin" / ("vqro.exe" if sys.platform == "win32" else "vqro")
        self.core_image.parent.mkdir(parents=True)
        self.core_image.write_bytes(b"private installed core fixture")
        core_patch = patch.object(shared, "core_program", return_value=self.core_image)
        core_patch.start()
        self.addCleanup(core_patch.stop)

    def call(self, method, *args):
        return {"hello": self.hello, "workspace.snapshot": self.snapshot, "extension.list": {"extensions": self.facts}}[method]

    def value(self):
        return setup.scan(self.client, self.hello, self.state, self.ext)[1]

    def status(self):
        return self.store.status(self.value(), self.snapshot)

    def context(self):
        return self.store.context(self.store.observe(self.value(), self.snapshot))

    def test_retired_installed_checker_is_refused_before_observing_or_dispatch(self):
        self.snapshot['entries']['doc/vqro/extension-install'] = {
            'version': 1, 'value': {'v': 2, 'base_closure': str(self.ext)}}
        retired = self.root / 'retired'
        retired.mkdir()
        (retired / 'sample.py').write_text('# previous installed bytes\n')
        current = self.store.observe(self.value(), self.snapshot)
        before = self.store.path.read_bytes()
        expected = {key: self.store.context(current)[key] for key in ('setup_id', 'generation', 'instance')}
        status = unit.setup_status(self.state, retired, client=self.client, hello=self.hello)
        self.assertEqual(status.get('kind'), 'vqro.setup-status-error')
        self.assertIn('this agent was started before the last install; restart it to test the current setup', status['error'])
        with patch.object(unit, 'tests_row', side_effect=AssertionError('no stale test dispatch')):
            result = unit.collect(self.state, retired, client=self.client, hello=self.hello,
                                  record=True, expected=expected)
        self.assertEqual(result.get('kind'), 'vqro.test-admission')
        self.assertEqual(result['outcome'], 'error')
        self.assertIn('this agent was started before the last install', result['reason'])
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_real_installed_closure_switch_changes_generation_once(self):
        key = 'doc/vqro/extension-install'
        self.snapshot['entries'][key] = {'version': 1, 'value': {'v': 2, 'base_closure': str(self.ext)}}
        before = self.store.observe(self.value(), self.snapshot)
        switched = self.root / 'next-installed'
        switched.mkdir()
        (switched / 'sample.py').write_text('# next installed extension\n')
        self.snapshot['entries'][key] = {'version': 2, 'value': {'v': 2, 'base_closure': str(switched)}}
        with self.assertRaisesRegex(ValueError, 'restart it to test the current setup'):
            self.value()
        for _ in range(12):
            snapshot, value = setup.scan(self.client, self.hello, self.state, switched)
            self.assertEqual(self.store.observe(value, snapshot)['generation'], before['generation'] + 1)

    def test_malformed_installed_baseline_is_not_a_legacy_selection_fallback(self):
        self.snapshot['entries']['doc/vqro/extension-install'] = {'version': 1, 'value': {'v': 2}}
        with self.assertRaisesRegex(ValueError, 'installed extension closure'):
            self.value()
        self.assertFalse(self.store.path.exists())

    def coverage(self):
        directory = self.ext / "tests/sample"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "test_sample.py").write_text("import unittest\nclass Tests(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n")

    def record(self, verdict="pass", suite="unit", coverage=True):
        context = self.context()
        directory = self.state / ("test-unit" if suite == "unit" else "test-integration" if suite == "integration" else "test-perf")
        directory.mkdir(exist_ok=True)
        path = directory / ("receipt-" + str(time.time_ns()) + ".json")
        rows = [shared.row("status", "sample", "pass", "running"),
                shared.row("tests", "sample", "pass" if coverage else "skip", "fixture" if coverage else "no tests installed: no coverage")]
        if verdict == "fail":
            rows.append(shared.row("check", "sample", "fail", "intentional failed check"))
        receipt = {"kind": "vqro.test-receipt", "version": 1, "suite": suite, "verdict": verdict,
                   "started_at": shared.utc_now(), "rows": rows, "counts": {s: sum(r["status"] == s for r in rows) for s in shared.STATUSES},
                   "recorded": suite == "unit", "tests_enabled": True}
        setup.stamp_receipt(receipt, context, context)
        shared.write_receipt(receipt, path)
        return path, receipt

    @unittest.skipUnless(os.name == "posix", "requires the supported recorder lock; missing-lock health has separate portable controls")
    def test_real_handler_transient_recorder_fault_cannot_recover_old_pass_after_new_fail(self):
        self.coverage()
        for phase in ("observe", "begin"):
            with self.subTest(phase=phase):
                self.facts["sample"]["display_status"] = "running"
                handlers = {}
                ext = Mock()
                ext.info, ext.vqro = self.hello, self.client
                ext.entries = self.snapshot["entries"]
                ext.value.side_effect = lambda key, default=None: self.snapshot["entries"].get(key, {}).get("value", default)
                ext.command.side_effect = lambda name, title: lambda fn: handlers.setdefault(name, fn)
                with patch("vqro_ext.Extension", return_value=ext), patch.object(unit.threading, "Thread"), patch.dict(os.environ, {"VQRO_EXTENSIONS_DIR": str(self.ext)}):
                    unit.extension_main()
                    self.record()
                    self.store.skip(self.value(), self.snapshot, "integration", "current fixture explanation")
                    before = handlers["test.setup.status"]({})
                    self.assertTrue(before["finish_ok"], before)
                    old_setup = before["setup_id"]
                    self.facts["sample"]["display_status"] = "failed"  # Runtime failure, not a configured-byte change.
                    original = getattr(setup.SetupStore, phase)
                    calls = [0]

                    def transient(store, *args, **kwargs):
                        calls[0] += 1
                        if calls[0] == 1:
                            raise OSError("one-attempt recorder fault")
                        return original(store, *args, **kwargs)

                    with patch.object(setup.SetupStore, phase, transient), patch.object(unit, "tests_row", return_value=shared.row("tests", "sample", "pass", "mocked installed suite")), patch.object(unit, "collect", wraps=unit.collect) as collect:
                        latest = handlers["test.unit"]({})
                    collect.assert_called_once()  # No replay of the failed health attempt.
                    self.assertEqual(latest["health_verdict"], "fail")
                    self.assertFalse(latest["recorded"])
                    recovered = handlers["test.setup.status"]({})
                    self.assertEqual(recovered["setup_id"], old_setup)
                    self.assertGreater(recovered["generation"], before["generation"])
                    self.assertFalse(recovered["finish_ok"], recovered)
                    self.assertNotEqual(recovered["unit"]["state"], "pass")

    def restart(self):
        self.snapshot["epoch"] = self.hello["epoch"] = "restarted-" + self.snapshot["epoch"]
        self.store = setup.SetupStore(self.state)
        self.store.restart(self.hello["epoch"])
        return self.status()

    def cli_status(self):
        output = io.StringIO()
        def call(method, *args):
            return {"resources": []} if method == "resource.list" else self.call(method, *args)
        with patch.object(shared, "PlainClient", return_value=self.client), \
             patch.object(self.client, "call", side_effect=call), contextlib.redirect_stdout(output):
            code = unit.main(["--setup-status", "--json", "--socket", self.hello["socket"],
                              "--state-dir", str(self.state), "--extensions-dir", str(self.ext)])
        self.assertEqual(code, 0, output.getvalue())
        return json.loads(output.getvalue())

    def test_setup_status_cli_does_not_create_recorder_state_or_lock(self):
        self.assertFalse(self.store.directory.exists())
        self.cli_status()
        self.assertFalse(self.store.directory.exists(), "read-only status must not initialize the recorder")

    def test_setup_status_cli_does_not_persist_a_read_only_epoch_observation(self):
        self.record()
        self.record(suite="integration")
        before = self.store.path.read_bytes()
        self.snapshot["epoch"] = self.hello["epoch"] = "new-private-core"
        early = self.cli_status()
        self.assertEqual(early["unit"]["state"], "pass", early)
        self.assertEqual(early["integration"]["state"], "pass", early)
        self.assertEqual(self.store.path.read_bytes(), before, "read-only status must not advance persisted observer epoch")

    def test_status_before_managed_observer_start_does_not_make_core_restart_stale(self):
        self.record()
        self.record(suite="integration")
        before = self.status()
        self.snapshot["epoch"] = self.hello["epoch"] = "new-private-core"
        early = self.cli_status()  # deterministic cut before extension_main calls restart(epoch)
        self.assertEqual(early["setup_id"], before["setup_id"])
        self.store.restart(self.hello["epoch"])
        after = self.status()
        self.assertEqual(after["setup_id"], before["setup_id"])
        self.assertEqual(after["generation"], before["generation"], after)
        self.assertEqual(after["unit"]["state"], "pass", after)
        self.assertEqual(after["integration"]["state"], "pass", after)

    def test_off_startup_then_on_still_detects_same_core_observer_restart(self):
        def start_managed():
            handlers = {}
            ext = Mock()
            ext.info, ext.vqro = copy.deepcopy(self.hello), self.client
            ext.entries = self.snapshot["entries"]
            ext.value.side_effect = lambda key, default=None: self.snapshot["entries"].get(key, {}).get("value", default)
            ext.command.side_effect = lambda name, title: lambda fn: handlers.setdefault(name, fn)
            with patch("vqro_ext.Extension", return_value=ext), patch.object(unit.threading, "Thread"), \
                 patch.dict(os.environ, {"VQRO_EXTENSIONS_DIR": str(self.ext)}):
                unit.extension_main()
            return handlers

        first = start_managed()
        self.record()
        self.record(suite="integration")
        self.assertEqual(first["test.setup.status"]({})["unit"]["state"], "pass")
        self.snapshot["entries"][setup.POLICY_KEY]["value"] = False
        first["test.setup.status"]({})
        persisted = self.store.path.read_bytes()
        self.snapshot["epoch"] = self.hello["epoch"] = "core-started-while-off"
        with patch.object(setup.SetupStore, "locked", side_effect=AssertionError("OFF startup must not lock recorder")) as locked:
            second = start_managed()
            locked.assert_not_called()
        self.assertEqual(self.store.path.read_bytes(), persisted)
        self.snapshot["entries"][setup.POLICY_KEY]["value"] = True
        second["test.setup.status"]({})
        self.record()
        self.record(suite="integration")
        before = second["test.setup.status"]({})
        self.assertEqual(before["unit"]["state"], "pass")
        self.assertEqual(before["integration"]["state"], "pass")
        third = start_managed()  # Extension-only restart, still in the second core.
        after = third["test.setup.status"]({})
        self.assertGreater(after["generation"], before["generation"])
        self.assertEqual(after["unit"]["state"], "stale", after)
        self.assertEqual(after["integration"]["state"], "stale", after)

    def test_all_recording_contexts_leave_managed_observer_epoch_unchanged(self):
        base = self.state
        for writer in ("unit", "integration-start", "integration-end", "perf-start", "perf-end"):
            with self.subTest(writer=writer):
                self.state = base / writer
                self.state.mkdir()
                self.store = setup.SetupStore(self.state)
                self.snapshot["epoch"] = self.hello["epoch"] = "before-" + writer
                self.hello["state_dir"] = str(self.state)
                self.record()
                self.record(suite="integration")
                before = self.status()
                self.snapshot["epoch"] = self.hello["epoch"] = "after-" + writer
                if writer == "unit":
                    with patch.object(unit, "tests_row", return_value=shared.row("tests", "sample", "pass", "fixture")):
                        result = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, record=True)
                    self.assertTrue(result["recorded"], result)
                    shared.write_receipt(result, result["receipt"])
                elif writer.endswith("start"):
                    setup.bind_start({}, self.value(), self.snapshot, self.state, writer.split("-")[0])
                else:
                    context = self.store.context(self.store.preview(self.value(), self.snapshot))
                    result = {"not_covered": []}
                    setup.bind_end(result, context, self.client, self.hello, self.state, self.ext)
                    self.assertTrue(result["closure"]["matched"], result)
                observed = self.store.read()
                self.assertEqual(observed["instance"]["epoch"], self.hello["epoch"])
                self.assertEqual(observed["observer_epoch"], before["instance"]["epoch"])
                self.store.restart(self.hello["epoch"])
                after = self.status()
                self.assertEqual(after["generation"], before["generation"], after)
                self.assertEqual(after["unit"]["state"], "pass", after)
                self.assertEqual(after["integration"]["state"], "pass", after)

    def test_read_only_startup_status_does_not_hide_a_real_setting_change(self):
        self.record()
        self.record(suite="integration")
        before = self.status()
        self.snapshot["epoch"] = self.hello["epoch"] = "new-private-core"
        self.cli_status()
        self.snapshot["entries"]["doc/settings/changed"] = {"version": 2, "value": True}
        early = self.cli_status()
        self.assertEqual(early["unit"]["state"], "stale", early)
        self.assertEqual(early["integration"]["state"], "stale", early)
        self.store.restart(self.hello["epoch"])
        after = self.status()
        self.assertNotEqual(after["setup_id"], before["setup_id"])
        self.assertEqual(after["unit"]["state"], "stale", after)
        self.assertEqual(after["integration"]["state"], "stale", after)

    def test_extension_only_restart_still_invalidates_after_read_only_status(self):
        self.record()
        self.record(suite="integration")
        before = self.status()
        self.cli_status()
        self.store.restart(self.hello["epoch"])
        after = self.status()
        self.assertGreater(after["generation"], before["generation"])
        self.assertEqual(after["unit"]["state"], "stale", after)
        self.assertEqual(after["integration"]["state"], "stale", after)

    def test_actual_legacy_state_migrates_once_and_survives_restart(self):
        # Actual pre-fix incident state: portable paths and the corresponding
        # cached signature only; schema, versions and identity binding are retained.
        fixture = Path(__file__).parent / "fixtures/testing-setup-legacy.json"
        legacy = json.loads(fixture.read_text())
        self.assertEqual(legacy["version"], 1)
        self.assertNotIn("observer_epoch", legacy)
        self.store.directory.mkdir()
        self.store.path.write_text(json.dumps(legacy))
        value = copy.deepcopy(legacy["fingerprint"])
        self.snapshot = {"epoch": value["instance"]["epoch"], "entries": {
            key: {"version": version, "value": True if key == setup.POLICY_KEY else {}}
            for key, version in legacy["versions"].items()}}
        with patch.object(self, "value", return_value=value):
            self.record()
            self.record(suite="integration")
            self.assertEqual(self.store.read()["observer_epoch"], legacy["instance"]["epoch"])
            self.assertEqual(self.store.read()["generation"], legacy["generation"])
            stable = self.store.path.read_bytes()
            self.status()
            self.assertEqual(self.store.path.read_bytes(), stable)
            value["instance"]["epoch"] = self.snapshot["epoch"] = "restarted-legacy-core"
            self.context()  # A recording client can arrive before the managed observer.
            self.assertEqual(self.store.read()["observer_epoch"], legacy["instance"]["epoch"])
            self.store.restart(value["instance"]["epoch"])
            after = self.status()
            self.assertEqual(after["generation"], legacy["generation"], after)
            self.assertEqual(after["unit"]["state"], "pass", after)
            self.assertEqual(after["integration"]["state"], "pass", after)

    def test_identical_restart_retains_both_receipts_and_finish(self):
        self.record()
        self.record(suite="integration")
        before = self.status()
        for _ in range(2):
            after = self.restart()
            self.assertEqual(after["setup_id"], before["setup_id"])
            self.assertEqual(after["generation"], before["generation"])
            self.assertEqual(after["unit"]["state"], "pass", after)
            self.assertEqual(after["integration"]["state"], "pass", after)
            self.assertEqual(after["finish_ok"], before["finish_ok"])
        # Once a change is observed, reverting the bytes cannot revive old evidence.
        self.store.invalidate("observed change/revert")
        self.assertEqual(self.status()["unit"]["state"], "stale")
        self.assertEqual(self.restart()["unit"]["state"], "stale")

    def test_restart_interrupted_unit_does_not_revive_older_pass(self):
        self.record()
        self.record(suite="integration")
        self.assertTrue(self.status()["finish_ok"])
        self.store.begin(self.store.observe(self.value(), self.snapshot))
        self.assertEqual(self.status()["unit"]["state"], "pending")
        for _ in range(2):
            after = self.restart()
            self.assertEqual(after["unit"]["state"], "unverified", after)
            self.assertIn("interrupted", after["unit"]["why"])
            self.assertFalse(after["finish_ok"])
        with patch.object(unit, "tests_row", return_value=shared.row("tests", "sample", "pass", "fresh suite")):
            result = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, record=True)
        shared.write_receipt(result, result["receipt"])
        self.assertEqual(self.status()["unit"]["state"], "pass")
        self.assertTrue(self.status()["finish_ok"])

    def test_restart_byte_changes_or_unknown_never_carry(self):
        mutations = {
            "extension": lambda: (self.ext / "sample.py").write_text("# byte change\n"),
            "setting": lambda: self.snapshot["entries"].update({"doc/settings/changed": {"version": 1, "value": True}}),
            "executable": lambda: self.image.write_bytes(b"changed executable"),
            "core": lambda: self.core_image.write_bytes(b"changed core"),
            "unknown": lambda: self.snapshot["entries"]["extension/sample"]["value"].update(argv=["/missing/executable"]),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                # Each new receipt binds the current bytes; mutations accumulate deliberately.
                self.record()
                self.record(suite="integration")
                mutate()
                after = self.restart()
                self.assertNotEqual(after["unit"]["state"], "pass", after)
                self.assertEqual(after["integration"]["state"], "stale", after)
                self.assertFalse(after["finish_ok"])

    def test_restart_different_locations_never_carry(self):
        self.record()
        self.record(suite="integration")
        self.snapshot["epoch"] = self.hello["epoch"] = "other-epoch"
        for field in ("socket", "state_dir", "extensions_dir"):
            with self.subTest(field=field):
                value = self.value()
                value["instance"][field] += "-different"
                # Even a supplied equal identity cannot bypass the independent location check.
                status = self.store.status(value, self.snapshot)
                self.assertEqual(status["unit"]["state"], "stale", status)
                self.assertFalse(status["finish_ok"])

    def test_core_resolution_uses_path_then_platform_default(self):
        # Exercise the real resolver, not setUp's private-image stub.
        with patch.object(shared.shutil, "which", return_value=str(self.image)):
            self.assertEqual(CORE_PROGRAM(), self.image.resolve())
        unix_core = self.root / "home/.local/bin/vqro"
        unix_core.write_bytes(b"unix fixture")
        with patch.object(shared.shutil, "which", return_value=None), patch.object(shared.sys, "platform", "linux"), patch.object(shared.Path, "home", return_value=self.root / "home"):
            self.assertEqual(CORE_PROGRAM(), unix_core.resolve())
        with patch.object(shared.shutil, "which", return_value=None), patch.object(shared.sys, "platform", "win32"), patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "local")}):
            windows_core = self.root / "local/vqro/bin/vqro.exe"
            windows_core.parent.mkdir(parents=True)
            windows_core.write_bytes(b"windows fixture")
            self.assertEqual(CORE_PROGRAM(), windows_core.resolve())

    def test_unavailable_core_is_visible_comparable_coverage_gap(self):
        for unavailable in (None, self.root / "missing-core"):
            with self.subTest(path=unavailable), patch.object(shared, "core_program", return_value=unavailable):
                value = self.value()
                self.assertIsNotNone(value["setup_id"], value)
                self.assertTrue(any("core binary not covered" in note for note in value["not_covered"]))
                self.record()
                self.record(suite="integration")
                before = self.status()
                after = self.restart()
                self.assertEqual(after["setup_id"], before["setup_id"])
                self.assertTrue(after["finish_ok"], after)
                self.assertTrue(any("core binary not covered" in note for note in after["not_verified_reasons"]))
                report = {"not_covered": []}
                setup.bind_start(report, value, self.snapshot, self.state, "integration")
                self.assertTrue(any("core binary not covered" in note for note in report["not_covered"]))
                report = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, record=False)
                self.assertTrue(any("core binary not covered" in note for note in report["not_covered"]))

    def test_restart_exception_requires_same_current_receipt(self):
        self.record(verdict="fail")
        self.record(suite="integration")
        caller = {"actor": "human", "principal": "human"}
        self.store.accept(self.value(), self.snapshot, "owner reason", caller, "human")
        after = self.restart()
        self.assertTrue(after["unit"]["exception"], after)
        self.assertTrue(after["finish_ok"], after)
        self.core_image.write_bytes(b"new core")
        after = self.restart()
        self.assertIsNone(after["unit"]["exception"])
        self.assertFalse(after["finish_ok"])

    def test_in_app_invalidation_error_reads_fresh_policy_not_cached_on(self):
        handlers = {}
        ext = Mock()
        ext.info, ext.vqro = self.hello, self.client
        ext.entries = self.snapshot["entries"]
        ext.value.side_effect = lambda key, default=None: True if key == setup.POLICY_KEY else default
        ext.command.side_effect = lambda name, title: lambda fn: handlers.setdefault(name, fn)
        with patch("vqro_ext.Extension", return_value=ext), patch.object(unit.threading, "Thread"), \
             patch.object(setup.SetupStore, "invalidate", side_effect=OSError("evidence store inaccessible")), \
             patch.object(setup.SetupStore, "restart", side_effect=OSError("evidence store inaccessible")), \
             patch.dict(os.environ, {"VQRO_EXTENSIONS_DIR": str(self.ext)}):
            unit.extension_main()
            for raw, expected in ((True, "on"), (False, "off"), ("malformed", "unknown")):
                self.snapshot["entries"][setup.POLICY_KEY]["value"] = raw
                status = handlers["test.setup.status"]({})
                self.assertEqual(status["policy_state"], expected)
                self.assertEqual(status["require_unit"], raw is True)
                self.assertFalse(status["finish_ok"])
                self.assertEqual(status["unit"]["state"], "error")
            original = self.client.call.side_effect

            def unavailable(method, *args, **kwargs):
                if method == "workspace.snapshot":
                    raise OSError("fresh snapshot unavailable")
                return original(method, *args, **kwargs)

            self.client.call.side_effect = unavailable
            status = handlers["test.setup.status"]({})
            self.assertEqual(status["policy_state"], "unknown")
            self.assertFalse(status["require_unit"])
            self.assertFalse(status["finish_ok"])

    def test_status_segment_is_quiet_off_compact_on_and_keeps_full_details(self):
        for required in (False, True):
            snapshot = {"entries": {setup.POLICY_KEY: {"value": required}, "extension/pi": {"value": {"enabled": True}}}}
            for state in ("missing", "unverified", "stale", "pending", "error"):
                status = unit.error_status("full evidence detail", snapshot)
                status["unit"]["state"] = state
                status["integration"]["state"] = state
                segment = unit.status_segment(status)
                self.assertEqual(segment["label"], "tests !" if required else "")
                if required:
                    self.assertEqual(segment["style"], "warn")
                    self.assertLessEqual(len(segment["label"]), 8)
                self.assertIn(setup.RPC_RULE_NOTICE, status["not_verified_reasons"])
                details = "\n".join(item.get("text", "") for item in unit.setup_page(status)["items"])
                self.assertIn(setup.RPC_RULE_NOTICE, details)
                self.assertIn("full evidence detail", details)
            status["finish_ok"] = True
            self.assertEqual(unit.status_segment(status)["label"], "not verified" if required else "")
            if required:
                self.assertEqual(unit.status_segment(status)["style"], "warn")
                self.assertLessEqual(len(unit.status_segment(status)["label"]), 12)
            status["not_verified_reasons"].remove(setup.RPC_RULE_NOTICE)
            self.assertEqual(unit.status_segment(status)["label"], "")

        for suite in ("unit", "integration"):
            status = unit.error_status("details", {"entries": {setup.POLICY_KEY: {"value": False}}})
            status["setup_id"] = "a" * 64
            status[suite].update(state="fail", current=True)
            self.assertEqual(unit.status_segment(status), {"label": "tests !", "style": "warn"})
            status[suite]["current"] = False
            self.assertEqual(unit.status_segment(status)["label"], "")
            status[suite]["current"] = True
            status["setup_id"] = None
            self.assertEqual(unit.status_segment(status)["label"], "")
        status = unit.error_status("details")
        status["setup_id"] = "a" * 64
        status["performance"].update(state="fail", current=True)
        self.assertEqual(unit.status_segment(status)["label"], "")

    @unittest.skipUnless(os.name == "posix", "requires the supported recorder for a real accepted-finish fixture")
    def test_on_rpc_accepted_finish_still_shows_compact_warning(self):
        self.coverage()
        self.snapshot["entries"]["extension/pi"] = {"version": 1, "value": {
            "argv": [str(self.image), "sample.py"], "enabled": True}}
        self.record()
        self.store.skip(self.value(), self.snapshot, "integration", "private fixture")
        status = self.status()
        self.assertTrue(status["finish_ok"], status)
        self.assertIn(setup.RPC_RULE_NOTICE, status["not_verified_reasons"])
        self.assertEqual(unit.status_segment(status), {"label": "not verified", "style": "warn"})
        self.snapshot["entries"][setup.POLICY_KEY]["value"] = False
        off = self.status()
        self.assertFalse(off["require_unit"])
        self.assertIn(setup.RPC_RULE_NOTICE, off["not_verified_reasons"])
        self.assertEqual(unit.status_segment(off)["label"], "")

    def test_malformed_policy_has_explicit_unknown_state(self):
        self.snapshot["entries"][setup.POLICY_KEY]["value"] = "not-a-boolean"
        status = self.status()
        self.assertEqual(status["policy_state"], "unknown")
        self.assertFalse(status["finish_ok"])
        self.assertIn("Unit policy: unknown", unit.setup_page(status)["items"][1]["text"])

    def test_policy_off_status_and_health_never_touch_recorder_lock(self):
        self.snapshot["entries"][setup.POLICY_KEY]["value"] = False
        with patch.dict(sys.modules, {"fcntl": None}), patch.object(setup.SetupStore, "locked", side_effect=AssertionError("OFF must not lock")), patch.object(unit, "tests_row", return_value=shared.row("tests", "sample", "pass", "portable mocked suite")):
            status = self.status()
            result = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, record=False)
        self.assertFalse(status["require_unit"])
        self.assertEqual(result["health_verdict"], "pass")
        self.assertEqual(result["recording"]["state"], "not-requested")
        self.assertFalse(result["recorded"])
        self.assertFalse((self.state / "test-unit/setup-state.lock").exists())

    def test_rpc_followup_notice_is_in_status_page_segment_and_receipt(self):
        self.snapshot["entries"]["extension/pi"] = {"version": 1, "value": {"enabled": True, "argv": [str(self.image), "pi.py"]}}
        (self.ext / "pi.py").write_text("# declared RPC launcher fixture\n")
        (self.ext / "manifests/pi.json").write_text('{"name":"pi"}')
        self.facts["pi"] = {"enabled": True, "display_status": "running", "crashes": 0, "manifest": {"name": "pi"}, "dependencies": {"status": "ok"}}
        with patch.object(unit, "tests_row", side_effect=lambda name, *args, **kwargs: shared.row("tests", name, "pass", "portable mocked suite")):
            result = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, record=True)
        status = self.status()
        self.assertIn(setup.RPC_RULE_NOTICE, status["not_verified_reasons"])
        self.assertEqual(unit.notice(status)["label"], setup.RPC_RULE_NOTICE)
        self.assertTrue(any(setup.RPC_RULE_NOTICE in row.get("text", "") for row in unit.setup_page(status)["items"]))
        self.assertIn(setup.RPC_RULE_NOTICE, result["not_covered"])
        for suite in ("integration", "perf"):
            report = {"not_covered": []}
            setup.bind_start(report, self.value(), self.snapshot, self.state, suite)
            self.assertIn(setup.RPC_RULE_NOTICE, report["not_covered"])
        self.snapshot["entries"]["extension/pi"]["value"]["enabled"] = False
        self.assertIsNone(setup.rpc_rule_notice(self.snapshot))
        self.snapshot["entries"]["extension/custom-pi-launcher"] = {"version": 1, "value": {"enabled": True, "argv": [str(self.image)],
            "manifest": {"provides": ["command/pi.new"]}}}
        self.assertEqual(setup.rpc_rule_notice(self.snapshot), setup.RPC_RULE_NOTICE)

    def test_missing_fcntl_preserves_health_checks_without_completion_evidence(self):
        self.coverage()
        with patch.dict(sys.modules, {"fcntl": None}), patch.object(unit, "tests_row", return_value=shared.row("tests", "sample", "pass", "portable mocked suite")) as run:
            result = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, record=True)
            status = unit.setup_status(self.state, self.ext, client=self.client, hello=self.hello)
        run.assert_called_once()
        self.assertEqual(result["health_verdict"], "pass")
        self.assertEqual(result["verdict"], "unverified")
        self.assertFalse(result["recorded"])
        self.assertEqual(result["recording"]["state"], "unsupported")
        self.assertIn("fcntl", result["recording"]["reason"])
        self.assertTrue(any(row["id"] == "tests/sample" and row["status"] == "pass" for row in result["rows"]))
        self.assertFalse(any(row["id"] == "error/harness" for row in result["rows"]))
        self.assertFalse(status["finish_ok"])
        self.assertFalse((self.state / "test-unit/setup-state.lock").exists())

    def test_observer_error_does_not_skip_portable_health_checks(self):
        with patch.object(setup.SetupStore, "observe", side_effect=RuntimeError("observer fixture failure")), patch.object(unit, "tests_row", return_value=shared.row("tests", "sample", "pass", "portable mocked suite")) as run:
            result = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, record=True)
        run.assert_called_once()
        self.assertEqual(result["health_verdict"], "pass")
        self.assertEqual(result["recording"]["state"], "unsupported")
        self.assertFalse(result["recorded"])
        self.assertFalse(any(row["id"] == "error/harness" for row in result["rows"]))

    def test_record_cli_with_unsupported_lock_prints_health_without_writing_a_record(self):
        with patch.dict(sys.modules, {"fcntl": None}), patch("vqro_testing.PlainClient", return_value=self.client), patch.object(unit, "tests_row", return_value=shared.row("tests", "sample", "pass", "portable mocked suite")), patch.object(unit, "save_receipt", side_effect=AssertionError("must not publish unsupported recording")), contextlib.redirect_stdout(io.StringIO()) as stdout:
            code = unit.main(["--json", "--record", "--socket", self.hello["socket"], "--state-dir", str(self.state), "--extensions-dir", str(self.ext)])
        result = json.loads(stdout.getvalue())
        self.assertEqual(code, 77)
        self.assertEqual(result["health_verdict"], "pass")
        self.assertEqual(result["recording"]["state"], "unsupported")
        self.assertFalse(result["recorded"])
        self.assertNotIn("receipt", result)

    def test_record_cli_refuses_no_tests_before_connecting_or_writing(self):
        before = set(self.state.iterdir())
        with patch("vqro_testing.PlainClient", side_effect=AssertionError("must not connect")), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                unit.main(["--record", "--no-tests", "--state-dir", str(self.state), "--extensions-dir", str(self.ext)])
        self.assertEqual(error.exception.code, 2)
        self.assertEqual(set(self.state.iterdir()), before)

    def test_caller_disabled_tests_cannot_grant_finish_even_with_matching_pass_receipt(self):
        self.coverage()
        for enabled in (False, None):
            path, result = self.record()
            result["tests_enabled"] = enabled
            shared.write_receipt(result, path)
            self.store.skip(self.value(), self.snapshot, "integration", "unit-only fixture")
            status = self.status()
            self.assertEqual(status["unit"]["state"], "unverified")
            self.assertFalse(status["finish_ok"])

    def test_in_app_style_record_with_tests_disabled_is_unverified(self):
        self.coverage()
        result = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, tests=False, record=True)
        self.assertNotEqual(result["verdict"], "pass")
        self.assertFalse(result["tests_enabled"])
        shared.save_receipt(result, self.state, result.get("receipt"))
        self.store.skip(self.value(), self.snapshot, "integration", "unit-only fixture")
        self.assertFalse(self.status()["finish_ok"])

    def test_fingerprint_covers_recursive_packages_assets_tests_settings_and_images(self):
        baseline = self.value()
        self.assertEqual(baseline["version"], 2)
        self.assertIsNotNone(baseline["setup_id"])
        for relative in ("pkg/nested/code.py", "tests/sample/scenarios/change.json", "assets/theme.css"):
            path = self.ext / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("new installed input")
            after = self.value()
            self.assertNotEqual(after["setup_id"], baseline["setup_id"])
            baseline = after
        self.snapshot["entries"]["doc/settings/sample"] = {"version": 1, "value": {"enabled": True}}
        after = self.value()
        self.assertNotEqual(after["setup_id"], baseline["setup_id"])
        self.image.write_text("#!/bin/sh\nexit 1\n")
        self.assertNotEqual(self.value()["setup_id"], after["setup_id"])

    def test_receipts_logs_and_caches_never_dirty_the_setup(self):
        baseline = self.value()["setup_id"]
        for relative in ("__pycache__/sample.pyc", ".run/whatever", "test-unit/receipt-fixture.json", "receipt-fixture.json", "ext-sample.log", "logs/running.log", "receipts/data.json"):
            path = self.ext / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("not a configured installed input")
        self.assertEqual(self.value()["setup_id"], baseline)
        (self.ext / "tests/test-unit").mkdir(parents=True)
        (self.ext / "tests/test-unit/test_fixture.py").write_text("# installed suite, not a result directory\n")
        self.assertNotEqual(self.value()["setup_id"], baseline)
        first = self.value()["setup_id"]
        (self.ext / "tests/test-unit/receipt-scenario.json").write_text('{"steps":[]}')
        self.assertNotEqual(self.value()["setup_id"], first)

    def test_unknown_oversized_unreadable_and_unresolved_inputs_never_hash_as_empty(self):
        missing = self.snapshot["entries"]["extension/sample"]["value"]["argv"]
        missing[0] = str(self.root / "not-installed")
        value = self.value()
        self.assertIsNone(value["setup_id"])
        self.assertTrue(any("argv[0]" in reason for reason in value["unknown"]))
        missing[0] = str(self.image)
        asset = self.ext / "big.asset"
        asset.write_bytes(b"12345")
        with patch.object(shared, "ASSET_FILE_BYTES", 4):
            self.assertIsNone(self.value()["setup_id"])
        asset.unlink()
        original = Path.open

        def denied(path, *args, **kwargs):
            if path == self.ext / "sample.py":
                raise PermissionError("fixture unreadable")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", denied):
            value = self.value()
        self.assertIsNone(value["setup_id"])
        self.assertTrue(any("unreadable" in reason for reason in value["unknown"]))
        status = self.store.status(value, self.snapshot)
        self.assertFalse(status["finish_ok"])
        self.assertTrue(status["not_verified_reasons"])

    def test_automatic_admission_faults_never_fall_through_to_unreserved_suites_or_invalidate(self):
        for error in (RuntimeError("fcntl unavailable"), OSError("transient admission IO"), OSError("recurring admission IO")):
            with self.subTest(error=str(error)):
                state = self.store.observe(self.value(), self.snapshot)
                expected = {key: state[key] for key in ("setup_id", "generation", "instance")}
                with patch.object(setup.SetupStore, "admit_unit", side_effect=error), \
                     patch.object(unit, "tests_row", return_value=shared.row("tests", "sample", "pass", "must not dispatch")) as suites:
                    decision = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, record=True, expected=expected)
                suites.assert_not_called()
                self.assertEqual(decision["kind"], "vqro.test-admission")
                self.assertEqual(decision["outcome"], "error")
                self.assertIn(str(error), decision["reason"])
                self.assertEqual(self.store.read()["generation"], expected["generation"])
                self.assertNotIn("unit", self.store.read().get("pending", {}))

    def test_automatic_admission_reserves_once_with_two_observers_at_the_same_barrier(self):
        state = self.store.observe(self.value(), self.snapshot)
        expected = {key: state[key] for key in ("setup_id", "generation", "instance")}
        barrier = threading.Barrier(2)
        def observer():
            value = self.value()  # Both helpers have already sampled the same expected setup.
            barrier.wait(timeout=5)
            return setup.SetupStore(self.state).admit_unit(value, self.snapshot, expected)
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda _: observer(), range(2)))
        self.assertEqual(sorted(result["outcome"] for result in results), ["adopted", "started"])
        paths = [result["context"]["receipt"] for result in results]
        self.assertEqual(paths[0], paths[1])
        self.assertEqual(self.status()["unit"]["run_id"], paths[0])

    def test_automatic_admission_adopts_manual_pending_and_completed_results_and_never_overwrites(self):
        state = self.store.observe(self.value(), self.snapshot)
        expected = {key: state[key] for key in ("setup_id", "generation", "instance")}
        manual = self.store.begin(state)  # Another observer wins after scheduler status, before admission.
        pending_before = self.store.read()["pending"]["unit"]
        adopted = self.store.admit_unit(self.value(), self.snapshot, expected)
        self.assertEqual(adopted["outcome"], "adopted")
        self.assertEqual(adopted["context"]["receipt"], manual["receipt"])
        self.assertEqual(self.store.read()["pending"]["unit"], pending_before)
        with patch.object(unit, "tests_row") as suites:
            decision = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, record=True, expected=expected)
        suites.assert_not_called()
        self.assertEqual(decision["outcome"], "adopted")
        path, _ = self.record()
        Path(manual["receipt"]).write_bytes(path.read_bytes())  # The winning manual run completes before admission.
        adopted = self.store.admit_unit(self.value(), self.snapshot, expected)
        self.assertEqual(adopted["outcome"], "adopted")
        self.assertEqual(adopted["context"]["receipt"], manual["receipt"])

    def test_old_automatic_claim_neither_satisfies_nor_blocks_the_next_generation(self):
        state = self.store.observe(self.value(), self.snapshot)
        old = {key: state[key] for key in ("setup_id", "generation", "instance")}
        first = self.store.admit_unit(self.value(), self.snapshot, old)
        self.assertEqual(first["outcome"], "started")
        self.snapshot["entries"]["doc/settings/next"] = {"version": 1, "value": True}
        status = self.status()
        self.assertNotEqual(status["unit"]["state"], "pending")
        self.assertFalse(status["finish_ok"])
        new = {key: status[key] for key in ("setup_id", "generation", "instance")}
        second = self.store.admit_unit(self.value(), self.snapshot, new)
        self.assertEqual(second["outcome"], "started")
        self.assertNotEqual(second["context"]["receipt"], first["context"]["receipt"])
        self.assertEqual(self.store.admit_unit(self.value(), self.snapshot, old)["outcome"], "superseded")
        self.assertEqual(self.status()["unit"]["run_id"], second["context"]["receipt"])

    def test_interrupted_automatic_attempt_is_adopted_as_a_barrier_not_replayed(self):
        state = self.store.observe(self.value(), self.snapshot)
        pending = self.store.begin(state)
        after = self.restart()
        self.assertEqual(after["unit"]["state"], "unverified")
        expected = {key: after[key] for key in ("setup_id", "generation", "instance")}
        decision = self.store.admit_unit(self.value(), self.snapshot, expected)
        self.assertEqual(decision["outcome"], "adopted")
        self.assertEqual(decision["context"]["receipt"], pending["receipt"])
        self.assertEqual(self.status()["unit"]["state"], "unverified")

    def test_automatic_admission_fences_expected_generation_before_any_suite_dispatch(self):
        state = self.store.observe(self.value(), self.snapshot)
        expected = {key: state[key] for key in ("setup_id", "generation", "instance")}
        entered, release = threading.Event(), threading.Event()
        original = unit.fingerprint
        def scan_barrier(*args, **kwargs):
            result = original(*args, **kwargs)
            entered.set()
            self.assertTrue(release.wait(5))
            return result
        with patch.object(unit, "fingerprint", side_effect=scan_barrier), patch.object(unit, "tests_row") as tests:
            with ThreadPoolExecutor(max_workers=1) as worker:
                run = worker.submit(unit.collect, self.state, self.ext, client=self.client, hello=self.hello,
                                    record=True, expected=expected)
                try:
                    self.assertTrue(entered.wait(5))
                    self.snapshot["entries"]["doc/settings/new-generation"] = {"version": 1, "value": True}
                    self.store.observe(self.value(), self.snapshot)
                finally:
                    release.set()
                refused = run.result(timeout=5)
            tests.assert_not_called()
        self.assertEqual(refused["kind"], "vqro.test-admission")
        self.assertEqual(refused["outcome"], "superseded")
        self.assertGreater(refused["context"]["generation"], expected["generation"])
        self.assertNotIn("unit", self.store.read().get("pending", {}))

    def test_layout_only_observation_preserves_setup_generation_and_receipts(self):
        self.record()
        self.record(suite="integration")
        before = self.status()
        self.snapshot["seq"] += 1
        self.snapshot["entries"]["layout/private"] = {"version": 1, "value": {"type": "empty"}}
        after = self.status()
        for key in ("setup_id", "generation", "invalidation"):
            self.assertEqual(after[key], before[key], key)
        self.assertTrue(after["finish_ok"], after)
        self.assertEqual(after["unit"]["receipt"], before["unit"]["receipt"])

    def test_invalidation_exposes_reason_keys_and_changed_fingerprint_fields(self):
        self.record()
        before = self.status()
        key = "doc/settings/private-control"
        self.snapshot["entries"][key] = {"version": 1, "value": True}
        after = self.status()
        self.assertGreater(after["generation"], before["generation"])
        self.assertEqual(after["invalidation"]["reason"], "setup fingerprint or entry versions changed")
        self.assertEqual(after["invalidation"]["changed_keys"], [key])
        self.assertIn("settings", after["invalidation"]["changed_fields"])
        self.assertIn(key, json.dumps(unit.setup_page(after)))
        self.store.invalidate("missed setup events")
        missed = self.status()
        self.assertEqual(missed["invalidation"]["reason"], "missed setup events")
        self.assertEqual(missed["invalidation"]["changed_keys"], [])
        self.store.invalidate("observed setup entries changed", [key])
        self.assertEqual(self.status()["invalidation"]["changed_keys"], [key])

    def test_file_only_change_reports_fingerprint_fields_not_invented_entry_keys(self):
        self.record()
        before = self.status()
        (self.ext / "sample.py").write_text("# changed installed bytes\n")
        after = self.status()
        self.assertGreater(after["generation"], before["generation"])
        self.assertEqual(after["invalidation"]["changed_keys"], [])
        self.assertIn("extensions", after["invalidation"]["changed_fields"])
        self.assertIn("not currently applicable", " ".join(unit.setup_details(after)))

    def test_pending_status_identifies_exact_run_start_and_elapsed_time(self):
        state = self.store.observe(self.value(), self.snapshot)
        context = self.store.begin(state)
        pending = self.status()["unit"]
        self.assertEqual(pending["run_id"], context["receipt"])
        self.assertIsNotNone(pending["started_at"])
        self.assertGreaterEqual(pending["elapsed_ms"], 0)
        self.assertIn(context["receipt"], json.dumps(unit.setup_page(self.status())))

    def test_carried_receipt_discloses_tested_at_and_restart_reason(self):
        _, receipt = self.record()
        self.record(suite="integration")
        before = self.status()
        after = self.restart()
        self.assertEqual(after["generation"], before["generation"])
        self.assertEqual(after["unit"]["tested_at"], receipt["started_at"])
        self.assertTrue(after["unit"]["carried_across_restart"])
        self.assertEqual(after["epoch_transition"]["from"], before["instance"]["epoch"])
        self.assertEqual(after["epoch_transition"]["to"], after["instance"]["epoch"])
        self.assertIn("unchanged", after["epoch_transition"]["reason"])
        self.assertIn("Core epoch", json.dumps(unit.setup_page(after)))

    def test_generation_catches_entry_change_revert_and_observer_restart(self):
        path, _ = self.record()
        before = self.status()
        self.snapshot["entries"]["extension/sample"]["version"] += 2
        after = self.status()
        self.assertEqual(before["setup_id"], after["setup_id"])
        self.assertGreater(after["generation"], before["generation"])
        self.assertEqual(after["unit"]["state"], "stale")
        self.store.invalidate("missed entries")
        missed = self.status()
        self.assertGreater(missed["generation"], after["generation"])
        self.assertNotEqual(missed["unit"]["state"], "pass")
        self.store.invalidate("observer restarted")
        self.assertGreater(self.status()["generation"], missed["generation"])
        self.assertTrue(path.exists())

    def test_default_off_and_unknown_identity_are_distinct(self):
        self.snapshot["entries"].pop(setup.POLICY_KEY)
        status = self.status()
        self.assertFalse(status["require_unit"])
        self.assertTrue(status["finish_ok"])
        self.assertEqual(unit.notice(status)["label"], "NOT VERIFIED")
        self.snapshot["entries"]["extension/sample"]["value"]["argv"][0] = str(self.root / "missing")
        status = self.status()
        self.assertIsNone(status["setup_id"])
        self.assertFalse(status["finish_ok"])

    def test_matching_pass_and_explicit_integration_skip_allow_finish(self):
        self.record()
        status = self.status()
        self.assertEqual(status["unit"]["state"], "pass")
        self.assertFalse(status["finish_ok"])
        status = self.store.skip(self.value(), self.snapshot, "integration", "No behavioural change; reviewed explicitly")
        self.assertEqual(status["integration"]["state"], "skipped")
        self.assertTrue(status["finish_ok"])
        self.assertEqual(status["performance"]["state"], "missing")
        self.assertIn("NOT VERIFIED", unit.notice(status)["label"])

    def test_missing_or_unreadable_installed_root_invalidates_old_pass_not_just_coverage(self):
        self.record()
        self.store.skip(self.value(), self.snapshot, 'integration', 'fixture explanation')
        self.assertTrue(self.status()['finish_ok'])
        _, value = setup.scan(self.client, self.hello, self.state, self.root/'missing-installed-root')
        status = self.store.status(value, self.snapshot)
        self.assertIsNone(status['setup_id'])
        self.assertFalse(status['finish_ok'])
        self.assertEqual(status['unit']['state'], 'unverified')
        self.assertTrue(any('installed extensions directory is unavailable' in reason
                            for reason in status['not_verified_reasons']), status)
        original = Path.iterdir
        def unreadable(path):
            if path == self.ext:
                raise PermissionError('fixture installed directory denied')
            return original(path)
        with patch.object(Path, 'iterdir', unreadable):
            value = self.value()
        status = self.store.status(value, self.snapshot)
        self.assertIsNone(status['setup_id'])
        self.assertFalse(status['finish_ok'])
        self.assertEqual(status['unit']['state'], 'unverified')
        self.assertTrue(any('fixture installed directory denied' in reason
                            for reason in status['not_verified_reasons']), status)

    def test_legacy_gap_receipt_uses_current_declared_extension_metadata_on_all_surfaces(self):
        self.snapshot['entries']['extension/sample']['value'].update(
            kind='provider', description='Terminals in sample-core. Longer instructions.')
        self.record(coverage=False)
        self.store.skip(self.value(), self.snapshot, 'integration', 'fixture explanation')
        status = self.status()
        expected = 'the sample extension (backend: Terminals in sample-core) has no tests installed'
        self.assertEqual(status['coverage_gaps'], [expected])
        self.assertIn(expected, json.dumps(unit.setup_page(status)))
        self.assertTrue(status['finish_ok'])

    def test_zero_changed_gaps_still_discloses_installed_total_from_legacy_receipt(self):
        self.record(coverage=False)
        with self.store.locked():
            state = self.store.read()
            state['changed_extensions'] = []
            shared.write_receipt(state, self.store.path)
        status = self.store.skip(self.value(), self.snapshot, 'integration', 'explicit fixture skip')
        self.assertEqual(status['coverage_gaps'], [])
        self.assertIn('coverage_gaps_total', status)
        self.assertEqual(status['coverage_gaps_total'], ['the sample extension has no tests installed'])
        self.assertTrue(status['finish_ok'], 'installed total is disclosure, not a new finish gate')
        page = json.dumps(unit.setup_page(status))
        self.assertIn('0 of the extensions changed since the last check have no tests', page)
        self.assertIn('1 installed extension has no tests in total', page)
        self.assertIn('the sample extension has no tests installed', page)

    def test_total_counts_all_enabled_receipt_gaps_with_labels_not_the_changed_scope(self):
        snapshot = {'entries': {
            'extension/alpha': {'value': {'kind': 'provider', 'description': 'Terminals in alpha-core.'}},
            'extension/beta': {'value': {}},
            'extension/off': {'value': {'enabled': False}},
            'extension/observed-off': {'value': {}}},
            'extensions': {'observed-off': {'enabled': False}}}
        rows = [shared.row('tests', name, 'skip', 'no tests installed: no coverage')
                for name in ('beta', 'alpha', 'off', 'observed-off')]
        expected = ['the alpha extension (backend: Terminals in alpha-core) has no tests installed',
                    'the beta extension has no tests installed']
        self.assertEqual(setup.installed_coverage_gaps(rows, snapshot), expected)
        rows[0]['evidence'] = 'the beta extension (UI: Widgets) has no tests installed; no coverage'
        expected[1] = 'the beta extension (UI: Widgets) has no tests installed'
        self.assertEqual(setup.installed_coverage_gaps(rows, snapshot), expected)
        for bad_rows in (rows[1:], rows + [rows[0]],
                         [*rows[1:], shared.row('tests', 'beta', 'skip', 'tests disabled by caller')]):
            self.assertIsNone(setup.installed_coverage_gaps(bad_rows, snapshot))
        for unavailable in (None, {}, {'entries': {'extension/alpha': None}},
                            {'entries': {'extension/alpha': {'value': {}}}, 'extensions': None}):
            self.assertIsNone(setup.installed_coverage_gaps(rows, unavailable))

    def test_total_zero_needs_complete_current_receipt_and_unknown_never_becomes_zero(self):
        self.assertIsNone(self.status()['coverage_gaps_total'])
        path, receipt = self.record()
        self.assertEqual(self.status()['coverage_gaps_total'], [])
        receipt['rows'] = receipt['rows'][:1]  # Legacy/incomplete: no tests row at all.
        receipt['counts'] = {s: sum(r['status'] == s for r in receipt['rows']) for s in shared.STATUSES}
        shared.write_receipt(receipt, path)
        self.assertIsNone(self.status()['coverage_gaps_total'])
        self.assertEqual(self.status()['unit']['state'], 'pass', 'unknown total cannot demote Unit evidence')
        self.assertIn('no tests in total: unknown', json.dumps(unit.setup_page(self.status())))
        self.assertIsNone(unit.error_status('checker unavailable')['coverage_gaps_total'])

    def test_total_is_disclosed_even_for_current_failed_unit_and_unknown_when_stale(self):
        self.record(verdict='fail', coverage=False)
        self.assertEqual(self.status()['coverage_gaps_total'], ['the sample extension has no tests installed'])
        (self.ext / 'sample.py').write_text('# another setup\n')
        self.assertIsNone(self.status()['coverage_gaps_total'])

    def test_coverage_gaps_warn_but_do_not_turn_a_unit_pass_into_a_finish_block(self):
        self.record(coverage=False)
        status = self.store.skip(self.value(), self.snapshot, "integration", "explicit unit-only change")
        self.assertEqual(status["unit"]["verdict"], "pass")
        self.assertEqual(status["unit"]["state"], "pass")
        self.assertTrue(status["finish_ok"])
        self.assertEqual(status["coverage_gaps"], ["the sample extension has no tests installed"])
        self.assertTrue(any("Coverage gap:" in item.get("text", "") for item in unit.setup_page(status)["items"]))

    def test_only_current_owner_can_accept_and_exception_expires_after_change(self):
        self.record(verdict="fail")
        self.store.skip(self.value(), self.snapshot, "integration", "Intentional skip")
        for caller, owner in (({"actor": "agent", "principal": "human"}, "human"), ({"actor": "human", "principal": "agent"}, "human"), (None, "human"), ({"actor": "human", "principal": "human"}, None)):
            with self.subTest(caller=caller), self.assertRaisesRegex(PermissionError, "workspace owner principal"):
                self.store.accept(self.value(), self.snapshot, "explicit exception", caller, owner)
        status = self.store.accept(self.value(), self.snapshot, "Known failing check accepted", {"actor": "human", "principal": "human"}, "human")
        self.assertTrue(status["finish_ok"])
        self.assertEqual(status["unit"]["state"], "fail")
        self.assertEqual(status["unit"]["exception"]["accepted_by"], "human")
        (self.ext / "sample.py").write_text("# changed again\n")
        status = self.status()
        self.assertIsNone(status["unit"]["exception"])
        self.assertFalse(status["finish_ok"])

    def test_wrong_endpoint_suite_generation_and_truncated_receipts_never_pass(self):
        path, original = self.record()
        corruptions = [dict(original, instance={**original["instance"], "socket": "different-instance"}),
                       dict(original, suite="integration"), dict(original, generation=original["generation"] - 1),
                       dict(original, closure={"matched": True}), dict(original, version=True),
                       dict(original, rows=[], counts={})]
        for malformed in corruptions:
            with self.subTest(malformed=malformed):
                shared.write_receipt(malformed, path)
                self.assertNotEqual(self.status()["unit"]["state"], "pass")
                self.assertFalse(self.status()["finish_ok"])
        path.write_text('{"kind":')
        self.assertEqual(self.status()["unit"]["state"], "unverified")
        self.assertFalse(self.status()["finish_ok"])

    def test_pending_attempt_is_not_replaced_by_an_older_pass(self):
        self.record()
        state = self.store.observe(self.value(), self.snapshot)
        pending = self.store.begin(state)
        self.assertEqual(self.status()["unit"]["state"], "pending")
        self.assertFalse(self.status()["finish_ok"])
        Path(pending["receipt"]).write_text('{"kind":')
        self.assertEqual(self.status()["unit"]["state"], "unverified")
        self.assertFalse(self.status()["finish_ok"])

    def test_pending_identity_uses_pid_start_time_not_volatile_scheduler_state(self):
        context = self.context()
        destination = self.store.directory / "receipt-pending.json"
        with patch.object(setup, "process_identity", return_value=(123, "R")):
            self.store.pending("unit", destination, 777, context)
        with patch.object(setup, "process_identity", return_value=(123, "S")):
            self.assertEqual(self.status()["unit"]["state"], "pending")
        with patch.object(setup, "process_identity", return_value=(456, "S")):
            self.assertEqual(self.status()["unit"]["state"], "error")

    def test_integration_pending_failure_and_skip_never_hide_a_result(self):
        self.record()
        self.store.skip(self.value(), self.snapshot, "integration", "initially not needed")
        self.record(suite="integration")
        context = self.context()
        destination = self.state / "test-integration/receipt-pending.json"
        self.store.pending("integration", destination, os.getpid(), context)
        self.assertEqual(self.status()["integration"]["state"], "pending")
        self.assertFalse(self.status()["finish_ok"])
        with self.assertRaises(ValueError):
            self.store.skip(self.value(), self.snapshot, "integration", "hide the pending run")
        _, failed = self.record(suite="integration", verdict="fail")
        shared.write_receipt(failed, destination)
        status = self.status()
        self.assertEqual(status["integration"]["state"], "fail")
        self.assertIsNone(status["integration"]["skip_reason"])
        with self.assertRaises(ValueError):
            self.store.skip(self.value(), self.snapshot, "integration", "hide the failure")
        self.assertTrue(status["finish_ok"])  # attached failure is disclosed, not called a pass.
        self.store.pending("integration", self.state / "test-integration/receipt-later.json", 99999999, context)
        self.assertEqual(self.status()["integration"]["state"], "fail")
        self.assertIsNone(self.status()["integration"]["skip_reason"])
        with self.assertRaises(ValueError):
            self.store.skip(self.value(), self.snapshot, "integration", "a dead later attempt cannot hide the completed failure")

    def test_disabled_guard_and_corrupt_state_are_prominently_non_green(self):
        self.record()
        self.store.skip(self.value(), self.snapshot, "integration", "explicit reason")
        self.snapshot["extensions"] = {"test-unit": {"enabled": False, "display_status": "off"}}
        status = self.status()
        self.assertFalse(status["finish_ok"])
        self.assertTrue(any("changes are not tracked" in reason for reason in status["not_verified_reasons"]))
        status = self.store.accept(self.value(), self.snapshot, "Owner explicitly accepts this current guard exception", {"actor": "human", "principal": "human"}, "human")
        self.assertTrue(status["finish_ok"])
        self.assertEqual(unit.notice(status)["label"].split(" · ")[0], "NOT VERIFIED")
        self.store.path.write_text('{"version":')
        status = unit.setup_status(self.state, self.ext, client=self.client, hello=self.hello)
        self.assertEqual(status["unit"]["state"], "error")
        self.assertFalse(status["finish_ok"])
        self.store.path.unlink()
        self.assertNotEqual(self.status()["unit"]["state"], "pass")

    def test_recorded_unit_has_before_after_closure_and_cli_adopts_its_own_path(self):
        self.coverage()
        self.store.skip(self.value(), self.snapshot, "integration", "unit-only change")
        with patch.object(shared, "PlainClient", return_value=self.client), contextlib.redirect_stdout(io.StringIO()) as output:
            code = unit.main(["--json", "--record", "--socket", self.hello["socket"], "--state-dir", str(self.state), "--extensions-dir", str(self.ext)])
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(result["recorded"])
        self.assertTrue(result["closure"]["matched"])
        self.assertTrue(Path(result["receipt"]).is_file())
        self.assertEqual(Path(result["receipt"]).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.status()["unit"]["state"], "pass")
        with patch.object(shared, "PlainClient", return_value=self.client), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(unit.main(["--setup-status", "--json", "--socket", self.hello["socket"], "--state-dir", str(self.state), "--extensions-dir", str(self.ext)]), 0)
        self.assertTrue(json.loads(output.getvalue())["finish_ok"])

    def test_ad_hoc_out_is_not_an_acknowledgement_even_in_the_receipt_directory(self):
        self.coverage()
        self.status()
        path = self.store.directory / "receipt-adhoc.json"
        with patch.object(shared, "PlainClient", return_value=self.client), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(unit.main(["--json", "--out", str(path), "--socket", self.hello["socket"], "--state-dir", str(self.state), "--extensions-dir", str(self.ext)]), 0)
        self.assertFalse(json.loads(path.read_text())["recorded"])
        self.assertNotEqual(self.status()["unit"]["state"], "pass")

    def test_unit_concurrent_edit_makes_the_receipt_unverified(self):
        self.coverage()

        def changed(*args, **kwargs):
            (self.ext / "sample.py").write_text("# changed while checking\n")
            return shared.row("tests", "sample", "pass", "fixture passed")

        with patch.object(unit, "tests_row", side_effect=changed):
            result = unit.collect(self.state, self.ext, client=self.client, hello=self.hello, record=True)
        shared.save_receipt(result, self.state, result["receipt"])
        self.assertEqual(result["verdict"], "unverified")
        self.assertFalse(result["closure"]["matched"])
        self.assertNotEqual(self.status()["unit"]["state"], "pass")
        self.assertFalse(self.status()["finish_ok"])


if __name__ == "__main__":
    unittest.main()
