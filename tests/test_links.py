"""links.open: URLs to the opener, files to an editor split, relative to the terminal's folder. No sockets."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from test_workspace_tabs import Core, load
from vqro_ext import VqroError


class Links(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.record = os.path.join(self.dir.name, "opened")
        opener = os.path.join(self.dir.name, "opener")
        with open(opener, "w", encoding="utf-8") as f:
            f.write("import sys\nwith open(sys.argv[1], 'a', encoding='utf-8') as out:\n"
                    "    out.write(''.join(arg + '\\n' for arg in sys.argv[2:]))\n")
        os.makedirs(os.path.join(self.dir.name, "src"))
        open(os.path.join(self.dir.name, "src", "main.rs"), "w").close()
        self.core = Core()
        self.core.resources["r0"] = {"id": "r0", "kind": "terminal", "argv": ["sh"], "state": "live", "cwd": self.dir.name}
        self.core.apply([
            {"op": "set", "key": "view/term-r0", "value": {"kind": "terminal", "resource": "r0"}},
            {"op": "set", "key": "layout/main", "value": {"tabs": [{"title": "sh", "node": {"view": "term-r0"}}], "active": 0}},
            {"op": "set", "key": "workspace/active", "value": {"layout": "main"}},
            {"op": "set", "key": "doc/settings/links", "value": {"opener": [sys.executable, opener, self.record], "editor": ["myedit", "--flag"]}}], "setup")
        mods = load(self.core, "panes", "links")
        self.core.vqro.call = self.call_through(self.core.call)
        self.mods = mods

    def call_through(self, call):
        """Nested command.invoke reaches the other extension, as the core routes it."""
        def routed(method, params=None):
            if method == "command.invoke":
                return self.core.invoke(params["name"], params.get("args"))
            return call(method, params)
        return routed

    def tearDown(self):
        self.dir.cleanup()

    def ctx(self, link):
        return {"layout": "main", "layout_version": self.core.version("layout/main"), "path": [0], "view": "term-r0",
                "kind": "terminal", "resource": "r0", "tab_path": [], "tab_index": 0, "link": link, "link_kind": link["kind"]}

    def opened(self):
        for _ in range(50):
            if os.path.exists(self.record):
                with open(self.record, encoding="utf-8") as f:
                    return f.read().split("\n")[:-1]
            time.sleep(0.05)
        return None

    def test_a_url_goes_to_the_opener(self):
        out = self.core.handlers["links.open"]({"context": self.ctx({"kind": "url", "text": "https://example.org/zz"})})
        self.assertEqual(out["opened"], "https://example.org/zz")
        self.assertEqual(self.opened(), ["https://example.org/zz"])

    def test_a_non_ascii_url_reaches_the_python_opener_unchanged(self):
        url = "https://example.org/café/λ"
        self.core.handlers["links.open"]({"context": self.ctx({"kind": "url", "text": url})})
        self.assertEqual(self.opened(), [url])

    def test_a_relative_file_opens_in_an_editor_split_at_its_line(self):
        out = self.core.handlers["links.open"]({"context": self.ctx({"kind": "path", "text": "src/main.rs", "line": 12, "column": 5})})
        path = os.path.join(self.dir.name, "src", "main.rs")
        spawn = [p for m, p in self.core.calls if m == "resource.spawn"][-1]
        self.assertEqual(spawn, {"cwd": os.path.dirname(path), "argv": ["myedit", "--flag", "+12", path], "observation": True})
        tab = self.core.value("layout/main")["tabs"][0]["node"]
        self.assertEqual(tab["split"], "h")
        self.assertEqual(tab["children"][0], {"view": "term-r0"})
        self.assertEqual(out, {"client": {"focus": {"view": tab["children"][1]["view"]}}})

    def test_system_opens_absolute_files_and_folders_without_a_pane(self):
        for name in ("src/main.rs", "src"):
            for context in ({}, self.ctx({"kind": "path", "text": name})):
                with self.subTest(name=name, context=context):
                    path = os.path.join(self.dir.name, *name.split("/"))
                    before = self.core.value("layout/main")
                    calls = list(self.core.calls)
                    receipt = {"opened": path, "with": sys.executable}
                    with mock.patch.dict(self.core.handlers["links.open"].__globals__,
                                         launch=mock.Mock(return_value=receipt)):
                        out = self.core.handlers["links.open"]({
                            "link": {"kind": "path", "text": path, "line": 12},
                            "with": "system", "context": context})
                        self.core.handlers["links.open"].__globals__["launch"].assert_called_once_with(
                            self.core.value("doc/settings/links")["opener"] + [path], path)
                    self.assertEqual(out, receipt)
                    self.assertEqual(self.core.value("layout/main"), before)
                    self.assertEqual(self.core.calls, calls)

    def test_system_relative_paths_keep_resource_and_layout_resolution(self):
        self.core.apply([{"op": "set", "key": "doc/layout/main", "value": {"cwd": self.dir.name}}], "folder")
        for context in ({"resource": "r0"}, {"layout": "main"}):
            with self.subTest(context=context):
                path = os.path.join(self.dir.name, "src", "main.rs")
                with mock.patch.dict(self.core.handlers["links.open"].__globals__, launch=mock.Mock()) as namespace:
                    self.core.handlers["links.open"]({"link": {"kind": "path", "text": "src/main.rs"},
                                                       "with": "system", "context": context})
                    namespace["launch"].assert_called_once_with(
                        self.core.value("doc/settings/links")["opener"] + [path], path)
                self.assertFalse(any(method == "resource.spawn" for method, _ in self.core.calls))

    def test_system_missing_file_is_not_found_without_launching(self):
        before = self.core.value("layout/main")
        for text in (os.path.join(self.dir.name, "missing"), "missing"):
            with self.subTest(text=text), mock.patch.dict(
                    self.core.handlers["links.open"].__globals__, launch=mock.Mock()) as namespace:
                with self.assertRaises(VqroError) as error:
                    self.core.handlers["links.open"]({"link": {"kind": "path", "text": text},
                                                       "with": "system", "context": {"resource": "r0"}})
                self.assertEqual(error.exception.kind, "not_found")
                namespace["launch"].assert_not_called()
        self.assertEqual(self.core.value("layout/main"), before)

    def test_unknown_with_is_invalid_and_never_falls_back(self):
        links = ({"kind": "url", "text": "https://example.org"},
                 {"kind": "path", "text": "src/main.rs"},
                 {"kind": "path", "text": "src"},
                 {"kind": "path", "text": "missing"})
        before = self.core.value("layout/main")
        for link in links:
            for value in ("editor", "unknown", "", None, False, [], {}):
                with self.subTest(link=link, value=value), mock.patch.dict(
                        self.core.handlers["links.open"].__globals__, launch=mock.Mock()) as namespace:
                    with self.assertRaises(VqroError) as error:
                        self.core.handlers["links.open"]({"link": link, "with": value, "context": self.ctx(link)})
                    self.assertEqual(error.exception.kind, "invalid")
                    namespace["launch"].assert_not_called()
        self.assertEqual(self.core.value("layout/main"), before)
        self.assertFalse(any(method == "resource.spawn" for method, _ in self.core.calls))

    def test_default_file_open_still_requires_a_pane(self):
        path = os.path.join(self.dir.name, "src", "main.rs")
        with self.assertRaises(VqroError) as error:
            self.core.handlers["links.open"]({"link": {"kind": "path", "text": path}})
        self.assertEqual(error.exception.kind, "invalid")
        self.assertFalse(any(method == "resource.spawn" for method, _ in self.core.calls))

    def test_windows_default_opener_uses_startfile_for_literal_urls_folders_and_files(self):
        self.core.apply([{"op": "set", "key": "doc/settings/links", "value": {}}], "default opener")
        names = (r"C:\lab\a&calc.exe&.txt", r"C:\lab\%PATH%.txt", "C:\\lab\\a spaced café.txt")
        for kind in ("url", "folder", "file"):
            for name in names:
                target = "https://example.org/" + name.rsplit("\\", 1)[-1] if kind == "url" else name
                with self.subTest(kind=kind, target=target), \
                        mock.patch.object(sys, "platform", "win32"), \
                        mock.patch.object(os, "startfile", create=True) as startfile, \
                        mock.patch("subprocess.Popen") as popen, \
                        mock.patch("threading.Thread") as thread, \
                        mock.patch.object(os.path, "isabs", return_value=True), \
                        mock.patch.object(os.path, "isdir", return_value=kind == "folder"), \
                        mock.patch.object(os.path, "isfile", return_value=kind == "file"):
                    out = self.core.handlers["links.open"]({
                        "link": {"kind": "url" if kind == "url" else "path", "text": target}, "with": "system"})
                    startfile.assert_called_once_with(target)
                    popen.assert_not_called()
                    thread.assert_not_called()
                    self.assertEqual(out, {"opened": target, "with": "startfile"})
        self.assertFalse(any(method == "resource.spawn" for method, _ in self.core.calls))

    def test_windows_startfile_error_reports_unavailable_and_setting(self):
        self.core.apply([{"op": "set", "key": "doc/settings/links", "value": {}}], "default opener")
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(os, "startfile", create=True, side_effect=OSError(2, "not associated")), \
                mock.patch("subprocess.Popen") as popen, mock.patch("threading.Thread"):
            with self.assertRaises(VqroError) as error:
                self.core.handlers["links.open"]({"link": {"kind": "url", "text": "https://example.org"}})
            self.assertEqual(error.exception.kind, "unavailable")
            self.assertIn("doc/settings/links.opener", str(error.exception))
            popen.assert_not_called()

    def test_windows_configured_opener_stays_literal_argv(self):
        target = "https://example.org/a&calc.exe&%PATH%.txt"
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(os, "startfile", create=True) as startfile, \
                mock.patch("subprocess.Popen") as popen, mock.patch("threading.Thread"):
            out = self.core.handlers["links.open"]({"link": {"kind": "url", "text": target}})
            popen.assert_called_once_with(self.core.value("doc/settings/links")["opener"] + [target],
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.PIPE, start_new_session=True)
            startfile.assert_not_called()
            self.assertEqual(out, {"opened": target, "with": sys.executable})

    def test_a_missing_file_says_so_and_changes_nothing(self):
        before = self.core.value("layout/main")
        with self.assertRaises(VqroError) as e:
            self.core.handlers["links.open"]({"context": self.ctx({"kind": "path", "text": "nope/x.rs"})})
        self.assertEqual(e.exception.kind, "not_found")
        self.assertEqual(self.core.value("layout/main"), before)

    def test_without_a_link_nothing_opens(self):
        with self.assertRaises(VqroError):
            self.core.handlers["links.open"]({"context": {}})
        self.assertIsNone(self.opened() if os.path.exists(self.record) else None)

    def test_menu_items_match_the_link_kind(self):
        url = self.core.value("menu/links.open-url")
        path = self.core.value("menu/links.open-file")
        self.assertEqual((url["when"], path["when"]), ({"link_kind": "url"}, {"link_kind": "path"}))


if __name__ == "__main__":
    unittest.main()
