"""Running-Pi model declarations, recorded catalogues only; no sessions or model calls."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "extensions"))
from pi_bridge import control


class RecordedPi:
    def __init__(self, models, state):
        self.models, self.state = models, state

    async def request(self, command):
        data = {"get_state": self.state, "get_available_models": {"models": self.models},
                "get_available_thinking_levels": {"levels": []}, "get_commands": {"commands": []}}[command]
        return {"outcome": "accepted", "data": data}


class PiModelsTests(unittest.IsolatedAsyncioTestCase):
    async def test_complete_recorded_catalogue_not_first_64(self):
        recorded = json.loads((Path(__file__).parent / "fixtures/pi_metadata_1.5.2.json").read_text())
        models = recorded["get_available_models"]["models"]
        options, native = await control.read(RecordedPi(models, recorded["get_state"]))
        model = next(row for row in options if row["id"] == "model")
        self.assertEqual({c["value"] for c in model["choices"]}, {control.model_value(m) for m in models})
        self.assertLess(len(json.dumps(options).encode()), 56 * 1024)
        self.assertIn("switchable now", model["description"].lower())
        self.assertEqual(model['choice_status'], 'switchable_now')
        self.assertEqual({c['group'] for c in model['choices']}, {m['provider'] for m in models})

    async def test_provider_after_first_64_is_not_hidden(self):
        models = [{"provider": "anthropic", "id": f"fake-{n}"} for n in range(80)]
        models.append({"provider": "openai-codex", "id": "fake-luna", "name": "Luna"})
        options, _ = await control.read(RecordedPi(models, {"model": models[0]}))
        model = next(row for row in options if row["id"] == "model")
        declarations = control.Declarations()
        declarations.update(options, [])
        self.assertEqual(declarations.configure({"id": "model", "value": control.model_value(models[-1])}),
                         ("set_model", {"provider": "openai-codex", "modelId": "fake-luna"}))

    async def test_count_and_byte_bounds_disclose_how_many_models_are_missing(self):
        models = [{'provider': 'p', 'id': str(n), 'name': 'N' * 80} for n in range(control.MAX_MODELS + 1)]
        options, _ = await control.read(RecordedPi(models, {'model': models[-1]}))
        model = next(row for row in options if row['id'] == 'model')
        shown = len(model['choices'])
        self.assertLess(shown, len(models))
        self.assertLessEqual(shown, control.MAX_MODELS)
        self.assertLessEqual(len(json.dumps(model['choices'], ensure_ascii=False, separators=(',', ':')).encode()), control.MODEL_CHOICES_BYTES)
        self.assertIn(f'{len(models) - shown} more models not shown', model['description'])
        declarations = control.Declarations()
        declarations.update(options, [])
        self.assertNotEqual(declarations.configure({'id': 'model', 'value': control.model_value(models[-1])})[0], 'set_model')

    async def test_current_value_label_is_bounded_like_choice_labels(self):
        current = {'provider': 'p', 'id': 'current', 'name': '界' * 100000}
        options, _ = await control.read(RecordedPi([current], {'model': current}))
        model = next(row for row in options if row['id'] == 'model')
        self.assertLessEqual(len(model['value_label']), 220)
        self.assertEqual(model['value_label'], 'p · ' + '界' * 80)

    async def test_native_pair_is_not_split_or_confused_with_another_provider(self):
        models = [{'provider': 'custom/provider', 'id': 'model/one'}, {'provider': 'custom', 'id': 'provider/model/one'}]
        options, _ = await control.read(RecordedPi(models, {'model': models[0]}))
        declarations = control.Declarations()
        declarations.update(options, [])
        self.assertNotEqual(control.model_value(models[0]), control.model_value(models[1]))
        for model in models:
            self.assertEqual(declarations.configure({'id': 'model', 'value': control.model_value(model)}),
                             ('set_model', {'provider': model['provider'], 'modelId': model['id']}))

    async def test_named_account_discloses_and_refuses_other_provider_models(self):
        models = [{'provider': 'named-alias', 'id': 'allowed'}, {'provider': 'other', 'id': 'offered'}]
        options, _ = await control.read(RecordedPi(models, {'model': models[0]}))
        declarations = control.Declarations()
        declarations.account_provider = 'named-alias'  # explicit launcher metadata, not auth inspection
        declarations.update(options, [])
        choice = declarations.options[0]['choices'][1]
        self.assertEqual(choice.get('status'), 'not_usable_with_account')
        command, reason = declarations.configure({'id': 'model', 'value': control.model_value(models[1])})
        self.assertNotEqual(command, 'set_model')
        self.assertIn('new input would be refused', reason)
        self.assertEqual(declarations.configure({'id': 'model', 'value': control.model_value(models[0])})[0], 'set_model')

    async def test_bridge_uses_its_own_named_account_launch_metadata(self):
        from pi_bridge.program import Bridge
        env = {'VQRO_ACCOUNT': json.dumps({'id': 'named'}),
               'VQRO_PI_ACCOUNT': json.dumps({'id': 'named', 'native_provider': 'named-alias'})}
        bridge = Bridge(['fake-pi'], cwd=Path('/private-fixture'), env=env, token='fixture-only')
        self.assertEqual(bridge.declared.account_provider, 'named-alias')
        shared = Bridge(['fake-pi'], cwd=Path('/private-fixture'), env={}, token='fixture-only')
        self.assertIsNone(shared.declared.account_provider)

    async def test_combined_facts_shrink_models_and_keep_exact_notice(self):
        from types import SimpleNamespace
        from pi_bridge.program import Bridge
        recorded = json.loads((Path(__file__).parent / 'fixtures/pi_metadata_1.5.2.json').read_text())
        options, _ = await control.read(RecordedPi(recorded['get_available_models']['models'], recorded['get_state']))
        bridge = Bridge(['fake-pi'], cwd=Path('/private-fixture'), env={}, token='fixture-only')
        bridge.declared.update(options, [{'name': 'cmd' + str(n), 'description': 'x' * 300} for n in range(64)])
        bridge.pi = SimpleNamespace(snapshot=lambda: {'status': 'blocked', 'available': True, 'run': {}, 'queues': {},
                                                     'requests': [{'message': '界\\\"' * 4000}]})
        facts = bridge.facts()
        from vqro_provider import facts as validate_facts
        validate_facts(facts)
        self.assertLessEqual(len(json.dumps(facts['data'], ensure_ascii=False).encode()), 65536)
        model = next(row for row in facts['data']['agent']['config'] if row['id'] == 'model')
        missing = len(recorded['get_available_models']['models']) - len(model['choices'])
        self.assertGreater(missing, 0)
        self.assertIn(f'{missing} more models not shown', model['description'])

    async def test_current_model_not_offered_is_not_switchable(self):
        current = {"provider": "old-account", "id": "current"}
        options, _ = await control.read(RecordedPi([{"provider": "new-account", "id": "offered"}], {"model": current}))
        declarations = control.Declarations()
        declarations.update(options, [])
        command, _ = declarations.configure({"id": "model", "value": control.model_value(current)})
        self.assertNotEqual(command, "set_model")


if __name__ == "__main__":
    unittest.main()
