"""Keep the opt-in non-TTY compatibility matrix in sync with concrete documented commands."""
import unittest

from cli_script_recipes_e2e import COMMON_COMMANDS, RECIPE_COMMANDS, pending_ack_args, recipe_inventory
import test_coordination_engine as coordination_fixture
from coordination_engine import CoordinationError


class RecipeInventory(unittest.TestCase):
    def test_every_concrete_documented_run_is_in_the_matrix(self):
        inventory = recipe_inventory()
        self.assertEqual(set(inventory), RECIPE_COMMANDS)
        self.assertTrue(all(references for references in inventory.values()))

    def test_matrix_report_edit_ack_explicitly_sends_another_paused_message(self):
        fixture = coordination_fixture.EngineTests()
        fixture.setUp()
        engine, owner = fixture.engine, coordination_fixture.OWNER
        epoch = engine.window()['epoch']
        target = fixture.resources['r1']
        address = {'agent':target['id'],'incarnation':target['incarnation'],
            'session':target['data']['agent']['session']['id']}
        operation = epoch+':recipe-report'
        sent = engine.send({'op':operation,'submission':operation,'to':address,
            'mode':'start','priority':'low','content':[{'type':'text','text':'REPORT private fixture'}]},owner)
        delivery = sent['delivery']
        record = engine.get(delivery)
        engine.operation(owner['principal'],operation)
        engine.edit({'op':epoch+':recipe-edit','delivery':delivery,'expect':record['revision'],
            'content':[{'type':'text','text':'REPORT corrected private fixture'}]},owner)
        # First prove the unchanged production protection still applies despite reply_to.
        plain = pending_ack_args(epoch,delivery,address)
        del plain['send_new']
        plain.update(op=epoch+':plain-ack',submission=epoch+':plain-ack')
        with self.assertRaises(CoordinationError) as raised:
            engine.send(plain,owner)
        self.assertEqual(raised.exception.kind,'pending_exists')
        ack = engine.send(pending_ack_args(epoch,delivery,address),owner)
        self.assertNotEqual(ack['delivery'],delivery)
        self.assertEqual(engine.get(delivery)['state'],'held')
        self.assertEqual(engine.get(ack['delivery'])['reply_to'],delivery)
        self.assertEqual(fixture.ledger,[])

    def test_common_agent_calls_are_included(self):
        self.assertEqual(COMMON_COMMANDS, {'pi.new', 'agents.send', 'tabs.open', 'workspaces.add', 'agents.stop'})


if __name__ == '__main__':
    unittest.main()
