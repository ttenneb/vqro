"""Keep the opt-in non-TTY compatibility matrix in sync with concrete documented commands."""
import unittest

from cli_script_recipes_e2e import COMMON_COMMANDS, RECIPE_COMMANDS, recipe_inventory


class RecipeInventory(unittest.TestCase):
    def test_every_concrete_documented_run_is_in_the_matrix(self):
        inventory = recipe_inventory()
        self.assertEqual(set(inventory), RECIPE_COMMANDS)
        self.assertTrue(all(references for references in inventory.values()))

    def test_common_agent_calls_are_included(self):
        self.assertEqual(COMMON_COMMANDS, {'pi.new', 'agents.send', 'tabs.open', 'workspaces.add', 'agents.stop'})


if __name__ == '__main__':
    unittest.main()
