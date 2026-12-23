"""Full-only, model-free AUTO cutover through the real Pi bridge and core.

Uses pi_provider_e2e's private namespace/process lifecycle and the ordinary
fake_pi native RPC fixture. No invented core resources, identity retagging,
account-guard bypass, owner Restart click, credentials or input replay.
"""
import copy
import json
import select
import subprocess
import sys
import time
import uuid

from extension_layout import install_extensions
from pi_provider_e2e import E2E, REPO, identity
from vqro_ext import views_in


class AccountAuto(E2E):
    def set_entries(self, values):
        entries = self.snapshot()['entries']
        self.call('workspace.apply', {'ops':[
            {'op':'set','key':key,'value':value,'expect':entries.get(key,{}).get('version',0)}
            for key,value in values.items()], 'note':'private AUTO cutover fixture'})

    def effect(self, name, args=None, *, allow_error=False, readiness_gate=None):
        # The authenticated public SDK, not a fabricated caller envelope.
        if not hasattr(self, 'sdk'):
            program = self.root/'owner-sdk.py'
            program.write_text('import json,sys\nsys.path.insert(0,'+repr(str(REPO/'extensions'))+')\n'
                'from vqro_ext import Vqro,VqroError\nv=Vqro('+repr(self.env['VQRO_SOCKET'])+',lambda *event:print(repr(event),file=sys.stderr,flush=True),principal="owner")\n'
                'v.call("hello",{"client":"private-auto-cutover"})\nfor row in sys.stdin:\n'
                ' r=json.loads(row);v._command_context.layout=r["layout"]\n'
                ' try: reply={"ok":True,"result":v.call("command.invoke",{"name":r["name"],"args":r["args"],"deadline_ms":30000})}\n'
                ' except VqroError as e: reply={"ok":False,"error":str(e),"kind":e.kind}\n'
                ' print(json.dumps(reply),flush=True)\n')
            self.sdk_log = (self.root/'owner-sdk.log').open('w')
            self.sdk = subprocess.Popen([sys.executable,'-I',str(program)],env=self.env,cwd=self.root,
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.sdk_log,text=True)
            self.tracked.append(identity(self.sdk.pid))
        snapshot = self.snapshot(); key = next(key for key in snapshot['entries'] if key.startswith('layout/'))
        payload = copy.deepcopy(args or {})
        payload['context'] = {'layout':key[7:],'layout_version':snapshot['entries'][key]['version']}
        began = time.monotonic()
        self.sdk.stdin.write(json.dumps({'name':name,'args':payload,'layout':key[7:]})+'\n'); self.sdk.stdin.flush()
        if readiness_gate is not None:
            rid = args['resource']
            self.wait(lambda:self.resource(rid)['data']['agent']['state']=='unknown',
                'first native preflight waits for held positive readiness',timeout=2)
            assert not select.select([self.sdk.stdout],[],[],0)[0], 'startup was refused before positive readiness'
            assert not any(row.get('type')=='prompt' for row in self.native_trace()), 'native input before positive readiness'
            readiness_gate.write_text('ready\n')
        assert select.select([self.sdk.stdout],[],[],45)[0], name
        reply = json.loads(self.sdk.stdout.readline()); self.log.append({'owner_command':name,'reply':reply,
            'elapsed_ms':round(1000*(time.monotonic()-began),3)})
        if not reply['ok'] and allow_error:return reply
        assert reply['ok'], reply
        return reply['result']

    def native_trace(self):
        return [json.loads(line) for line in (self.root/'native-trace.jsonl').read_text().splitlines()]

    def claimed_continuation(self, resource):
        observed = time.monotonic()
        path = self.root/'vqro/operational/accounts.json'
        journal = json.loads(path.read_text()) if path.exists() else {'entries':{}}
        pending = [row for entry in journal['entries'].values()
            for claim in entry['value'].get('claims',{}).values()
            for row in claim.get('continuations',{}).values() if row.get('state')=='claimed']
        if not pending:
            self.last_no_continuation = observed
            return None
        if not hasattr(self,'claim_observations'):self.claim_observations = {}
        for row in pending:
            # A no-claim read BEFORE publication brackets the earliest possible
            # native preparation. accounts_dispatch commits the claim BEFORE
            # invoking agent.send; Guard.prepare's one-second bound starts later.
            assert hasattr(self,'last_no_continuation'),'missing pre-claim observation'
            self.claim_observations.setdefault(row['resource'],
                {'first_seen':observed,'earliest_prepare':self.last_no_continuation})
            if resource is None or row.get('resource')==resource:return row
        return None

    def native_fixture(self, session):
        source = (REPO/'tests/fixtures/fake_pi.py').read_text()
        changes = [
            ('import threading', 'import threading\nif "--version" in sys.argv:\n    print("1.5.2"); raise SystemExit(0)'),
            ('session = 1', 'session = 1\nprivate_session = sys.argv[sys.argv.index("--session")+1] if "--session" in sys.argv else '+repr(str(session))+'\nprivate_id = json.loads(open(private_session).readline())["id"]\nalias = json.loads(sys.argv[sys.argv.index("--vqro-account")+1])["native_provider"]\nconfig["model"] = {"id":"fixture-model","provider":alias,"api":"openai-codex-responses","reasoning":True}\nconfig["thinkingLevel"]="high"'),
            ('f"{session_prefix}-{session}"', 'private_id'),
            ('"messageCount": len(accepted)', '"sessionFile": private_session, "messageCount": len(accepted)'),
            ('"stopReason": "error", "errorMessage": message', '"stopReason": "error", "timestamp":123456, "errorMessage": message'),
            ('trace_path = sys.argv[sys.argv.index("--trace-file") + 1] if "--trace-file" in sys.argv else None', 'trace_path = '+repr(str(self.root/'native-trace.jsonl'))),
            ('elif kind == "get_commands":', 'elif kind == "get_commands":\n        reply(command,{"commands":[{"name":"vqro-account-quiesce","source":"extension"},{"name":"fixture-error","source":"extension"},{"name":"fixture-startup-check","source":"extension"}]})\n        continue'),
            ('message = command.get("message")', 'message = command.get("message")\n        if message == "/fixture-startup-check":\n            reply(command); continue\n        if message == "/fixture-error":\n            reply(command); emit({"type":"agent_start"}); error_turn("You have hit your ChatGPT usage limit."); continue\n        if isinstance(message,str) and message.startswith("/vqro-account-quiesce "):\n            reply(command); sys.exit(0)'),
        ]
        for old,new in changes:
            assert old in source, 'native RPC fixture shape changed: '+old
            source = source.replace(old,new)
        if getattr(getattr(self, 'args', None), 'account_auto_unknown_queue', False):
            # Harness-only option belongs INSIDE the fake program, not the
            # configured native argv that fresh-work admission must validate.
            source = source.replace('import threading', 'import threading\nsys.argv.append("--error-queue-unknown")', 1)
        if getattr(self,'startup_gates',False):
            marker = 'reported_saved_session = None'
            assert source.count(marker)==1
            source = source.replace(marker,marker+'\nsys.argv += ["--saved-status-gate", '+repr(str(self.root/'saved-ready-'))+'+alias]')
        program = self.root/'pi-account-fixture'
        program.write_text('#!'+sys.executable+'\n'+source); program.chmod(0o700)
        return program

    def run(self):
        install_extensions(REPO/'extensions',self.root/'ext',defaults=False,
            include=('*.py','manifests/*.json','pi_bridge/**','pi_accounts/**'))
        self.env['VQRO_PRINCIPAL'] = 'owner'
        self.start(); self.hc_process = identity(self.hc('server','start')['pid'])
        values = {'extension/'+name:{'enabled':True,'argv':[sys.executable,str(self.root/'ext'/(module+'.py'))]}
            for name,module in [('agents','agents'),('pi','pi'),('tabs','tabs'),('panes','panes'),
                                ('coord','coordination'),('accounts','accounts')]}
        values.update({'view/fixture-empty':{'kind':'panel','items':[]},
            'layout/main':{'tabs':[{'title':'Fixture','node':{'view':'fixture-empty'}}],'active':0}})
        self.set_entries(values)
        self.wait(lambda:{'pi.new','agents.command'} <= {row['name'] for row in self.call('command.list')['commands']
                  if row.get('available')},'AUTO fixture commands')
        session = self.root/'sessions/native.jsonl'; sid = str(uuid.uuid4())
        session.write_text(json.dumps({'type':'session','version':3,'id':sid,'cwd':str(self.root/'work')})+'\n')
        self.startup_gates = True
        native = self.native_fixture(session)
        a = {'id':'a','label':'Fixture A','runtime':'pi','kind':'subscription',
             'provider':'openai-codex','native_provider':'alias-a'}
        b = dict(a,id='b',label='Fixture B',native_provider='alias-b')
        continuation = 'Private AUTO continuation (one NEW fixture turn).'
        unknown_queue = getattr(self.args, 'account_auto_unknown_queue', False)
        native_argv = [str(native),'--mode','rpc']
        self.set_entries({'doc/settings/pi':{'runtimes':[{'name':'private-account-fixture','argv':native_argv}]},
            'doc/settings/accounts':{'accounts':[a,b]},'doc/settings/accounts-policy':{'blocked':'auto_restart','continuation_text':continuation}})
        reply = self.effect('pi.new',{'runtime':'private-account-fixture','account':'a','cwd':str(self.root/'work')})
        old = reply['agent']; source = self.resource(old)
        assert isinstance(source.get('incarnation'),str) and 0 < len(source['incarnation']) <= 128, source
        assert source['data']['agent']['host']['incarnation'] == source['incarnation'], source
        assert source['data']['agent']['tool_principal'] not in (None,'','owner'), source
        # First human control after initial publication: the real core must route
        # the published incarnation, never the legacy empty transport pin.
        trace_path = self.root/'native-trace.jsonl'
        before = sum(json.loads(line).get('type')=='get_state' for line in trace_path.read_text().splitlines())
        first = self.effect('agents.command',{'resource':old,'name':'get_state'})
        assert first.get('outcome') in ('observed','dispatched'), first
        self.wait(lambda:sum(json.loads(line).get('type')=='get_state' for line in trace_path.read_text().splitlines())==before+1,
                  'first published-incarnation effect reaches the same native child')
        self.log.append({'first_core_effect':True,'resource':old,'published_incarnation':source['incarnation'],
                         'command':'get_state','outcome':first['outcome']})
        entries = self.snapshot()['entries']
        original = next(key[5:] for key,row in entries.items() if key.startswith('view/')
            and isinstance(row['value'],dict) and row['value'].get('resource')==old and row['value'].get('owner')=='agents')
        panel = copy.deepcopy(entries['view/'+original]['value']); panel['title'] = 'Account alias'
        record = copy.deepcopy(entries['doc/agent-restore/views/'+original]['value']); record['title'] = 'Account alias'
        self.set_entries({'view/account-alias':panel,'doc/agent-restore/views/account-alias':record,
            'layout/account-alias':{'view':'account-alias'}})
        # Genuine bounded timeout: no matching positive observation, no native
        # bytes. A later positive must not replay this expired owner attempt.
        began = time.monotonic()
        refused = self.effect('agents.command',{'resource':old,'name':'fixture-startup-check'},allow_error=True)
        assert refused['ok'] is False and refused['kind']=='starting', refused
        assert 'Pi was still starting' in refused['error'] and time.monotonic()-began >= .9, refused
        assert not any(row.get('type')=='prompt' for row in self.native_trace())
        # A separately authorized first dispatch must WAIT before writing, then
        # succeed within its original bound when the exact positive arrives.
        self.effect('agents.command',{'resource':old,'name':'fixture-startup-check'},
            readiness_gate=self.root/'saved-ready-alias-a')
        self.wait(lambda:self.resource(old)['data']['agent']['state']=='idle','startup-check preflight released')
        assert [row['message'] for row in self.native_trace() if row.get('type')=='prompt']==['/fixture-startup-check'], 'expired input replayed'
        self.claimed_continuation(None)  # Explicit no-claim cut before the usage-limit trigger.
        if unknown_queue:
            facts = self.resource(old)['data']['agent']
            sent = self.call('resource.invoke',{'resource':old,'op':'agent.send','args':{
                'v':0,'epoch':facts['epoch'],'caps_rev':facts['caps']['rev'],'mode':'start','delivery':'fixture-error-unknown-queue',
                'guard':{'session':facts['session']['id']},'content':[{'type':'text','text':'fixture-usage-limit'}],
                'origin':{'kind':'tool','sender':'vqro.fixture'},'render':['attributed_user']}})
            assert sent['outcome'] in ('observed','accepted','dispatched'), sent
        else:
            self.effect('agents.command',{'resource':old,'name':'fixture-error'})
        # No owner accounts.offer/restart call. Only the real Accounts AUTO worker can cut over.
        def presentation_changed():
            self.claimed_continuation(None)  # Keep the no-claim/publication bracket while waiting.
            return self.snapshot()['entries']['view/'+original]['value'].get('resource') != old
        self.wait(presentation_changed,'AUTO account continuation',timeout=45)
        entries = self.snapshot()['entries']; new = entries['view/'+original]['value']['resource']
        target = self.resource(new)
        # Read the REAL committed claim; never manufacture an authority record.
        # The automatic continuation is in preflight while its resumed binding's
        # positive observation is held. Metadata/readback and Rule-A rebind have
        # already completed; releasing readiness, not retrying, admits this turn.
        self.wait(lambda:self.claimed_continuation(new) and self.resource(new)['data']['agent']['state']=='unknown',
            'automatic continuation waits for exact resumed readiness',timeout=5)
        assert not any(row.get('type')=='prompt' and str(row.get('message','')).endswith(continuation)
            for row in self.native_trace()), 'continuation reached native before positive readiness'
        seen = self.claim_observations[new]; releasing = time.monotonic()
        upper_ms = 1000*(releasing-seen['earliest_prepare'])
        seen_ms = 1000*(releasing-seen['first_seen'])
        self.log.append({'resumed_readiness_hold':{'claim_observed_to_release_ms':seen_ms,
            'earliest_possible_prepare_to_release_ms':upper_ms,'adapter_bound_ms':1000,
            'minimum_margin_before_fixture_io_ms':1000-upper_ms,
            'basis':'last no-claim read precedes committed claim; native Guard.prepare starts AFTER that claim'}})
        assert 0 <= upper_ms < 500, 'host did not preserve at least500ms readiness margin; not a product refusal'
        (self.root/'saved-ready-alias-b').write_text('ready\n')
        assert not self.call('resource.list',{'id':old})['resources'], 'old endpoint must really retire'
        assert target['incarnation'] and target['incarnation'] != source['incarnation'], (source,target)
        assert target['data']['agent']['account']['id'] == 'b', target
        assert target['data']['agent']['session']['id'] == sid, target
        assert target['data']['agent']['session']['native']['file'] == str(session), target
        # Audit the fixture's own durable evidence; never insert or modify a claim.
        journal = json.loads((self.root/'vqro/operational/pi-restart.json').read_text())
        attempts = [row['value'] for row in journal['entries'].values() if row['value'].get('source',{}).get('id')==old]
        assert len(attempts)==1, attempts
        witness = attempts[0]['native_exit_observation']
        assert witness['origin']=='live_resource_event' and witness['source']['incarnation']==source['incarnation'],witness
        assert witness['resource']['exit']=={'success':True,'code':0},witness
        assert witness['resource']['data']['agent']['lifecycle']=='ended',witness
        for view in (original,'account-alias'):
            assert entries['view/'+view]['value']['resource'] == new, entries['view/'+view]
            saved = entries['doc/agent-restore/views/'+view]['value']
            assert saved['resource']==new and saved['account']['account']=='b', saved
        assert not any('agents-'+new in views_in(row['value']) for key,row in entries.items() if key.startswith('layout/'))
        self.wait(lambda:len([row for row in self.native_trace() if row.get('type')=='prompt'])>=4,
                  'one new policy-authorized continuation')
        trace = self.native_trace()
        assert len({row['pid'] for row in trace if 'pid' in row}) == 2, trace
        prompts = [row['message'] for row in trace if row.get('type')=='prompt']
        assert len(prompts)==4 and prompts[0]=='/fixture-startup-check' and (prompts[1].endswith('fixture-usage-limit') if unknown_queue else prompts[1]=='/fixture-error') and prompts[2].startswith('/vqro-account-quiesce '), prompts
        if unknown_queue:
            marker = next(i for i,row in enumerate(trace) if row.get('fixture_error_queue_unknown'))
            quiesce = next(i for i,row in enumerate(trace) if row.get('type')=='prompt' and row.get('message','').startswith('/vqro-account-quiesce '))
            reads = [row for row in trace[marker:quiesce] if row.get('type')=='get_state']
            assert len(reads)==1, ('one bounded positive observation before cutover',reads)
        assert prompts[3].endswith(continuation) and prompts[3].count(continuation)==1,prompts
        self.log.append({'startup_positive_gate':True,'first_command_waited':True,'resumed_continuation_waited':True,
            'true_timeout_plain':True,'expired_input_replayed':False,'native_input_before_positive':False})
        self.log.append({'PASS':True,'case':'actual-bridge-AUTO-account-cutover','source':old,'successor':new,
            'source_incarnation':source['incarnation'],'successor_incarnation':target['incarnation'],
            'native_rpc_processes':2,'new_visible_continuations':1,'old_input_replayed':False,'owner_restart_click':False,
            'unknown_queue_after_error':unknown_queue,'views':[original,'account-alias']})
