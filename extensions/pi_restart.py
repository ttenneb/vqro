"""Confirmed exact-session Pi replacement; no turns, receipt transfer or effect replay.

The launcher owns native execution. Owner-confirmed tickets are process-local;
only the managed agents extension can consume them later for a waiting bulk job.
The operational fence survives launcher loss, unlike callback/initiator authority.
"""
import copy
import json
import threading
import time
import uuid

from agent_launch import launch
from agent_restore import account_observation, binding_conflicts, switched_binding
from pi_restore import resume_parameters, resume_account
from vqro_ext import VqroError, command_payload, views_in

PREFIX = 'doc/agent-restore/views/'
COMMAND = 'vqro-restart-quiesce'
LIMIT = 128
EXIT_WAIT = 8
TERMINAL_STARTUP = frozenset(('ended', 'replaced', 'lost', 'ambiguous', 'retired'))
from agent_restart_text import NOTICE, EXTERNAL_PATH, EXTERNAL_RISK, LEGACY_PATH, LEGACY_NOTICE, CAPABILITY_REFUSAL, FRESH_REFUSAL, CUSTOM_GUARD_NOTE, successor_notices


from agent_restart_watch import facts, idle, identity, human_available, activity


class PiRestarts:
    def __init__(self, pi):
        self.pi, self.ext = pi, pi.ext
        from pi_restart_physical import PhysicalRestarts
        self.physical = PhysicalRestarts(self.ext)
        self.lock = threading.RLock()
        self.tickets, self.pending, self.ended, self.sources = {}, {}, {}, {}
        from pi_restart_continuity import PiRestartContinuity
        self.continuity = PiRestartContinuity(self)
        self.ext.on_event(self.event)
        for name, fn, title in [('prepare', self.prepare, 'Prepare an exact-session restart as owner or evidenced direct launching principal'),
                                ('authorize', self.continuity.authorize, 'Authorize one exact restart attempt using protected launch relations'),
                                ('inspect', self.inspect, 'Inspect a waiting exact-session restart'),
                                ('arm', self.arm, 'Arm the next qualifying bridge publication; never reuse a snapshot'),
                                ('confirm_idle', self.confirm_idle, 'Confirm personally that this one agent is idle'),
                                ('cancel', self.cancel, 'Cancel an unstarted exact-session restart'),
                                ('finish', self.finish, 'Finish a delayed observed restart; never spawn or send input'),
                                ('', self.restart, 'Consume a confirmed exact-session restart ticket')]:
            self.ext.command('pi.restart' + ('.' + name if name else ''), title)(lambda args, fn=fn: fn(command_payload(args)))

    def owner(self, *, waiting=False):
        entry = self.ext.vqro.call('workspace.get', {'key': 'doc/principals/owner'})
        owner = (entry or {}).get('value')
        caller = self.ext.caller() or {}
        direct = isinstance(owner, str) and owner not in ('', 'undeclared', 'owner-unset') \
            and caller.get('principal') == owner and caller.get('initiator') == owner
        worker = waiting and caller.get('actor') == 'extension:agents' \
            and caller.get('principal') == 'extension:agents' and caller.get('initiator') == 'extension:agents'
        if not (direct or worker):
            raise VqroError('Only the authenticated workspace owner can confirm agent restarts.', 'forbidden')
        return entry

    def requester(self, plan=None, *, waiting=False, owner_override=False):
        from agent_restart_caller import requester
        expected = (plan.get('requester', plan['owner']['value']) if plan is not None else None)
        return requester(self.ext, expected, waiting=waiting, owner_override=owner_override)

    def resource(self, rid):
        rows = self.ext.vqro.call('resource.list', {'id': rid}).get('resources', [])
        if len(rows) != 1:
            raise VqroError('Original Pi endpoint is no longer observable; nothing stopped.', 'unavailable')
        return rows[0]

    def event(self, kind, data=None):
        if kind != 'resource' or not isinstance(data, dict) or facts(data).get('lifecycle') != 'ended': return
        self.physical.observe_account_exit(data)
        with self.lock:
            for plan in self.tickets.values():
                if plan['core_epoch'] == self.ext.epoch and identity(data) == plan['source']:
                    self.ended[plan['source']['id']] = copy.deepcopy(data)

    def exit_source(self, plan):
        rows = self.ext.vqro.call('resource.list', {'id': plan['source']['id']}).get('resources', [])
        with self.lock:
            witnessed = copy.deepcopy(self.ended.get(plan['source']['id']))
        source = rows[0] if len(rows) == 1 else witnessed if not rows else None
        if source is None or plan['core_epoch'] != self.ext.epoch or identity(source) != plan['source']:
            raise VqroError('Exact old Pi exit evidence is unavailable; no replacement started.', 'indeterminate')
        return source

    @staticmethod
    def paused_recovery_proof(view, entries, epoch):
        from pi_restart_bindings import digest
        binding, record = entries['view/' + view], entries[PREFIX + view]
        return {'core_epoch': epoch, 'view': view, 'binding_version': binding['version'],
                'restore_version': record['version'], 'binding_digest': digest(binding['value']),
                'restore_digest': digest(record['value'])}

    @staticmethod
    def valid_paused_recovery(journal, epoch):
        proof = journal.get('paused_restore_recovery')
        required = {'core_epoch', 'view', 'binding_version', 'restore_version', 'binding_digest', 'restore_digest'}
        return (journal.get('purpose') == 'paused_restore_recovery' and isinstance(proof, dict)
                and set(proof) == required and proof['core_epoch'] == epoch and journal.get('core_epoch') == epoch
                and isinstance(proof['view'], str) and proof['view'] == journal.get('view')
                and all(type(proof[name]) is int and proof[name] > 0 and proof[name] == journal.get(name)
                        for name in ('binding_version', 'restore_version'))
                and all(isinstance(proof[name], str) and len(proof[name]) == 64
                        and all(char in '0123456789abcdef' for char in proof[name])
                        for name in ('binding_digest', 'restore_digest')))

    def recovery_writers(self, record, rows=None):
        """Managed observations only: unknown matching writers block; this is not an outside lease."""
        session = record.get('session') or {}
        native_file = (session.get('native') or {}).get('file')
        rows = self.ext.resources.values() if rows is None else rows
        for row in rows:
            rid = row.get('id')
            if rid in (record.get('resource'), record.get('host')) or row.get('kind') not in ('agent', 'terminal'):
                continue
            native = facts(row)
            if row.get('state') == 'finished' or native.get('lifecycle') == 'ended':
                continue
            candidates = [native.get('session') or {}]
            if row.get('kind') == 'terminal':
                declared = self.ext.value('doc/agents/terminals/' + str(rid)) or {}
                candidates.append(declared.get('session') or {})
            elif (row.get('available') is not True or not candidates[0].get('id')
                  or not (candidates[0].get('native') or {}).get('file')):
                # Lost native facts do not erase a retained matching identity.
                candidates.extend((entry['value'].get('session') or {}) for key, entry in self.ext.entries.items()
                                  if key.startswith(PREFIX) and isinstance(entry.get('value'), dict)
                                  and entry['value'].get('resource') == rid)
            if any(other.get('id') == session.get('id')
                   or native_file and (other.get('native') or {}).get('file') == native_file for other in candidates):
                raise VqroError('Another or unknown managed writer uses this saved session; nothing resumed.', 'conflict')

    def prepare(self, args):
        owner, principal = self.requester()
        recover_paused = args.get('recover_paused', False)
        if type(recover_paused) is not bool:
            raise VqroError('recover_paused must be a boolean.', 'invalid')
        if recover_paused:
            self.owner()  # a new human intent, never a launcher or a borrowed worker callback
            if args.get('target_account') is not None:
                raise VqroError('Paused recovery keeps its exact account; account changes are separate.', 'forbidden')
        if principal != owner['value'] and args.get('target_account') is not None:
            raise VqroError('Account changes remain owner-only; launcher restart keeps its exact account.', 'forbidden')
        self.ext.fresh()
        source = self.resource(args.get('resource'))
        requester_authority = None
        if principal != owner['value']:
            requester_authority = self.ext.invoke('coordination.notice.restart.check', {'source': source['id']})
            if requester_authority.get('kind') != 'launching_principal' or requester_authority.get('principal') != principal:
                raise VqroError('Protected direct-launch authority is unavailable; nothing stopped.', 'forbidden')
        native = facts(source)
        view = args.get('view')
        if not isinstance(view, str) or not view or '/' in view:
            raise VqroError('Restart requires the original agent pane.', 'invalid')
        from pi_restart_bindings import capture, digest
        bindings = capture(self.ext, identity(source))
        keys = ['view/' + view, PREFIX + view, 'doc/settings/pi', 'doc/settings/accounts']
        entries = {key: self.ext.vqro.call('workspace.get', {'key': key}) for key in keys}
        binding = (entries['view/' + view] or {}).get('value') or {}
        record = (entries[PREFIX + view] or {}).get('value') or {}
        provider = self.ext.providers.get(source.get('provider')) or {}
        session = native.get('session') or {}
        model = session.get('model') or {}
        recorded_session = record.get('session') or {}
        same_session = (recorded_session.get('id') == session.get('id')
                        and (recorded_session.get('native') or {}).get('file') == (session.get('native') or {}).get('file')
                        and recorded_session.get('cwd') == session.get('cwd'))
        observed_account = account_observation(source)
        effective = copy.deepcopy(record)
        if (record.get('account_unknown') or binding_conflicts(record.get('account'), observed_account)
                or record.get('account_observation', observed_account) != observed_account):
            effective.update(switched_binding(self.ext, record, observed_account))
        if effective.get('account_unknown') or binding_conflicts(effective.get('account'), observed_account):
            launch_binding = record.get('account')
            launch_id = launch_binding.get('account') if isinstance(launch_binding, dict) else None
            catalog = ((entries['doc/settings/accounts'] or {}).get('value') or {}).get('accounts') or []
            catalog = catalog if isinstance(catalog, list) and isinstance(launch_id, str) else []
            launch_name = next((row.get('label') or launch_id for row in catalog
                                if isinstance(row, dict) and row.get('id') == launch_id), launch_id)
            raise VqroError('Current account binding could not be verified against its recorded references.', 'conflict',
                            data={'restart_reason': 'account_changed', 'launch_account_name': launch_name})
        effective.update(session=copy.deepcopy(session), model=copy.deepcopy(model))
        from pi import default_bridge
        settings = (entries['doc/settings/pi'] or {}).get('value')
        programs = settings.get('runtimes', []) if isinstance(settings, dict) else []
        programs = programs if isinstance(programs, list) else []
        configured = next((row for row in programs if isinstance(row, dict)
                           and row.get('name') == record.get('configuration')), {})
        custom = 'bridge_argv' in configured and configured['bridge_argv'] != default_bridge()
        guarded = any(row.get('name') == COMMAND for row in native.get('commands') or [] if isinstance(row, dict))
        fresh_status = any(row.get('name') == 'get_state' for row in native.get('commands') or [] if isinstance(row, dict))
        legacy = (not guarded and not fresh_status and args.get('allow_legacy') is True
                  and isinstance((native.get('caps') or {}).get('agent.stop'),dict))
        if recover_paused:
            backend = self.ext.providers.get(record.get('provider')) or {}
            if (record.get('pause_reason') != 'restart' or type(record.get('testing_enabled')) is not bool
                    or not provider.get('connected') or not provider.get('synced')
                    or not backend.get('connected') or not backend.get('synced')):
                raise VqroError('Fresh saved-restored Pi inventory is required for owner recovery.', 'unavailable')
            self.recovery_writers(record)
        if not guarded and args.get('allow_older') is True and not fresh_status and not legacy:
            raise VqroError(CUSTOM_GUARD_NOTE if custom else CAPABILITY_REFUSAL, 'unsupported')
        external = not guarded and args.get('allow_older') is True and fresh_status and isinstance((native.get('caps') or {}).get('agent.stop'), dict)
        valid = (source.get('kind') == 'agent' and source.get('available') is True
                 and native.get('lifecycle') == 'live' and provider.get('role') == 'runtime'
                 and provider.get('host') == source.get('host') and isinstance((provider.get('capabilities') or {}).get('agent.command'), dict)
                 and (guarded or external or legacy)
                 and binding.get('owner') == 'agents' and binding.get('kind') == 'panel'
                 and binding.get('resource') == source['id']
                 and (binding.get('publication_paused') is not True or recover_paused)
                 and record.get('runtime') == 'pi' and record.get('resource') == source['id']
                 and record.get('host') == source.get('host') and same_session
                 and record.get('principal') == native.get('tool_principal')
                 and ((native.get('caps') or {}).get('agent') or {}).get('tool_principal') == 'env'
                 and isinstance(native.get('epoch'), str) and bool(native['epoch'])
                 and all(isinstance(value, str) and value and '\0' not in value for value in
                         (record.get('principal'), session.get('id'), (session.get('native') or {}).get('file'),
                          record.get('cwd'), model.get('id'), model.get('effort'), (model.get('native') or {}).get('provider')))
                 and not binding_conflicts(effective.get('account'), observed_account))
        if not valid:
            raise VqroError('Exact Pi runtime/account/model/session/pane restart evidence is unavailable; not supported yet.', 'unsupported')
        host = self.resource(source['host'])
        if host.get('provider') != record.get('provider'):
            raise VqroError('Recorded execution backend changed; nothing stopped.', 'conflict')
        # Reject a bad configuration BEFORE stop. Reuse reboot restore's native argv and account checks.
        params = self.parameters(effective, model)
        open_pane = view not in {item for key,row in self.ext.entries.items() if key.startswith('layout/')
                                 for item in views_in(row.get('value') or {})}
        if recover_paused and open_pane:
            raise VqroError('Place this existing saved view before owner paused recovery; nothing stopped.', 'unsupported')
        with self.lock:
            if source['id'] in self.sources:
                raise VqroError('Agent is already restarting; cancel or finish its existing restart first.', 'busy')
            if len(self.sources) >= LIMIT:
                raise VqroError('Restart confirmation capacity reached; cancel older confirmations.', 'overloaded')
            ticket = uuid.uuid4().hex
            self.sources[source['id']] = ticket
            self.tickets[ticket] = {'ticket': ticket, 'source': identity(source), 'owner': owner,
                                    'requester': principal, 'requester_authority': copy.deepcopy(requester_authority),
                                    'entries': copy.deepcopy(entries),
                                    'view': view, 'bindings': bindings, 'open_pane':open_pane, 'unplaced_source':open_pane,
                                    'canonical_restore':open_pane,
                                    'canonical_source':({'key':PREFIX+view,
                                        'expect':entries[PREFIX+view]['version'],
                                        'digest':digest(entries[PREFIX+view]['value'])} if open_pane else None),
                                    'record': effective, 'params': params, 'state': 'prepared',
                                    'path': LEGACY_PATH if legacy else EXTERNAL_PATH if external else 'native guarded', 'core_epoch': self.ext.epoch,
                                    'reservation': args.get('reservation') or ticket,
                                    **({'paused_restore_recovery': self.paused_recovery_proof(view, entries, self.ext.epoch)}
                                       if recover_paused else {})}
        from accounts_manual import prepare as account_prepare
        source_effective = effective
        try:
            if args.get('target_account') is not None:
                plan, source = self.current(ticket)
                source = self.refresh_unknown_queue(ticket, plan, source)
            effective, manual, choices, revision = account_prepare(self.ext, source, source_effective,
                args.get('target_account'), args.get('_account_revision'))
            if manual:
                params = self.parameters(effective, model)
                with self.lock:
                    saved = self.tickets.get(ticket)
                    if saved is None or saved['state'] != 'prepared':
                        raise VqroError('Account preview was cancelled; nothing dispatched.', 'conflict')
                    saved.update(record=effective, params=params, **manual)
        except Exception:
            self.cancel({'ticket': ticket})
            raise
        return {'ticket': ticket, 'resource': source['id'], 'view': view, 'open_pane':open_pane,
                **({'paused_restore_recovery': True, 'session': copy.deepcopy(session)} if recover_paused else {}),
                'state': 'ready' if idle(source) and not legacy else 'waiting',
                'path': LEGACY_PATH if legacy else EXTERNAL_PATH if external else 'native guarded', 'notice': NOTICE,
                'current_model': copy.deepcopy(model), 'current_account': (source_effective.get('account') or {}).get('account'),
                'account_choices': choices if principal == owner['value'] else [], 'account_revision': revision,
                **({'restart_account': manual['manual_account']} if manual else {}),
                'values_changed': list(dict.fromkeys([key for key in ('model', 'account') if record.get(key) != source_effective.get(key)]
                                                     + (['account'] if manual else []))),
                **({'legacy_notice':LEGACY_NOTICE,'human_available':principal == owner['value'] and idle(source)} if legacy else {}),
                **({'risk': EXTERNAL_RISK} if external else {}),
                **({'launcher_notice': CUSTOM_GUARD_NOTE} if external and custom else {})}

    def parameters(self, record, model):
        params = resume_parameters(self.ext, record, observed_model=model)
        separator = len(params['argv']) - 1 - params['argv'][::-1].index('--')
        from agent_launch import pi_launch_argv
        selector = model['id'] if record.get('account') else model['native']['provider'] + '/' + model['id']
        params['argv'] = [*params['argv'][:separator], '--', *pi_launch_argv(params['argv'][separator + 1:],
                         {'model': selector, 'thinking': model['effort']})]
        return params

    def current(self, ticket):
        with self.lock:
            plan = self.tickets.get(ticket)
            if plan is None or plan['state'] != 'prepared':
                raise VqroError('Restart ticket is absent, cancelled or already attempted; never replay.', 'conflict')
            plan = copy.deepcopy(plan)
        self.requester(plan, waiting=True)
        return plan, self.revalidate(plan)

    def validate_context(self, plan):
        owner, _ = self.requester(plan, waiting=True, owner_override=plan.get('owner_recovery') is True)
        if plan['core_epoch'] != self.ext.epoch:
            raise VqroError('Restart belongs to another core epoch; nothing dispatched.', 'conflict')
        if owner != plan['owner']:
            raise VqroError('Workspace owner changed; restart cancelled.', 'conflict')
        if plan.get('paused_restore_recovery'):
            expected = self.paused_recovery_proof(plan['view'], plan['entries'], plan['core_epoch'])
            if (plan['paused_restore_recovery'] != expected or plan.get('requester') != owner['value']):
                raise VqroError('Exact human paused-recovery intent changed; nothing dispatched.', 'conflict')
            self.recovery_writers(plan['record'])
        if plan.get('requester_authority'):
            query = ({'intent': plan['continuity_intent']} if plan.get('continuity_intent')
                     else {'source': plan['source']['id']})
            authority = self.ext.invoke('coordination.notice.restart.check', query)
            if authority != plan['requester_authority']:
                raise VqroError('Launch authority changed before admission; prepare again.', 'conflict')
        from pi_restart_bindings import validate
        validate(self.ext, plan)
        for key, expected in plan['entries'].items():
            if plan.get('unplaced_source') and key == 'view/' + plan['view']:
                continue  # a hidden declaration is not a pane-write target
            if self.ext.vqro.call('workspace.get', {'key': key}) != expected:
                raise VqroError('Restart configuration or pane changed; nothing stopped.', 'conflict')
        if 'params' in plan:
            # Preview-frozen argv must not outlive a fresh global testing cut.
            # This guard repeats at the actual before_spawn boundary. Ignore
            # only the freshly allocated terminal name, never argv or env.
            current = self.parameters(plan['record'], plan['record']['model'])
            if any(current[key] != plan['params'][key] for key in ('argv', 'env')):
                raise VqroError('Settings changed; confirm the restart again', 'stale')
    def revalidate(self, plan):
        self.validate_context(plan)
        source = self.resource(plan['source']['id'])
        if identity(source) != plan['source']:
            raise VqroError('Native session/account/model or endpoint changed; nothing stopped.', 'conflict')
        return source

    def arm(self,args, *, human=False, publication=None, after_event_seq=None,
            observation_generation=None, observation_instance=None, clicked_at_ns=None):
        if set(args)!={'ticket'}: raise VqroError('Arming accepts only its prepared ticket.','invalid')
        plan,source=self.current(args.get('ticket'))
        if human:
            self.owner()  # personal idle confirmation is NEVER launcher authority
        else:
            self.requester(plan)
        if plan['path']!=LEGACY_PATH and not human: return {'state':'not needed'}
        if not plan.get('continuity_intent'):
            self.continuity.authorize({'ticket': args['ticket']})
            plan,source=self.current(args['ticket'])
        seq=(facts(source).get('settled') or {}).get('seq',0)
        answer=self.ext.invoke('agents.restart.admission',{'action':'arm','resource':source['id'],
            'reservation':plan['reservation'],'identity':plan['source'],'after_seq':seq if type(seq) is int else 0,
            **({'publication': publication} if publication is not None else {}),
            **({'after_event_seq': after_event_seq} if after_event_seq is not None else {}),
            **({'observation_generation': observation_generation, 'observation_instance': observation_instance}
               if observation_generation is not None else {}),
            **({'clicked_at_ns': clicked_at_ns} if clicked_at_ns is not None else {})})
        with self.lock:
            cancelled=self.tickets.get(args['ticket'],{}).get('state')!='prepared'
            safe_release=self.sources.get(source['id'])!=args['ticket']
            if not cancelled:self.tickets[args['ticket']]['legacy_armed']=True
        if cancelled:
            # Cancellation (or positive completed exit) already released Pi's exact
            # source. Never release while an attempted/uncertain source still owns it.
            if safe_release:
                self.ext.invoke('agents.restart.admission',{'action':'release','resource':source['id'],'reservation':plan['reservation']})
            raise VqroError('Restart was cancelled while arming; no new stop dispatched.','conflict')
        return answer

    def confirm_idle(self,args):
        # Freeze before owner/context RPCs too: a direct protected invocation
        # must not forget an ABA publication that arrived before arm processed.
        clicked_at_ns = time.monotonic_ns()
        clicked_seq = getattr(self.ext, 'seq', 0)
        clicked_seq = clicked_seq if type(clicked_seq) is int else 0
        if 'ticket' not in args or set(args) - {'ticket', 'publication', 'observation_generation', 'observation_instance'}:
            raise VqroError('Human confirmation accepts only this prepared ticket and its observed publication cut.','invalid')
        if 'publication' in args and (type(args['publication']) is not int or args['publication'] < 0):
            raise VqroError('Invalid human publication cut.','invalid')
        if 'observation_generation' in args and (type(args['observation_generation']) is not int
                                                  or args['observation_generation'] < 0):
            raise VqroError('Invalid human observation generation.', 'invalid')
        if 'observation_instance' in args and (not isinstance(args['observation_instance'], str)
                                              or not 1 <= len(args['observation_instance']) <= 160):
            raise VqroError('Invalid human observation instance.', 'invalid')
        # The normal clicking frontend IS the observer: its generation travels
        # on the existing owner RPC. A direct Pi invocation cannot read that
        # foreign generation at entry, so only that path uses the same-host
        # monotonic cut; no backend/runtime clock is consulted.
        observation_generation = (args.get('observation_generation')
                                  if (self.ext.caller() or {}).get('actor') == 'extension:agents'
                                  and args.get('observation_instance') else None)
        owner=self.owner()  # never the waiting worker's standing identity
        plan,source=self.current(args.get('ticket'))
        if not human_available(source) or (plan['path'] != LEGACY_PATH and idle(source)):
            raise VqroError('This agent is working or no longer needs human idle confirmation; nothing stopped.','conflict')
        armed = self.arm({'ticket':args['ticket']}, human=True, publication=args.get('publication'),
                         after_event_seq=clicked_seq, observation_generation=observation_generation,
                         observation_instance=args.get('observation_instance'), clicked_at_ns=clicked_at_ns if observation_generation is None else None)
        publication = args.get('publication', armed.get('publication', 0))
        authority={'kind':'human_confirmation','principal':owner['value'],'at_ms':int(time.time()*1000),
                   'resource':source['id'],'core_epoch':self.ext.epoch,'identity':plan['source']}
        closed=self.ext.invoke('agents.restart.admission',{'resource':source['id'],'reservation':plan['reservation'],
            'human_confirmed':True,'activity':activity(source),'publication':publication,
            'observation_generation':armed.get('observation_generation'),
            'observation_instance':armed.get('observation_instance')})
        if closed.get('closed') is not True or closed.get('reservation')!=plan['reservation']:
            raise VqroError('Owned send admission is unconfirmed; nothing stopped.','indeterminate')
        self.current(args['ticket'])  # drain cannot silently change the confirmed target
        with self.lock:
            self.tickets[args['ticket']]['authorization']=authority
        return {'state':'confirmed','authorization':authority}

    def legacy_authorization(self,plan):
        human=plan.get('authorization',{}).get('kind')=='human_confirmation'
        if not plan.get('legacy_armed') and not human:return None
        watch=self.ext.invoke('agents.restart.admission',{'action':'inspect','resource':plan['source']['id'],'reservation':plan['reservation']})
        plan['legacy_status']=watch
        if watch['state'] in ('disarmed','cancelled'): raise VqroError(watch['reason'],'conflict')
        if human:
            if watch['state']!='consumed' or watch.get('kind')!='human_confirmation':
                raise VqroError('Human confirmation no longer owns a live pre-stop cut; nothing stopped.','conflict')
            return plan['authorization']
        if watch['state']!='observed': return None
        return {'kind':'bridge_publication','settlement':watch['settlement'],'resource':plan['source']['id'],
                'core_epoch':self.ext.epoch,'identity':plan['source']}

    def refresh_unknown_queue(self, ticket, plan, source):
        from pi_queue_observation import needs_read, read_idle_queue
        if not needs_read(source):
            return source
        with self.lock:
            live = self.tickets.get(ticket)
            if live is None or live.get('queue_read_attempted'):
                return source
            live['queue_read_attempted'] = True  # one read per ticket, never a retry hot loop
        proven = read_idle_queue(self.ext, source)
        # Never write queue:[] ourselves. The runtime must positively publish it;
        # delayed publication is handled by the existing observation/event path.
        if proven:
            _, source = self.current(ticket)
        return source

    def inspect(self, args):
        ticket = args.get('ticket')
        plan, source = self.current(ticket)
        source = self.refresh_unknown_queue(ticket, plan, source)
        human = plan.get('authorization', {}).get('kind') == 'human_confirmation'
        owner_scope = plan.get('requester', plan['owner']['value']) == plan['owner']['value']
        if plan['path']==LEGACY_PATH or human:
            authority=self.legacy_authorization(plan)
            return {'resource':source['id'],'state':'ready' if authority and (human or idle(source)) else 'waiting',
                    'human_available':owner_scope and human_available(source),'legacy_notice':LEGACY_NOTICE if plan['path']==LEGACY_PATH else None,
                    'waiting_reason':(plan.get('legacy_status') or {}).get('reason')}
        return {'resource': source['id'], 'state': 'ready' if idle(source) else 'waiting',
                'human_available':owner_scope and human_available(source) and not idle(source)}

    def cancel(self, args):
        ticket = args.get('ticket')
        with self.lock:
            saved = copy.deepcopy(self.tickets.get(ticket))
        if saved is None:
            self.owner(waiting=True)
        else:
            self.requester(saved, waiting=True, owner_override=True)
        with self.lock:
            saved = self.tickets.get(ticket)
            if saved is None or saved['state'] != 'prepared':
                return {'state': 'already attempted', 'reason': 'Cancellation cannot recall a dispatched native stop.'}
            saved['state'] = 'cancelling'
            plan = copy.deepcopy(saved)
        # No policy lock spans an RPC; an event reader may need that same lock.
        # The single-flight receipt can still own an acknowledged intent when
        # only its local execution alias was lost. Unknown replies do no RPC.
        cancelled = self.continuity.cancel(plan)
        if cancelled.get('state') == 'cancelled' and plan.get('physical_claim'):
            self.physical.cancel(plan['physical_claim'])
        with self.lock:
            self.tickets.pop(ticket, None)
            if self.sources.get(plan['source']['id']) == ticket:
                self.sources.pop(plan['source']['id'])
        return {'state': 'cancelled', 'stopped': False}

    @staticmethod
    def attempt_key(source):
        from pi_restart_physical import PhysicalRestarts
        return PhysicalRestarts.key(source)

    def binding_fence(self, plan, result, agent, host):
        """Claim one presentation dispatch in the same protected native attempt."""
        from pi_restart_bindings import guards
        if result.get('binding_attempted'):
            raise VqroError('Reconnection is unconfirmed. Check the current pane; binding is not repeated.', 'indeterminate')
        key = self.attempt_key(plan['source'])
        saved = self.ext.vqro.call('operational.get', {'domain':'pi-restart', 'key':key})
        entry = saved.get('entry') or {}
        journal = entry.get('value') or {}
        if (saved.get('epoch') != self.ext.epoch or journal.get('state') != 'attempted'
                or journal.get('ticket') != plan['ticket'] or journal.get('view') != plan['view']
                or journal.get('continuity_intent') != plan['continuity_intent']
                or journal.get('continuity_reservation') != plan['continuity_reservation']
                or journal.get('binding_version') != plan['entries']['view/'+plan['view']]['version']
                or journal.get('restore_version') != plan['entries'][PREFIX+plan['view']]['version']
                or journal.get('bindings') != (guards(plan['bindings']) if 'bindings' in plan else None)
                or journal.get('unplaced_source', False) != plan.get('unplaced_source', False)
                or journal.get('canonical_restore', False) != plan.get('canonical_restore', False)
                or journal.get('canonical_source') != plan.get('canonical_source')
                or journal.get('paused_restore_recovery') != plan.get('paused_restore_recovery')
                or (journal.get('purpose') == 'paused_restore_recovery') != bool(plan.get('paused_restore_recovery'))):
            raise VqroError('Protected presentation attempt does not match; no binding dispatched.', 'conflict')
        # Fence before the claim RPC too: a lost receipt never licenses this
        # caller to continue. The protected CAS serializes host/reservation
        # recovery and survives launcher loss; only its acknowledged winner writes.
        result['binding_attempted'] = True
        if journal.get('binding_attempted'):
            raise VqroError('Reconnection is unconfirmed. Check the current pane; binding is not repeated.', 'indeterminate')
        value = dict(journal, binding_attempted=True, binding_agent=agent, binding_host=host,
                     binding_proofs=copy.deepcopy(plan['binding_proofs']),
                     binding_preconditions=copy.deepcopy(plan.get('binding_preconditions', [])))
        receipt = self.ext.vqro.call('operational.apply', {'domain':'pi-restart', 'ops':[
            {'op':'set', 'key':key, 'expect':entry['version'], 'value':value}],
            'note':'pi: claim exact restart presentation dispatch'})
        if not any(row.get('key') == key and type(row.get('version')) is int for row in receipt.get('changes', [])):
            raise VqroError('Presentation dispatch claim is unconfirmed; no binding dispatched.', 'indeterminate')

    def claim(self, plan):
        from pi_restart_bindings import guards
        # The live requester claims BEFORE cross-extension notice authorization.
        # Unknown replies remain occupied, even if the launcher disappears.
        source = plan['source']
        binding = plan['record'].get('account')
        effective_account = None if binding is None else {
            'account': binding['account'], 'revision': binding['revision'],
            'ref': {name: copy.deepcopy(binding['ref'][name])
                    for name in ('native_provider', 'login_ref', 'secret_ref', 'host') if name in binding['ref']}}
        value = {'state': 'claimed', 'purpose': ('paused_restore_recovery' if plan.get('paused_restore_recovery')
                                                else 'manual_account' if plan.get('manual_account') else 'ordinary'),
                 'owner': copy.deepcopy(plan['owner']), 'source': source, 'view': plan['view'], 'reservation': plan['reservation'],
                 **({'requester':plan['requester'], 'requester_authority':copy.deepcopy(plan['requester_authority'])}
                    if plan.get('requester_authority') else {}),
                 **({'stop_actor':'extension:agents'} if plan['path']==LEGACY_PATH or plan.get('authorization',{}).get('kind')=='human_confirmation' else {}),
                 **({'authorization':copy.deepcopy(plan['authorization'])} if plan.get('authorization') else {}),
                 'ticket': plan['ticket'], 'path': plan['path'], 'continuity_intent': plan.get('continuity_intent'),
                 'open_pane': plan.get('open_pane', False), 'unplaced_source':plan.get('unplaced_source', False),
                 'canonical_restore':plan.get('canonical_restore', False),
                 'canonical_source':copy.deepcopy(plan.get('canonical_source')),
                 **({'paused_restore_recovery': copy.deepcopy(plan['paused_restore_recovery'])}
                    if plan.get('paused_restore_recovery') else {}),
                 'account_label': (plan['record'].get('account') or {}).get('account', 'shared native login'),
                 'effective_account': effective_account,
                 'effective_account_observation': copy.deepcopy(plan.get('expected_account_observation')) if plan.get('manual_account')
                     else account_observation({'data': {'agent': {'account': source.get('account')}}}),
                 **({name: copy.deepcopy(plan[name]) for name in ('manual_account','expected_model','expected_account_observation')}
                    if plan.get('manual_account') else {}),
                 **({'bindings': guards(plan['bindings'])} if 'bindings' in plan else {}),
                 'binding_version': plan['entries']['view/' + plan['view']]['version'],
                 'restore_version': plan['entries'][PREFIX + plan['view']]['version']}
        return self.physical.claim(value)

    def fence(self, plan):
        acknowledged = plan.get('physical_claim')
        if not acknowledged:
            raise VqroError('Physical source claim was not acknowledged; nothing dispatched.', 'indeterminate')
        return self.physical.dispatch(acknowledged, continuity_intent=plan.get('continuity_intent'),
                                      **({'authorization':copy.deepcopy(plan['authorization'])} if plan.get('authorization') else {}))

    def reserve_continuity(self, plan, fence):
        answer = self.continuity.reserve(plan)
        value = dict(fence['value'], continuity_reservation=plan['continuity_reservation'])
        receipt = self.ext.vqro.call('operational.apply', {'domain': 'pi-restart', 'ops': [
            {'op': 'set', 'key': fence['key'], 'expect': fence['version'], 'value': value}],
            'note': 'pi: bind exact protected notice reservation before native stop'})
        version = next((row.get('version') for row in receipt.get('changes', []) if row.get('key') == fence['key']), None)
        if type(version) is not int:
            raise VqroError('Protected notice/journal binding is unconfirmed; nothing stopped.', 'indeterminate')
        fence.update(value=value, version=version)
        return answer

    def no_effect(self, result, fence, reason, *, reply='rejected'):
        result.update(state='skipped', stop_requested=False, stop_reply=reply, no_effect=True,
                      reason='Not restarted: ' + reason)
        try:
            self.ext.vqro.call('operational.apply', {'domain': 'pi-restart', 'ops': [
                {'op': 'set', 'key': fence['key'], 'expect': fence['version'],
                 'value': dict(fence['value'], state='rejected', reason=reason)}],
                 'note': 'pi: positively rejected stop; no native effect'})
        except Exception as error:
            result['fence_cleanup'] = 'Unconfirmed; another restart remains refused: ' + str(error)
        return result

    @staticmethod
    def presentation_outcome(result):
        """Native restart success is distinct from an unconfirmed pane write."""
        if result.get('bound') and result.pop('reconnection_unconfirmed', False):
            result.pop('running_agent', None)
            result.pop('final_message', None)
            result.pop('reason', None)
            result.pop('error', None)
            result['state'] = 'restarted'
        elif result.get('resumed') and not result.get('bound'):
            details = result.setdefault('reconnection_details', {})
            if result.get('reason'):
                details.setdefault('initial_reason', result['reason'])
                details['latest_reason'] = result.pop('reason')
            if result.get('error'):
                details['error'] = result.pop('error')
            details['binding_attempted'] = result.get('binding_attempted') is True
            result.update(state='restarted', reconnection_unconfirmed=True,
                          running_agent=result['agent'],
                          final_message=result.get('binding_notice') or
                          'The restarted agent is running. Reconnecting this pane was not confirmed.')
            result.pop('finish_host', None)
            result.pop('finish_reservation', None)
        return result

    def acknowledge_recovery_binding(self, plan, result, receipt):
        """Retain an ACTUAL workspace ACK, not matching readback, in the existing physical claim."""
        versions = {row.get('key'): row.get('version') for row in (receipt or {}).get('changes', [])}
        if any(type(versions.get(op['key'])) is not int or versions[op['key']] <= 0 for op in plan['binding_ops']):
            raise VqroError('Paused recovery presentation ACK is incomplete; nothing repeated.', 'indeterminate')
        key, entry = self.physical.read(plan['source'])
        value = (entry or {}).get('value') or {}
        if (value.get('state') != 'attempted' or value.get('ticket') != plan['ticket']
                or value.get('core_epoch') != self.ext.epoch
                or plan['paused_restore_recovery'].get('core_epoch') != self.ext.epoch
                or value.get('paused_restore_recovery') != plan['paused_restore_recovery']
                or value.get('binding_agent') != result['agent'] or not value.get('binding_attempted')):
            raise VqroError('Paused recovery binding claim changed; nothing repeated.', 'conflict')
        self.physical.write(key, entry['version'], dict(value, binding_acknowledged=True,
                            binding_ack_versions=versions), 'pi: retain acknowledged paused-recovery presentation')
        result['binding_acknowledged'] = True

    def binding_readback(self, plan, agent, host, session):
        if 'bindings' in plan:
            if not plan['bindings'] and not plan.get('canonical_restore'):
                return True  # older empty scopes had no canonical-record effect to confirm
            from pi_restart_bindings import readback
            return readback(self.ext, plan)
        current = self.ext.vqro.call('workspace.get', {'key':'view/'+plan['view']})
        restored = self.ext.vqro.call('workspace.get', {'key':PREFIX+plan['view']})
        panel = (current or {}).get('value') or {}
        record = (restored or {}).get('value') or {}
        return (panel.get('owner') == 'agents' and panel.get('resource') == agent
                and record.get('resource') == agent and record.get('host') == host
                and record.get('session') == session)

    def binding_status(self, plan, result, *, fresh=True):
        """Whole-set observation is separate from the recorded dispatch readback."""
        from pi_restart_bindings import remaining
        result['bound'] = False  # a failed rescan never inherits a positive label
        result['remaining_views'] = remaining(self.ext, plan['source'], fresh=fresh)
        if result['remaining_views']:
            count = len(result['remaining_views'])
            result['binding_notice'] = (str(count) + (' other pane still shows' if count == 1 else ' other panes still show')
                                        + ' the old agent. Check Details.')
        else:
            result['bound'] = result.get('bindings_committed') is True
            result.pop('binding_notice', None)

    def completion_recovery(self, plan, result):
        # Host and protected-reservation recovery must not forget the owner-only
        # purpose before typed-notice attestation or presentation is approached.
        _, entry = self.physical.read(plan['source'])
        journal = (entry or {}).get('value') or {}
        proof = journal.get('paused_restore_recovery')
        recovery = journal.get('purpose') == 'paused_restore_recovery'
        if recovery or proof is not None or plan.get('paused_restore_recovery') or result.get('paused_restore_recovery'):
            owner = self.ext.vqro.call('workspace.get', {'key': 'doc/principals/owner'})
            if (not self.valid_paused_recovery(journal, self.ext.epoch) or proof != plan.get('paused_restore_recovery')
                    or journal.get('ticket') != plan['ticket'] or journal.get('owner') != plan['owner']
                    or journal.get('owner') != owner or journal.get('core_epoch') != self.ext.epoch
                    or proof.get('core_epoch') != self.ext.epoch or proof.get('view') != plan['view']
                    or journal.get('requester_authority') or journal.get('requester', (owner or {}).get('value')) != (owner or {}).get('value')):
                raise VqroError('Protected human paused-recovery purpose changed; nothing reconnected or transferred.', 'conflict')
            result['paused_restore_recovery'] = True
            if result.get('binding_acknowledged') and journal.get('binding_acknowledged') is not True:
                raise VqroError('Protected paused-recovery ACK is unavailable; nothing reconnected.', 'conflict')

    def complete(self, plan, source, answer, result):
        partial_setup = answer.get('state') == 'partial' and answer.get('setup_confirmed') is False
        if answer.get('outcome') != 'observed' or not answer.get('agent') or (answer.get('ready') is False and not partial_setup):
            raise VqroError('Replacement startup is unconfirmed; inspect the host, never replay.', 'indeterminate')
        native = facts(source)
        session = native['session']
        model = plan['expected_model'] if plan.get('manual_account') else session['model']
        expected_account = plan['expected_account_observation'] if plan.get('manual_account') else account_observation(source)
        resumed = self.resource(answer['agent'])
        actual = facts(resumed)
        actual_session = actual.get('session') or {}
        actual_model = actual_session.get('model') or {}
        observed_account = account_observation(resumed)
        same_account = (observed_account == expected_account)
        if plan.get('manual_account'):
            # Account metadata's optional native_provider/rev fields vary by
            # runtime. Require positive selected id/base plus the EXACT model
            # alias below and current opaque references; reject contradictions.
            same_account = (all(observed_account['account'].get(key) == expected_account['account'].get(key)
                                for key in ('id','provider'))
                            and not binding_conflicts(plan['record']['account'], observed_account))
        provider = self.ext.providers.get(resumed.get('provider')) or {}
        if not idle(resumed):
            raise VqroError('The replacement is not idle yet. Finish restart after its current turn.', 'busy')
        same_model = all(actual_model.get(key) == model.get(key) for key in ('id', 'effort')) and all(
            (actual_model.get('native') or {}).get(key) == (model.get('native') or {}).get(key) for key in ('provider', 'api'))
        if (actual_session.get('id') != session['id'] or not same_model
                or (actual_session.get('native') or {}).get('file') != (session.get('native') or {}).get('file')
                or actual.get('epoch') in (None, '', native['epoch'])
                or actual.get('tool_principal') != native['tool_principal']
                or not same_account
                or actual_session.get('cwd') != session.get('cwd')
                or resumed.get('host') != answer['host'] or provider.get('role') != 'runtime'
                or provider.get('host') != answer['host']):
            raise VqroError('Replacement session/account/model/thinking readback did not match; no input sent.', 'indeterminate')
        result.update(resumed=True, agent=resumed['id'], host=answer['host'], session=actual_session['id'],
                      model={'id': actual_model['id'], 'provider': (actual_model.get('native') or {}).get('provider'),
                             'thinking': actual_model['effort']},
                      account=(plan['record'].get('account') or {}).get('account', 'shared native login'))
        self.completion_recovery(plan, result)
        if plan.get('unplaced_source'):
            # The successor is verified even if its configuration CAS later
            # refuses. Offer the ordinary canonical pane, never a hidden view.
            result.update(unplaced_source=True, running_agent=resumed['id'], pane_placement='offered')
        # Finish has the same current catalog/reference check as ordinary stop,
        # without replaying launch/testing setup or granting another spawn.
        resume_account(self.ext, plan['record'])
        if partial_setup:
            result.update(setup_confirmed=False, setup_notice=answer.get('notice'))
        result.setdefault('notice', NOTICE)
        from pi_testing import restore_notice, testing_enabled
        testing_notice = restore_notice(self.ext, plan['record'], plan.get('params'))
        try:
            pane_testing_on = testing_enabled(self.ext)
        except VqroError:
            pane_testing_on = None  # presentation uncertainty never changes an observed restart outcome
        if testing_notice and testing_notice not in result['notice']:
            result['notice'] += ' ' + testing_notice + '.'
        notice_error = None
        try:
            if plan.get('paused_restore_recovery'):
                # Attestation also migrates typed notice inbox rows. This fresh
                # owner recovery grants neither old routing nor old deliveries.
                result['notices'] = {'state': 'held', 'reservation': plan['continuity_reservation'], 'transferred': 0}
                result['notice'] += ' Old launch-notice routing and inbox rows remain held; nothing transferred.'
            else:
                result['notices'] = self.continuity.attest(plan, resumed)
        except Exception as error:
            notice_error = error
            result['notices'] = {'state': 'unconfirmed', 'reservation': plan.get('continuity_reservation'),
                                 'reason': str(error)}
        view = plan['view']
        binding = plan['entries']['view/' + view]
        record = dict(plan['record'], resource=resumed['id'], host=answer['host'], session=actual_session,
                      model=actual_model, account_observation=observed_account, notice_parent=None, resume_current_model=True)
        canonical_record = None
        if plan.get('canonical_restore'):
            from agent_restore import launch_record
            from pi_restart_bindings import canonical_source_fence
            result['configuration_carried'] = False
            canonical_source_fence(self.ext, plan)
            self.ext.fresh()
            canonical_record = launch_record(self.ext, resumed, 'Pi', plan['record'])
            canonical_record.update(provider=record['provider'], notice_parent=None, resume_current_model=True)
            canonical_record.pop('notice_parent_error', None)
        # The finished restart's generic disclosure belongs to report Details,
        # not a permanent warning under replies. Keep a distinct testing issue
        # reachable without carrying the old generic banner into this pane.
        testing_items = ([{'id': 'agents-restart-testing', 'text': 'Testing setup needs review — next: open Details.',
                           'style': 'dim', 'expanded': False,
                           'children': [{'type': 'text', 'style': 'dim', 'wrap': True,
                                         'text': testing_notice + ' — next: ask the workspace owner to choose testing before the next restart.'}]}]
                         if testing_notice and pane_testing_on is not False else [])
        presentation = dict(binding['value'], resource=resumed['id'], agent_binding=True, publication_paused=False,
                            agent_notice=successor_notices(binding['value'].get('agent_notice'), testing_items))
        if result.get('binding_attempted') and not result.get('bound'):
            if plan.get('paused_restore_recovery') and result.get('binding_acknowledged') is not True:
                raise VqroError('Paused recovery presentation ACK is unconfirmed; binding is not repeated.', 'indeterminate')
            # Readback is not redispatch: a committed write whose reply was
            # lost may already have reconnected the exact saved pane.
            result['bound'] = self.binding_readback(plan, resumed['id'], answer['host'], actual_session)
        if not result.get('bound'):
            from pi_restart_bindings import operations, proofs
            if not result.get('binding_attempted'):
                ops, preconditions = operations(self.ext, plan, record, presentation, canonical_record=canonical_record,
                                                new_notices=testing_items)
                plan.update(binding_ops=ops, binding_proofs=proofs(ops), binding_preconditions=preconditions)
            if result.get('binding_attempted') or plan['binding_ops']:
                self.binding_fence(plan, result, resumed['id'], answer['host'])
                try:
                    receipt = self.ext.apply(plan['binding_ops'], 'pi: exact-session restart in all agent panes',
                                             preconditions=plan.get('binding_preconditions', []))
                    if plan.get('paused_restore_recovery'):
                        self.acknowledge_recovery_binding(plan, result, receipt)
                except Exception as error:
                    if plan.get('paused_restore_recovery') or not self.binding_readback(plan, resumed['id'], answer['host'], actual_session):
                        raise
                    result['reconnection_details'] = {'write_reply':str(error), 'binding_readback':'confirmed'}
        result.update(state='restarted', bindings_committed=True, bound=False)
        if plan.get('canonical_restore'):
            result['configuration_carried'] = True
        self.binding_status(plan, result)
        result.pop('finish_host', None)
        result.pop('finish_reservation', None)
        if notice_error:
            result['state'] = 'failed'
            raise VqroError('Pi resumed, but protected notice continuity is unconfirmed: ' + str(notice_error), 'indeterminate')

    @staticmethod
    def startup_observation(answer):
        return {key: copy.deepcopy(answer[key]) for key in
                ('state', 'notice', 'host', 'agent', 'host_state', 'launch_error', 'setup_confirmed') if key in answer}

    def startup_final(self, source, answer, result):
        """A terminal observation cannot authorize another finish or spawn."""
        state = answer.get('state')
        message, next_step = {
            'ended': ('The replacement stopped.', 'Use Restore to reopen the saved conversation.'),
            'retired': ('The replacement stopped.', 'Use Restore to reopen the saved conversation.'),
            'replaced': ('The replacement host changed.', 'Inspect the existing host and saved conversation before starting anything.'),
            'lost': ('The launch recovery record is unavailable.', 'Use the existing agent if it is running; otherwise restore the saved conversation.'),
            'ambiguous': ('More than one agent registered.', 'Choose the existing agent to keep; do not restart again.'),
        }.get(state, ('Startup cannot be finished here.', 'Inspect the existing host and saved conversation.'))
        observed = self.ext.resources.get(answer.get('agent'), {})
        if (observed.get('available') is True and observed.get('state') == 'live'
                and facts(observed).get('lifecycle') == 'live'
                and (facts(observed).get('session') or {}).get('id') == (facts(source).get('session') or {}).get('id')):
            result['running_agent'] = observed['id']
            next_step = 'Agent ' + observed['id'] + ' is reported running. Use its existing pane; do not start another.'
        result.update(state='failed', startup_terminal=True, final_message=message, next_step=next_step,
                      reason=message + ' ' + next_step)
        result.pop('finish_host', None)
        return result

    def finish(self, args):
        if 'reservation' in args:
            return self.continuity.recover(args)
        host = args.get('host')
        with self.lock:
            saved = self.pending.get(host)
            if saved is None: raise VqroError('No delayed restart in this launcher lifetime; inspect the host, never respawn.', 'not_found')
            plan, source, result = copy.deepcopy(saved)
        owner, principal = self.requester(plan, owner_override=True)
        plan['owner_recovery'] = principal == owner['value'] and plan.get('requester', principal) != principal
        if owner != plan['owner']: raise VqroError('Workspace owner changed; inspect the restart explicitly.', 'conflict')
        answer = self.ext._agent_launches.finish({'host': host})
        result['finish_observation'] = self.startup_observation(answer)
        if answer.get('state') in TERMINAL_STARTUP:
            with self.lock:
                self.pending.pop(host, None)
            return self.startup_final(source, answer, result)
        partial_setup = answer.get('state') == 'partial' and answer.get('setup_confirmed') is False and answer.get('agent')
        if answer.get('ready') is False and not partial_setup:
            return dict(result, state='pending', reason=answer.get('notice', 'Restart is not finished yet.'))
        with self.lock:
            if self.pending.pop(host, None) is None: raise VqroError('Restart finish was already claimed; inspect current binding.', 'conflict')
        try:
            self.complete(plan, source, answer, result)
        except Exception as error:
            result.update(state='failed', reason=str(error), error=getattr(error, 'kind', 'unknown'))
            if not result.get('binding_attempted'):
                # Pure observation failed: no presentation or native effect to
                # replay. Keep this same observed-host recovery for a later click.
                with self.lock:
                    self.pending.setdefault(host, saved)
                result['state'] = 'pending'
            else:
                result.pop('finish_host', None)
                result.pop('finish_reservation', None)
        return self.presentation_outcome(result)

    def restart(self, args):
        ticket = args.get('ticket')
        plan, source = self.current(ticket)
        source = self.refresh_unknown_queue(ticket, plan, source)
        if plan['path'] == EXTERNAL_PATH and args.get('older_confirmed') is not True:
            raise VqroError('The missing-safe-restart-check risk requires a separate explicit confirmation for this run.', 'forbidden')
        human = plan.get('authorization', {}).get('kind') == 'human_confirmation'
        if plan['path']==LEGACY_PATH or human:
            authority=self.legacy_authorization(plan)
            if not authority:
                raise VqroError('Waiting until the agent\'s bridge reports its turn finished with nothing queued, or this agent\'s human confirmation; nothing stopped.','busy')
            plan['authorization']=copy.deepcopy(authority)
        if not idle(source) and not human:
            raise VqroError('Pi is busy, queued or native idle is unknown; waiting without stopping.', 'busy')
        # Revalidate account/runtime/backend before the irreversible one-shot fence.
        resume_parameters(self.ext, plan['record'], observed_model=plan['record']['model'])
        if not plan.get('continuity_intent'):
            self.continuity.authorize({'ticket': ticket})  # live scoped requester only
            authorization = copy.deepcopy(plan.get('authorization'))
            plan, source = self.current(ticket)
            if authorization:
                plan['authorization'] = authorization
        with self.lock:
            if self.tickets.get(ticket, {}).get('state') != 'prepared':
                raise VqroError('Restart already attempted; never replay.', 'conflict')
            self.tickets[ticket]['state'] = 'attempted'
        result = {'state': 'failed', 'resource': source['id'], 'view': plan['view'], 'stopped': False,
                  'resumed': False, 'bound': False, 'notice': NOTICE, 'path': plan['path'],
                  **({'authorization':copy.deepcopy(plan['authorization'])} if plan.get('authorization') else {}),
                  **({'paused_restore_recovery': True} if plan.get('paused_restore_recovery') else {})}
        fence = None
        try:
            fence = self.fence(plan)
            if plan['path'] in (EXTERNAL_PATH,LEGACY_PATH) or human:
                legacy_args=({'event':True} if plan.get('authorization',{}).get('kind')=='bridge_publication'
                             else {'human_confirmed':True}) if plan['path']==LEGACY_PATH or human else {}
                admission = self.ext.invoke('agents.restart.admission', {'resource': source['id'], 'reservation': plan['reservation'],**legacy_args})
                if legacy_args.get('event') and admission.get('settlement')!=plan['authorization']['settlement']:
                    raise VqroError('Exact settlement watch changed while input drained; nothing stopped.','conflict')
                if admission.get('closed') is not True or admission.get('reservation') != plan['reservation']:
                    raise VqroError('This attempt did not confirm ownership of closed local admission; nothing stopped.', 'unavailable')
            result['notices'] = self.reserve_continuity(plan, fence)
            # The fence write can wait. Recheck the pinned state and idle after it.
            source = self.revalidate(plan)
            if plan['path'] != EXTERNAL_PATH and not idle(source) and not human:
                raise VqroError('Pi changed before native stop; nothing stopped.', 'busy')
            native = facts(source)
            session = native['session']
            model = session['model']
            if plan['path'] == EXTERNAL_PATH:
                try:
                    observed = self.ext.vqro.call('resource.invoke', {'resource': source['id'], 'op': 'agent.command', 'args': {
                        'v': 0, 'caps_rev': native['caps']['rev'], 'epoch': native['epoch'], 'guard': {'session': session['id']},
                        'name': 'get_state'}})
                    data = observed.get('data') or {}
                    expected_model = {'id': model['id'], 'provider': model['native']['provider'],
                                      'api': model['native'].get('api'), 'thinking': model['effort']}
                    proven = (observed.get('outcome') == 'observed' and data.get('source') == 'native.get_state'
                              and data.get('epoch') == native['epoch'] and data.get('session') == session['id']
                              and data.get('idle') is True and data.get('queue_empty') is True
                              and data.get('model') == expected_model)
                except Exception:
                    observed, data, proven = {}, {}, False
                if human:
                    # Old bridges have no positive-busy field. False idle or
                    # queue_empty alone also represents unknown, not busy proof.
                    if (observed.get('outcome') == 'observed' and data.get('source') == 'native.get_state'
                            and data.get('epoch') == native['epoch'] and data.get('session') == session['id']
                            and data.get('busy') is True):
                        return self.no_effect(result, fence, source['id'] + ' is busy; nothing stopped.', reply='not dispatched')
                else:
                    if not proven:
                        return self.no_effect(result, fence, FRESH_REFUSAL, reply='not dispatched')
                    result['idle_evidence'] = 'Native get_state round trip after local admission drained'
            request = {'session': session['id'], 'file': session['native']['file'],
                       'provider': model['native']['provider'], 'model': model['id'], 'thinking': model['effort']}
            self.continuity.stop_admitted(plan)
            # Authorization/reservation are blocking handoffs, not leases through
            # native input. Recheck owner, settings, catalogue and source AFTER
            # the final handoff, while this producer still proves no stop sent.
            source = self.revalidate(plan)
            if plan['path'] != EXTERNAL_PATH and not idle(source) and not human:
                raise VqroError('Pi changed during stop admission; nothing stopped.', 'busy')
            result['stop_requested'] = True
            wire = {'v': 0, 'caps_rev': native['caps']['rev'], 'epoch': native['epoch'], 'guard': {'session': session['id']}}
            if plan['path'] in (EXTERNAL_PATH,LEGACY_PATH) or human:
                wire['covers'] = ['foreground', 'queued']
                operation = 'agent.stop'
            else:
                wire.update(name=COMMAND, args=json.dumps(request, separators=(',', ':')))
                operation = 'agent.command'
            try:
                if plan['path']==LEGACY_PATH or human:
                    result['stop_actor']='extension:agents'
                    stopped=self.ext.invoke('agents.restart.admission',{'action':'stop','resource':source['id'],'reservation':plan['reservation']})
                else:
                    stopped = self.ext.vqro.call('resource.invoke', {'resource': source['id'], 'op': operation, 'args': wire})
            except Exception as error:
                if isinstance(error, VqroError) and (error.data or {}).get('outcome') == 'rejected':
                    return self.no_effect(result, fence, str(error))
                # Native shutdown can close the RPC before its slash-command ACK.
                # A separate exact successful exit observation may still prove end;
                # never resend the command to resolve the missing acknowledgement.
                result.update(stop_reply='unconfirmed', stop_reply_reason=str(error))
                stopped = {}
            if stopped.get('outcome') == 'rejected':
                return self.no_effect(result, fence, 'Native restart admission refused; nothing stopped by this request.')
            if stopped.get('outcome') in ('accepted', 'observed', 'dispatched'):
                result['stop_reply'] = stopped['outcome']
            else:
                result['stop_reply'] = 'unconfirmed'
            deadline = time.monotonic() + EXIT_WAIT
            while True:
                ended = self.exit_source(plan)
                exit_info = ended.get('exit') or {}
                if facts(ended).get('lifecycle') == 'ended':
                    clean = (exit_info.get('success') is True and type(exit_info.get('code')) is int
                             and exit_info['code'] == 0)
                    native_exit = (stopped.get('data') or {}).get('exit')
                    native_exit = native_exit if isinstance(native_exit, dict) else {}
                    positive_death = (isinstance(native_exit, dict) and native_exit.get('observed') is not False
                                      and (type(native_exit.get('code')) is int or native_exit.get('signal') is True))
                    if plan.get('paused_restore_recovery') and (native_exit.get('observed') is False
                            or not clean and not (native_exit.get('observed') is True and positive_death)):
                        raise VqroError('Exact positive native exit is unconfirmed; no paused-recovery replacement started.', 'indeterminate')
                    human_fixed_stop = (human and result.get('stop_actor') == 'extension:agents'
                                        and stopped.get('outcome') == 'observed' and positive_death)
                    if human and (native_exit.get('observed') is False or not clean and not human_fixed_stop):
                        raise VqroError('vqro could not confirm ' + source['id']
                                        + ' stopped; nothing started. Check it before trying again.', 'indeterminate')
                    if not clean and not human and plan['path'] not in (EXTERNAL_PATH, LEGACY_PATH):
                        raise VqroError('Old Pi did not confirm successful shutdown; no replacement started.', 'indeterminate')
                    result.update(stopped=True, old_exit=copy.deepcopy(exit_info))
                    if human_fixed_stop and not clean:
                        result['forced_stop'] = True
                        if isinstance(native_exit, dict):
                            result['native_exit'] = {key: native_exit[key] for key in ('code', 'observed', 'signal')
                                                     if key in native_exit}
                        result['forced_stop_notice'] = source['id'] + ' was stopped forcibly; its saved session was kept.'
                    break
                if time.monotonic() >= deadline:
                    raise VqroError('Old Pi exit remains unconfirmed; no replacement started; never retry automatically.', 'indeterminate')
                time.sleep(.1)
            from agent_restore import elsewhere_refusal
            inventory = self.ext.vqro.call('resource.list', {}).get('resources', [])
            if plan.get('paused_restore_recovery'):
                self.recovery_writers(plan['record'], inventory)
            if elsewhere_refusal(plan['record'], inventory, self.ext.entries):
                raise VqroError('Another observed native writer uses this session; old Pi stopped but no replacement started.', 'conflict')
            # No custom presenter can create a new pane. Shared launch observation
            # still owns exactly one spawn and reports delayed registration honestly.
            # Restart is not a new launch: a waiting worker has no configure
            # authority. Existing route/names/inbox handover belongs to the
            # current owner's separate, CAS-checked continuation in agents.
            self.validate_context(plan)  # old exit/inventory can wait while references change
            answer = launch(self.ext, plan['params'], brand='Pi restart', initialize_route=lambda _rid: None,
                            show_agent=lambda _: {}, show_terminal=lambda _: {}, expected_agents=1,
                            restart_witness=lambda observed: self.continuity.witness(plan, observed),
                            before_spawn=lambda: self.validate_context(plan))
            result.update({key: answer[key] for key in ('host', 'agent') if key in answer})
            if answer.get('outcome') == 'observed' and answer.get('host') and (not answer.get('agent') or answer.get('ready') is False):
                result['startup'] = self.startup_observation(answer)
                if answer.get('state') in TERMINAL_STARTUP:
                    return self.startup_final(source, answer, result)
                result['finish_host'] = answer['host']
                with self.lock:
                    self.pending[answer['host']] = (copy.deepcopy(plan), copy.deepcopy(source), copy.deepcopy(result))
                result.update(state='pending', reason='Restart is not finished yet. Finish restart to reconnect this pane.')
                return result
            self.complete(plan, source, answer, result)
        except Exception as error:
            if fence is not None and not result.get('stop_requested'):
                return self.no_effect(result, fence, str(error), reply='not dispatched')
            result.update(reason=str(error), error=getattr(error, 'kind', 'unknown'))
        finally:
            if not result.get('stop_requested'):
                try:
                    result['notices'] = self.continuity.cancel(plan)
                except Exception as error:
                    result['notices'] = {'state': 'unconfirmed', 'reason': str(error),
                                         'reservation': plan.get('continuity_reservation'), 'intent': plan.get('continuity_intent')}
            if result.get('notices', {}).get('reservation') and result.get('notices', {}).get('state') not in ('active','cancelled'):
                result['finish_reservation'] = result['notices']['reservation']
            if result.get('resumed') and result.get('notices', {}).get('state') != 'active' and result.get('host'):
                result['finish_host'] = result['host']
                with self.lock:
                    self.pending[result['host']] = (copy.deepcopy(plan), copy.deepcopy(source), copy.deepcopy(result))
            with self.lock:
                self.tickets.pop(ticket, None)
                self.ended.pop(plan['source']['id'], None)
                safe_release = not result.get('stop_requested') or result.get('stopped')
                if safe_release and self.sources.get(source['id']) == ticket:
                    self.sources.pop(source['id'])
            if plan['path'] in (EXTERNAL_PATH,LEGACY_PATH) or human:
                if safe_release:
                    try:
                        released = self.ext.invoke('agents.restart.admission',
                            {'action': 'release', 'resource': plan['source']['id'], 'reservation': plan['reservation']})
                        matched = released.get('resource') == plan['source']['id'] and released.get('reservation') == plan['reservation']
                        if not matched or not isinstance(released.get('released'), bool):
                            raise VqroError('Admission release was not confirmed.', 'indeterminate')
                        result['admission_release'] = 'released' if released['released'] else 'not owned'
                    except Exception:
                        result['admission_release'] = 'unconfirmed'
                        result['reason'] = result.get('reason', '') + ' Local admission release is unconfirmed; inspect it, nothing is retried.'
                else:
                    result['admission_release'] = 'retained'
                    result['reason'] = result.get('reason', '') + ' Local admission stays closed because the stop is unconfirmed; inspect the agent, nothing is retried.'
            if result.get('resumed') and result.get('binding_attempted') and not result.get('bound'):
                # Retain only an owner-observation path for explicit host
                # inspection; the final card never offers another write.
                with self.lock:
                    self.pending.setdefault(result['host'], (copy.deepcopy(plan), copy.deepcopy(source), copy.deepcopy(result)))
        return self.presentation_outcome(result)
