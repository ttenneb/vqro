"""Workspace folder creation and project-folder settings use only extension policy and public state."""
import errno
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from test_workspace_tabs import Core, LaggingCore, VqroError, load


class WorkspaceFolders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.projects = self.home / "Projects"
        self.projects.mkdir()
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.core = Core()
        self.ws = load(self.core, "workspaces")["workspaces"]
        self.core.notify = mock.Mock()

    def set_project_dir(self, path):
        return self.core.handlers["workspaces.project_dir"]({"text": str(path)})

    def add(self, path):
        return self.core.handlers["workspaces.add"]({"text": str(path)})

    def paths(self):
        return [item["path"] for item in (self.core.value("doc/workspaces/list") or {}).get("items", [])]

    def test_bare_name_is_created_under_configured_project_folder_and_added(self):
        base = self.home / "custom"
        base.mkdir()
        self.set_project_dir(base)
        self.add("new-project")
        path = base / "new-project"
        self.assertTrue(path.is_dir())
        self.assertEqual(self.paths(), [str(path)])
        self.core.notify.assert_called_once_with(f"created {path}", "ok")

    def test_existing_folder_is_added_without_mkdir(self):
        path = self.projects / "existing"
        path.mkdir()
        with mock.patch("os.mkdir") as mkdir:
            self.add(path)
        mkdir.assert_not_called()
        self.assertEqual(self.paths(), [str(path)])

    def test_already_added_missing_folder_is_refused_without_mkdir(self):
        for core_class in (Core, LaggingCore):
            with self.subTest(core=core_class.__name__):
                self.core = core_class()
                load(self.core, "workspaces")
                path = self.projects / f"deleted-{core_class.__name__}"
                path.mkdir()
                self.add(path)
                path.rmdir()
                self.core.notify = mock.Mock()
                with mock.patch("os.mkdir", wraps=os.mkdir) as mkdir:
                    with self.assertRaises(VqroError) as error:
                        self.add(path)
                self.assertEqual((error.exception.kind, str(error.exception)), ("conflict", "already added"))
                mkdir.assert_not_called()
                self.assertFalse(path.exists())
                self.core.fresh()
                self.assertEqual(self.paths(), [str(path)])
                self.core.notify.assert_not_called()

    def test_missing_parent_is_refused_without_creating_or_adding(self):
        path = self.projects / "missing" / "child"
        with self.assertRaises(VqroError) as error:
            self.add(path)
        self.assertIn(str(path), str(error.exception))
        self.assertIn(os.strerror(errno.ENOENT), str(error.exception))
        self.assertFalse(path.parent.exists())
        self.assertEqual(self.paths(), [])
        self.core.notify.assert_not_called()

    def test_file_in_the_way_is_refused_without_adding(self):
        path = self.projects / "file"
        path.write_text("keep me")
        with self.assertRaises(VqroError) as error:
            self.add(path)
        self.assertIn(str(path), str(error.exception))
        self.assertIn(os.strerror(errno.EEXIST), str(error.exception))
        self.assertEqual(path.read_text(), "keep me")
        self.assertEqual(self.paths(), [])

    def test_file_as_parent_is_refused_without_adding(self):
        parent = self.projects / "file"
        parent.write_text("keep me")
        path = parent / "child"
        with self.assertRaises(VqroError) as error:
            self.add(path)
        self.assertIn(str(path), str(error.exception))
        self.assertIn(os.strerror(errno.ENOTDIR), str(error.exception))
        self.assertEqual(self.paths(), [])

    def test_permission_failure_names_reason_and_path_and_does_not_add(self):
        path = self.projects / "denied"
        with mock.patch("os.mkdir", side_effect=PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))):
            with self.assertRaises(VqroError) as error:
                self.add(path)
        self.assertIn(str(path), str(error.exception))
        self.assertIn(os.strerror(errno.EACCES), str(error.exception))
        self.assertFalse(path.exists())
        self.assertEqual(self.paths(), [])

    def test_absolute_path_is_created_in_place_not_under_project_folder(self):
        path = self.home / "absolute"
        self.add(path)
        self.assertTrue(path.is_dir())
        self.assertEqual(self.paths(), [str(path)])

    def test_bare_name_uses_default_project_folder(self):
        self.add("default-project")
        self.assertEqual(self.paths(), [str(self.projects / "default-project")])
        self.assertTrue((self.projects / "default-project").is_dir())

    def test_relative_path_with_slash_keeps_current_directory_resolution(self):
        path = self.projects / "relative"
        raw = os.path.relpath(path)
        self.assertIn(os.sep, raw)
        self.add(raw)
        self.assertEqual(self.paths(), [str(path)])
        self.assertTrue(path.is_dir())

    def test_home_and_home_relative_paths_still_work(self):
        self.add("~")
        self.add("~/new-folder")
        self.assertEqual(self.paths(), [str(self.home), str(self.home / "new-folder")])
        self.assertTrue((self.home / "new-folder").is_dir())

    def test_project_folder_default_projects_else_home(self):
        self.assertEqual(self.ws["project_dir"](), str(self.projects))
        self.projects.rmdir()
        self.assertEqual(self.ws["project_dir"](), str(self.home))
        self.projects.write_text("not a folder")
        self.assertEqual(self.ws["project_dir"](), str(self.home))

    def test_project_folder_setting_is_resolved_published_and_preserves_other_prefs(self):
        self.core.apply([{"op": "set", "key": "doc/settings/workspaces", "value": {"open_shell_when_empty": False}}], "setup")
        self.set_project_dir("~/Projects/../custom")
        path = str(self.home / "custom")
        self.assertEqual(self.core.value("doc/settings/workspaces"), {"project_dir": path, "open_shell_when_empty": False})
        self.assertEqual(self.ws["project_dir"](), path)
        row = next(row for row in self.core.live["settings.page.workspaces"]["items"] if row["text"] == "Project folder")
        self.assertEqual(row["detail"], path)
        self.assertEqual(row["prefill"], path)
        self.assertEqual(row["command"], "workspaces.project_dir")
        self.assertTrue(row["input"])
        self.assertEqual(self.core.inputs["workspaces.project_dir"], row["input"])

    def test_project_folder_setting_retries_against_fresh_preferences(self):
        self.core = LaggingCore()
        load(self.core, "workspaces")
        self.core.apply([{"op": "set", "key": "doc/settings/workspaces", "value": {"open_shell_when_empty": False}}], "setup")
        self.set_project_dir("~/custom")
        self.assertEqual(self.core.value("doc/settings/workspaces"), {"project_dir": str(self.home / "custom"), "open_shell_when_empty": False})

    def test_empty_project_folder_setting_is_refused_without_mutation(self):
        for text in ("", "   "):
            with self.assertRaises(VqroError):
                self.set_project_dir(text)
        self.assertIsNone(self.core.value("doc/settings/workspaces"))

    def test_switcher_keeps_one_prompt_for_folder_path_or_new_name(self):
        row = self.ws["switcher"]()["items"][-1]
        self.assertEqual(row["command"], "workspaces.add")
        self.assertEqual(row["input"], "Folder path, or a new folder name")
        self.assertEqual(self.core.inputs["workspaces.add"], row["input"])

    def test_creation_happens_once_outside_list_cas_retries(self):
        self.core = LaggingCore()
        load(self.core, "workspaces")
        self.add(self.projects)  # Leave the extension cache behind the store.
        path = self.projects / "new-project"
        with mock.patch("os.mkdir", wraps=os.mkdir) as mkdir:
            self.add("new-project")
        mkdir.assert_called_once_with(str(path))
        self.assertEqual([i["path"] for i in self.core.store["doc/workspaces/list"]["value"]["items"]], [str(self.projects), str(path)])


if __name__ == "__main__":
    unittest.main()
