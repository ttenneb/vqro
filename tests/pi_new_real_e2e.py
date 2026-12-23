"""Opt-in pi.new script/provider regression with real Pi 1.5.2, no model turns.

Pass --run --bin <private staged binaries> --hc <herdr-core> --pi-cli <1.5.2 cli.js>
--settings <read-only saved doc/settings/pi reply> --scratch-parent <short private root>.
Use --model-routing instead of --settings for model-only/loopback/alias qualification.
Uses the existing provider harness, private user/network namespace and HOME; never
reads human credentials, starts a model turn, or executes saved fork runtimes.
"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback

from extension_layout import install_extensions
from pi_provider_e2e import E2E, REPO, identity
from vqro_testing import SandboxClient


def cancel_action(items, popup):
    """Use the selected identity: a command-bearing account selector may precede Cancel."""
    matches = [item for item in items if item.get('id') == popup.get('reveal') and item.get('command')]
    assert len(matches) == 1, (popup, items)
    cancel = matches[0]
    assert cancel['args'].get('cancel') or cancel['command'] == 'agents.restart.cancel', cancel
    return cancel


class Probe(E2E):
    def interactive(self, name, args=None):
        # These two readiness/picker controls intentionally model the existing UI path.
        return self.command([str(self.args.vqro), 'call', '--legacy-interaction', 'command.invoke',
                             json.dumps({'name': name, 'args': args or {}})])

    def command(self, argv, allow_error=False):
        result = super().command(argv, allow_error)
        if isinstance(result, dict) and isinstance(result.get('entries'), dict):
            self.log[-1]['result'] = {'epoch':result.get('epoch'), 'seq':result.get('seq'),
                'entries':len(result['entries']), 'resources':len(result.get('resources', []))}
        return result

    def set(self, key, value):
        entries = self.snapshot()['entries']
        return self.call('workspace.apply', {'ops':[{'op':'set','key':key,'value':value,
            'expect':entries.get(key, {}).get('version', 0)}], 'note':'private pi.new script qualification'})

    def invoke(self, args, error=None):
        command = [str(self.args.vqro), 'run', 'pi.new', json.dumps(args)]
        if error is None:
            return self.command(command)
        reply = self.command(command, allow_error=True)
        assert reply.returncode != 0, reply.stdout
        assert error in reply.stderr, reply.stderr
        self.log.append({'expected_error':error, 'stderr':reply.stderr})
        return reply.stderr

    def boots(self):
        path = self.root/'native-boots.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def last_tab_script_compatibility(self, rid):
        # A real Pi/bridge view remains shown in main. Closing this last kept occurrence
        # must still execute as on main, spawn one replacement shell, and leave Pi alive.
        layout = 'cli-last-' + rid
        key = 'layout/' + layout
        self.set(key, {'tabs':[{'title':'Real Pi kept','node':{'view':'agents-' + rid}}], 'active':0})
        def close(keep=False):
            entry = self.call('workspace.get', {'key':key})
            return self.command([str(self.args.vqro),'run','tabs.close',json.dumps({
                **({'keep':True} if keep else {}), 'context':{'layout':layout,
                'layout_version':entry['version'],'tab_path':[],'tab_index':0}})])
        kept = close(keep=True)
        assert not kept.get('client', {}).get('popup'), kept
        entry = self.call('workspace.get', {'key':key})
        view = entry['value']['tabs'][0]['node']['view']
        shell = self.call('workspace.get', {'key':'view/' + view})['value']['resource']
        assert self.resource(shell)['kind'] == 'terminal' and self.resource(rid)['available']
        # Its replacement is a private idle shell: default script close, without keep/stop
        # or legacy interaction, must stop it and create the next replacement as on main.
        replaced = close()
        assert not replaced.get('client', {}).get('popup'), replaced
        after = self.call('workspace.get', {'key':key})['value']['tabs'][0]['node']['view']
        assert after != view, (view, after)
        self.wait(lambda: self.resource(shell) is None or self.resource(shell)['state'] != 'live',
            'last idle shell stopped by ordinary script close')
        assert self.resource(rid)['available'] is True
        self.log.append({'changed_path':'tabs.close ordinary non-TTY last keep and idle-shell default',
            'real_pi':rid,'keep_preserved_pi':True,'idle_shell_stopped':shell,
            'replacement_view':after,'legacy_interaction':False,'model_turns':0})

    def routing_profiles(self, wrapper):
        """Private synthetic catalogue/auth only, never a saved login/profile."""
        self.loopback_requests = []
        requests = self.loopback_requests
        class Stub(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(500); self.end_headers()
            do_POST = do_GET
            def log_message(self, *_):
                pass
        self.loopback = HTTPServer(('127.0.0.1', 0), Stub)
        self.loopback_thread = threading.Thread(target=self.loopback.serve_forever, daemon=True)
        self.loopback_thread.start()
        self.routing_trace = self.root/'routing-native.jsonl'
        synthetic = {'type': 'oauth', 'access': 'private-fixture-not-a-credential',
                     'refresh': 'private-fixture-not-a-credential', 'expires': int(time.time() * 1000) + 3600000}
        (self.root/'agent/auth.json').write_text(json.dumps({key: synthetic for key in
            ('vqro-fixture-p', 'vqro-fixture-q', 'vqro-account-routing-a', 'vqro-account-routing-b')}))
        (self.root/'agent/auth.json').chmod(0o600)
        (self.root/'agent/settings.json').write_text(json.dumps({'retry': {'enabled': False}, 'compaction': {'enabled': False}}))
        def profile(name, provider=None):
            argv = [str(wrapper), '--mode', 'rpc', '--model', 'route-model', '--thinking', 'medium']
            if provider: argv += ['--provider', provider]
            return {'name': name, 'argv': argv,
                    'bridge_argv': [str(self.args.bin/'vqro-bridge-pi'), '--account-extension', str(self.root/'ext/pi_accounts/index.mjs')],
                    'bridge_env': {'A131_ROUTING_TRACE': str(self.routing_trace),
                                   'A131_LOOPBACK_URL': 'http://127.0.0.1:' + str(self.loopback.server_port), 'PI_OFFLINE': '1'}}
        return [profile('Specific choice', 'vqro-fixture-p'), profile('Wrong provider', 'vqro-fixture-q'), profile('Neutral choice')]

    def routing_boots(self):
        return [row for row in self.boots() if '--version' not in row['argv']]

    def model_routing(self, profiles):
        specific, wrong, neutral = profiles
        model = 'vqro-fixture-p/route-model'
        self.routing_observer = SandboxClient(self.env['VQRO_SOCKET'], self.root)
        self.routing_observer.call('hello', {'client': 'model-routing-notices'})
        self.routing_observer.call('events.subscribe', {'types': ['notify']})
        def launch(args, runtime, source, native_provider='vqro-fixture-p', thinking='medium'):
            before = len(self.routing_boots())
            settings = self.call('workspace.get', {'key': 'doc/settings/pi'})
            result = self.invoke(args)
            assert result.get('agent') and result.get('ready') is not False, result
            assert result['launch_selection'] == {'runtime': runtime, 'source': source, 'provider': 'vqro-fixture-p'}, result
            def observed():
                native = (self.resource(result['agent']) or {}).get('data', {}).get('agent', {})
                current = native.get('session', {}).get('model', {})
                return native if (current.get('id'), current.get('native', {}).get('provider'), current.get('effort')) == ('route-model', native_provider, thinking) else None
            native = self.wait(observed, 'model-only actual Pi model/provider/thinking', timeout=25)
            assert len(self.routing_boots()) == before + 1
            argv = self.routing_boots()[-1]['argv']
            assert argv[argv.index('--provider') + 1] == 'vqro-fixture-p', argv
            assert argv[argv.index('--model') + 1] == 'route-model', argv
            assert self.call('workspace.get', {'key': 'doc/settings/pi'}) == settings
            deadline = time.monotonic() + 5
            while True:
                event = self.routing_observer.next_event(deadline)
                notice = event.get('params', {}).get('data', {}).get('text', '')
                leading = result['agent'] + ' started'
                if notice == leading or notice.startswith(leading + ' · '):
                    break
            # The reply/notice text is qualification evidence, not an auth/entitlement claim.
            self.log.append({'changed_path': 'pi.new model-only actual Pi + real bridge', 'args': args,
                             'launch_selection': result['launch_selection'], 'observed': native['session']['model'],
                             'configuration': result.get('configuration'), 'native_argv': argv,
                             'native_boot_delta': 1, 'launch_notice': notice, 'model_turns': 0})
            return result, native
        def refuse(rows, phrase):
            self.set('doc/settings/pi', {'runtimes': rows})
            before = self.snapshot()
            boots = len(self.routing_boots())
            reply = self.command([str(self.args.vqro), 'run', '--json', 'pi.new', json.dumps({'model': model})], allow_error=True)
            assert reply.returncode != 0 and not reply.stdout
            error = json.loads(reply.stderr)['error']
            assert phrase in error['message'] and error['data']['outcome'] == 'rejected', error
            assert error['data']['next'] and len(self.routing_boots()) == boots, error
            after = self.snapshot()
            assert after['entries'] == before['entries'], 'routing refusal wrote workspace entries'
            assert after['live'].get('pi-runtimes') == before['live'].get('pi-runtimes')
            assert after['live'].get('accounts-choice-pi-new') == before['live'].get('accounts-choice-pi-new')
            assert {row['id'] for row in after['resources']} == {row['id'] for row in before['resources']}
            self.log.append({'changed_path': 'pi.new model-only refusal', 'error': error, 'native_boot_delta': 0})
        self.set('doc/settings/accounts', {'accounts': []})
        self.set('doc/settings/accounts-policy', {'new_agents': 'ask'})
        refuse([specific, dict(specific, name='Second specific'), neutral], 'several runtimes')
        refuse([wrong, neutral, dict(neutral, name='Second neutral')], 'provider-neutral')
        refuse([wrong], 'no configured runtime')
        self.set('doc/settings/pi', {'runtimes': profiles})
        launch({'model': model}, specific['name'], 'provider')
        self.set('doc/settings/pi', {'runtimes': [wrong, neutral]})
        launch({'model': model, 'thinking': 'high'}, neutral['name'], 'provider_neutral', thinking='high')
        def account(ident, provider='vqro-fixture-p', alias=None):
            return {'id': ident, 'label': ident, 'runtime': 'pi', 'kind': 'subscription',
                    'provider': provider, 'native_provider': alias or 'vqro-account-routing-' + ident}
        a, b = account('a'), account('b')
        self.set('doc/settings/accounts', {'accounts': [account('foreign', 'vqro-fixture-q'), a, b]})
        named, native = launch({'model': model, 'account': 'a', 'thinking': 'high'}, neutral['name'],
                               'provider_neutral', a['native_provider'], 'high')
        assert native['account']['id'] == 'a', native
        assert named['configuration']['comparison']['model'] == 'differs', named  # honest native alias, not rewritten
        self.set('doc/settings/accounts-policy', {'new_agents': 'round_robin'})
        _, native = launch({'model': model}, neutral['name'], 'provider_neutral', a['native_provider'])
        assert native['account']['id'] == 'a', native
        cursor = 'doc/accounts/round-robin/pi'
        assert self.call('workspace.get', {'key': cursor})['value'] == {'last': 'a'}
        # A missing synthetic alias login must fail native binding, never try another account/profile.
        self.set('doc/settings/accounts', {'accounts': [account('missing')]})
        before = len(self.routing_boots())
        missing = self.invoke({'model': model, 'account': 'missing'})
        assert missing.get('ready') is False and missing['launch_selection']['runtime'] == neutral['name'], missing
        assert len(self.routing_boots()) == before + 1, 'native auth failure replayed launch'
        assert self.call('workspace.get', {'key': cursor})['value'] == {'last': 'a'}
        self.log.append({'changed_path': 'model-only missing alias auth refuses readiness without fallback', 'result': missing})
        traces = [json.loads(line) for line in self.routing_trace.read_text().splitlines()]
        assert traces and not any(row['kind'].startswith('unexpected_') for row in traces), traces
        assert not self.loopback_requests, self.loopback_requests
        for row in self.boots(): self.tracked.append(identity(row['pid']))
        self.log.append({'result': 'PASS', 'case': 'model-only specific/neutral, alias/AUTO, ambiguity/none',
                         'pi_version': '1.5.2', 'native_launches': len(self.routing_boots()),
                         'prompt_count': 0, 'model_calls': 0, 'loopback_requests': 0, 'paid_calls': 0, 'external_network_calls': 0})

    def cleanup(self):
        try:
            for row in self.boots(): self.tracked.append(identity(row['pid']))
            if hasattr(self, 'routing_observer'):
                self.routing_observer.close()
            super().cleanup()
        finally:
            if hasattr(self, 'loopback'):
                self.loopback.shutdown(); self.loopback.server_close()
                self.loopback_thread.join(timeout=2)
                assert not self.loopback_thread.is_alive(), 'private loopback stub did not stop'
                assert not self.loopback_requests, self.loopback_requests
                if self.routing_trace.exists():
                    trace = [json.loads(line) for line in self.routing_trace.read_text().splitlines()]
                    assert not any(row['kind'].startswith('unexpected_') for row in trace), trace
                self.log.append({'post_cleanup_zero_model_calls': True, 'loopback_requests': 0})

    def run(self):
        install_extensions(REPO/'extensions', self.root/'ext', defaults=False,
            include=('*.py', 'manifests/*.json', 'pi_bridge/**', 'pi_accounts/**', 'tasking_tools/**'))
        self.env.update(VQRO_PRINCIPAL='owner', PI_SKIP_VERSION_CHECK='1')
        self.hc_process = identity(self.hc('server', 'start')['pid'])
        self.start()
        self.set('view/fixture-empty', {'kind':'panel','items':[]})
        self.set('layout/main', {'tabs':[{'title':'Fixture','node':{'view':'fixture-empty'}}], 'active':0})
        # Pi's public input hook handles every test prompt without entering a model turn.
        # Types/source: Pi 1.5.2 dist/core/extensions/types.d.ts InputEvent/InputEventResult.
        self.input_log = self.root/'native-inputs.jsonl'
        hook = self.root/'input-hook.mjs'
        hook.write_text("import fs from 'node:fs'; export default pi => {pi.on('input', async event => {"
            + 'fs.appendFileSync(' + json.dumps(str(self.input_log)) + ",JSON.stringify({text:event.text,source:event.source})+'\\n');"
            + "return {action:'handled'};});};\n")
        if self.args.model_routing:
            hook = self.root/'model-routing.mjs'
            shutil.copyfile(REPO/'tests/fixtures/pi_model_routing.mjs', hook)
        wrapper = self.root/'pi1'
        wrapper.write_text('#!'+sys.executable+'\nimport json,os,sys\n'
            'with open('+repr(str(self.root/'native-boots.jsonl'))+',"a") as out: out.write(json.dumps({"pid":os.getpid(),"argv":sys.argv[1:]})+"\\n")\n'
            'os.execve("/usr/bin/node",["/usr/bin/node",'+repr(str(self.args.pi_cli))+',"--extension",'+repr(str(hook))+']+sys.argv[1:],dict('
            '{k:v for k,v in os.environ.items() if k not in ("AWS_PROFILE","AWS_BEARER_TOKEN_BEDROCK")},'
            'PI_CODING_AGENT_DIR='+repr(str(self.root/'agent'))+'))\n')
        wrapper.chmod(0o700)
        if self.args.model_routing:
            runtimes = self.routing_profiles(wrapper)
        else:
            saved = json.loads(self.args.settings.read_text())['value']['runtimes']
            # Preserve configured names/providers/models, but never execute session/fork entries.
            selected = [row for row in saved if '--fork' not in row['argv'] and '--session' not in row['argv']][:2]
            assert len(selected) == 2
            runtimes = [dict(row, argv=[str(wrapper), *row['argv'][1:]]) for row in selected]
            for row in runtimes:
                row['bridge_argv'] = [str(self.args.bin/'vqro-bridge-pi')]
        self.set('doc/settings/pi', {'runtimes':runtimes})
        for name, module in (('tabs','tabs'), ('panes','panes'), ('agents','agents'),
                             ('pi','pi'), ('coord','coordination'), ('accounts','accounts')):
            self.set('extension/'+name, {'enabled':True,'argv':[sys.executable,str(self.root/'ext'/(module+'.py'))]})
        self.wait(lambda: {'pi.new','agents.show','tabs.show','coord.status'} <=
            {row['name'] for row in self.call('command.list')['commands'] if row.get('available')}, 'launch commands')
        self.wait(lambda: self.interactive('coord.status')['state']=='ready', 'coord ready')
        if self.args.model_routing:
            self.model_routing(runtimes)
            return
        error = self.invoke({'context': {'layout': 'main'}}, error='runtime required')
        assert len(error.strip().splitlines()) == 2 and error.count('next:') == 1, error
        assert 'nothing launched' in error.splitlines()[0]
        # The next text preserves the exact alternative JSON; the CLI may append literal argv.
        assert json.JSONDecoder().raw_decode(error.split('next: ', 1)[1])[0] == {'runtime':selected[0]['name']}, error
        assert not self.boots(), 'script error spawned native Pi'
        first, second = selected
        first_provider = first['argv'][first['argv'].index('--provider')+1]
        second_provider = second['argv'][second['argv'].index('--provider')+1]
        second_model = second['argv'][second['argv'].index('--model')+1]
        assert first_provider != second_provider
        for model in (second_model, second_provider+'/'+second_model):
            error = self.invoke({'runtime':first['name'],'model':model,'account':'normal'},
                                error='conflicts with runtime' if '/' in model else 'is configured for runtime')
            assert len(error.strip().splitlines()) == 2 and error.count('next:') == 1, error
            assert 'nothing launched' in error.splitlines()[0]
            assert json.JSONDecoder().raw_decode(error.split('next: ', 1)[1])[0] == {'runtime':second['name'],'model':model,
                **({'account': 'normal'} if '/' in model else {})}, error
        assert not self.boots(), 'provider conflict spawned native Pi'
        self.set('doc/settings/accounts', {'accounts':[{'id':'private-a','label':'Private A','runtime':'pi',
            'kind':'subscription','provider':first_provider,'native_provider':'vqro-account-private-a'}]})
        self.set('doc/settings/accounts-policy', {'new_agents':'ask'})
        before_picker = self.snapshot()['live'].get('accounts-choice-pi-new')
        error = self.invoke({'runtime':first['name'], 'context': {'layout': 'main'}}, error='account required')
        assert len(error.strip().splitlines()) == 2 and error.count('next:') == 1, error
        assert 'nothing launched' in error.splitlines()[0]
        assert json.JSONDecoder().raw_decode(error.split('next: ', 1)[1])[0] == {'runtime':first['name'],'account':'normal'}
        assert self.snapshot()['live'].get('accounts-choice-pi-new') == before_picker
        interactive = self.interactive('pi.new', {'runtime':first['name'],'context':{'layout':'main'}})
        assert interactive['client']['popup']['view'] == 'accounts-choice-pi-new', interactive
        self.set('doc/settings/accounts-policy', {'new_agents':'round_robin'})
        cursor = 'doc/accounts/round-robin/pi'
        assert self.call('workspace.get', {'key':cursor}) is None
        self.invoke({'runtime':first['name'],'model':second_provider+'/'+second_model}, error='conflicts with runtime')
        neutral = dict(runtimes[0], name='Private provider-neutral')
        argv = list(neutral['argv']); at = argv.index('--provider'); del argv[at:at+2]; neutral['argv'] = argv
        self.set('doc/settings/pi', {'runtimes':[*runtimes, neutral]})
        self.invoke({'runtime':neutral['name'],'model':second_provider+'/'+second_model}, error='account required')
        assert self.call('workspace.get', {'key':cursor}) is None, 'refusal advanced account rotation'
        assert not self.boots(), 'account admission refusal spawned native Pi'
        self.log.append({'account_script_error':'PASS','interactive_account_picker':'PASS',
            'runtime_and_account_provider_refusals_no_rotation_write':'PASS','credential_access':False})
        for ordinal, row in enumerate(selected):
            model = row['argv'][row['argv'].index('--model')+1]
            provider = row['argv'][row['argv'].index('--provider')+1]
            launch_args = {'runtime':row['name'], 'model':model, 'account':'normal', 'cwd':str(self.root/'work')}
            if ordinal == 0:
                starting = self.command([str(self.args.vqro), 'call', 'command.invoke',
                    json.dumps({'name':'pi.new','args':launch_args,'deadline_ms':5000})])
                assert starting['state'] == 'starting' and starting['outcome'] == 'observed', starting
                continuation = starting['finish_launch']
                assert continuation['command'] == 'agents.finish_launch'
                def registered():
                    for agent in self.call('resource.list', {'host':starting['host']})['resources']:
                        native = agent.get('data', {}).get('agent', {})
                        current_model = native.get('session', {}).get('model', {})
                        if (agent.get('kind') == 'agent' and agent.get('available') and current_model.get('id') == model
                                and current_model.get('native', {}).get('provider') == provider):
                            return agent
                    return None
                self.wait(registered, 'native Pi metadata before explicit strict finish', timeout=25)
                result = self.command([str(self.args.vqro),'run',continuation['command'],json.dumps(continuation['args'])])
                again = self.command([str(self.args.vqro),'run',continuation['command'],json.dumps(continuation['args'])])
                assert again['state'] == 'already_set_up' and again['host'] == starting['host'], again
                self.log.append({'changed_path':'strict pi.new starting -> agents.finish_launch -> pi.finish_launch; repeat reads receipt',
                    'host':starting['host'],'starting':starting,'completion':result,'repeat':again,'spawn_replayed':False})
            else:
                result = self.invoke(launch_args)
            assert result.get('agent') and result.get('ready') is not False, result
            rid = result['agent']
            def observed():
                resource = self.resource(rid) or {}
                native = resource.get('data', {}).get('agent', {})
                session_model = native.get('session', {}).get('model', {})
                return native if session_model.get('id') == model and session_model.get('native', {}).get('provider') == provider else None
            native = self.wait(observed, 'real Pi model/provider observation', timeout=25)
            self.log.append({'runtime':row['name'],'resource':rid,'model':native['session']['model'],
                'configuration':result.get('configuration'), 'real_pi':'1.5.2','model_turns':0})
            before_inputs = self.input_log.read_text().splitlines() if self.input_log.exists() else []
            before_popup = self.snapshot()['live'].get('agents-send-' + rid)
            for extra in ({}, {'mode':'start', 'caps_rev':-1}):
                reply = self.command([str(self.args.vqro), 'run', '--json', 'agents.send',
                    json.dumps({'resource':rid, 'text':'CLI123-NOT-SENT', **extra})], allow_error=True)
                assert reply.returncode != 0 and not reply.stdout
                error = json.loads(reply.stderr)['error']
                assert error['data']['outcome'] == 'rejected' and error['data']['next'], error
            assert (self.input_log.read_text().splitlines() if self.input_log.exists() else []) == before_inputs
            assert self.snapshot()['live'].get('agents-send-' + rid) == before_popup
            marker = 'CLI123-SCRIPT-SEND-' + rid
            sent = self.command([str(self.args.vqro), 'run', 'agents.send',
                json.dumps({'resource':rid,'mode':'start','text':marker})])
            # Pi may honestly return only dispatched/recorded before the native input is observed.
            # Preserve that receipt; the independent hook marker below proves this test's native handling.
            assert sent.get('outcome') in ('recorded','dispatched','accepted','observed'), sent
            self.wait(lambda: self.input_log.exists() and any(json.loads(line)['text'] == marker
                for line in self.input_log.read_text().splitlines()), 'native Pi input-hook handled script send')
            assert sum(json.loads(line)['text'] == marker for line in self.input_log.read_text().splitlines()) == 1
            self.log.append({'changed_path':'agents.send strict missing/stale refusal then explicit start',
                'resource':rid,'delivery':sent.get('delivery'),'receipt':sent,'native_hook_marker':marker,
                'native_sends':1,'model_turns':0})
            snapshot = self.snapshot()
            layout = snapshot['entries']['layout/main']
            index = next(i for i, tab in enumerate(layout['value']['tabs']) if tab['node'].get('view') == 'agents-' + rid)
            selections = [('tabs.close', {'context':{'layout':'main','layout_version':layout['version'],
                'tab_path':[], 'tab_index':index}}), ('agents.restart', {'resource':rid})]
            for command, selection in selections:
                rejected = None
                if command == 'agents.restart':
                    reply = self.command([str(self.args.vqro),'run','--json',command,json.dumps(selection)], allow_error=True)
                    assert reply.returncode != 0 and not reply.stdout
                    rejected = json.loads(reply.stderr)['error']['data']
                    assert rejected['outcome'] == 'rejected' and rejected['impact'], rejected
                # An idle tab close is intentionally NOT attempted as a script refusal: main
                # already executes it. The interactive path must still disclose impact/Cancel.
                confirmation = self.interactive(command, selection)['client']['popup']
                items = self.snapshot()['live'][confirmation['view']]['items']
                if rejected is not None:
                    assert rejected['impact'] in items[0]['text'], items
                else:
                    assert 'stop ' + rid in items[0]['text'], items
                cancel = cancel_action(items, confirmation)
                assert confirmation['reveal'] == cancel['id']
                self.interactive(cancel['command'], cancel['args'])
                assert self.resource(rid)['available'] is True
                self.log.append({'changed_path':command + ' real-Pi impact / selected UI Cancel',
                    'resource':rid,'impact':items[0]['text'],'script_refusal':rejected is not None,
                    'cancel_selected':True,'native_stop_or_resume':False})
            self.last_tab_script_compatibility(rid)
        assert len([row for row in self.boots() if '--version' not in row['argv']]) == 2, self.boots()
        for row in self.boots():
            self.tracked.append(identity(row['pid']))
        self.log.append({'changed_path':'pi.new strict runtime/account error with layout / provider conflict / valid explicit launch + agents.send',
            'native_launches':2, 'model_turns':0, 'result':'PASS'})


def main(*, entrypoint=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', required=True)
    parser.add_argument('--bin', type=Path, required=True)
    parser.add_argument('--hc', type=Path, required=True)
    parser.add_argument('--pi-cli', type=Path, required=True)
    parser.add_argument('--settings', type=Path)
    parser.add_argument('--model-routing', action='store_true', help='real Pi model-only routing, private loopback/OAuth aliases and refusals; zero model turns')
    parser.add_argument('--scratch-parent', type=Path, required=True)
    parser.add_argument('--isolated-root', type=Path)
    parser.add_argument('--parent-net')
    args = parser.parse_args()
    if not args.model_routing and args.settings is None:
        parser.error('--settings is required unless --model-routing supplies synthetic profiles')
    package = args.pi_cli.parents[2]
    assert json.loads((package/'package.json').read_text())['version'] == '1.5.2'
    if args.isolated_root is None:
        args.scratch_parent.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix='n-', dir=args.scratch_parent)); root.chmod(0o700)
        (root/'.private-e2e').touch(); (root/'home').mkdir()
        # A derived producer must select its class again after exec into isolation.
        command = ['/usr/bin/unshare','-Urn', sys.executable, str(Path(entrypoint or __file__).resolve()), *sys.argv[1:],
            '--isolated-root',str(root),'--parent-net',os.readlink('/proc/self/ns/net')]
        child = subprocess.run(command, env={'HOME':str(root/'home'),'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'}, cwd=root, timeout=240 if args.model_routing else 150)
        print(json.dumps({'code':child.returncode,'receipt':str(root/'receipt.json')}), flush=True)
        raise SystemExit(child.returncode)
    assert (args.isolated_root/'.private-e2e').exists()
    assert args.parent_net != os.readlink('/proc/self/ns/net')
    assert not any(key.startswith('HERDR_') for key in os.environ)
    args.vqro = args.bin/'vqro'
    args.agents_extension = args.rust_bridge = True
    args.agents_ui = args.real_pi_metadata = False
    probe = Probe(args)
    producer_revision = subprocess.check_output(['/usr/bin/git','rev-parse','HEAD'], cwd=REPO, env=probe.env, text=True).strip()
    producer_dirty = subprocess.check_output(['/usr/bin/git','status','--porcelain'], cwd=REPO, env=probe.env, text=True).strip()
    receipt = {'result':'FAIL','cleanup':'FAIL','pi_version':'1.5.2','pi_cli':str(args.pi_cli),
        'producer_revision':producer_revision, 'producer_dirty':producer_dirty,
        'pi_cli_sha256':hashlib.sha256(args.pi_cli.read_bytes()).hexdigest(),
        'candidate_pi_sha256':hashlib.sha256((REPO/'extensions/pi.py').read_bytes()).hexdigest(),
        'model_routing':args.model_routing, 'bridge_sha256':hashlib.sha256((args.bin/'vqro-bridge-pi').read_bytes()).hexdigest(),
        'routing_fixture_sha256':hashlib.sha256((REPO/'tests/fixtures/pi_model_routing.mjs').read_bytes()).hexdigest(),
        'extensions_sha256':{name:hashlib.sha256((REPO/'extensions'/name).read_bytes()).hexdigest() for name in
                             ('pi.py', 'agent_launch.py', 'agent_launch_wait.py', 'account_credentials.py')}}
    try:
        assert not producer_dirty, 'qualification requires a clean committed producer pin'
        probe.run()
        receipt['result'] = 'PASS'
    except BaseException:
        receipt['error'] = traceback.format_exc()
    finally:
        try:
            probe.cleanup(); receipt['cleanup'] = 'PASS'
        except BaseException:
            receipt['cleanup_error'] = traceback.format_exc()
        receipt['log'] = probe.log
        (args.isolated_root/'receipt.json').write_text(json.dumps(receipt, indent=2)+'\n')
    raise SystemExit(0 if receipt['result'] == receipt['cleanup'] == 'PASS' else 1)


if __name__ == '__main__':
    main()
