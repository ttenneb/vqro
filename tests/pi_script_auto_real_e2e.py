"""Opt-in script busy-Auto through real Pi1.5.2/bridge and a private loopback-only model stub.

No external model, login or credential access. The first synthetic HTTP response is held so Pi
itself reports running; an ordinary non-TTY agents.send mode:auto must choose declared settle.
"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import traceback

from extension_layout import install_extensions
from pi_provider_e2e import E2E, REPO, identity
from python_interpreter import python


class BusyAuto(E2E):
    def set(self,key,value):
        entry = self.call('workspace.get',{'key':key})
        return self.call('workspace.apply',{'ops':[{'op':'set','key':key,'value':value,
            'expect':entry['version'] if entry else 0}],'note':'private script Auto fixture'})

    def run_command(self,name,args=None):
        return self.command([str(self.args.vqro),'run',name,json.dumps(args or {})])

    def start_model(self):
        subprocess.run(['/usr/sbin/ip','link','set','lo','up'],check=True)
        self.release = threading.Event()
        self.requests = []
        probe = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):
                pass
            def do_POST(self):
                length = int(self.headers['Content-Length'])
                assert length < 1024*1024
                request = json.loads(self.rfile.read(length))
                probe.requests.append(request)
                number = len(probe.requests)
                with (probe.root/'model-requests.jsonl').open('a') as output:
                    output.write(json.dumps({'number':number,'request':request,'at_ns':time.monotonic_ns()})+'\n')
                if number == 1:
                    assert probe.release.wait(45),'private first-response barrier expired'
                events = [
                    {'type':'message_start','message':{'id':'private-'+str(number),'type':'message','role':'assistant',
                        'model':'vqro-script-auto','content':[],'stop_reason':None,'stop_sequence':None,
                        'usage':{'input_tokens':10,'output_tokens':0}}},
                    {'type':'content_block_start','index':0,'content_block':{'type':'text','text':''}},
                    {'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':'Private response '+str(number)}},
                    {'type':'content_block_stop','index':0},
                    {'type':'message_delta','delta':{'stop_reason':'end_turn','stop_sequence':None},'usage':{'output_tokens':5}},
                    {'type':'message_stop'}]
                body = ''.join('event: '+event['type']+'\ndata: '+json.dumps(event)+'\n\n' for event in events).encode()
                self.send_response(200)
                self.send_header('Content-Type','text/event-stream')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
        self.model = ThreadingHTTPServer(('127.0.0.1',0),Handler)
        threading.Thread(target=self.model.serve_forever,daemon=True).start()
        return {'providers':{'anthropic':{'baseUrl':'http://127.0.0.1:'+str(self.model.server_port),
            'api':'anthropic-messages','apiKey':'private-not-a-real-key','models':[{'id':'vqro-script-auto',
                'name':'Private script Auto stub','reasoning':False,'input':['text'],'contextWindow':32000,
                'maxTokens':128,'cost':{'input':0,'output':0,'cacheRead':0,'cacheWrite':0}}]}}}

    def run(self):
        self.env.update(VQRO_PRINCIPAL='owner',PI_SKIP_VERSION_CHECK='1')
        install_extensions(REPO/'extensions',self.root/'ext',defaults=False,
            include=('*.py','manifests/*.json','pi_bridge/**','pi_accounts/**','tasking_tools/**'))
        self.hc_process = identity(self.hc('server','start')['pid'])
        self.start()
        self.set('view/fixture',{'kind':'panel','items':[]})
        self.set('layout/main',{'tabs':[{'title':'Private script Auto','node':{'view':'fixture'}}],'active':0})
        profile = self.root/'agent'
        (profile/'auth.json').write_text('{}\n')
        (profile/'models.json').write_text(json.dumps(self.start_model()))
        (profile/'settings.json').write_text(json.dumps({'compaction':{'enabled':False}}))
        wrapper = self.root/'pi1'
        wrapper.write_text('#!'+python()+'\nimport json,os,sys\n'
            'with open('+repr(str(self.root/'native-boots.jsonl'))+',"a") as out: out.write(json.dumps({"pid":os.getpid(),"argv":sys.argv[1:]})+"\\n")\n'
            'os.execve("/usr/bin/node",["/usr/bin/node",'+repr(str(self.args.pi_cli))+']+sys.argv[1:],dict('
            '{k:v for k,v in os.environ.items() if k not in ("AWS_PROFILE","AWS_BEARER_TOKEN_BEDROCK")},'
            'PI_CODING_AGENT_DIR='+repr(str(profile))+'))\n')
        wrapper.chmod(0o700)
        argv = [str(wrapper),'--mode','rpc','--provider','anthropic','--model','vqro-script-auto','--thinking','off',
            '--session',str(self.root/'sessions/auto.jsonl'),'--no-extensions','--no-skills','--no-prompt-templates','--no-themes','--no-tools']
        self.set('doc/settings/pi',{'runtimes':[{'name':'Private Pi','argv':argv,
            'bridge_argv':[str(self.args.vqro.parent/'vqro-bridge-pi')]}]})
        for name in ('tabs','panes','agents','pi','accounts'):
            self.set('extension/'+name,{'enabled':True,'argv':[python(),str(self.root/'ext'/(name+'.py'))]})
        self.wait(lambda:{'pi.new','agents.send','agents.delivery_status'} <= {
            row['name'] for row in self.call('command.list')['commands']},'script Auto commands')
        launched = self.run_command('pi.new',{'runtime':'Private Pi','account':'normal','cwd':str(self.root/'work')})
        rid = launched['agent']
        self.wait(lambda:self.resource(rid)['data']['agent'].get('state')=='idle','actual Pi idle')
        first = 'SCRIPT-AUTO-FIRST-WORK'
        followup = 'SCRIPT-AUTO-NATIVE-FOLLOWUP'
        started = self.run_command('agents.send',{'resource':rid,'mode':'start','text':first})
        self.wait(lambda:len(self.requests)==1 and self.resource(rid)['data']['agent'].get('state')=='running',
            'real Pi busy while private HTTP response is held')
        native = self.resource(rid)['data']['agent']
        assert 'settle' in native['caps']['agent.send']['modes'],native['caps']
        result = self.run_command('agents.send',{'resource':rid,'mode':'auto','text':followup})
        assert not result.get('client',{}).get('popup'),result
        def admitted():
            status = self.run_command('agents.delivery_status',{'resource':rid,'delivery':result['delivery']})
            return status if status['outcome'] in ('accepted','observed') else None
        status = self.wait(admitted,'native follow-up admission while busy')
        assert status['stage'] in ('queued','admitted','inserted'),status
        assert len(self.requests)==1,'Auto started another model request before the held work completed'
        panel = self.snapshot()['live']['agents-'+rid]
        rows = [row for group in panel['items'] if group.get('id')=='send-queue' for row in group['children']]
        queue_row = next(row for row in rows if row.get('id')=='send:'+result['delivery'])
        assert queue_row['columns'][1].startswith('Queue · '),queue_row
        self.release.set()
        self.wait(lambda:len(self.requests)==2 and self.resource(rid)['data']['agent'].get('state')=='idle',
            'native queued follow-up completes after held work')
        assert json.dumps(self.requests[0]).count(followup)==0
        assert json.dumps(self.requests[1]).count(followup)==1
        boots = [json.loads(line) for line in (self.root/'native-boots.jsonl').read_text().splitlines()]
        assert len([row for row in boots if '--version' not in row['argv']])==1,boots
        for row in boots:
            self.tracked.append(identity(row['pid']))
        self.log.append({'changed_path':'ordinary non-TTY script busy Auto -> declared native settle',
            'pi_version':'1.5.2','resource':rid,'first_receipt':started,'auto_receipt':result,'native_admission':status,
            'queue_row_mode':'Queue','synthetic_loopback_model_requests':len(self.requests),
            'external_model_calls':0,'paid_model_calls':0,'native_state_not_instrumented':True})

    def cleanup(self):
        if hasattr(self,'release'):
            self.release.set()
        try:
            super().cleanup()
        finally:
            if hasattr(self,'model'):
                self.model.shutdown()
                self.model.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',action='store_true',required=True)
    parser.add_argument('--vqro',type=Path,required=True)
    parser.add_argument('--hc',type=Path,required=True)
    parser.add_argument('--pi-cli',type=Path,required=True)
    parser.add_argument('--scratch-parent',type=Path,required=True)
    parser.add_argument('--isolated-root',type=Path)
    parser.add_argument('--parent-net')
    args = parser.parse_args()
    assert json.loads((args.pi_cli.parents[2]/'package.json').read_text())['version']=='1.5.2'
    if args.isolated_root is None:
        args.scratch_parent.mkdir(parents=True,exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix='sa-',dir=args.scratch_parent))
        (root/'.private-e2e').touch()
        (root/'home').mkdir()
        command = ['/usr/bin/unshare','-Urn',python(),str(Path(__file__).resolve()),*sys.argv[1:],
            '--isolated-root',str(root),'--parent-net',os.readlink('/proc/self/ns/net')]
        result = subprocess.run(command,cwd=root,env={'HOME':str(root/'home'),'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'},timeout=180)
        print(json.dumps({'code':result.returncode,'receipt':str(root/'receipt.json')}),flush=True)
        raise SystemExit(result.returncode)
    assert (args.isolated_root/'.private-e2e').is_file()
    assert args.parent_net != os.readlink('/proc/self/ns/net')
    assert not any(key.startswith('HERDR_') for key in os.environ)
    args.agents_extension = args.rust_bridge = True
    args.agents_ui = args.real_pi_metadata = False
    probe = BusyAuto(args)
    receipt = {'result':'FAIL','cleanup':'FAIL','producer_revision':subprocess.check_output(
        ['/usr/bin/git','rev-parse','HEAD'],cwd=REPO,env=probe.env,text=True).strip(),
        'pi_version':'1.5.2','pi_cli':str(args.pi_cli),'pi_cli_sha256':hashlib.sha256(args.pi_cli.read_bytes()).hexdigest()}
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
    raise SystemExit(0 if receipt['result']==receipt['cleanup']=='PASS' else 1)


if __name__=='__main__':
    main()
