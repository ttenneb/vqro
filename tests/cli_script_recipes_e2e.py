"""Opt-in non-TTY recipe matrix: real extensions/core/bridge, private fake Pi, no model calls.

Run with --run --vqro /private/debug/vqro --hc /path/to/herdr-core.
Recipe identifiers/versions/models are observations to substitute, not runnable literal IDs.
The companion unit test inventories every concrete `vqro run` command in the recipe sources.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import traceback

from extension_layout import install_extensions
from python_interpreter import python
from pi_provider_e2e import E2E, REPO, identity

RECIPE_COMMANDS = {
    'tasking.open', 'tasking.status', 'claude-code.new', 'agent-notices.status', 'agent-notices.setup',
    'pi.new', 'pi.repair_launch_notices', 'agents.configure', 'agents.context', 'agents.stop', 'coordination.inbox.list',
    'coordination.inbox.get', 'coordination.inbox.op', 'coordination.inbox.window', 'coordination.scope',
    'coordination.inbox.send', 'coordination.inbox.edit', 'panes.make_group',
    'tabs.new_in_group', 'tabs.move_to_group', 'tabs.convert_to_stack',
    'tabs.convert_to_tabs', 'tabs.move_stack_child', 'tabs.move_to_workspace', 'workspaces.open',
    'collections.create', 'collections.rename',
}
COMMON_COMMANDS = {'pi.new', 'agents.send', 'tabs.open', 'workspaces.add', 'agents.stop'}


def recipe_inventory():
    """Include split-line inline recipes; exclude only the non-executable coord.<name> template."""
    result = {}
    for path in sorted([*(REPO/'extensions').glob('*.md'), *(REPO/'docs/recipes').glob('*.md')]):
        text = path.read_text()
        for match in re.finditer(r'\bvqro\s+run\s+([a-zA-Z][\w.-]*)(?![\w.-])', text):
            if text[match.end():].startswith('<'):
                continue
            result.setdefault(match[1], []).append(f'{path.relative_to(REPO)}:{text.count(chr(10), 0, match.start()) + 1}')
    return result


def pending_ack_args(epoch, delivery, address):
    # Two intentional messages to this paused target: reply_to alone must not bypass pending protection.
    return {'op':epoch+':recipe-ack','submission':epoch+':recipe-ack','to':address,
        'mode':'start','priority':'low','reply_to':delivery,'send_new':True,
        'content':[{'type':'text','text':'ACK private fixture'}]}


class Recipes(E2E):
    def set(self, key, value):
        entry = self.call('workspace.get', {'key':key})
        return self.call('workspace.apply', {'ops':[{'op':'set','key':key,'value':value,
            'expect':entry['version'] if entry else 0}], 'note':'private CLI recipe fixture'})

    def run_command(self, name, args=None, *, chooser=None):
        # E2E.command uses capture_output, never a terminal. stdin is explicitly closed as well.
        process = subprocess.run([str(self.args.vqro),'run','--json',name,json.dumps(args or {})],
            env=self.env,cwd=self.root/'work',stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=20)
        self.covered.add(name)
        record = {'recipe_command':name,'args':args or {},'code':process.returncode,'stderr':process.stderr}
        self.log.append(record)
        if chooser:
            assert process.returncode and not process.stdout, record
            error = json.loads(process.stderr)['error']
            data = error['data']
            assert data.get('next'), error
            assert data.get('outcome') == chooser, error
            if chooser == 'indeterminate':
                assert data['result']['client']['popup'], error
                assert 'do not resend' in data['next']['text'], error
            assert 'script interaction not supported' not in process.stderr, record
            record['refusal_reason'] = error['message']
            return data
        assert process.returncode == 0 and not process.stderr, record
        result = json.loads(process.stdout)
        assert not isinstance(result, dict) or not result.get('client', {}).get('popup'), result
        record['result'] = result
        return result

    def layout(self, name='main'):
        return self.call('workspace.get', {'key':'layout/'+name})

    def seed_tabs(self):
        self.set('layout/main', {'tabs':[
            {'title':'One','node':{'view':'one'}},
            {'title':'Destination','node':{'tabs':[{'title':'Two','node':{'view':'two'}}],'active':0}},
            {'title':'Three','node':{'view':'three'}}], 'active':0})
        return self.layout()['version']

    def run(self):
        inventory = recipe_inventory()
        assert set(inventory) == RECIPE_COMMANDS, inventory
        self.covered = set()
        self.log.append({'recipe_inventory':inventory,'stdin':'DEVNULL','stdout':'PIPE','stderr':'PIPE'})
        install_extensions(REPO/'extensions',self.root/'ext',defaults=False,
            include=('*.py','manifests/*.json','pi_bridge/**','pi_accounts/**','tasking_tools/**'))
        self.hc_process = identity(self.hc('server','start')['pid'])
        self.start()
        owner = self.call('workspace.get',{'key':'doc/principals/owner'})
        if not owner or not isinstance(owner.get('value'),str):
            self.call('workspace.owner.bootstrap',{'principal':'p:recipe-owner'})
            owner = self.call('workspace.get',{'key':'doc/principals/owner'})
        self.env['VQRO_PRINCIPAL'] = owner['value']
        for view in ('one','two','three'):
            self.set('view/'+view,{'kind':'panel','items':[{'text':view}]})
        self.seed_tabs()
        self.set('doc/settings/workspaces',{'open_shell_when_empty':False})
        native = [python(),str(REPO/'tests/fixtures/fake_pi.py'),'--bridge-e2e','--trace-file',str(self.root/'native.jsonl')]
        self.set('doc/settings/pi',{'runtimes':[{'name':'pi','argv':native,
            'bridge_argv':[str(self.args.vqro.parent/'vqro-bridge-pi')]}]})
        self.set('doc/settings/claude-code',{'runtimes':[
            {'name':name,'argv':['/bin/false']} for name in ('fixture-a','fixture-b')]})
        modules = {'tabs':'tabs','panes':'panes','agents':'agents','pi':'pi','accounts':'accounts',
            'workspaces':'workspaces','coord':'coordination','tasking':'tasking',
            'agent-notices':'agent_notices','claude-code':'claude_code','collections':'agent_collections'}
        self.call('workspace.apply',{'ops':[{'op':'set','key':'extension/'+name,'value':{
            'enabled':True,'argv':[python(),str(self.root/'ext'/(module+'.py'))]}} for name,module in modules.items()]})
        required = (RECIPE_COMMANDS | COMMON_COMMANDS) - {name for name in RECIPE_COMMANDS if name.startswith('coordination.')}
        self.wait(lambda: required <= {row['name'] for row in self.call('command.list')['commands']},'recipe commands',timeout=30)
        self.wait(lambda: self.call('command.invoke',{'name':'coord.status'})['state']=='ready','coord ready')
        self.wait(lambda: self.run_command('tasking.status').get('stage')=='ready','tasking ready')
        self.run_command('tasking.open',chooser='indeterminate')  # Board requests a popup, not a CLI answer.
        self.run_command('claude-code.new',{'account':'claude-a'},chooser='indeterminate')  # Runtime chooser.
        self.run_command('agents.context')
        self.run_command('tabs.open',{'argv':['/bin/sh'],'cwd':str(self.root/'work')})
        self.run_command('workspaces.add',{'path':str(self.root/'work'/'new-folder')})
        assert (self.root/'work'/'new-folder').is_dir()
        # docs/recipes/launch-placement.md: placement target only, never a popup or shell.
        placed = self.run_command('workspaces.open',{'path':str(self.root/'work'/'new-folder'),'materialize':True})
        assert self.layout(placed['layout']), placed
        launched = self.run_command('pi.new',{'runtime':'pi','model':'fixture/fake-large','thinking':'high',
            'account':'normal','cwd':str(self.root/'work')})
        rid = launched['agent']
        # Owner-created hosts have no managed original agent-parent witness to repair.
        # The documented public script must refuse, never adopt the owner's identity.
        refused = self.run_command('pi.repair_launch_notices',{'host':launched['host']},chooser='rejected')
        assert refused['kind']=='unavailable' and refused['phase']=='notice_repair',refused
        spare = self.run_command('pi.new',{'runtime':'pi','thinking':'high','account':'normal','cwd':str(self.root/'work')})
        # Exercise the documented owner inspect/resume path on the unused child;
        # keep rid paused for the pending-message inspection controls below.
        scope = 'agent:' + spare['agent']
        preview = self.run_command('coordination.scope',{'action':'inspect','scope':scope})
        gate_window = self.run_command('coordination.inbox.window')['epoch']
        self.run_command('coordination.scope',{'op':gate_window+':recipe-resume','action':'resume','scope':scope,'expect':preview['expect']})
        agent = self.wait(lambda: (row if (row := self.resource(rid)) and row.get('data',{}).get('agent',{}).get('config') else None),'fake Pi config')
        for setting in ('model','thinking_level'):
            option = next(row for row in agent['data']['agent']['config'] if row['id']==setting)
            value = option['choices'][-1]['value']
            self.run_command('agents.configure',{'resource':rid,'id':setting,'value':value})
        self.run_command('agent-notices.status',{'agent':rid})
        self.run_command('agent-notices.setup',{'resource':rid})
        self.run_command('agents.send',{'resource':rid,'text':'must not send without a mode'},chooser='rejected')
        self.run_command('agents.send',{'resource':rid,'mode':'start','text':'private non-TTY fake prompt'})
        self.run_command('agents.stop',{'resource':rid},chooser='indeterminate')  # Stop requires consent.
        assert self.resource(rid)['available']

        # Existing-agent collection recipes: organization only, no selection or launch.
        self.set('layout/recipe-collections', {'tabs': [{'title': 'Existing', 'node': {'view': 'one'}}], 'active': 0})
        active = self.call('workspace.get', {'key': 'workspace/active'})
        self.wait(lambda: self.call('workspace.get', {'key': 'view/agents-' + rid})
                  and self.call('workspace.get', {'key': 'view/agents-' + spare['agent']}), 'existing agent views')
        created = self.run_command('collections.create', {'layout': 'recipe-collections', 'title': 'Workers',
                                                         'agents': [rid, spare['agent']]})
        organized = self.layout('recipe-collections')
        group = organized['value']
        assert group['active'] == 0 and len(group['tabs']) == 2, organized
        assert group['tabs'][0]['node'] == {'view': 'one'}, organized
        assert [child['node']['view'] for child in group['tabs'][1]['node']['tabs']] == ['agents-' + rid, 'agents-' + spare['agent']], organized
        renamed = self.run_command('collections.rename', {'stack_id': created['stack_id'], 'title': 'Review'})
        renamed_tab = self.layout('recipe-collections')['value']['tabs'][1]
        assert renamed['state'] == 'renamed' and renamed_tab['node']['title'] == renamed_tab['title'] == 'Review'
        assert self.call('workspace.get', {'key': 'workspace/active'}) == active
        assert self.resource(rid)['available'] and self.resource(spare['agent'])['available']

        # Coordination starts paused; pending records can be inspected/edited without native delivery.
        window = self.run_command('coordination.inbox.window')
        epoch = window['epoch']
        target = self.resource(rid)
        address = {'agent':rid,'incarnation':target['incarnation'],'session':target['data']['agent']['session']['id']}
        operation = epoch+':recipe-report'
        sent = self.run_command('coordination.inbox.send',{'op':operation,'submission':operation,'to':address,
            'mode':'start','priority':'low','content':[{'type':'text','text':'REPORT private fixture'}]})
        delivery = sent['delivery']
        record = self.run_command('coordination.inbox.get',{'delivery':delivery})
        self.run_command('coordination.inbox.op',{'op':operation})
        self.run_command('coordination.inbox.list',{'target':rid})
        self.run_command('coordination.inbox.edit',{'op':epoch+':recipe-edit','delivery':delivery,
            'expect':record['revision'],'content':[{'type':'text','text':'REPORT corrected private fixture'}]})
        self.run_command('coordination.inbox.send',pending_ack_args(epoch,delivery,address))

        # Recreate observed layout versions for each independent documentation example.
        self.set('layout/main',{'split':'h','children':[{'view':'one'},{'view':'two'}]})
        self.run_command('panes.make_group',{'context':{'layout':'main','layout_version':self.layout()['version'],'path':[0],'view':'one'}})
        version = self.seed_tabs()
        self.run_command('tabs.new_in_group',{'context':{'layout':'main','layout_version':version,'tab_path':[1]}},chooser='indeterminate')
        version = self.seed_tabs()
        self.run_command('tabs.move_to_group',{'destination':'main','destination_version':version,'destination_path':[1],
            'context':{'layout':'main','layout_version':version,'tab_path':[],'tab_index':0,'view':'one'}})
        version = self.seed_tabs()
        self.run_command('tabs.convert_to_stack',{'context':{'layout':'main','layout_version':version,'tab_path':[]}})
        stack = self.layout()
        self.run_command('tabs.move_stack_child',{'context':{'layout':'main','layout_version':stack['version'],
            'stack_path':[],'stack_id':stack['value']['id'],'stack_entry_id':stack['value']['tabs'][0]['id']}},chooser='indeterminate')
        self.run_command('tabs.convert_to_tabs',{'context':{'layout':'main','layout_version':stack['version'],
            'stack_path':[],'stack_id':stack['value']['id']}})
        version = self.seed_tabs()
        self.set('layout/other',{'tabs':[{'title':'Other','node':{'view':'two'}}],'active':0})
        self.run_command('tabs.move_to_workspace',{'destination':'other','context':{'layout':'main','layout_version':version,'tab_path':[],'tab_index':0}})
        assert self.covered == RECIPE_COMMANDS | COMMON_COMMANDS, self.covered
        self.log.append({'result':'PASS','covered':sorted(self.covered),'paid_model_turns':0})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',action='store_true',required=True)
    parser.add_argument('--vqro',type=Path,required=True)
    parser.add_argument('--hc',type=Path,required=True)
    parser.add_argument('--scratch-parent',type=Path,default=REPO/'.run')
    parser.add_argument('--isolated-root',type=Path)
    parser.add_argument('--parent-net')
    args = parser.parse_args()
    if sys.platform != 'linux':
        raise SystemExit(77)
    if args.isolated_root is None:
        args.scratch_parent.mkdir(parents=True,exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix='cr-',dir=args.scratch_parent))
        (root/'.private-e2e').touch()
        (root/'home').mkdir()
        command = ['/usr/bin/unshare','-Urn',python(),str(Path(__file__).resolve()),*sys.argv[1:],
            '--isolated-root',str(root),'--parent-net',os.readlink('/proc/self/ns/net')]
        result = subprocess.run(command,cwd=root,env={'HOME':str(root/'home'),'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'},timeout=240)
        print(json.dumps({'code':result.returncode,'receipt':str(root/'receipt.json')}),flush=True)
        raise SystemExit(result.returncode)
    assert (args.isolated_root/'.private-e2e').is_file()
    assert args.parent_net != os.readlink('/proc/self/ns/net')
    assert not any(key.startswith('HERDR_') for key in os.environ)
    args.agents_extension = args.rust_bridge = True
    args.agents_ui = args.real_pi_metadata = False
    probe = Recipes(args)
    receipt = {'result':'FAIL','cleanup':'FAIL', 'producer_revision':subprocess.check_output(
        ['/usr/bin/git','rev-parse','HEAD'],cwd=REPO,env=probe.env,text=True).strip()}
    try:
        assert not subprocess.check_output(['/usr/bin/git','status','--porcelain'],cwd=REPO,env=probe.env,text=True).strip(), 'qualification requires a clean producer pin'
        probe.run()
        receipt['result'] = 'PASS'
    except BaseException:
        receipt['error'] = traceback.format_exc()
        traceback.print_exc()
    finally:
        try:
            probe.cleanup()
            receipt['cleanup'] = 'PASS'
        except BaseException:
            receipt['cleanup_error'] = traceback.format_exc()
        receipt['log'] = probe.log
        (probe.root/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    raise SystemExit(0 if receipt['result'] == receipt['cleanup'] == 'PASS' else 1)


if __name__ == '__main__':
    main()
