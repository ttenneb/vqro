"""Owner-confirmed restart UI and event-driven waiting policy; no input replay.

Runtime launchers own stop/resume. Waiting jobs use their real extension identity,
not a retained or fabricated owner callback. Inbox transfer is an explicit owner
finish action when the original callback did not finish it.
"""
import copy
import contextlib
import threading
import time
import uuid

from agent_restart_text import NOTICE, NOTICE_DETAILS, EXTERNAL_PATH, EXTERNAL_RISK, EXTERNAL_DETAILS, LEGACY_PATH, LEGACY_NOTICE, LEGACY_DETAILS, HUMAN_CONFIRM, compact_panel, restart_impact, successor_notices
from agent_restart_watch import LegacyWatches, facts, activity
from agent_restart_admission import AdmissionLeases
from vqro_ext import VqroError
from vqro_display import label

LIMIT = 128


class AgentRestarts:
    def __init__(self, ext, *, asynchronous=True, executor=None, publish_resource=None):
        self.ext, self.asynchronous = ext, asynchronous
        self.publish_resource = publish_resource
        self.executor = executor or self.restart_one
        self.jobs, self.blocked = {}, set()
        self.reservations, self.block_owners = {}, {}
        self.lock = threading.RLock()
        self.admissions = threading.Condition(self.lock)
        self.in_flight = {}
        self.legacy = LegacyWatches(self)
        self.leases = AdmissionLeases(self)
        self.wake, self.finished = threading.Event(), threading.Event()
        self.slots = threading.BoundedSemaphore(8)
        self.worker_started = False
        self.admission_instance = uuid.uuid4().hex
        self.admission_revision = 0
        self.admission_dirty = False
        ext.command('agents.restart', 'Restart agent as owner or its evidenced launching principal…', execution={'script': True},
                    description='Request guarded restart of a selected agent in its existing panes as owner or its evidenced direct launcher.',
                    args_schema={'type':'object','properties':{'resource':{'type':'string'},'context':{'type':'object'}}},
                    examples=[{'args':{'resource':'r2'},'description':'Illustrative: use an observed resource.'}],
                    careful='Requires protected confirmation; earlier input is never replayed. Scripts refuse before reservations.')(self.single)
        ext.command('agents.restart_paused', 'Restart this paused saved Pi as owner…', execution={'script': True},
                    description='Fresh human-owner recovery of an exact saved Pi; preserves its conversation, never replays old input.',
                    careful='One guarded stop/resume; leaves old restore attempts and pending inbox rows untouched.')(self.single_paused)
        ext.command('agents.restart_all', 'Restart eligible agents; permission is checked per target…', execution={'script': True},
                    careful='Selects all reported agents; protected checks may skip targets. Scripts refuse before reservations.')(self.prepare)
        ext.command('agents.restart.confirm', 'Confirm the listed agent restarts')(self.confirm)
        ext.command('agents.restart.account', 'Preview this idle Pi restart with a registered subscription alias')(self.select_account)
        ext.command('agents.restart.confirm_idle', 'Restart this one agent on my human idle confirmation')(self.confirm_idle)
        ext.command('agents.restart.cancel', 'Cancel waiting agent restarts')(self.cancel)
        ext.command('agents.restart.report', 'Show the per-agent restart report')(self.report)
        ext.command('agents.restart.finish', 'Finish an observed delayed restart in its original pane')(self.finish)
        ext.command('agents.restart.move_inbox', 'Move pending inbox messages to a restarted agent')(self.move_inbox)
        ext.command('agents.restart.admission', 'Manage bounded owned-send admission and the exact Pi restart cut', execution={'script': True})(self.admission)
        ext.contribute({
            'view/agents-restart-confirm': {'kind': 'panel', 'title': 'Restart agents', 'items': []},
            'view/agents-restart-details': {'kind': 'panel', 'title': 'Restart details', 'items': []},
            'view/agents-restart-report': {'kind': 'panel', 'title': 'Agent restart report', 'items': [
                {'type': 'text', 'style': 'warn', 'text': 'No restart report in this extension lifetime. Older effects were not replayed; inspect the agents.'}]},
        }, exclusive=False)
        ext.publish('settings.page.agents', {'title': 'Agents', 'items': [
            {'text': 'Restart all agents…', 'command': 'agents.restart_all'},
            {'type': 'text', 'text': 'One confirmation. Busy agents wait until settled; waiting restarts can be cancelled.'}]})
        ext.on_event(self.event)
        if hasattr(ext,'on_snapshot'):
            ext.on_snapshot(lambda data:self.event('snapshot',data))

    def admission_changed(self):
        """Local-only hint scheduling; safe under the admission/cache callbacks."""
        with self.lock:
            if self.admission_revision >= 2 ** 53 - 1:
                self.admission_instance, self.admission_revision = uuid.uuid4().hex, 0
            self.admission_revision += 1
            self.admission_dirty = True
            if self.asynchronous and not self.worker_started:
                self.worker_started = True
                threading.Thread(target=self.worker, daemon=True, name='agents-restarts').start()
            self.wake.set()

    def publish_admission(self):
        # Match cache -> admission lock ordering, including pre-replacement
        # snapshot hooks. Release BOTH before I/O; this hint conveys no grant.
        cache = getattr(self.ext, 'cache_lock', contextlib.nullcontext())
        with cache:
            with self.lock:
                if not self.admission_dirty:
                    return False
                content = {'instance': self.admission_instance, 'revision': self.admission_revision}
                self.admission_dirty = False
        try:
            self.ext.publish('agents.restart.admission', content)
        except Exception:
            with self.lock:
                self.admission_dirty = True
            raise  # next real event may republish; no polling/retry worker
        return True

    def owner(self):
        entry = self.ext.vqro.call('workspace.get', {'key': 'doc/principals/owner'})
        caller = self.ext.caller() or {}
        owner = (entry or {}).get('value')
        if not isinstance(owner, str) or owner in ('', 'undeclared', 'owner-unset') \
                or caller.get('principal') != owner or caller.get('initiator') != owner:
            raise VqroError('Only the authenticated workspace owner can confirm agent restarts.', 'forbidden')
        return entry

    def requester(self, job=None, *, owner_override=False):
        from agent_restart_caller import requester
        expected = job.get('requester', job['owner']['value']) if job is not None else None
        return requester(self.ext, expected, owner_override=owner_override)

    def job_caller(self, job_id, *, owner_override=False):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise VqroError('Restart job is no longer available.', 'not_found')
        return self.requester(job, owner_override=owner_override)

    def single(self, args):
        self.ext.fresh()
        context = args.get('context') or {}
        rid, view = args.get('resource') or context.get('resource'), context.get('view')
        if view and args.get('selected_resource') != args.get('resource'):
            binding = self.ext.vqro.call('workspace.get', {'key': 'view/' + view})
            value = (binding or {}).get('value') or {}
            if value.get('owner') == 'agents': rid = value.get('resource')
        if not rid:
            raise VqroError('Choose the agent pane to restart.', 'invalid')
        return self.prepare(dict(args, resource=rid, **({'view': view} if view else {})))

    def single_paused(self, args):
        self.owner()
        context = args.get('context') or {}
        view = args.get('view') or context.get('view')
        if not isinstance(view, str) or not view:
            raise VqroError('Choose the existing saved Pi view first.', 'invalid')
        binding = self.ext.vqro.call('workspace.get', {'key': 'view/' + view})
        current = (binding or {}).get('value') or {}
        rid = args.get('resource') or context.get('resource') or current.get('resource')
        if not rid or current.get('resource') != rid:
            raise VqroError('Selected saved Pi view changed; nothing restarted.', 'stale')
        return self.prepare(dict(args, resource=rid, view=view, recover_paused=True))

    def choose_pane(self, rid, requested=None, *, allow_paused=False):
        from agent_restore import elsewhere_locations
        locations = elsewhere_locations(self.ext.entries, rid, include_paused=allow_paused)
        placed = list(dict.fromkeys(location['view'] for location in locations
            if (self.ext.value('view/' + location['view']) or {}).get('owner') == 'agents'
            and (self.ext.value('view/' + location['view']) or {}).get('kind') == 'panel'))
        owned = [key[5:] for key,entry in self.ext.entries.items() if key.startswith('view/')
                 and isinstance(entry.get('value'),dict) and entry['value'].get('resource') == rid
                 and entry['value'].get('owner') == 'agents' and entry['value'].get('kind') == 'panel'
                 and entry['value'].get('publication_paused') is not True]
        candidates = placed or sorted(owned,key=lambda view:(view != 'agents-'+rid,view))
        if not candidates:
            if locations:
                raise VqroError('Not restarted: placed pane(s) ' + ', '.join(dict.fromkeys(item['view'] for item in locations))
                                + ' are not agent-owned saved agent panels.', 'unsupported')
            raise VqroError('Not restarted: no saved agent view for ' + rid + '; no placed agent pane.', 'unsupported')
        views = [view for view in candidates if (self.ext.value('doc/agent-restore/views/'+view) or {}).get('resource') == rid]
        if requested and requested not in views:
            raise VqroError('Not restarted: selected pane ' + requested + ' is no longer an eligible saved agent pane.', 'conflict')
        if not views:
            raise VqroError('Not restarted: view(s) ' + ', '.join(candidates) + ' have no saved resume record matching resource '+rid+'.', 'unsupported')
        view = requested or views[0]
        location = next((item for item in locations if item['view'] == view),None)
        if location:
            choice = 'Pane ' + view + ' in ' + location['context']['layout']
            if location['tab']: choice += ' / ' + location['tab']
        else:
            choice = 'Agent '+rid+' is not shown in any pane. After the restart, use Open running agent to show it in its usual pane.'
        if len(placed) > 1:
            choice += '; all ' + str(len(placed)) + ' placed panes follow the restarted agent.'
        aliases = sorted(alias for alias in placed if alias != view)
        if aliases:
            choice += ' All its panes follow the restarted agent, including '+', '.join(aliases)+'.'
        return view, choice

    def prepare(self, args):
        owner, principal = self.requester()
        recover_paused = args.get('recover_paused', False)
        if type(recover_paused) is not bool:
            raise VqroError('recover_paused must be a boolean.', 'invalid')
        if recover_paused:
            self.owner()
            if not args.get('resource') or not args.get('view') or args.get('target_account') is not None:
                raise VqroError('Owner paused recovery requires one explicit saved view and keeps its account.', 'invalid')
        if principal != owner['value'] and args.get('target_account') is not None:
            raise VqroError('Account changes remain owner-only; launcher restart keeps its exact account.', 'forbidden')
        if args.get('target_account') is not None and not args.get('resource'):
            raise VqroError('Account choice is available for one idle Pi only, never bulk.', 'unsupported')
        self.ext.fresh()
        resources = [row for row in self.ext.resources.values() if row.get('kind') == 'agent'
                     and (not args.get('resource') or row['id'] == args['resource'])]
        if len(resources) > LIMIT:
            raise VqroError('More than 128 agents; select an agent individually. Nothing restarted.', 'too_large')
        impact = restart_impact(resources)
        if self.ext.script_mode():
            self.ext.refuse(impact + '; human confirmation required; nothing restarted.',
                            'keep the current agents running; open Restart agent… for explicit human confirmation',
                            argv=['vqro', 'help', 'agents.restart'], impact=impact)
        rows = []
        for resource in sorted(resources, key=lambda row: row['id']):
            rid = resource['id']
            row = {'resource': rid, 'requester': principal, 'label': label(resource.get('name') or rid),
                   'state': 'skipped', 'reservation': uuid.uuid4().hex}
            try:
                self.reserve(rid, row['reservation'])
                requested = args.get('view') if args.get('resource') else None
                view, choice = self.choose_pane(rid, requested, allow_paused=recover_paused)
                row.update(view=view, pane_choice=choice)
                record = self.ext.value('doc/agent-restore/views/' + view) or {}
                if record.get('runtime') != 'pi':
                    raise VqroError('Native restart for this runtime is not supported yet.', 'unsupported')
                plan = self.ext.invoke('pi.restart.prepare', {'resource': rid, 'view': view, 'allow_older': True, 'allow_legacy':True,
                                                           'reservation': row['reservation'],
                                                           **({'recover_paused': True} if recover_paused else {}),
                                                           **({'target_account':args['target_account'],'_account_revision':args.get('_account_revision')}
                                                              if args.get('target_account') is not None else {})})
                if recover_paused and plan.get('paused_restore_recovery') is not True:
                    raise VqroError('Runtime did not acknowledge paused recovery; nothing stopped.', 'unsupported')
                row.update(plan, view=view, state='waiting', readiness=plan['state'])
            except Exception as error:
                row['reason'] = str(error)
                failure = getattr(error, 'data', None)
                if isinstance(failure, dict):
                    row['reason_code'] = failure.get('restart_reason')
                    row['launch_account_name'] = failure.get('launch_account_name')
                self.release(rid, row['reservation'])
            if not args.get('resource'):
                row.pop('account_choices', None)
                row.pop('account_revision', None)
            rows.append(row)
        from pi_restart_bindings import shown
        with self.ext.cache_lock:
            view_sources = {key[5:]:entry['value'].get('resource') for key, entry in self.ext.entries.items()
                            if key.startswith('view/') and isinstance(entry.get('value'), dict)
                            and isinstance(entry['value'].get('resource'), str)}
            shown_sources = {view_sources[view] for view in shown(self.ext.entries) if view in view_sources}
        with self.lock:
            # Retain unresolved stale-pane reports as well as live jobs/tickets.
            if len(self.jobs) >= 8:
                done = next((key for key, job in self.jobs.items() if all(row['state'] not in ('waiting', 'restarting')
                    and self.reservations.get(row['resource']) != row['reservation']
                    and not (row.get('bindings_committed') and row['resource'] in shown_sources)
                    for row in job['agents'])), None)
                if done: del self.jobs[done]
                else:
                    for row in rows:
                        self.release(row['resource'], row['reservation'])
                        if row.get('ticket'): self.ext.invoke('pi.restart.cancel', {'ticket': row['ticket']})
                    raise VqroError('Restart report capacity reached; resolve stale panes or cancel waiting jobs first.', 'overloaded')
            job_id = uuid.uuid4().hex
            self.jobs[job_id] = {'owner': owner, 'requester': principal, 'agents': rows, 'state': 'confirm', 'job': job_id, 'impact': impact}
        items = [{'type': 'text', 'text': 'Restart the listed agents in their existing panes. No earlier input is replayed.'},
                 {'type': 'text', 'style': 'warn', 'text': NOTICE},
                 {'type':'text','style':'warn','text':'sends made directly through resource.invoke are not held'},
                 {'type': 'text', 'text': 'Busy agents wait until settled; cancel waiting work in the report. Later restarts may need an explicit inbox move.'}]
        if recover_paused:
            items.append({'type': 'text', 'style': 'warn', 'text':
                'Owner recovery: stop this exact Pi, resume its saved conversation once, then reconnect this view. '
                'Its old restore attempt remains history. Pending inbox messages are NOT moved or resent.'})
        for row in rows:
            if row.get('paused_restore_recovery'):
                session = row.get('session') or {}
                items.append({'type': 'text', 'text': 'Session: ' + label(str(session.get('id') or 'not reported'), 128)
                              + ' · file: ' + label(str((session.get('native') or {}).get('file') or 'not reported'), 512)})
            items.append({'type': 'text', 'text': row['label'] + ' · ' + row['resource'] + ' · ' + row.get('view', 'no pane')
                          + ' · ' + (row.get('path', 'native guarded') + ' · ' + row.get('readiness', 'waiting')
                                     if row['state'] != 'skipped' else 'skipped: ' + row['reason'])})
            if row.get('pane_choice'):
                items.append({'type':'text','text':row['pane_choice']})
            if row.get('path')==LEGACY_PATH:
                items.append({'type':'text','style':'warn','text':row['label']+': '+LEGACY_NOTICE})
            if row.get('launcher_notice'):
                items.append({'type': 'text', 'style': 'warn', 'text': row['label'] + ': ' + row['launcher_notice']})
        external = [row['resource'] for row in rows if row.get('path') == EXTERNAL_PATH]
        if external:
            items += [{'type': 'text', 'style': 'warn', 'text': 'Missing safe restart check: ' + ', '.join(external)},
                      {'type': 'text', 'style': 'warn', 'text': EXTERNAL_RISK}]
        confirmation = 'Restart (missing safe restart check)' if external and args.get('resource') else 'Confirm restart' + (' including the listed external-check agents' if external else '')
        if any(row['state'] == 'waiting' for row in rows):
            items.append({'text': confirmation, 'command': 'agents.restart.confirm',
                          'args': {'job': job_id, 'older_confirmed': bool(external)}})
        else:
            items.append({'type':'text','style':'warn','text':'Nothing can be restarted from this selection; see the reasons above. No agent is waiting.'})
        items.append({'text': 'Cancel; restart nothing', 'command': 'agents.restart.cancel', 'args': {'job': job_id}})
        self.ext.publish('agents-restart-confirm', compact_panel(self.jobs[job_id], items, confirmation=True))
        return {'job': job_id, 'client': {'popup': {'view': 'agents-restart-confirm', 'width': 100, 'reveal': 'agents-restart-cancel'}}}

    def select_account(self, args):
        owner = self.owner()
        with self.lock:
            job = self.jobs.get(args.get('job'))
            if (job is None or job['owner'] != owner or job.get('requester', owner['value']) != owner['value']
                    or job['state'] != 'confirm' or len(job['agents']) != 1):
                raise VqroError('This account preview is stale or not a single-agent confirmation.', 'conflict')
            row = job['agents'][0]
            options = {option['value'] for option in row.get('account_choices') or []}
            if (row.get('state') != 'waiting' or row.get('path') != 'native guarded' or not options
                    or type(args.get('_account_revision')) is not int
                    or args['_account_revision'] != row.get('account_revision')
                    or args.get('value') not in options | {'_current'}):
                raise VqroError('Account choice changed or is unsupported; reopen this agent restart.', 'stale')
            job['state'] = 'retargeting'  # stale button cannot confirm either account
            row.update(state='skipped', reason='Unstarted preview replaced by an explicit account selection.')
        self.cancel_unstarted(row)
        with self.lock:
            job['state'] = 'cancelled'
            if self.reservations.get(row['resource']) == row['reservation'] or row.get('stop_requested'):
                raise VqroError('Old preview cancellation is unconfirmed; no new account prepared.', 'indeterminate')
        target = {} if args['value'] == '_current' else {'target_account':args['value'], '_account_revision':args['_account_revision']}
        return self.prepare({'resource':row['resource'], 'view':row['view'], **target})

    def confirm(self, args):
        owner, _ = self.job_caller(args.get('job'))
        with self.lock:
            job = self.jobs.get(args.get('job'))
            if job is None or job['state'] != 'confirm' or job['owner'] != owner:
                raise VqroError('Restart confirmation is stale or already used; nothing repeated.', 'conflict')
            if any(row.get('path') == EXTERNAL_PATH for row in job['agents']) and args.get('older_confirmed') is not True:
                raise VqroError('Confirm the disclosed missing-safe-restart-check risk for this run.', 'forbidden')
            job.update(state='authorizing', older_confirmed=args.get('older_confirmed') is True)
        # Inbox metadata is not stop authority. Capture every default-executor
        # handover before ANY watch is armed: capture's SDK reload must remain
        # a genuine invalidation, never a way to erase later live publications.
        if self.executor == self.restart_one:
            from agent_restart_inbox import capture
            for row in job['agents']:
                if row['state'] != 'waiting':
                    continue
                try:
                    row['inbox_before_stop'] = capture(self.ext, row['resource'])
                except Exception as error:
                    row.update(state='skipped', reason=str(error))
                    self.cancel_unstarted(row)
        # Record exact protected intent in the live requester callback before either
        # legacy watch arming or a worker can approach the native stop boundary.
        for row in job['agents']:
            if row['state'] != 'waiting':
                continue
            try:
                authorized = self.ext.invoke('pi.restart.authorize', {'ticket': row['ticket']})
                if authorized.get('state') != 'authorized':
                    raise VqroError('Protected restart authorization is unconfirmed; nothing stopped.', 'indeterminate')
                with self.lock:
                    if row['state'] != 'waiting' or job['state'] != 'authorizing':
                        continue
                if row.get('path') == LEGACY_PATH:
                    self.ext.invoke('pi.restart.arm', {'ticket': row['ticket']})
            except Exception as error:
                with self.lock:
                    cancel = row['state'] == 'waiting'
                    if cancel:
                        row.update(state='disarmed' if row.get('path') == LEGACY_PATH else 'skipped', reason=str(error))
                if cancel:
                    self.cancel_unstarted(row)
        with self.lock:
            if job['state'] == 'authorizing':
                job['state'] = 'confirmed'
        # Idle work starts in the scoped callback. Remaining work is event-driven
        # and consumes only its exact protected intent, never callback authority.
        if self.asynchronous:
            with self.lock:
                if not self.worker_started:
                    self.worker_started = True
                    threading.Thread(target=self.worker, daemon=True, name='agents-restarts').start()
            self.pump()
            self.harvest(job['job'])
            self.wake.set()
        else:
            self.pump(in_callback=True)
        return self.report({'job': job['job']})

    def confirm_idle(self,args):
        with self.lock:
            publication = self.legacy.publications.get(args.get('resource'), 0)
            observation_generation = self.legacy.continuity_cut()
        owner=self.owner()
        with self.lock:
            job=self.jobs.get(args.get('job'))
            row=next((row for row in (job or {}).get('agents',[]) if row['resource']==args.get('resource')),None)
            if (not job or job['owner']!=owner or job.get('requester', owner['value']) != owner['value']
                    or job['state']!='confirmed' or not row
                    or row['state']!='waiting' or not row.get('human_available')):
                raise VqroError('This per-agent idle confirmation is stale; nothing repeated.','conflict')
        answer=self.ext.invoke('pi.restart.confirm_idle',{'ticket':row['ticket'], 'publication':publication,
                                                       'observation_generation':observation_generation,
                                                       'observation_instance':self.admission_instance})
        with self.lock:
            row['authorization']=answer.get('authorization')
        self.pump(in_callback=not self.asynchronous)
        if self.asynchronous: self.harvest(job['job'])
        return self.report({'job':job['job']})

    def event(self, kind, _data=None):
        with self.lock:
            self.leases.observe(kind,_data)
            self.legacy.observe(kind,_data)
        if kind in ('resource', 'resource.removed', 'provider', 'missed', 'snapshot'):
            self.admission_changed()  # gate cache/capacity may now admit an old sender
        if kind in ('resource', 'resource.removed', 'entries', 'provider', 'missed','snapshot'):
            self.wake.set()

    def worker(self):
        while True:
            self.wake.wait()
            self.wake.clear()
            try:
                self.publish_admission()
            except Exception as error:
                self.ext.log('Admission availability publication unconfirmed:', str(error))
            self.pump()

    def pump(self, *, in_callback=False):
        # caller() is None in the standing worker. An immediate async pump
        # still has live callback attribution even when in_callback is False;
        # never inspect/cancel somebody else's ticket under that attribution.
        requester_scope = None
        if self.ext.caller() is not None:
            _, requester_scope = self.requester()
        with self.lock:
            waiting = [(job['job'], row) for job in self.jobs.values() if job['state'] == 'confirmed'
                       and (requester_scope is None or job.get('requester', job['owner']['value']) == requester_scope)
                       for row in job['agents'] if row['state'] == 'waiting']
        deadline = self.ext.command_deadline(default_ms=30000) if in_callback and hasattr(self.ext, 'command_deadline') else None
        for job_id, row in waiting:
            if deadline is not None and deadline - time.monotonic() < 12:
                break  # no stop with an exhausted spawn/readback/report budget
            try:
                owner = self.ext.vqro.call('workspace.get', {'key': 'doc/principals/owner'})
                if owner != self.jobs[job_id]['owner']:
                    raise VqroError('Workspace owner changed; waiting restart cancelled.', 'conflict')
                readiness = self.ext.invoke('pi.restart.inspect', {'ticket': row['ticket']})
                with self.lock:
                    row['human_available']=readiness.get('human_available',False)
                    if readiness.get('waiting_reason'):row['reason']=readiness['waiting_reason']
                    elif row['state']=='waiting':row.pop('reason',None)
                if readiness.get('state')!='ready':
                    self.publish(job_id)
                    continue
                with self.lock:
                    if row['state'] != 'waiting': continue
                    if self.asynchronous and not self.slots.acquire(blocking=False): continue
                    row.update(state='restarting', in_callback=in_callback, job=job_id,
                               older_confirmed=self.jobs[job_id].get('older_confirmed', False))
                    self.block(row['resource'], row['reservation'])
                if self.asynchronous:
                    threading.Thread(target=self.run_row, args=(job_id, row), daemon=True, name='agent-restart-' + row['resource']).start()
                else:
                    self.run_row(job_id, row)
            except Exception as error:
                with self.lock:
                    cancel = row['state'] == 'waiting'
                    if cancel:
                        row.update(state='disarmed' if row.get('path')==LEGACY_PATH else 'skipped', reason=str(error))
                if cancel:
                    self.cancel_unstarted(row)
            self.publish(job_id)

    def run_row(self, job_id, row):
        try:
            try:
                result = self.executor(copy.deepcopy(row))
            except Exception as error:
                # A lost launcher callback is not evidence that no native stop
                # happened. Only an acknowledged cancellation of its still-
                # prepared ticket permits releasing this reservation.
                try:
                    cancelled = self.ext.invoke('pi.restart.cancel', {'ticket': row['ticket']})
                    no_effect = cancelled.get('state') == 'cancelled'
                except Exception:
                    no_effect = False
                result = {'state': 'failed', 'reason': str(error), 'error': getattr(error, 'kind', 'unknown'),
                          'stop_requested': not no_effect, 'stopped': False}
            with self.lock:
                row.update(result)
                if not result.get('stop_requested') or result.get('stopped'):
                    self.release(row['resource'], row['reservation'])
            self.publish(job_id)
        finally:
            if self.asynchronous: self.slots.release()
            self.finished.set()
            self.wake.set()

    def harvest(self, job_id):
        with self.lock:
            job = self.jobs[job_id]
            if job.get('requester', job['owner']['value']) != job['owner']['value']:
                return  # a live launcher callback is NOT owner continuation authority
        # Native workers never borrow the owner's proof. While this real callback
        # is alive, it can finish their exact inbox moves using its own authority.
        deadline = self.ext.command_deadline(default_ms=30000) if hasattr(self.ext, 'command_deadline') else time.monotonic() + 30
        deadline = (deadline or time.monotonic() + 30) - 2
        while time.monotonic() < deadline:
            self.finished.clear()
            with self.lock:
                job = self.jobs[job_id]
                completed = [row for row in job['agents'] if row.get('resumed') and row.get('inbox_notice')
                             and not row.get('paused_restore_recovery')
                             and 'pending' in row.get('inbox', {}) and not row.get('inbox_move_attempted')]
                active = any(row['state'] == 'restarting' for row in job['agents'])
            for row in completed:
                if deadline - time.monotonic() < 2: break
                self.owner()
                self.move_inbox({'job': job_id, 'resource': row['resource']})
            if not active: return
            self.finished.wait(max(0, deadline - time.monotonic()))

    def reserve(self, rid, reservation):
        with self.lock:
            if self.reservations.get(rid) not in (None, reservation):
                raise VqroError('Agent is already restarting; cancel or finish its existing restart first.', 'busy')
            self.reservations[rid] = reservation

    def block(self, rid, reservation):
        with self.lock:
            self.reserve(rid, reservation)
            if self.block_owners.get(rid) not in (None, reservation):
                raise VqroError('Agent is already restarting under another admission reservation.', 'busy')
            self.block_owners[rid] = reservation
            self.blocked.add(rid)

    def release(self, rid, reservation):
        with self.lock:
            owned = self.reservations.get(rid) == reservation or self.block_owners.get(rid) == reservation
            if self.reservations.get(rid) == reservation: self.reservations.pop(rid)
            if self.block_owners.get(rid) == reservation:
                self.block_owners.pop(rid)
                self.blocked.discard(rid)
            watch=self.legacy.rows.get(rid)
            if owned and watch and watch['reservation']==reservation:
                watch.pop('closing',None)
                if watch['state'] not in ('consumed','disarmed'):
                    watch.update(state='cancelled',reason='Restart reservation was released; no later event may re-arm it.')
            if owned:
                self.admission_changed()
            return owned

    def admission(self, args):
        caller = self.ext.caller() or {}
        rid = args.get('resource')
        if not isinstance(rid, str): raise VqroError('Exact source resource required.', 'invalid')
        action = args.get('action', 'close')
        if action in ('enter','leave'):
            holder=caller.get('author')
            if action=='enter':return self.leases.enter(rid,holder,args.get('lease_ms',30000))
            return self.leases.leave(args.get('lease'),holder)
        if action=='stop':
            if caller.get('actor')!='extension:pi':
                raise VqroError('Only managed Pi can dispatch its exact admitted legacy stop.','forbidden',data={'outcome':'rejected','sent':False})
            return self.stop_legacy(args)
        if caller.get('actor') != 'extension:pi': self.owner()
        if action in ('arm','inspect'):
            if caller.get('actor')!='extension:pi':
                raise VqroError('Only managed Pi can arm or inspect a restart publication watch.','forbidden')
            if not isinstance(args.get('reservation'),str) or not args['reservation']:
                raise VqroError('Exact restart reservation required.','invalid')
            if action=='inspect':
                with self.lock:return self.legacy.inspect(args)
            # Refuse rather than sample an in-progress snapshot or resource projection.
            # Same cache -> admission order as replacement and the physical stop guard.
            if not self.ext.cache_lock.acquire(blocking=False):
                raise VqroError('Workspace cache replacement is pending; restart was not armed.','busy')
            try:
                if getattr(self.ext,'_snapshot_replacing',False):
                    raise VqroError('Workspace cache replacement is pending; restart was not armed.','busy')
                with self.lock:return self.legacy.arm(args)
            finally:self.ext.cache_lock.release()
        if action == 'release':
            reservation = args.get('reservation')
            if not isinstance(reservation, str) or not reservation or len(reservation) > 160:
                raise VqroError('Exact restart reservation required to release admission.', 'invalid')
            return {'released': self.release(rid, reservation), 'resource': rid, 'reservation': reservation}
        if action != 'close': raise VqroError('Unknown restart admission action.', 'invalid')
        deadline = self.ext.command_deadline(default_ms=30000) if hasattr(self.ext, 'command_deadline') else None
        deadline = deadline or time.monotonic() + 30
        reservation = args.get('reservation') or uuid.uuid4().hex
        with self.admissions,self.human_close_scope(args,rid,reservation):
            confirmed_activity = copy.deepcopy(args.get('activity', activity(self.ext.resources.get(rid, {}))))
            confirmed_publication = args.get('publication', self.legacy.publications.get(rid, 0))
            confirmed_observation = args.get('observation_generation', self.legacy.continuity_cut())
            if args.get('human_confirmed') is True and (confirmed_observation != self.legacy.continuity_cut()
                    or args.get('observation_instance', self.admission_instance) != self.admission_instance):
                raise VqroError(self.legacy.lost(rid), 'conflict')
            self.leases.assert_restart_known(rid)
            if args.get('event') is True or args.get('human_confirmed') is True:
                watch=self.legacy.inspect(args)
                valid=watch['state']=='observed' if args.get('event') is True else watch['state'] in ('armed','observed','consumed')
                if not valid:
                    raise VqroError(watch.get('reason','No qualifying restart authorization; nothing stopped.'),'conflict')
            self.block(rid, reservation)
            draining=[row for row in self.leases.rows.values() if row['resource']==rid]
            while self.in_flight.get(rid, 0):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    message=('Local input is still settling; human close ended before native stop.' if args.get('human_confirmed') is True
                             else 'Local input is still settling; restarting admission stays closed, nothing stopped.')
                    raise VqroError(message,'timeout',data={'outcome':'rejected','sent':False})
                self.admissions.wait(remaining)
            if args.get('human_confirmed') is True and (confirmed_observation != self.legacy.continuity_cut()
                    or args.get('observation_instance', self.admission_instance) != self.admission_instance):
                self.legacy.disarm(self.legacy.rows[rid], self.legacy.lost(rid))
                raise VqroError(self.legacy.lost(rid), 'conflict', data={'outcome': 'rejected', 'sent': False})
            if args.get('human_confirmed') is True and (activity(self.ext.resources.get(rid, {})) != confirmed_activity
                    or self.legacy.publications.get(rid, 0) != confirmed_publication):
                watch = self.legacy.rows[rid]
                self.legacy.disarm(watch, rid + ' changed after your confirmation; nothing stopped. Confirm again.')
                raise VqroError(watch['reason'], 'conflict', data={'outcome': 'rejected', 'sent': False})
            if any(row.get('completion')=='unreported' for row in draining):
                self.release(rid,reservation)
                raise VqroError('A send to this agent did not report back; nothing stopped.','conflict')
            if self.block_owners.get(rid)!=reservation or rid not in self.blocked:
                raise VqroError('Owned send admission reopened before close completed; nothing stopped.','conflict',data={'outcome':'rejected','sent':False})
            publication = None
            if args.get('event') is True:
                watch=self.legacy.inspect(args)
                if watch['state']!='observed' or self.block_owners.get(rid)!=reservation:
                    raise VqroError(watch.get('reason','No qualifying live bridge publication; nothing stopped.'),'conflict')
                self.legacy.rows[rid]['state']='consumed'
                publication=watch['settlement']
            elif args.get('human_confirmed') is True:
                watch=self.legacy.rows[rid]
                if watch['state']!='consumed':
                    watch.update(kind='human_confirmation',confirmed_seq=(facts(self.ext.resources.get(rid,{})).get('settled') or {}).get('seq'),
                                 confirmed_activity=confirmed_activity, confirmed_publication=confirmed_publication,
                                 confirmed_observation_generation=confirmed_observation,
                                 confirmed_observation_instance=self.admission_instance)
                watch['state']='consumed'
                self.legacy.validate(watch)
        return {'closed': True, 'resource': rid, 'reservation': reservation, **({'settlement':publication} if publication else {})}

    @contextlib.contextmanager
    def human_close_scope(self,args,rid,reservation):
        watch=self.legacy.rows.get(rid) if args.get('human_confirmed') is True else None
        if watch and watch['reservation']!=reservation:watch=None
        if watch:watch['closing']=True
        try:yield
        except BaseException:
            if watch and watch['state'] not in ('stop_issued','disarmed','cancelled'):
                self.legacy.disarm(watch,'Human close failed before any stop dispatch; sends reopened')
            raise
        finally:
            if watch:
                watch.pop('closing',None)
                if watch['state']=='disarmed':self.wake.set()

    def stop_legacy(self,args):
        """Pi's one fixed human/older-bridge stop beside its revocable cut; no caller-selected payload."""
        if set(args)-{'action','resource','reservation','context'} or not isinstance(args.get('reservation'),str):
            raise VqroError('Stop accepts only its exact source reservation.','invalid',data={'outcome':'rejected','sent':False})
        rid=args['resource']; reservation=args['reservation']
        def check():
            try:watch=self.legacy.rows[rid]
            except KeyError:raise VqroError('Restart watch is absent; nothing stopped.','conflict',data={'outcome':'rejected','sent':False}) from None
            if watch['reservation']!=reservation:
                raise VqroError('Restart watch was superseded; nothing stopped.','conflict',data={'outcome':'rejected','sent':False})
            row=self.legacy.validate(watch)
            if watch['state']!='consumed' or self.block_owners.get(rid)!=reservation or self.in_flight.get(rid):
                raise VqroError('Exact owned-send cut is not closed; nothing stopped.','conflict',data={'outcome':'rejected','sent':False})
            return watch,facts(row)
        with self.ext.cache_lock,self.admissions:
            watch,native=check()
            if not isinstance(native.get('caps',{}).get('agent.stop'),dict):
                raise VqroError('Bridge no longer declares stop; nothing stopped.','unsupported',data={'outcome':'rejected','sent':False})
            wire={'v':0,'caps_rev':native['caps']['rev'],'epoch':native['epoch'],
                  'guard':{'session':native['session']['id']},'covers':['foreground','queued']}
        @contextlib.contextmanager
        def guard():
            # Same order as SDK snapshot invalidation. No network or reply wait inside.
            with self.ext.cache_lock,self.admissions:
                current,native=check()
                if native.get('caps',{}).get('rev')!=wire['caps_rev'] or not isinstance(native.get('caps',{}).get('agent.stop'),dict):
                    self.legacy.disarm(current,'Bridge capabilities changed before stop')
                    raise VqroError(current['reason'],'conflict',data={'outcome':'rejected','sent':False})
                current['state']='stop_issued'
                yield  # retain the exact local cut through sendall, even a partial failed write
        invoke=getattr(self.ext.vqro,'guarded_call',None)
        if invoke is None:
            raise VqroError('SDK cannot guard the physical dispatch cut; nothing stopped.','unsupported',data={'outcome':'rejected','sent':False})
        return invoke('resource.invoke',{'resource':rid,'op':'agent.stop','args':wire},guard)

    def dispatch(self, params):
        rid = params['resource']
        caller=self.ext.caller() or {}
        holder=caller.get('author') or (getattr(self.ext,'info',{}) or {}).get('author') or 'local:'+self.ext.name
        budget=params.get('deadline_ms',30000)
        budget=max(1,min(30000,budget)) if type(budget) is int else 30000
        deadline=time.monotonic()+budget/1000
        lease=self.leases.enter(rid,holder,budget)
        try:
            with self.ext.vqro.budget(deadline):return self.ext.vqro.call('resource.invoke', params)
        finally:
            self.leases.leave(lease['lease'],holder)

    def restart_one(self, row):
        # Save pre-stop inbox/identity facts, not authority. The clicking owner
        # alone can finish handover if this call is running in the worker.
        from agent_restart_inbox import capture
        binding = (copy.deepcopy(row['inbox_before_stop']) if 'inbox_before_stop' in row
                   else capture(self.ext, row['resource']))
        result = self.ext.vqro.call('command.invoke', {'name': 'pi.restart', 'deadline_ms': 30000,
            'args': {'ticket': row['ticket'], 'older_confirmed': row.get('older_confirmed') is True}})
        result['inbox'] = binding
        if not result.get('resumed') or not result.get('agent') or not result.get('bound'): return result
        return self.after_resume(row, result, binding)

    def after_resume(self, row, result, binding):
        if row.get('paused_restore_recovery') or result.get('paused_restore_recovery'):
            # Recovery owns no old delivery continuation. Do not even prepare a
            # destination/move button, and do not rebind again to add a notice.
            result['paused_restore_recovery'] = True
            result['inbox'] = binding
            result['inbox_notice'] = 'Pending inbox messages were not moved or resent during owner paused recovery.'
            return result
        from agent_restart_inbox import finish, pending
        binding['destination'] = result['agent']
        try:
            binding['pending'] = pending(self.ext, row['resource'])
        except Exception as error:
            result.update(inbox_error=str(error), inbox_notice='Pending message count is unknown; no inbox messages were moved. Inspect coordination explicitly.')
            self.pane_notice(row, result)
            return result
        result['inbox'] = binding
        owner_continuation = False
        if row.get('in_callback'):
            try:
                owner = self.owner()
                owner_continuation = row.get('requester', owner['value']) == owner['value']
            except VqroError:
                pass  # report pending metadata; only an explicit owner can continue
        if owner_continuation:
            try:
                result['inbox_result'] = finish(self.ext, binding)
                self.pane_notice(row, result)
                return result
            except Exception as error:
                self.handover_failure(result, error)
        result.setdefault('inbox_notice', str(len(binding['pending'])) + ' pending messages for ' + row['resource'] + ' were not moved')
        self.pane_notice(row, result)
        return result

    @staticmethod
    def handover_failure(result, error):
        result['inbox_error'] = str(error)
        progress = (getattr(error, 'data', None) or {}).get('handover') or {}
        if progress.get('attempted'):
            result['inbox_move_attempted'] = True
            result['inbox_progress'] = progress
            result['inbox_notice'] = (str(progress['completed']) + ' of ' + str(progress['selected'])
                + ' pending-message handovers confirmed complete; remaining binding/outcome is unconfirmed. '
                  'Inspect coordination plans; no automatic retry.')

    def pane_notice(self, row, result):
        try:
            binding = self.ext.vqro.call('workspace.get', {'key': 'view/' + row['view']})
            if (binding or {}).get('value', {}).get('resource') != result.get('agent'):
                return  # a newer human binding wins
            current = binding['value'].get('agent_notice') or []
            if not isinstance(current, list) or any(not isinstance(item, dict) for item in current):
                return
            # Clear only our own reminder and the exact historical generic banner;
            # newer unrelated notices and human binding changes still win.
            items = []
            pending = result.get('inbox', {}).get('pending')
            moved = result.get('inbox_result', {}).get('state') == 'moved'
            if result.get('inbox_error') or (pending and not moved):
                children = [{'type': 'text', 'style': 'dim', 'wrap': True,
                             'text': result.get('inbox_notice') or 'Pending messages need review.'}]
                if pending and not result.get('inbox_move_attempted'):
                    children.append({'text': 'Move pending messages', 'command': 'agents.restart.move_inbox',
                                     'args': {'job': row['job'], 'resource': row['resource']}})
                children.append({'text': 'Restart details', 'command': 'agents.restart.report',
                                 'args': {'job': row['job'], 'details': True}})
                items.append({'id': 'agents-restart-inbox', 'text': 'Messages need review — next: open Details.',
                              'style': 'dim', 'expanded': False, 'children': children})
            items = successor_notices(current, items, remove_ids={'agents-restart-inbox'})
            if items != current:
                self.ext.invoke('agents.bind', {'view': row['view'], 'resource': result['agent'], 'expect': binding['version'],
                                               'notice_items': items})
        except Exception as error:
            result['pane_notice_error'] = str(error)

    def finish(self, args):
        self.job_caller(args.get('job'), owner_override=True)
        with self.lock:
            job = self.jobs.get(args.get('job'))
            row = next((row for row in (job or {}).get('agents', []) if row['resource'] == args.get('resource')), None)
            if row is None or not (row.get('finish_host') or row.get('finish_reservation')):
                raise VqroError('No observed protected restart can be finished here.', 'not_found')
            recovery = (row.get('finish_host'), row.get('finish_reservation'))
            selected = ({'reservation': recovery[1]} if recovery[1] else {'host': recovery[0]})
            revision = row.get('_finish_revision', 0)
            binding = copy.deepcopy(row.get('inbox'))
        result = self.ext.vqro.call('command.invoke', {'name': 'pi.restart.finish', 'deadline_ms': 30000, 'args': selected})
        with self.lock:
            current = (self.jobs.get(args['job']) is job and any(candidate is row for candidate in job['agents'])
                       and row.get('_finish_revision', 0) == revision
                       and (row.get('finish_host'), row.get('finish_reservation')) == recovery)
            if current:
                # Pending observations cannot invalidate binding replies. Fence
                # both host and protected-reservation recovery before any owner
                # continuation; a known binding still ends host recovery.
                final = result.get('bound') is True or not (result.get('finish_host') or result.get('finish_reservation'))
                row.update(result)
                row['_finish_revision'] = revision + int(final)
                if final or not result.get('finish_host'):
                    row.pop('finish_host', None)
                if not result.get('finish_reservation'):
                    row.pop('finish_reservation', None)
                if result.get('state') == 'restarted':
                    row.pop('reason', None)
                    row.pop('error', None)
                adopted_revision = row['_finish_revision']
                continued_row = dict(row, in_callback=True)
        if not current:
            return self.report({'job': args['job']})  # stale reply cannot regress a newer result
        if result.get('resumed') and result.get('agent') and result.get('bound'):
            result = self.after_resume(continued_row, result, binding)
            with self.lock:
                if self.jobs.get(args['job']) is job and row.get('_finish_revision') == adopted_revision:
                    row.update(result)
                    if final or not result.get('finish_host'):
                        row.pop('finish_host', None)
                    if not result.get('finish_reservation'):
                        row.pop('finish_reservation', None)
        return self.report({'job': args['job']})

    def move_inbox(self, args):
        self.owner()
        with self.lock:
            job = self.jobs.get(args.get('job'))
            row = next((row for row in (job or {}).get('agents', []) if row['resource'] == args.get('resource')), None)
            if row is not None and row.get('paused_restore_recovery'):
                raise VqroError('Owner paused recovery keeps old inbox and routing held; nothing moved or resent.', 'conflict')
            if row is None or not row.get('inbox') or row.get('inbox_move_attempted'):
                raise VqroError('No unattempted inbox move remains. Inspect coordination state; never replay.', 'conflict')
            row['inbox_move_attempted'] = True
        from agent_restart_inbox import finish
        try:
            result = finish(self.ext, row['inbox'])
            with self.lock:
                row.update(inbox_result=result)
                row.pop('inbox_notice', None)
                row.pop('inbox_error', None)
            self.pane_notice(row, row)
        except Exception as error:
            with self.lock: self.handover_failure(row, error)
            self.pane_notice(row, row)
        return self.report({'job': args['job']})

    def cancel_unstarted(self, row):
        try:
            cancelled = self.ext.invoke('pi.restart.cancel', {'ticket': row['ticket']})
            proven = cancelled.get('state') == 'cancelled'
        except Exception:
            proven = False
        with self.lock:
            if proven:
                self.release(row['resource'], row['reservation'])
            else:
                self.block(row['resource'], row['reservation'])
                row.update(state='failed', stop_requested=True, stopped=False,
                           reason='Native cancellation is unconfirmed; admission stays closed. Inspect the restart; nothing is retried.')

    def cancel(self, args):
        self.job_caller(args.get('job'), owner_override=True)
        with self.lock:
            job = self.jobs.get(args.get('job'))
            if job is None: raise VqroError('Restart job is no longer available.', 'not_found')
            if job['state'] == 'confirm' or job['state'] == 'authorizing' and not args.get('resource'):
                job['state'] = 'cancelled'
            tickets = []
            for row in job['agents']:
                if row['state'] == 'waiting' and (not args.get('resource') or row['resource'] == args['resource']):
                    row.update(state='skipped', reason='Waiting restart cancelled; nothing stopped.')
                    tickets.append(row)
        for row in tickets:
            self.cancel_unstarted(row)
        return self.report({'job': job['job']})

    def pane_warning(self, rid):
        """Live restart status, not another binding transaction or transcript block."""
        with self.lock:
            candidates = [(job_id, row['resource']) for job_id, job in reversed(list(self.jobs.items()))
                          for row in job['agents'] if row.get('agent') == rid and row.get('bindings_committed')]
        from pi_restart_bindings import remaining
        match = next(((job_id, source, views) for job_id, source in candidates
                      if (views := remaining(self.ext, {'id': source}, fresh=False))), None)
        if match is None:
            with self.ext.cache_lock:
                accounts = copy.deepcopy((self.ext.live.get('agent-resume-bindings') or {}).get('attempts', []))
            account = next(((row, views) for row in reversed(accounts) if row.get('agent') == rid
                            and (views := remaining(self.ext, {'id':row['source']}, fresh=False))), None)
            if account is None:
                return []
            row, views = account
            source = row['source']
            details = {'text':'Details', 'command':'pi.resume.presentation.finish',
                       'args':{'attempt':row['attempt']}}
        else:
            job_id, source, views = match
            details = {'text':'Details', 'command':'agents.restart.report', 'args':{'job':job_id,'details':True}}
        count = len(views)
        short_count = str(count) if count < 10000 else 'Many'
        notice = str(count) + (' other pane still shows' if count == 1 else ' other panes still show') + ' the old agent. Check Details.'
        short = short_count + (' stale pane' if count == 1 else ' stale panes')
        fix = dict(details, text='Fix')
        return [{'id': 'agents:' + source + ':restart', 'type': 'text', 'focusable': True,
                 'display_hint': 'status', 'style': 'warn', 'text': short, 'short': short,
                 'actions': [fix], 'menu': [dict(details, label='Details')],
                 'expanded': False, 'children': [details, {'type': 'text', 'text': notice}]}]

    def pending_panel(self, rid):
        with self.lock:
            match = next(((job_id, copy.deepcopy(row)) for job_id, job in reversed(list(self.jobs.items()))
                          for row in job['agents'] if row['resource'] == rid and
                          (row.get('finish_host') or row.get('startup_terminal')
                           or row.get('binding_attempted') and not row.get('bound'))), None)
        if match is None:
            return None
        job_id, row = match
        if row.get('reconnection_unconfirmed'):
            items = [{'type':'text', 'text':row['final_message']},
                     {'text':'Open running agent', 'command':'agents.show', 'args':{'resource':row['running_agent']}},
                     {'text':'Details', 'command':'agents.restart.report', 'args':{'job':job_id,'details':True}}]
            return compact_panel({'job':job_id,'agents':[row]}, items)
        if row.get('startup_terminal'):
            items = [{'type': 'text', 'text': row['final_message'] + ' ' + row['next_step']}]
            if row.get('running_agent'):
                items.append({'text': 'Open running agent', 'command': 'agents.show',
                              'args': {'resource': row['running_agent']}})
        elif not row.get('finish_host'):
            items = [{'type': 'text', 'text': 'Reconnection is unconfirmed. Check the current pane.'}]
        else:
            items = [{'type': 'text', 'text': 'Restart not finished. The old agent stopped.'},
                     {'text': 'Finish restart', 'command': 'agents.restart.finish',
                      'args': {'job': job_id, 'resource': rid}}]
        items.append({'text': 'Details', 'command': 'agents.restart.report', 'args': {'job': job_id, 'details': True}})
        return compact_panel({'job':job_id,'agents':[row]}, items)

    def publish(self, job_id):
        with self.lock:
            job = copy.deepcopy(self.jobs[job_id])
        items = [{'type': 'text', 'style': 'dim', 'text': NOTICE_DETAILS}]
        for row in job['agents']:
            state = row['state']
            if row.get('notice'):
                items.append({'type': 'text', 'style': 'dim', 'text': row['notice']})
            if row.get('path') == LEGACY_PATH:
                items.append({'type': 'text', 'style': 'dim', 'text': LEGACY_DETAILS})
            elif row.get('path') == EXTERNAL_PATH:
                items.append({'type': 'text', 'style': 'dim', 'text': EXTERNAL_DETAILS})
            if row.get('reconnection_unconfirmed'):
                text = row['final_message']
            elif row.get('startup_terminal'):
                text = row['final_message'] + ' ' + row['next_step']
            elif row.get('finish_host'):
                text = 'Restart not finished. Finish to reconnect this pane.'
            elif state == 'restarted':
                text = 'Reconnected. Check startup details.' if row.get('setup_confirmed') is False else 'Restarted.'
            elif state == 'waiting':
                text = ("vqro can't confirm " + row['resource'] + ' is idle.' if row.get('human_available')
                        else 'Waiting for this turn to finish.')
            elif row.get('resumed') and not row.get('bound'):
                text = 'Reconnection is unconfirmed. Check the current pane.'
            elif row.get('stopped'):
                text = 'Old agent stopped; restart needs attention.'
            else:
                text = {'skipped': 'Not restarted.', 'cancelled': 'Cancelled.',
                        'restarting': 'Restarting.'}.get(state, 'Restart needs attention.')
            items.append({'type': 'text', 'text': row['label'] + ' — ' + text})
            if row.get('finish_host'):
                action = {'text': 'Finish restart', 'command': 'agents.restart.finish',
                          'args': {'job': job_id, 'resource': row['resource']}}
                items.append(action)
            card = self.pending_panel(row['resource'])
            if card is not None and isinstance(row.get('view'), str):
                entry = self.ext.entries.get('view/' + row['view'], {}).get('value', {})
                if entry.get('owner') == 'agents' and entry.get('resource') == row['resource'] and not entry.get('publication_paused'):
                    self.ext.publish(row['view'], card)
            if row.get('running_agent'):
                items.append({'text': 'Open running agent', 'command': 'agents.show',
                              'args': {'resource': row['running_agent']}})
            if row.get('reconnection_unconfirmed'):
                continue  # one primary action; internals use the shared Details view
            if row.get('path') == LEGACY_PATH:
                items.append({'type': 'text', 'style': 'warn', 'text': LEGACY_NOTICE})
            if state == 'waiting' and row.get('human_available') and job['state'] == 'confirmed':
                items.append({'text': HUMAN_CONFIRM, 'command': 'agents.restart.confirm_idle',
                              'args': {'job': job_id, 'resource': row['resource']}})
            if state == 'waiting':
                items.append({'text': 'Cancel waiting restart', 'command': 'agents.restart.cancel',
                              'args': {'job': job_id, 'resource': row['resource']}})
            if row.get('inbox_notice'):
                items.append({'type': 'text', 'style': 'warn', 'text': 'Inbox handover needs your confirmation. See Details.'})
                if 'pending' in row.get('inbox', {}) and not row.get('inbox_move_attempted'):
                    items.append({'text': 'Reconnect inbox', 'command': 'agents.restart.move_inbox',
                                  'args': {'job': job_id, 'resource': row['resource']}})
        items.append({'text': 'Details', 'command': 'agents.restart.report', 'args': {'job': job_id, 'details': True}})
        self.ext.publish('agents-restart-report', compact_panel(job, items))
        if self.publish_resource:
            for row in job['agents']:
                if row.get('remaining_views') and row.get('agent'):
                    try:
                        self.publish_resource(row['agent'])
                    except Exception as error:
                        self.ext.log('Restart pane status publication unconfirmed:', str(error))
        return job

    def publish_details(self, job_id):
        with self.lock:
            job = copy.deepcopy(self.jobs[job_id])
        waiting = sum(row['state'] == 'waiting' for row in job['agents'])
        items = [{'type': 'text', 'style': 'dim', 'text': NOTICE_DETAILS},
                 {'type':'text','text':str(waiting) + ' waiting; ' + str(sum(row['state'] == 'skipped' for row in job['agents'])) + ' skipped.'}]
        for row in job['agents']:
            items.append({'type': 'text', 'text': row['label'] + ' · ' + row['resource'] + ': ' + row['state']
                          + (' (' + row['path'] + ')' if row.get('path') else '')
                          + (' — ' + row['reason'] if row.get('reason') else '')})
            if row.get('pane_choice'):
                items.append({'type':'text','text':row['pane_choice']})
            if row.get('remaining_views'):
                items.append({'type': 'text', 'text': 'Panes still showing the old agent: ' + ', '.join(row['remaining_views'])})
            if 'stop_requested' in row or row.get('stopped'):
                items.append({'type': 'text', 'text': 'Stop reply: ' + row.get('stop_reply', 'not observed')
                    + '; old native exit: ' + ('observed ' + str(row.get('old_exit', {})) if row.get('stopped') else 'not confirmed')
                    + '; same-session readback: ' + ('confirmed' if row.get('resumed') else 'not confirmed')
                    + ('; shown panes: ' if row.get('unplaced_source') else '; original pane: ')
                    + ('bound' if row.get('bound') else 'unconfirmed' if row.get('binding_attempted') else 'not attempted')})
            if row.get('path')==LEGACY_PATH:
                items.append({'type':'text','style':'warn','text':LEGACY_NOTICE})
            if row['state']=='waiting' and row.get('human_available') and job['state']=='confirmed':
                items.append({'text':HUMAN_CONFIRM,'command':'agents.restart.confirm_idle',
                              'args':{'job':job_id,'resource':row['resource']}})
            if row.get('authorization'):
                authority=row['authorization']
                if authority['kind']=='human_confirmation':
                    when=time.strftime('%H:%M:%S %Z',time.localtime(authority['at_ms']/1000))
                    text='Human confirmation by '+authority['principal']+' at '+when+'; vqro did not prove native idle.'
                else:
                    text="The agent's bridge reported its turn finished with nothing queued; this coalesced report is not a native guard."
                items.append({'type':'text','text':text})
            if row.get('stop_actor'):
                items.append({'type':'text','text':'Stop dispatch service: '+row['stop_actor']+'; live principal/initiator forwarded.'})
            if row.get('forced_stop'):
                items.append({'type': 'text', 'style': 'warn', 'text': row['resource'] + ' was stopped forcibly; its saved session was kept.'})
                native_exit = row.get('native_exit') or {}
                text = ('Native exit: signal (signal number unavailable).' if 'code' in native_exit and native_exit['code'] is None
                        else 'Native exit code: ' + str(native_exit['code']) + '.' if 'code' in native_exit
                        else 'Native exit: observed; signal details unavailable.')
                items.append({'type': 'text', 'text': text})
            for key, label in (('startup', 'Original startup observation'), ('finish_observation', 'Latest finish observation')):
                if row.get(key):
                    items.append({'type': 'text', 'text': label + ': ' + str(row[key])})
            if row.get('setup_notice'):
                items.append({'type': 'text', 'style': 'warn', 'text': 'Startup setup: ' + row['setup_notice']})
            if 'configuration_carried' in row:
                items.append({'type':'text','text':'Verified restart configuration: '
                              + ('carried.' if row['configuration_carried'] else 'not carried (unconfirmed).')})
            if row.get('pane_placement'):
                items.append({'type':'text','text':'New pane placement: '+row['pane_placement']})
            if row.get('reconnection_details'):
                items.append({'type':'text','text':'Pane reconnection claim/attempt: '+str(row['reconnection_details'])})
            if row.get('model'):
                model = row['model']
                items.append({'type': 'text', 'text': 'Observed model: ' + str(model.get('provider')) + '/' + str(model.get('id'))
                    + '; thinking: ' + str(model.get('thinking')) + '; account context: ' + str(row.get('account'))})
            if row.get('notices'):
                notice = row['notices']
                items.append({'type':'text','text':'Protected notice continuity: ' + str(notice.get('state','unknown'))
                              + (' — ' + str(notice['reason']) if notice.get('reason') else '')})
            if row.get('finish_host') or row.get('finish_reservation'):
                items.append({'text': 'Finish this observed restart (no new spawn)', 'command': 'agents.restart.finish',
                              'args': {'job': job_id, 'resource': row['resource']}})
            if row.get('inbox_notice'):
                items.append({'type': 'text', 'style': 'warn', 'text': row['inbox_notice']})
                if 'pending' in row.get('inbox', {}) and not row.get('inbox_move_attempted'):
                    items.append({'text': 'Move ' + str(len(row['inbox']['pending'])) + ' pending messages to the restarted agent',
                                  'command': 'agents.restart.move_inbox', 'args': {'job': job_id, 'resource': row['resource']}})
            if row.get('inbox_error'):
                items.append({'type': 'text', 'style': 'warn', 'text': 'Inbox binding/move unconfirmed: ' + row['inbox_error']})
            if row['state'] == 'waiting':
                items.append({'text': 'Cancel waiting restart for ' + row['label'], 'command': 'agents.restart.cancel',
                              'args': {'job': job_id, 'resource': row['resource']}})
            elif row['state'] == 'restarting':
                items.append({'type': 'text', 'text': 'Native stop/resume may already be dispatched; cancellation cannot recall it.'})
        if waiting:
            items.append({'text': 'Cancel all waiting restarts', 'command': 'agents.restart.cancel', 'args': {'job': job_id}})
        with self.lock:
            others = [(key, other['state']) for key, other in self.jobs.items() if key != job_id]
        for key, state in others:
            items.append({'text': 'Another restart report (' + state + ')', 'command': 'agents.restart.report', 'args': {'job': key}})
        self.ext.publish('agents-restart-details', {'title': 'Restart details', 'items': items})
        return job

    def report(self, args):
        owner, principal = self.requester()
        job_id = args.get('job')
        if job_id is None:
            with self.lock:
                job_id = next((key for key, job in reversed(list(self.jobs.items()))
                               if principal == owner['value'] or job.get('requester', job['owner']['value']) == principal), None)
        if job_id not in self.jobs: raise VqroError('No restart report in this extension lifetime.', 'not_found')
        self.job_caller(job_id, owner_override=True)
        details = args.get('details') is True
        job = self.publish_details(job_id) if details else self.publish(job_id)
        # Tickets are launcher-local references, not a public report field.
        agents = [{key: value for key, value in row.items() if key not in ('ticket', 'inbox', 'inbox_before_stop', 'reservation', '_finish_revision')} for row in job['agents']]
        return {'job': job_id, 'agents': agents, 'client': {'popup': {
            'view': 'agents-restart-details' if details else 'agents-restart-report', 'width': 100 if details else 80}}}
