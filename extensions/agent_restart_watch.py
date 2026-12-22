"""Owned coalesced bridge-publication watches, never native-event queue proofs or snapshots."""
import copy
import time
from vqro_ext import VqroError


def facts(row):
    return (row.get('data') or {}).get('agent') or {}


def idle(row):
    native=facts(row)
    return (row.get('available') is True and row.get('state')=='live' and native.get('lifecycle')=='live'
            and native.get('state')=='idle' and native.get('queue')==[] and native.get('requests')==[])


def working(row):
    native = facts(row)
    status = row.get('status') or {}
    return (native.get('state') in ('running', 'working')
            or isinstance(status, dict) and status.get('state') in ('running', 'working'))


def human_available(row):
    return (row.get('available') is True and row.get('state') == 'live'
            and facts(row).get('lifecycle') == 'live' and not working(row))


def activity(row):
    native = facts(row)
    return {'status': copy.deepcopy(row.get('status')), 'incarnation': row.get('incarnation'),
            **{key: copy.deepcopy(native.get(key))
               for key in ('state', 'queue', 'requests', 'settled', 'lifecycle', 'session')}}


def identity(row):
    native=facts(row)
    return {**{key:copy.deepcopy(row.get(key)) for key in ('id','host','provider','instance','incarnation','principal')},
            **{key:copy.deepcopy(native.get(key)) for key in ('epoch','session','tool_principal','account')}}


class LegacyWatches:
    def __init__(self,parent):
        self.parent,self.ext,self.rows=parent,parent.ext,{}
        self.publications = {}  # live resource callbacks only, bounded by current resource IDs
        self.publication_events = {}  # core event sequence, never a cache-reload sequence
        self.activities = {rid: activity(row) for rid, row in self.ext.resources.items()}
        self.observation_generation = 0
        self.last_discontinuity_ns = time.monotonic_ns()  # observer startup is a new observation epoch
        self.was_degraded = bool(getattr(self.ext, 'degraded', None))

    def continuity_cut(self):
        degraded = bool(getattr(self.ext, 'degraded', None))
        if degraded != self.was_degraded:
            self.observation_generation += 1
            self.last_discontinuity_ns = time.monotonic_ns()
            self.was_degraded = degraded
        return self.observation_generation

    @staticmethod
    def lost(rid):
        return 'vqro lost track of ' + rid + ' after your confirmation; nothing stopped. Confirm again.'

    def generation(self,row):
        return row.get('provider_generation',(self.ext.providers.get(row.get('provider')) or {}).get('generation'))

    def arm(self,args):
        rid,reservation=args['resource'],args['reservation']
        row=self.ext.resources.get(rid,{})
        self.parent.leases.assert_restart_known(rid)
        generation = self.continuity_cut()
        if ('observation_generation' in args and (args['observation_generation'] != generation
                                                 or args.get('observation_instance') != self.parent.admission_instance)
                or 'clicked_at_ns' in args and self.last_discontinuity_ns >= args['clicked_at_ns']):
            raise VqroError(self.lost(rid), 'conflict')
        if ('publication' in args and args['publication'] != self.publications.get(rid, 0)
                or 'after_event_seq' in args and self.publication_events.get(rid, 0) > args['after_event_seq']):
            raise VqroError(rid + ' changed after your confirmation; nothing stopped. Confirm again.', 'conflict')
        if getattr(self.ext,'degraded',None):
            raise VqroError('Observation continuity is degraded; bridge-publication wait cannot be armed.','unavailable')
        if identity(row)!=args.get('identity'):
            raise VqroError('Agent identity changed before arming; nothing stopped.','conflict')
        after=args.get('after_seq')
        if type(after) is not int or not 0<=after<2**64:
            raise VqroError('Exact current-core settlement baseline required.','invalid')
        self.parent.reserve(rid,reservation)
        existing=self.rows.get(rid)
        if existing and existing['reservation']==reservation:
            return self.inspect(args)  # an ACK retry never takes a new snapshot baseline
        # The SDK snapshot callback runs before cache replacement. Once its
        # cache lock is released, seed non-publication metadata from this fully
        # replaced row; never count a cache load as an activity publication.
        self.activities[rid] = activity(row)
        seq=(facts(row).get('settled') or {}).get('seq',0)
        seq=max(seq if type(seq) is int else 0,after)
        self.rows[rid]={'resource':rid,'reservation':reservation,'identity':identity(row),
            'generation':self.generation(row),'core_epoch':self.ext.epoch,'last_seq':seq if type(seq) is int else 0,
            'settled_supported':(facts(row).get('caps',{}).get('agent.settled') or {}).get('v')==0,
            'state':'armed'}
        # Keep only current reservations; completed watches are not a second history store.
        for old,watch in list(self.rows.items()):
            if old!=rid and self.parent.reservations.get(old)!=watch['reservation']:
                self.rows.pop(old)
        return self.inspect(args)

    def inspect(self,args):
        row=self.rows.get(args['resource'])
        if not row or row['reservation']!=args.get('reservation'):
            raise VqroError('Bridge-publication watch is absent or superseded; nothing stopped.','conflict')
        return dict(copy.deepcopy(row), publication=self.publications.get(args['resource'], 0),
                    observation_generation=self.continuity_cut(), observation_instance=self.parent.admission_instance)

    def validate(self,watch):
        """Local-only final-cut check; caller holds cache -> admission locks."""
        if watch['state']=='stop_issued':
            raise VqroError('The one stop was already issued; outcome must be inspected, never repeated.','indeterminate',
                            data={'outcome':'indeterminate','sent':True})
        if watch['state'] not in ('observed','consumed'):
            raise VqroError(watch.get('reason','No live restart authorization remains.'),'conflict',data={'outcome':'rejected','sent':False})
        rid=watch['resource']; self.parent.leases.assert_restart_known(rid)
        row=self.ext.resources.get(rid,{})
        provider=self.ext.providers.get(watch['identity']['provider']) or {}
        seq=(facts(row).get('settled') or {}).get('seq')
        human = watch.get('kind') == 'human_confirmation'
        expected=watch.get('confirmed_seq') if human else (watch.get('settlement') or {}).get('seq')
        if human and (self.continuity_cut() != watch.get('confirmed_observation_generation')
                      or watch.get('confirmed_observation_instance') != self.parent.admission_instance):
            self.disarm(watch, self.lost(rid))
            raise VqroError(watch['reason'], 'conflict', data={'outcome': 'rejected', 'sent': False})
        if human and (activity(row) != watch.get('confirmed_activity')
                      or self.publications.get(rid, 0) != watch.get('confirmed_publication')):
            self.disarm(watch, rid + ' changed after your confirmation; nothing stopped. Confirm again.')
            raise VqroError(watch['reason'], 'conflict', data={'outcome': 'rejected', 'sent': False})
        if (getattr(self.ext,'degraded',None) or self.ext.epoch!=watch['core_epoch']
                or identity(row)!=watch['identity'] or self.generation(row)!=watch['generation']
                or provider.get('connected') is not True or provider.get('synced') is False
                or provider.get('generation')!=watch['generation'] or (not human and not idle(row)) or seq!=expected
                or self.parent.reservations.get(rid)!=watch['reservation']
                or watch['state']=='consumed' and (self.parent.block_owners.get(rid)!=watch['reservation'] or rid not in self.parent.blocked)
                or watch.get('kind')!='human_confirmation' and (facts(row).get('caps',{}).get('agent.settled') or {}).get('v')!=0):
            self.disarm(watch,'Agent identity, activity or observation continuity changed before stop')
            raise VqroError(watch['reason'],'conflict',data={'outcome':'rejected','sent':False})
        return row

    def disarm(self,row,reason):
        row.update(state='disarmed',reason=reason if reason.endswith('Confirm again.') else reason+'; restart disarmed, nothing retried.')
        self.parent.release(row['resource'],row['reservation'])

    def drained(self,rid):
        watch=self.rows.get(rid)
        if watch and watch['state']=='armed' and not watch.get('closing') and watch.pop('overlap',False):
            if self.parent.block_owners.get(rid)==watch['reservation']:
                self.parent.block_owners.pop(rid,None); self.parent.blocked.discard(rid)
            watch['reason']='Earlier owned input drained; sends reopened, waiting for a new bridge publication.'

    def observe(self,kind,data):
        self.continuity_cut()
        if kind in ('snapshot', 'missed', 'degraded'):
            self.observation_generation += 1
            self.last_discontinuity_ns = time.monotonic_ns()
        if kind == 'resource' and isinstance(data, dict) and isinstance(data.get('id'), str):
            rid = data['id']
            current = activity(data)
            if self.activities.get(rid) != current:
                self.publications[rid] = self.publications.get(rid, 0) + 1
                seq = getattr(self.ext, 'seq', None)
                self.publication_events[rid] = seq if type(seq) is int else self.publications[rid]
            self.activities[rid] = current
        elif kind in ('snapshot', 'missed'):
            self.publications = {key: value for key, value in self.publications.items() if key in self.ext.resources}
            self.publication_events = {key: value for key, value in self.publication_events.items() if key in self.ext.resources}
            self.activities = {rid: activity(row) for rid, row in self.ext.resources.items()}
        elif kind == 'resource.removed':
            rid = (data or {}).get('id', (data or {}).get('resource'))
            self.publications.pop(rid, None)
            self.publication_events.pop(rid, None)
            self.activities.pop(rid, None)
        for watch in list(self.rows.values()):
            if watch['state'] not in ('armed','observed','consumed'): continue
            rid=watch['resource']
            if kind in ('missed','snapshot','degraded') or watch['core_epoch']!=self.ext.epoch:
                self.disarm(watch, self.lost(rid) if watch.get('kind') == 'human_confirmation'
                            else 'SDK snapshot replaced the event cut' if kind == 'snapshot' else 'Event continuity was lost'); continue
            if kind=='provider':
                provider=self.ext.providers.get(watch['identity']['provider']) or {}
                if (provider.get('connected') is not True or provider.get('synced') is False or
                        provider.get('generation')!=watch['generation']):
                    self.disarm(watch,'Runtime disconnected or reconnected')
                continue
            if kind=='resource.removed' and (data or {}).get('id',(data or {}).get('resource'))==rid:
                self.disarm(watch,'Original agent was removed'); continue
            if kind!='resource' or not isinstance(data,dict) or data.get('id')!=rid: continue
            if identity(data)!=watch['identity'] or self.generation(data)!=watch['generation']:
                self.disarm(watch,'Agent identity or provider generation changed'); continue
            n=facts(data); event=n.get('settled') or {}; seq=event.get('seq')
            if watch['state'] in ('observed','consumed'):
                expected=watch.get('confirmed_seq') if watch.get('kind')=='human_confirmation' else watch['settlement']['seq']
                if watch.get('kind') == 'human_confirmation':
                    if (activity(data) != watch.get('confirmed_activity')
                            or self.publications.get(rid, 0) != watch.get('confirmed_publication')):
                        self.disarm(watch, rid + ' changed after your confirmation; nothing stopped. Confirm again.')
                elif seq!=expected or not idle(data):self.disarm(watch,'Activity changed after restart authorization')
                continue
            if not watch['settled_supported']: continue
            if not self.parent.in_flight.get(rid):self.drained(rid)
            if (n.get('caps',{}).get('agent.settled') or {}).get('v')!=0:
                self.disarm(watch,'Bridge settled-publication capability changed'); continue
            if type(seq) is not int or seq<=watch['last_seq']: continue
            if seq!=watch['last_seq']+1:
                self.disarm(watch,'Bridge settlement sequence has a gap'); continue
            watch['last_seq']=seq  # later empty snapshots of this event are not new transitions
            if (event.get('native')!='agent_settled' or event.get('state')!='idle'
                    or event.get('session')!=(n.get('session') or {}).get('id') or not idle(data)):
                continue
            run=event.get('run')
            if not isinstance(run,str) or not run or len(run)>128: continue
            observation={key:copy.deepcopy(event.get(key)) for key in ('seq','run','session','state','reason','native')}
            observation.update(queue=copy.deepcopy(n['queue']),requests=copy.deepcopy(n['requests']),
                               provider_generation=watch['generation'],source='coalesced_bridge_publication')
            # ONE live resource publication, not a native-edge-bound queue sample.
            # Under the shared admission lock, no held owned producer slips through.
            self.parent.block(rid,watch['reservation'])
            if self.parent.in_flight.get(rid,0):
                watch['reason']='Owned input overlaps this boundary; waiting for its reply to drain.'
                watch['overlap']=True
                continue
            watch.update(state='observed',settlement=observation)
            watch.pop('reason',None)
