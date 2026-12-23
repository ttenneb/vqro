#!/usr/bin/env python3
"""Pi launch/runtime settings policy. Execution stays in the backend-owned bridge."""
import json
import copy
import re
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vqro_ext import Extension, VqroError, command_payload
from pi_testing import testing_notice, rpc_testing_launch, testing_enabled, without_testing, final_testing_check
from pi_restore import restore as restore_pi
from vqro_display import label
from vqro_placement import prepare as prepare_placement, forwarded
from account_credentials import choose as choose_account, environment as account_environment, provider_argv, runtime_environment, require_fresh, snapshot, selection_problem
from accounts_pi import history_file, membership_revision
import accounts_policy as policy
from agent_restore import launch_metadata
from agent_launch import initialize_request_route, launch, launch_cwd, runtimes as validate_runtimes, valid_argv, pi_launch_settings, pi_launch_argv, pi_launch_observation

SETTINGS = "doc/settings/pi"
LEGACY = "doc/settings/agents"
DEFAULTS = {"runtimes": [{"name": "pi", "argv": ["pi1", "--mode", "rpc"]}]}
EXTENSIONS = str(Path(__file__).resolve().parent)


def default_bridge():
    # Resolved by the terminal host, never selected from the core host's OS.
    # Windows/other hosts configure their launcher explicitly (e.g. py -3).
    return ["python3", "-I", str(Path(EXTENSIONS) / "pi_bridge" / "launch.py")]


def runtimes(value):
    return validate_runtimes(value, brand="Pi")


def native_selection(argv, *, strict=False):
    """Literal settings evidence only; a malformed pin is never a neutral profile."""
    selection = {}
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg == '--':
            if strict:
                raise VqroError('configured Pi argv ends option parsing; nothing launched', 'invalid',
                               data={'outcome': 'rejected', 'next': {'text': 'inspect Pi runtime settings', 'argv': ['vqro', 'help', 'pi.configure']}})
            break
        key = next((key for key in ('provider', 'model') if arg == '--' + key or arg.startswith('--' + key + '=')), None)
        if key is not None:
            value = arg.split('=', 1)[1] if '=' in arg else argv[index + 1] if index + 1 < len(argv) else ''
            if strict and (not value or value.startswith('-') or (key == 'provider' and
                    (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._\-]{0,255}', value)
                     or key in selection and selection[key] != value))):
                raise VqroError('configured Pi --' + key + ' is missing, malformed or conflicting; nothing launched', 'invalid',
                               data={'outcome': 'rejected', 'next': {'text': 'inspect Pi runtime settings', 'argv': ['vqro', 'help', 'pi.configure']}})
            if value:
                selection[key] = value
            if '=' not in arg:
                index += 1
        index += 1
    return selection


def qualified_model(requested):
    model = requested.get('model', '')
    if '/' not in model:
        return None
    provider, model_id = model.split('/', 1)
    if not model_id or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._\-]{0,255}', provider):
        raise VqroError('model must be provider/id with a nonempty ID; nothing launched', 'invalid',
                       data={'outcome': 'rejected', 'next': {'text': 'use provider/id; set thinking separately', 'argv': ['vqro', 'help', 'pi.new']}})
    return provider, model_id


def route_refusal(ext, args, candidates, message):
    """One display-only recovery action, never an automatically selected first row."""
    if candidates:
        alternative = {key: copy.deepcopy(args[key]) for key in
                       ('model', 'thinking', 'account', 'cwd', 'placement', 'fresh', 'notify_parent') if key in args}
        alternative['runtime'] = candidates[0]['name']
        next_text = json.dumps(alternative)
        argv = ['vqro', 'run', 'pi.new', next_text]
    else:
        next_text, argv = 'configure a compatible Pi runtime', ['vqro', 'help', 'pi.configure']
    ext.refuse('pi.new: ' + message + '; nothing launched.', next_text, argv=argv,
               kind='conflict', runtimes=runtime_choices(candidates))


def reject_alias_model(ext, args, qualified):
    """One public spelling: base provider/id plus independent account; never infer credentials."""
    if qualified is None:
        return
    rows, _ = snapshot(ext)
    aliases = [row for row in rows if row['runtime'] == 'pi' and selection_problem(row) is None
               and row.get('native_provider') == qualified[0]]
    if len(aliases) == 1:
        alternative = {key: copy.deepcopy(args[key]) for key in
                       ('runtime', 'thinking', 'cwd', 'placement', 'fresh', 'notify_parent') if key in args}
        alternative.update(model=aliases[0]['provider'] + '/' + qualified[1], account=aliases[0]['id'])
        ext.refuse('pi.new: use the base model provider and a separate account; nothing launched.', json.dumps(alternative),
                   argv=['vqro', 'run', 'pi.new', json.dumps(alternative)], kind='conflict')
    if aliases:
        ext.refuse('pi.new: account alias is ambiguous; use a base provider and explicit account; nothing launched.',
                   'inspect account choices', argv=['vqro', 'help', 'pi.new'], kind='conflict')


def select_runtime(ext, args, options, qualified):
    """Specific pin first, then native provider-neutral capability; never label/model heuristics."""
    selected = args.get('runtime') or args.get('value')
    if qualified is None:
        if selected is not None:
            return next((row for row in options if row['name'] == selected), None), 'explicit'
        return (options[0], 'default') if len(options) == 1 else (None, None)
    provider, _ = qualified
    pins = [(row, native_selection(row['argv'], strict=True).get('provider')) for row in options]
    specific = [row for row, pin in pins if pin == provider]
    candidates = specific or [row for row, pin in pins if pin is None]
    if selected is not None:
        runtime = next((row for row in options if row['name'] == selected), None)
        if runtime is None:
            raise VqroError('configured runtime not found', 'invalid')
        pin = native_selection(runtime['argv'], strict=True).get('provider')
        if pin is not None and pin != provider:
            route_refusal(ext, args, candidates, 'model provider ' + json.dumps(provider) + ' conflicts with runtime ' + json.dumps(selected) + ' (' + json.dumps(pin) + ')')
        return runtime, 'explicit'
    if len(candidates) == 1:
        return candidates[0], 'provider' if specific else 'provider_neutral'
    if not candidates:
        route_refusal(ext, args, [], 'no configured runtime accepts provider ' + json.dumps(provider))
    names = ', '.join(json.dumps(label(row['name'], 64)) for row in candidates[:3])
    if len(candidates) > 3:
        names += ', ' + str(len(candidates) - 3) + ' more'
    route_refusal(ext, args, candidates, ('several runtimes match provider ' if specific else 'several provider-neutral runtimes accept ') + json.dumps(provider) + ': ' + names + '; name a runtime')


def runtime_choices(options):
    return [{'name': row['name'], **{key: label(value) for key, value in native_selection(row['argv']).items()}}
            for row in options]


def check_model_provider(argv, requested, options, runtime, *, script=False, recovery_args=None):
    """Refuse evidenced conflicts; unknown selectors still belong to native Pi."""
    provider = native_selection(argv).get('provider')
    model = requested.get('model')
    if not provider or not model:
        return
    qualified, separator, model_id = model.partition('/')
    offers = [row for row in options if native_selection(row['argv']).get('model') == (model_id if separator else model)
              and (native_selection(row['argv']).get('provider') == qualified if separator else
                   native_selection(row['argv']).get('provider') not in (None, provider))]
    if (separator and qualified != provider) or (not separator and offers):
        if offers:
            target = offers[0]
            message = json.dumps(model) + ' is configured for runtime ' + json.dumps(target['name'])
            alternative = {'runtime': target['name'], 'model': model}
        else:
            message = 'model provider conflicts with runtime ' + json.dumps(runtime['name'])
            alternative = {'runtime': runtime['name']}  # keep its configured model, do not guess a new provider
        if recovery_args is not None:
            alternative = dict(forwarded(recovery_args), **alternative)
            if not offers:
                alternative.pop('model', None)  # only the conflicting model choice must change
        raise VqroError(message + ('; nothing launched.' if script else ' — next: ' + json.dumps(alternative)), 'conflict',
            data={'kind': 'conflict', 'outcome': 'rejected', 'runtimes': runtime_choices(options), 'model': model, 'provider': provider,
                  'next': {'text': json.dumps(alternative), 'argv': ['vqro', 'run', 'pi.new', json.dumps(alternative)]}})


class Pi:
    def __init__(self, ext):
        from agent_launch_wait import install
        install(ext)
        self.ext = ext
        for name, fn, title in [("restore", self.restore, "Restore paused Pi session"), ("new", self.new, 'New Pi agent (model provider/id selects a compatible runtime; thinking, account, cwd, placement). Example: {"model":"anthropic/claude-sonnet-4-5","account":"normal"}'), ("resume", self.resume, "Resume acknowledged Pi account cutover"), ("resume.prepare", self.prepare_resume, "Validate Pi resume before stopping"), ("resume.exit", self.resume_exit, "Read the existing account attempt's observed native exit; never infer or replay"), ("resume.claim", self.claim_resume, "Claim the shared physical Pi restart source"), ("resume.dispatch", self.dispatch_resume, "Consume acknowledged Pi error restart dispatch"), ("resume.reject", self.reject_resume, "Managed account producer rejects a known pre-effect dispatch"), ("resume.recover", self.recover_resume, "Recover stopped Pi on the intended account"), ("settings", self.settings, "Pi runtime settings"),
                                ("configure", self.configure, "Configure Pi runtime argv")]:
            ext.command("pi."+name, title, input="JSON list of {name, argv}" if name == "configure" else None,
                execution={'script': True} if name == 'new' else None,
                args_schema={'type':'object','properties':{**{key:{'type':'string'} for key in
                    ('runtime','cwd','model','thinking','account')}, 'placement':{'type':'object'},
                    'context':{'type':'object'}, 'fresh':{'type':'boolean'}, 'notify_parent':{'type':'boolean'}}} if name == 'new' else None,
                examples=[{'args':{'model':'anthropic/claude-sonnet-4-5','account':'normal'},
                           'description':'Use an approved provider/id; runtime is optional unless matching profiles are ambiguous.'}] if name == 'new' else None,
                careful='Provider/id selects one matching pinned runtime, else one provider-neutral runtime. Ambiguity or conflicting runtime/account refuses; no prompt is sent.' if name == 'new' else None,
                description=('Use model provider/id: one matching pinned provider profile wins, otherwise one provider-neutral profile. Several matches or no compatible profile refuse; runtime explicitly disambiguates, never changes a conflicting pin. '
                    'In script interaction, required account/runtime choices refuse; layout context never enables a chooser. Errors carry one next action and bounded choices. '
                    'Thinking is independent; account normal explicitly uses shared native login. launch_selection reports runtime intent, not native authentication; inspect configuration.observed. '
                    'From a protected RPC agent, use notify_parent:true to require notice preflight before spawn. Otherwise notices are best effort; inspect finish_notice and notices. '
                    'Armed is not delivery permission: paused delivery needs explicit owner resume. After that, end your turn: a fresh settled observation can wake you '
                    '(docs/recipes/automatic-parent-notices.md); do not poll.') if name == 'new' else None)(self.guarded(fn))
        ext.command('pi.repair_launch_notices','Repair original retained Pi launch notices (no spawn or delivery permission)',
            execution={'script':True}, args_schema={'type':'object','required':['host'],'additionalProperties':False,
                'properties':{'host':{'type':'string'},'context':{'type':'object'}}})(self.guarded(self.repair_launch_notices))
        def initialize():
            if not ext.version(SETTINGS):
                old = ext.value(LEGACY)
                value = {"runtimes": old["runtimes"]} if isinstance(old, dict) and "runtimes" in old else DEFAULTS
                ext.apply([{"op": "set", "key": SETTINGS, "expect": 0, "value": value}], "pi: migrate/default runtimes")
        ext.retrying(initialize)
        ext.contribute({
            # A compact "+<agent icon>" after the new-tab "+"; the name is in the command list (prefix a, :).
            "menu/pi.new": {"where": "tabbar", "label": "+", "icon_after": True,
                            "icon": {"name": "agent", "nerd": "\U000f06a9", "text": "◆"}, "command": "pi.new", "order": 5},
            "binding/pi.new": {"key": "a", "command": "pi.new", "label": "new Pi agent"},
            "view/accounts-choice-pi-new": {"kind":"panel","title":"Pi account","items":[]},
            "view/pi-runtimes": {"kind": "panel", "title": "Pi runtimes", "items": []},
            "view/pi-settings": {"kind": "panel", "title": "Pi runtime settings", "items": []},
            "view/pi-resume-presentation-details": {"kind":"panel", "title":"Account resume details", "items":[]},
        })
        from pi_restart import PiRestarts
        self.restarts = PiRestarts(self)
        self.resume_claims = {}
        from pi_resume_bindings import ResumePresentations
        self.resume_presentations = ResumePresentations(self)

    def guarded(self, fn):
        def command(args):
            try:
                return fn(args)
            except VqroError as error:
                if not self.ext.script_mode():
                    self.ext.notify(label(f"Pi: {error} ({error.kind}); no automatic retry."), "warn" if error.kind in ("timeout", "indeterminate") else "error")
                raise
        return command

    def repair_launch_notices(self, args):
        from agent_launch_wait import install, command_deadline, rpc_budget
        from pi_notice_repair import repair
        deadline = command_deadline(self.ext)
        with rpc_budget(self.ext,deadline):
            return repair(install(self.ext),args)

    def new(self, args):
        requested = pi_launch_settings(args)  # validate before chooser callbacks or any execution
        qualified = qualified_model(requested)
        if 'notify_parent' in args and type(args['notify_parent']) is not bool:
            self.ext.refuse('notify_parent must be a boolean; nothing launched.', 'use notify_parent:true to require a parent notice')
        required_notice = args.get('notify_parent') is True
        args = prepare_placement(self.ext, args)
        entry=self.ext.vqro.call("workspace.get",{"key":SETTINGS})
        options = runtimes(entry["value"] if entry else DEFAULTS)
        reject_alias_model(self.ext, args, qualified)
        runtime, selection_source = select_runtime(self.ext, args, options, qualified)
        cwd = launch_cwd(self.ext, args)
        if runtime is None and selection_source is None:
            if self.ext.script_mode():
                alternative = dict(forwarded(args), runtime=options[0]['name'])
                self.ext.refuse('pi.new: runtime required; nothing launched.', json.dumps(alternative),
                                argv=['vqro', 'run', 'pi.new', json.dumps(alternative)],
                                runtimes=runtime_choices(options))
            self.ext.publish("pi-runtimes", {"title": "New Pi agent: runtime", "requires": ["menu"], "items": [
                {"text": label(r["name"]), "description": label(" ".join(r["argv"])), "command": "pi.new",
                 "args": dict(forwarded(args), runtime=r['name'], **({'cwd': cwd} if cwd else {}))} for r in options]})
            return {"client": {"popup": {"view": "pi-runtimes", "width": 72}}}
        if runtime is None:
            raise VqroError("configured runtime not found", "invalid")
        if args.get('fresh') is True: require_fresh('pi', runtime['argv'])
        # Configuration-proven conflicts precede account policy selection/writes.
        if qualified is None:
            check_model_provider(runtime['argv'], requested, options, runtime, script=self.ext.script_mode(), recovery_args=args)
        selection = {'runtime': runtime['name'], 'source': selection_source}
        if qualified:
            selection['provider'] = qualified[0]
        else:
            pin = native_selection(runtime['argv']).get('provider')
            if pin: selection['provider'] = pin
        from agent_notices_setup import require_parent, require_notice_result
        notice_parent = None
        native_argv = None
        def admit_account(account):
            nonlocal native_argv, notice_parent
            bound_argv = provider_argv(runtime['argv'], account)
            if qualified:
                # Validate the public selector, then preserve its opaque ID exactly (even leading dots/slashes).
                native_argv = pi_launch_argv(bound_argv, requested, provider_override=qualified[0])
                native_argv[native_argv.index('--model') + 1] = qualified[1]
            else:
                check_model_provider(bound_argv, requested, options, runtime, script=self.ext.script_mode(), recovery_args=args)
                native_argv = pi_launch_argv(bound_argv, requested)
            # Account/model admission is pure and runs first. The chooser calls
            # this hook BEFORE any AUTO cursor write, so required notice
            # refusal is also pre-effect without duplicating account policy.
            if required_notice:
                notice_parent = require_parent(self.ext)
        account, popup = choose_account(self.ext, dict(args, runtime=runtime['name'], **({'cwd':cwd} if cwd else {})), 'pi', 'pi.new',
            before_select=admit_account, allow_popup=not self.ext.script_mode(), provider=qualified[0] if qualified else None)
        if popup:
            if required_notice:
                require_parent(self.ext)  # no selected account/cursor write on a chooser reply
            return popup
        assert native_argv is not None  # all successful selection paths completed read-only admission
        launcher = runtime.get("bridge_argv", default_bridge())
        # The local isolated launcher locates its installed package itself. Neither it nor
        # a configured host launcher injects a module path into the agent environment.
        env = account_environment(account, runtime_environment('pi', runtime))
        testing = []
        if testing_enabled(self.ext):
            testing, env = rpc_testing_launch(self.ext, EXTENSIONS, launcher, default_bridge(), env)
        else:
            env = without_testing(env)
        # A new agent owns its own logical work, not its launching TUI's undo scope.
        env.setdefault("VQRO_PRINCIPAL", "p:"+uuid.uuid4().hex)
        params = {"bridge": True, "name": "pi-bridge-"+uuid.uuid4().hex[:12], "argv": [*launcher, *testing, "--", *native_argv], "env": env}
        if cwd:
            params["cwd"] = cwd
        def before_spawn():
            if required_notice:
                require_parent(self.ext, notice_parent, after_selection=True)
            final_testing_check(self.ext, bool(testing))
        answer = launch(self.ext, params, brand="Pi", initialize_route=self.initialize_request_route,
                        show_terminal=self.terminal,
                        restore=dict(launch_metadata(self.ext, runtime, account), testing_enabled=bool(testing)),
                        placement_args=args, before_spawn=before_spawn,
                        launch_context={'launch_selection': selection}, launch_label=label(runtime['name'], 64),
                        notice_request=(lambda: copy.deepcopy({key:notice_parent[key] for key in ('parent','pin')}))
                            if required_notice else None)
        require_notice_result(self.ext, answer)
        try:
            return self._observe_new_launch(answer, requested, testing)
        except Exception as error:
            # The child/setup already happened. A display/readback failure must
            # not replace those facts with a bare error or invite a new spawn.
            result = copy.deepcopy(answer)
            result.update(ready=False, state='partial', setup_confirmed=False)
            data = getattr(error, 'data', None)
            result['post_launch_observation'] = {'state':'unconfirmed', 'error':{
                'kind':getattr(error, 'kind', 'extension'),
                'outcome':data.get('outcome', 'unknown') if isinstance(data, dict) else 'unknown'}}
            if requested and 'configuration' not in result:
                result['configuration'] = {'requested':requested,'observed':{},
                    'comparison':{key:'unknown' for key in requested},'state':'unconfirmed','source':'runtime-session'}
            result['notice'] = 'Post-launch settings/testing observation unconfirmed; the child already exists, do not repeat launch. ' + result.get('notice','')
            return result

    def _observe_new_launch(self, answer, requested, testing):
        if not answer.get('agent') or answer.get('ready') is False:
            # The shared launcher has already budgeted its reply. Do not spend
            # the exhausted callback on readback/notifications after starting.
            if testing:
                answer['testing_plugin'] = {'state': 'unverified'}
            if requested:
                answer['configuration'] = {'requested': requested, 'observed': {},
                    'comparison': {key: 'unknown' for key in requested}, 'state': 'unconfirmed', 'source': 'runtime-session'}
            return answer
        if testing:
            try:
                rows = self.ext.vqro.call("resource.list", {"id": answer.get("agent")})["resources"] if answer.get("agent") else []
                fact = next((row.get("data", {}).get("agent", {}).get("testing_plugin") for row in rows
                             if row.get("id") == answer.get("agent")), None)
            except Exception:
                fact = None
            answer["testing_plugin"] = fact or {"state": "unverified"}
            if not fact or fact.get("state") != "loaded":
                testing_notice(self.ext, "testing plugin loading unconfirmed for this RPC launch (NOT VERIFIED); no launch retry")
        if requested:
            answer['configuration'] = pi_launch_observation(self.ext, answer.get('agent'), requested)
        return answer

    def restore(self, args):
        return restore_pi(self, command_payload(args))

    def _resume_parameters(self,args,*,require_exit,recovery=False,restore_metadata=None,physical_metadata=None):
        """Shared read-only admission for pre-stop preparation and real resume."""
        args=command_payload(args)
        if not isinstance(args,dict) or set(args)!={'_claim'}:
            raise VqroError('Pi resume requires only its protected claim reference','invalid')
        claim=self.ext.invoke('accounts.claim.read',{'claim':args['_claim']})
        if not isinstance(claim,dict) or claim.get('state')!=('unknown' if recovery else 'claimed') or claim.get('runtime')!='pi':
            raise VqroError('acknowledged Pi restart claim required','forbidden')
        rows=self.ext.vqro.call('resource.list',{'id':claim['resource']}).get('resources',[])
        source = rows[0] if len(rows)==1 else None
        if not rows and require_exit:
            source = self.restarts.physical.account_exit(args['_claim'],claim)
        if source is None: raise VqroError('old Pi process evidence unavailable; no recorded live exit','indeterminate')
        native=policy.facts(source);session=native.get('session') or {};exited=source.get('exit') or {}
        expected={'host':source.get('host'),'source_incarnation':source.get('incarnation'),
                  'source_epoch':native.get('epoch'),'source_account':policy.configured_id(source),'session':session.get('id'),
                  'source_history':history_file(native),'source_principal':native.get('tool_principal')}
        settled=(native.get('lifecycle')=='ended' and exited.get('success') is True
                 and type(exited.get('code')) is int and exited['code']==0)
        live=(source.get('available') is True and native.get('lifecycle')=='live'
              and native.get('state')=='idle' and native.get('queue')==[])
        if any(claim.get(key)!=value for key,value in expected.items()) or not (settled if require_exit else live):
            raise VqroError('Pi source identity/lifecycle is not ready for this resume phase','indeterminate')
        self.ext.fresh()
        if not isinstance(claim['source_principal'],str) or not claim['source_principal'] or claim['source_principal']==self.ext.owner():
            raise VqroError('original non-owner tool principal is unavailable; never invent a fresh work scope','forbidden')
        accounts,revision=snapshot(self.ext)
        target=next((row for row in accounts if row['id']==claim['account']),None)
        if revision!=claim['_account_revision'] or target is None or selection_problem(target) or target['runtime']!='pi' or target['kind']!='subscription':
            raise VqroError('Pi target credential reference changed','stale')
        entry=self.ext.vqro.call('workspace.get',{'key':SETTINGS})
        options=runtimes(entry['value'] if entry else DEFAULTS)
        if len(options)!=1: raise VqroError('shared Pi runtime is ambiguous','stale')
        model=session.get('model') or {};runtime=options[0]
        if membership_revision(claim['affected'],claim['native_episode'],entry['version'] if entry else 0,
                model,claim['source_history'],claim['source_principal'])!=claim['membership_revision']:
            raise VqroError('Pi native model/history/shared runtime changed','stale')
        require_fresh('pi',runtime['argv'])
        native_argv=[*provider_argv(runtime['argv'],target),'--session',claim['source_history'],'--model',model['id']]
        if isinstance(model.get('effort'),str):native_argv+=['--thinking',model['effort']]
        hosts=self.ext.vqro.call('resource.list',{'id':claim['host']}).get('resources',[])
        if len(hosts)!=1 or not isinstance(hosts[0].get('provider'),str):
            raise VqroError('original execution backend is unavailable; no relocation','unavailable')
        with self.ext.cache_lock:backend=dict(self.ext.providers.get(hosts[0]['provider']) or {})
        spawn=(backend.get('capabilities') or {}).get('terminal.spawn')
        if backend.get('connected') is not True:
            raise VqroError('original execution backend is disconnected; nothing may be spawned','unavailable')
        if not isinstance(spawn,dict) or spawn.get('env') is False:
            raise VqroError('original backend cannot spawn a bridge with its required environment','unsupported')
        env=account_environment(target,runtime_environment('pi',runtime))
        env['VQRO_PRINCIPAL']=claim['source_principal']
        params={'bridge':True,'provider':hosts[0]['provider'],'name':'pi-resume-'+uuid.uuid4().hex[:12],
                'argv':[*runtime.get('bridge_argv',default_bridge()),'--',*native_argv],'env':env}
        cwd=session.get('cwd') or source.get('cwd')
        if isinstance(cwd,str) and cwd:params['cwd']=cwd
        admission=self.ext.invoke('accounts.claim.resume.validate',{'claim':args['_claim'],**({'recovery':True} if recovery else {})})
        if not isinstance(admission,dict) or admission.get('validated') is not True:
            raise VqroError('protected Pi resume admission is unconfirmed','unavailable')
        if physical_metadata is not None:
            from agent_restart_watch import identity
            physical_metadata.update(source=identity(source), source_observation=copy.deepcopy(source), claim=claim, core_epoch=self.ext.epoch,
                                     runtime_entry=copy.deepcopy(entry),
                                     owner_entry=copy.deepcopy(self.ext.vqro.call('workspace.get', {'key':'doc/principals/owner'})))
        if restore_metadata is not None:
            # Carry the already-validated selection across one-shot consumption.
            # Never reread a potentially changed registry to label the new process.
            restore_metadata.update(configuration=runtime['name'], account={
                'account':target['id'],
                'ref':{key:target[key] for key in ('native_provider','login_ref','secret_ref','host') if key in target},
                'revision':revision})
        return params

    def resume_exit(self,args):
        args=command_payload(args)
        if (not isinstance(args,dict) or set(args)!={'_claim'} or not isinstance(args['_claim'],str)
                or (self.ext.caller() or {}).get('actor')!='extension:accounts'):
            raise VqroError('Only the managed account attempt may inspect its native exit.','forbidden')
        saved=self.restarts.physical.account_record(args['_claim'])
        caller=self.ext.caller() or {}
        if saved is not None and saved[1]['value'].get('dispatch_caller') != {key:caller.get(key) for key in ('actor','principal','initiator')}:
            raise VqroError('Account exit observation belongs to another dispatch caller.','forbidden')
        claim=self.ext.invoke('accounts.claim.read',{'claim':args['_claim']})
        row=self.restarts.physical.account_exit(args['_claim'],claim)
        if row is None:return {'observed':False}
        from agent_restart_watch import identity
        return {'observed':True,'source':identity(row),'exit':copy.deepcopy(row['exit'])}

    def prepare_resume(self,args):
        self._resume_parameters(args,require_exit=False)
        return {'prepared':True}

    def claim_resume(self,args):
        context = {}
        self._resume_parameters(args, require_exit=False, physical_metadata=context)
        token = args['_claim']
        with self.restarts.lock:
            if token in self.resume_claims:
                raise VqroError('Physical account claim already running or unconfirmed; never repeat it.', 'conflict')
            self.resume_claims[token] = None
        claim = context['claim']
        acknowledged = self.restarts.physical.claim({'source':context['source'], 'purpose':'error_account',
            'ticket':'account:'+token, 'account_claim':token, 'target_account':claim['account'],
            'account_revision':claim['_account_revision'], 'bindings':self.resume_presentations.pin(context['source']),
            'dispatch_caller':{key:(self.ext.caller() or {}).get(key) for key in ('actor','principal','initiator')}})
        with self.restarts.lock:
            self.resume_claims[token] = acknowledged
        return {'claimed':True}

    def dispatch_resume(self,args):
        args=command_payload(args)
        if not isinstance(args,dict) or set(args)!={'_claim'}:
            raise VqroError('Public dispatch accepts only its protected claim reference.','invalid')
        token = args['_claim']
        with self.restarts.lock:
            acknowledged = self.resume_claims.get(token)
            if not acknowledged or acknowledged['value'].get('state') != 'claimed':
                raise VqroError('Acknowledged exact physical account claim is required.', 'conflict')
            caller={key:(self.ext.caller() or {}).get(key) for key in ('actor','principal','initiator')}
            if caller != acknowledged['value'].get('dispatch_caller'):
                raise VqroError('Physical dispatch belongs to another authenticated caller.', 'forbidden')
            # This fingerprint only fences ownership; fresh protected claim/
            # policy/credential authorization still runs after the phase CAS.
            # The receiver cannot know whether its PUBLIC reply reaches Accounts.
            # Retain no rejection handle once this handoff has begun.
            self.resume_claims[token] = None
        preparing = self.restarts.physical.prepare_dispatch(acknowledged)
        context = {}
        self._resume_parameters(args, require_exit=False, physical_metadata=context)
        if context['source'] != preparing['value']['source']:
            raise VqroError('Physical account source changed during dispatch preparation.','conflict')
        self.resume_presentations.plan(context['source'], preparing['value']['bindings'])
        self.restarts.physical.dispatch(preparing)
        return {'dispatched':True}

    def reject_resume(self,args):
        args = command_payload(args)
        caller = self.ext.caller() or {}
        if not isinstance(args, dict) or set(args) != {'_claim'} or caller.get('actor') != 'extension:accounts':
            raise VqroError('Only the managed account stop producer may report its own pre-effect refusal.', 'forbidden')
        token = args['_claim']
        with self.restarts.lock:
            acknowledged = self.resume_claims.get(token)
            if not acknowledged or acknowledged['value'].get('account_claim') != token:
                raise VqroError('Account source/dispatch acknowledgement is unknown; keep its fence.', 'indeterminate')
            self.resume_claims[token] = None
        self.restarts.physical.reject_account_dispatch(acknowledged)
        return {'rejected':True}

    def resume(self,args):
        """Finish one admitted restart only after confirmed graceful old exit."""
        return self._launch_resume(args,recovery=False)

    def recover_resume(self,args):
        return self._launch_resume(args,recovery=True)

    def resume_spawn_guard(self, args, context, metadata, *, recovery):
        # Compare the FROZEN selection; never reread a registry to relabel a
        # consumed launch. A changed reference means no spawn, not a new target.
        if self.ext.epoch != context['core_epoch'] or self.ext.vqro.call('workspace.get', {'key':SETTINGS}) != context['runtime_entry']:
            raise VqroError('Pi runtime/core changed before native spawn; replacement not launched.', 'stale')
        from pi_restore import resume_account
        resume_account(self.ext, metadata)
        claim = self.ext.invoke('accounts.claim.read', {'claim':args['_claim']})
        frozen=('account','_account_revision','runtime','automatic','resource','host','session','source_history',
                'source_principal','source_incarnation','source_epoch','source_account','native_episode','setup_id',
                'membership_revision','affected','inference','displayed_error','authorization','episode')
        if any(claim.get(key) != context['claim'].get(key) for key in frozen):
            raise VqroError('Protected Pi launch selection changed; replacement not launched.', 'stale')
        if recovery:
            caller=self.ext.caller() or {}
            owner=self.ext.vqro.call('workspace.get', {'key':'doc/principals/owner'})
            if owner != context['owner_entry'] or caller.get('principal') != (owner or {}).get('value') or caller.get('initiator') != (owner or {}).get('value'):
                raise VqroError('Owner recovery authority changed before spawn.', 'forbidden')
        else:
            from accounts_cutover import validate_claim_authority, validate_offer_policy_after_owner
            validate_claim_authority(self.ext, claim, claim['automatic'])
            # Enforce ALL dynamic fields from the same fresh projection, as
            # PiCutover.claimed does before stop. Never mix an old allowance
            # with a later configured-but-positive cap.
            mode=claim.get('blocked_mode')
            if mode not in ('auto_restart','offer_restart') or claim['automatic'] and mode!='auto_restart':
                raise VqroError('Account policy revoked before native spawn; no replacement launched.', 'policy_changed')
            if claim['automatic']:
                allowance=claim.get('max_switches');blocked=claim.get('known_blocked_targets')
                if type(allowance) is not int or allowance<=0 or not isinstance(blocked,list) or claim['account'] in blocked:
                    raise VqroError('Current AUTO budget/target eligibility refused native spawn; no replacement launched.','policy_changed')
            else:validate_offer_policy_after_owner(self.ext,mode)

    def _launch_resume(self,args,*,recovery):
        restore_metadata={}
        physical_metadata={}
        params=self._resume_parameters(args,require_exit=True,recovery=recovery,restore_metadata=restore_metadata,
                                       physical_metadata=physical_metadata)
        self.restarts.physical.consume_account_launch(physical_metadata['source'], args['_claim'],
            bindings=self.resume_presentations.pin(physical_metadata['source']))
        binding_key, binding_plan = self.resume_presentations.prepare(physical_metadata, args['_claim'])
        binding_result = {}
        presenter = self.resume_presentations.presenter(physical_metadata, restore_metadata, args['_claim'],
                                                      binding_key, binding_plan, binding_result)
        consumed=self.ext.invoke('accounts.claim.resume.consume',{'claim':args['_claim'],**({'recovery':True} if recovery else {})})
        if not isinstance(consumed,dict) or consumed.get('consumed') is not True:
            raise VqroError('Pi resume launch consumption unconfirmed; do not launch','indeterminate')
        def guard():
            try:
                self.resume_spawn_guard(args,physical_metadata,restore_metadata,recovery=recovery)
                from pi_restart_bindings import validate
                validate(self.ext, binding_plan)
            except VqroError as error:
                raise VqroError(str(error),error.kind,data=dict(error.data or {},replacement_not_launched=True)) from error
        try:
            guard()  # close consumed launch bookkeeping even on known refusal here
            result=launch(self.ext,params,brand='Pi resume',initialize_route=self.initialize_request_route,
                          show_terminal=self.terminal,expected_agents=1,restore=restore_metadata,before_spawn=guard,
                          show_agent=presenter, setup_fields=lambda:copy.deepcopy(binding_result))
        except Exception:
            self.ext.invoke('accounts.claim.resume.result',{'claim':args['_claim'],'observed':False})
            raise
        observed=isinstance(result,dict) and result.get('outcome')=='observed' and isinstance(result.get('agent'),str)
        self.ext.invoke('accounts.claim.resume.result',{'claim':args['_claim'],'observed':observed})
        return result

    def initialize_request_route(self, agent):
        # A deferred finish must retain the route's actual confirmation, rather
        # than reporting successful setup after a denied/unconfirmed route.
        return initialize_request_route(self.ext, agent, brand="Pi")

    def terminal(self, host):
        try:
            return self.ext.invoke("tabs.show", {"resource": host})
        except VqroError:
            self.ext.notify("Terminal "+host+" still exists; tabs unavailable. Use the resource picker.", "warn")

    def settings(self, args):
        self.ext.fresh()
        value = self.ext.value(SETTINGS, DEFAULTS)
        self.ext.publish("pi-settings", {"title": "Pi runtime argv", "requires": ["input"], "items": [
            {"type": "text", "text": "Literal Pi argv; optional bridge_argv and bridge_env resolve on the terminal host."},
            {"type": "text", "text": label(json.dumps(value.get("runtimes", value) if isinstance(value, dict) else value, ensure_ascii=False), 8192)},
            {"text": "Edit Pi runtimes JSON list", "input": "JSON list of {name, argv}", "command": "pi.configure"}]})
        return {"client": {"popup": {"view": "pi-settings", "width": 90}}}

    def configure(self, args):
        try:
            value = self.ext.value(SETTINGS, {})
            value = dict(value) if isinstance(value, dict) else {}
            value["runtimes"] = json.loads(args.get("text", ""))
        except (ValueError, TypeError):
            raise VqroError("enter a JSON list of {name, argv}", "invalid") from None
        runtimes(value)
        def save():
            self.ext.apply([{"op": "set", "key": SETTINGS, "value": value, "expect": self.ext.version(SETTINGS)}], "pi: runtimes")
        self.ext.retrying(save)
        self.ext.notify("Pi runtimes saved; existing agents unchanged.", "ok")
        return {"client": {"close": True}}


def main():
    ext = Extension("pi", event_types=["entries", "resource", "resource.removed", "provider", "effect"])
    Pi(ext)
    ext.run()


if __name__ == "__main__":
    main()
