"""Optional discovery metadata uses the existing SDK declaration seam (no core)."""
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "extensions"))
from vqro_ext import Extension


class CommandMetadata(unittest.TestCase):
    def extension(self):
        ext = Extension.__new__(Extension)
        ext.handlers, ext.titles, ext.inputs = {}, {}, {}
        ext.seq, ext.epoch, ext.event_types, ext.view_content = 0, "fixture", [], None
        calls = []
        ext.vqro = SimpleNamespace(call=lambda method, params: calls.append((method, params)))
        return ext, calls

    def test_optional_careful_uses_existing_registration_and_replacement_clears_it(self):
        ext, calls = self.extension()
        ext.command('careful', 'Careful', careful='Changes focus; may open a shell.')(lambda _: None)
        with patch('vqro_ext.threading.Event'):
            ext.run()
        self.assertEqual(calls[0], ('command.register', {'name':'careful','title':'Careful',
            'careful':'Changes focus; may open a shell.'}))
        calls.clear()
        ext.command('careful', 'Replaced')(lambda _: None)
        with patch('vqro_ext.threading.Event'):
            ext.run()
        self.assertNotIn('careful', calls[0][1])

    def test_optional_metadata_is_registered_as_json_not_shell_strings(self):
        ext, calls = self.extension()
        schema = {"type": "object", "properties": {"text": {"type": "string"}}}
        examples = [{"description": "Literal text", "args": {"text": "It's $HOME; `literal`\n雪"}}]
        ext.command("fixture.show", "Show text", "Text", description="A summary",
                    args_schema=schema, examples=examples)(lambda args: None)
        ext.command("plain", "Unchanged")(lambda args: None)
        with patch("vqro_ext.threading.Event"):
            ext.run()
        self.assertEqual(calls[:2], [
            ("command.register", {"name": "fixture.show", "title": "Show text", "input": "Text",
                                  "description": "A summary", "args_schema": schema, "examples": examples}),
            ("command.register", {"name": "plain", "title": "Unchanged"})])
        calls.clear()
        ext.command("fixture.show", "Replaced")(lambda args: None)
        with patch("vqro_ext.threading.Event"):
            ext.run()
        self.assertEqual(calls[0], ("command.register", {"name": "fixture.show", "title": "Replaced"}))


if __name__ == "__main__":
    unittest.main()
