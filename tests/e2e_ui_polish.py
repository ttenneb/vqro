#!/usr/bin/env python3
"""Opt-in generic UI-polish proof: isolated fake core, actual Rust80/40 and one OpenTUI smoke.

Reuses MenuProof/E2E process identity, RPC, tmux, rendered-readiness and cleanup helpers.
No native backend, agent, model, credential or package installation is needed.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import traceback

from e2e_agent_menu import MenuProof, REPO, locate
from pi_provider_e2e import identity
from python_interpreter import python


# Mirror the accepted ui_process_cleanup.stop_ui_groups pattern locally: this
# standalone harness must not depend on a helper from another branch.
def ui_process_identity(pid):
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    except FileNotFoundError:
        return None
    return {'pid': pid, 'birth': fields[19], 'state': fields[0], 'group': int(fields[2])}


def ui_process_environment(pid):
    try:
        raw = Path(f'/proc/{pid}/environ').read_bytes()
    except FileNotFoundError:
        return None
    return dict(part.split(b'=', 1) for part in raw.split(b'\0') if b'=' in part)


def ui_group_members(group):
    members = []
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        info = ui_process_identity(int(name))
        if info and info['group'] == group and info['state'] != 'Z':
            try:
                info['exe'] = os.path.realpath(os.readlink(f'/proc/{name}/exe'))
            except FileNotFoundError:
                info['exe'] = None
            members.append(info)
    return members


def capture_owned_bun_group(bun, env):
    """Custody comes only from this private tmux pane's exact birth identity."""
    info = ui_process_identity(bun['pid'])
    if not info or info['birth'] != bun['birth'] or info['state'] == 'Z':
        raise AssertionError('owned Bun exited before UI group custody was captured')
    group, home = info['group'], env['HOME']
    if group <= 1 or group == os.getpgrp() or not os.path.isabs(home):
        raise AssertionError('refusing caller, invalid or non-private UI process group')
    members = ui_group_members(group)
    for member in members:
        values = ui_process_environment(member['pid'])
        if member['exe'] is None or values is None or values.get(b'HOME') != os.fsencode(home):
            raise AssertionError('UI group ownership metadata is foreign or unavailable')
    if not any(member['pid'] == bun['pid'] and member['birth'] == bun['birth'] for member in members):
        raise AssertionError('owned Bun disappeared before group custody was captured')
    return {'group': group, 'home': home, 'witnesses': members}


def stop_owned_bun_group(captured, log, *, grace=1.0, forced=4.0):
    """TERM -> bounded grace -> KILL -> bounded exit proof; disclose escalation."""
    group = captured['group']
    report = {'group': group, 'grace_seconds': grace, 'forced_seconds': forced,
              'kill_needed': False, 'kill_sent': False, 'exit_proved': False}
    log.append({'owned_bun_stop': report})
    if group <= 1 or group == os.getpgrp():
        raise AssertionError('refusing caller or invalid UI process group')
    witnesses = list(captured['witnesses'])

    def send(sig, deadline):
        nonlocal witnesses
        while True:
            current = ui_group_members(group)
            if not current:
                return False
            if not any(any((now['pid'], now['birth'], now['group']) ==
                           (old['pid'], old['birth'], old['group'])
                           for old in witnesses) for now in current):
                raise AssertionError('refusing reused or unwitnessed UI process group')
            ready = True
            for now in current:
                values = ui_process_environment(now['pid'])
                if values is not None and b'HOME' in values and values[b'HOME'] != os.fsencode(captured['home']):
                    raise AssertionError('refusing UI group with a foreign HOME')
                if values is None or b'HOME' not in values or now['exe'] is None:
                    ready = False
            if ready:
                if not any(any((now['pid'], now['birth'], now['group'], now['exe']) ==
                               (old['pid'], old['birth'], old['group'], old['exe'])
                               for old in witnesses) for now in current):
                    raise AssertionError('refusing reused or unwitnessed UI process group')
                witnesses = current
                try:
                    os.killpg(group, sig)
                except ProcessLookupError:
                    return False
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError('live UI group ownership metadata stayed unavailable')
            time.sleep(min(.02, remaining))

    def gone_by(deadline):
        while ui_group_members(group):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(.02, remaining))
        return True

    deadline = time.monotonic() + grace
    send(signal.SIGTERM, deadline)
    if not gone_by(deadline):
        report['kill_needed'] = True
        deadline = time.monotonic() + forced
        report['kill_sent'] = send(signal.SIGKILL, deadline)
        if not gone_by(deadline):
            raise AssertionError('owned UI process group survived bounded SIGKILL wait')
    report['exit_proved'] = True


class PolishProof(MenuProof):
    def frame(self, name, *texts, target='ui', wrapped=()):
        width = int(self.ui('display-message', '-p', '-t', target+':0.0', '#{pane_width}').strip())
        assert width == self.widths[target], (target, width, self.widths)
        result = super().frame(name, *texts, target=target, wrapped=wrapped)
        self.log.append({'frame_geometry': name, 'target': target, 'width': width})
        return result

    def set_entries(self, entries):
        return self.call('workspace.apply', {'ops': [{'op':'set','key':key,'value':value}
                         for key,value in entries.items()], 'note':'Private generic UI-polish fixture'})

    def start_client(self, name, argv, width):
        self.widths[name] = width
        super().start_client(name, argv, width)
        return identity(int(self.ui('display-message', '-p', '-t', name+':0.0', '#{pane_pid}').strip()))

    def boot(self):
        assert self.args.parent_net != os.readlink('/proc/self/ns/net')
        assert not any(key.startswith('HERDR_') or key.startswith('AWS_') for key in os.environ)
        self.widths = {}
        self.env.update(VQRO_PRINCIPAL='owner', VQRO_HERDR='["/bin/false"]', PYTHONDONTWRITEBYTECODE='1')
        (self.root/'ext/defaults.json').write_text(json.dumps({'version':2,'extensions':[]}))
        (self.root/'records.jsonl').touch()
        with (self.root/'vqro.log').open('ab') as output:
            self.core = subprocess.Popen([str(self.args.vqro),'serve','--fake'], cwd=self.root/'work',
                                         env=self.env, stdout=output, stderr=subprocess.STDOUT)
        self.tracked.append(identity(self.core.pid))
        self.wait(lambda: self.snapshot(), 'private fake core')
        self.set_entries({'extension/polish': {'enabled':True,'argv':[python(),
            str(REPO/'tests/fixtures/ui_polish_probe.py'),str(REPO/'extensions'),str(REPO/'tests'),str(self.root)]}})
        self.wait(lambda: 'view/polish-header-80' in self.snapshot()['entries'], 'private fixture views')
        children = Path(f'/proc/{self.core.pid}/task/{self.core.pid}/children').read_text().split()
        self.tracked.extend(identity(int(pid)) for pid in children)
        self.scene('header',80)
        self.rid = 'Header fixture'
        self.start_client('ui',[str(self.args.vqro),'tui'],80)

    def records(self):
        text = (self.root/'records.jsonl').read_text()
        lines = text.splitlines()
        if text and not text.endswith('\n'): lines = lines[:-1]
        return [json.loads(line) for line in lines]

    def scene(self, name, width):
        view = f'polish-{name}-{width}'
        node = {'view':view}
        if name in ('above','below','small'):
            node = {'presentation':'stack','id':f'context-{name}-{width}','title':'Context',
                    'tabs':[{'id':f'slot-{name}-{width}','title':f'Synthetic {name}','expanded':True,
                             'size':{'cells':20},'node':node}]}
        self.set_entries({'layout/main':node,'workspace/active':{'layout':'main'}})
        return view

    def record_action(self, scope, width):
        count = len(self.records())
        screen = self.frame(f'{scope}-{width}-ready', scope.capitalize()+' fixture')
        heading = next(line for line in screen.splitlines() if 'Polish title' in line)
        assert '…' in heading.split('[',1)[0], 'title clipping must be marked independently of the action affordance'
        if width == 40:
            self.click_label('[…]')
            self.frame(f'{scope}-{width}-overflow-open', 'More actions', 'Inspect the original')
            assert len(self.records()) == count, 'opening overflow must not execute an action'
            self.keys('Enter')
        else:
            self.click_label('Inspect the original header action')
        self.frame(f'{scope}-{width}-input', 'Confirm record', 'approved')
        assert len(self.records()) == count
        self.keys('Enter')
        self.wait(lambda: len(self.records()) == count+1, 'exact fixture action recorded once')
        value = self.records()[-1]
        assert value['scope'] == scope and value['width'] == width and value['token'] == 'exact', value
        assert value['text'] == 'approved', value
        assert value['context']['panel_view'] == f'polish-{scope}-{width}', value
        self.wait(lambda: 'Confirm record' not in self.screen(), 'record input visibly closed')
        self.log.append({'exact_action_context':value})

    def shared_metadata(self, width, target='ui'):
        screen = self.frame(f'{target}-metadata-{width}', 'Senders: All', 'Use /command-name', 'selected.', target=target)
        pager = [line for line in screen.splitlines() if '1–2/5' in line or '1–2 of 5 items' in line]
        assert len(pager) == 1 and '‹' in pager[0] and '›' in pager[0], screen
        if target == 'ui':
            first = next(line for line in screen.splitlines() if 'First item' in line)
            assert pager[0].index('‹') == first.index('First item'), screen
            if width == 40: assert '1–2/5' in pager[0], screen

    def scroll_until(self, text, up):
        for _ in range(40):
            screen = self.screen()
            if text in screen: return
            marker = re.search(r'History \d{2}', screen)
            assert marker, screen
            x,y = locate(screen, marker.group())
            code = 64 if up else 65
            self.keys(f'\x1b[<{code};{x+1};{y+1}M', literal=True)
            self.wait(lambda: self.screen() != screen, 'local scroll redraw', timeout=3)
        raise AssertionError('bounded scroll did not reveal '+text)

    def context(self, name, width):
        self.scene(name,width)
        self.frame(f'context-{name}-{width}-ready', f'Synthetic {name}', 'keep')
        if name == 'below':
            self.scroll_until('History 00',True)
        before = len(self.records())
        self.keys('x',literal=True)
        reason = {'above':'Required context above','below':'Required context below','small':'Pane too small'}[name]
        screen = self.frame(f'context-{name}-{width}-refused',reason,'keep')
        assert 'keepx' not in screen and len(self.records()) == before, screen
        if name != 'small':
            self.scroll_until('Essential context',name == 'above')
            visible = self.frame(f'context-{name}-{width}-revealed', 'Essential context','keep')
            assert 'keepx' not in visible, 'reveal must not replay a refused key'
            self.keys('x',literal=True)
            self.frame(f'context-{name}-{width}-explicit-key', 'keepx')
            assert len(self.records()) == before

    def run_case(self):
        self.boot()
        for width in (80,40):
            self.widths['ui'] = width
            self.ui('resize-window','-t','ui','-x',str(width),'-y','35')
            self.scene('header',width)
            top = self.frame(f'header-{width}-title','Header fixture')
            title = top.splitlines()[0]
            # The title is long independently of any overflow label; both forms mark the title cut.
            assert 'Polish title' in title and '…' in title, title
            self.record_action('header',width)
            self.scene('open',width)
            self.frame(f'popup-{width}-launcher','Open popup')
            self.click_label('Open popup')
            self.record_action('popup',width)
            self.keys('Escape')
            self.wait(lambda: 'Popup fixture' not in self.screen(), 'popup visibly closed')
            self.scene('meta',width)
            self.shared_metadata(width)
            for name in ('above','below','small'): self.context(name,width)
        assert len(self.records()) == 4, self.records()
        self.log.append({'rust_80_40':'PASS','model_requests':0,'native_backend_operations':0})
        self.scene('meta',40)
        self.rid = 'Shared metadata'
        argv = json.loads(self.args.opentui_client)
        assert isinstance(argv,list) and argv and all(isinstance(s,str) for s in argv)
        bun = self.start_client('opentui',argv,40)
        owned_bun = capture_owned_bun_group(bun, self.env)
        self.shared_metadata(40,target='opentui')
        self.log.append({'opentui_shared_data_smoke':'PASS'})
        stop_owned_bun_group(owned_bun, self.log)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run',action='store_true',required=True)
    p.add_argument('--vqro',type=Path,required=True)
    p.add_argument('--opentui-client',required=True)
    p.add_argument('--scratch-parent',type=Path,required=True)
    p.add_argument('--inside',type=Path)
    p.add_argument('--parent-net')
    args=p.parse_args()
    if args.inside is None:
        args.scratch_parent.mkdir(parents=True,exist_ok=True)
        root=Path(tempfile.mkdtemp(prefix='p-',dir=args.scratch_parent));root.chmod(0o700);(root/'.private-e2e').touch()
        cmd=['/usr/bin/unshare','-Urn',python(),str(Path(__file__).resolve()),'--run','--vqro',str(args.vqro.resolve()),
             '--opentui-client',args.opentui_client,'--scratch-parent',str(args.scratch_parent),'--inside',str(root),
             '--parent-net',os.readlink('/proc/self/ns/net')]
        result=subprocess.run(cmd,cwd=root,env={'HOME':str(root/'home'),'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'},timeout=300)
        print(json.dumps({'code':result.returncode,'receipt':str(root/'receipt.json')}),flush=True)
        raise SystemExit(result.returncode)
    assert (args.inside/'.private-e2e').is_file()
    args.isolated_root,args.agents_extension,args.rust_bridge,args.hc=args.inside,False,False,Path('/bin/false')
    proof=PolishProof(args)
    receipt={'result':'FAIL','cleanup':'FAIL','scope':'generic Rust80/40 plus one shared-data OpenTUI smoke',
             'source':subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip(),
             'binary_sha256':hashlib.sha256(args.vqro.read_bytes()).hexdigest()}
    try: proof.run_case();receipt['result']='PASS'
    except BaseException: receipt['error']=traceback.format_exc();traceback.print_exc()
    finally:
        try: proof.cleanup();receipt['cleanup']='PASS'
        except BaseException: receipt['cleanup_error']=traceback.format_exc()
        receipt['log']=proof.log
        (proof.root/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    raise SystemExit(0 if receipt['result']==receipt['cleanup']=='PASS' else 1)


if __name__=='__main__':main()
