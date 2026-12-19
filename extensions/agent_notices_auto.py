"""Default-on notice policy over recorded parents. Recovery creates baselines, never sends.

Only owner actions call allow_parent(). Automatic reconciliation is read-only
apart from ephemeral arms and live status; it cannot issue grants or replay work.
"""
import copy
import json
from vqro_ext import VqroError
from agent_notices_setup import CONFIG, RESTORE, allow_parent, direct_caller, is_owner


class AutomaticNotices:
    def __init__(self, service):
        self.service, self.ext = service, service.ext
        self.states, self.signatures = {}, {}
        self.last_publication, self.publish_failed = None, False
        for name in ('setup', 'toggle', 'allow'):
            self.ext.command('agent-notices.' + name, 'Parent runtime notices: ' + name)(getattr(self, name))

    def log(self, *args):
        log = getattr(self.ext, 'log', None)
        if log:
            log('agent-notices:', *args)

    def start(self):
        self.ext.contribute({'view/agent-notices': {'kind': 'panel', 'title': 'Parent runtime notices', 'items': []}})
        self.reconcile('restart baseline', force=True)

    def routes(self, resources, entries):
        routes = {}
        records = [(key[len(RESTORE):], row['value']) for key, row in entries.items()
                   if key.startswith(RESTORE) and isinstance(row.get('value'), dict)]
        records.sort()
        for rid in sorted(resources)[:32]:
            bound = [(view, record) for view, record in records if record.get('resource') == rid]
            # Multiple conflicting records are not a guessed canonical parent.
            unique = len(bound) == 1
            key, record = bound[0] if unique else ('resource-' + rid, {})
            membership = (entries.get('doc/agents/members/' + rid) or {}).get('value') or {}
            parent = membership.get('reports_to')
            descriptor = record.get('notice_parent')
            if not parent and isinstance(descriptor, dict):
                parent = descriptor.get('agent')
                if descriptor.get('view'):
                    replacement = (entries.get(RESTORE + descriptor['view']) or {}).get('value') or {}
                    if replacement:
                        parent = replacement.get('resource')
            preference = (entries.get(CONFIG + key) or {}).get('value') or {}
            routes[rid] = {'key': key, 'parent': parent, 'enabled': preference.get('enabled', True) is not False,
                           'recorded': bool(parent), 'ambiguous': len(bound) > 1,
                           'version': (entries.get(CONFIG + key) or {}).get('version', 0)}
        return routes

    def authorized(self, rid, route, resources, entries):
        if route.get('parent'):
            self.service.authorize(route['parent'], resources, entries)
        else:
            caller = direct_caller(self.ext)
            if not caller or caller != (entries.get('doc/principals/owner') or {}).get('value'):
                raise VqroError('only owner or recorded parent may change notices', 'forbidden')

    def setup(self, args):
        rid = args.get('resource')
        with self.service.lock:
            # A read does not advance the SDK watermark. Check the just-recorded
            # launch parent before a snapshot can baseline unrelated sources.
            resources, entries = self.service.capture()
            view = args.get('view', 'agents-' + str(rid))
            saved = self.ext.vqro.call('workspace.get', {'key': RESTORE + view})
            if saved and isinstance(saved.get('value'), dict) and saved['value'].get('resource') == rid:
                entries[RESTORE + view] = saved
            member = self.ext.vqro.call('workspace.get', {'key': 'doc/agents/members/' + str(rid)})
            if member:
                entries['doc/agents/members/' + rid] = member
            # Source may not have reached this extension's inventory yet, but its
            # parent's identity must already be uniquely evidenced or owner-bound.
            routes = self.routes(dict(resources, **({rid: {'id': rid}} if isinstance(rid, str) else {})), entries)
            route = routes.get(rid, {'parent': None})
            self.authorized(rid, route, resources, entries)
            self.service.refresh_cut()
            self.reconcile('launch baseline', force=True, only=rid)
            return self.detail(rid)

    def toggle(self, args):
        rid = args.get('resource')
        with self.service.lock:
            resources, entries = self.service.capture()
            route = self.routes(resources, entries).get(rid)
            if route is None:
                raise VqroError('agent notice capacity or resource unavailable', 'unavailable')
            self.authorized(rid, route, resources, entries)
            resources, entries = self.service.refresh_cut()
            route = self.routes(resources, entries).get(rid)
            if route is None:
                raise VqroError('agent changed before toggle', 'conflict')
            self.authorized(rid, route, resources, entries)
            enabled = args.get('value', not route['enabled'])
            if type(enabled) is not bool:
                raise VqroError('notice toggle value must be boolean', 'invalid')
            key = CONFIG + route['key']
            if route['version'] == 0 and len([k for k in entries if k.startswith(CONFIG)]) >= 32:
                raise VqroError('notice preference capacity reached', 'overloaded')
            if enabled != route['enabled'] or route['version'] == 0:
                value = {'enabled': enabled}
                self.ext.apply([{'op': 'set', 'key': key, 'expect': route['version'], 'value': value}],
                               'agent-notices: Notify parent when idle ' + ('on' if enabled else 'off'))
                # Confirmed local adoption before the corresponding SDK event.
                with self.ext.cache_lock:
                    self.ext.entries[key] = {'version': route['version'] + 1, 'value': value}
            self.service.arms.pop(rid, None)
            self.service.queue = type(self.service.queue)(job for job in self.service.queue if job[0] != rid)
            self.reconcile('explicit toggle baseline', force=True, only=rid)
            return self.detail(rid)

    def allow(self, args):
        if not is_owner(self.ext):
            raise VqroError('Allow notices is owner-only', 'no_grant')
        with self.service.lock:
            resources, entries = self.service.refresh_cut()
            route = self.routes(resources, entries).get(args.get('resource'))
            if not route or not route.get('parent'):
                raise VqroError('no recorded parent; no grant created', 'not_found')
            result = allow_parent(self.ext, route['parent'])  # one isolated, owner-authorized grant source
            self.service.refresh_cut()
            self.reconcile('owner Allow baseline', force=True, only=args['resource'])
            return dict(self.detail(args['resource']), permission=result)

    def detail(self, rid):
        result = copy.deepcopy(self.states.get(rid, {'state': 'not set up', 'reason': 'no recorded parent or notice capacity reached',
                                                    'enabled': True}))
        arm = self.service.arms.get(rid)
        if arm and arm.get('automatic') and not arm.get('active') and result.get('enabled'):
            outcome = arm.get('outcome')
            gap = 'gap' in str(outcome)
            result.update(state='skipped: gap' if gap else 'not set up', reason=str(outcome)[:512])
        return result

    def publish(self):
        publish = getattr(self.ext, 'publish', None)
        if publish:
            content = {'data': {'default': True, 'agents': {rid: self.detail(rid) for rid in self.states}},
                       'items': [{'type': 'text', 'text': 'Runtime settlement observations; never work completion.'}]}
            if content == self.last_publication:
                return
            try:
                publish('agent-notices', content)
                self.last_publication, self.publish_failed = content, False
            except Exception:
                if not self.publish_failed:
                    self.log('live notice status unavailable; native delivery unchanged')
                self.publish_failed = True

    def reconcile(self, reason, *, force=False, only=None):
        # Called only at startup, a real event or an explicit owner/parent action.
        # No timer, grant creation, native operation or replay is performed here.
        from agent_notices import pin
        with self.service.lock:
            if getattr(self.ext, 'degraded', None):
                self.service.skip_gap()
                self.publish()
                return
            resources, entries = self.service.capture()
            routes = self.routes(resources, entries)
            for rid in list(self.signatures):
                if rid not in routes:
                    arm = self.service.arms.get(rid)
                    if arm and arm.get('automatic'):
                        self.service.arms.pop(rid, None)
                    self.signatures.pop(rid, None)
                    self.states.pop(rid, None)
            for rid, route in routes.items():
                arm = self.service.arms.get(rid)
                if arm and not arm.get('automatic'):
                    continue  # explicit manual arms retain their own original contract
                parent = route.get('parent')
                try:
                    identity = (pin(resources.get(rid, {})), pin(resources.get(parent, {})))
                except VqroError:
                    identity = tuple((r.get('available'), r.get('_notice_provider_connected'), r.get('_notice_provider_generation'),
                                      ((r.get('data') or {}).get('agent') or {}).get('epoch'),
                                      (((r.get('data') or {}).get('agent') or {}).get('session') or {}).get('id'))
                                     for r in (resources.get(rid, {}), resources.get(parent, {})))
                grants = [(key, row.get('version'), row.get('value')) for key, row in entries.items()
                          if key.startswith('doc/agents/grants/') and isinstance(row.get('value'), dict)
                          and row['value'].get('on') == 'agent:' + str(parent)]
                signature = json.dumps([route, identity, sorted(grants)], sort_keys=True, default=str)
                transition_gap = arm and not arm.get('active') and isinstance(arm.get('outcome'), str) and 'transition gap' in arm['outcome']
                reset = force and (only is None or only == rid)
                if not reset and not transition_gap and self.signatures.get(rid) == signature:
                    continue  # especially: no re-arm/retry after a failed send on the same identity
                self.signatures[rid] = signature
                self.service.queue = type(self.service.queue)(job for job in self.service.queue if job[0] != rid)
                self.service.arms.pop(rid, None)
                state = {'enabled': route['enabled'], 'parent': parent, 'state': 'not set up', 'reason': 'no recorded parent'}
                try:
                    if not route['enabled']:
                        state.update(state='off', reason='off')
                    elif route['ambiguous']:
                        state['reason'] = 'ambiguous launch records; no parent guessed'
                    elif not parent:
                        pass
                    else:
                        target = resources.get(parent, {})
                        native = (target.get('data') or {}).get('agent') or {}
                        self.service.activate({'agent': rid, 'to': {'agent': parent, 'incarnation': target.get('incarnation', ''),
                                                                  'session': (native.get('session') or {}).get('id')}}, resources, entries)
                        self.service.arms[rid]['automatic'] = True
                        state.update(state='armed', reason='baseline; no replay', after_seq=self.service.arms[rid]['seq'])
                        if 'gap' in reason or transition_gap:
                            state['skipped'] = 'gap'
                        self.log('auto-arm baseline', rid, 'parent', parent, reason, 'after_seq', state['after_seq'])
                except VqroError as error:
                    state['reason'] = ('notices to ' + str(parent) + ' not allowed yet' if error.kind == 'no_grant'
                                       else str(error)[:256])
                    state['allow'] = error.kind == 'no_grant'
                self.states[rid] = state
                if state['state'] != 'armed':
                    self.log(rid, state['state'] + ': ' + state['reason'])
            self.publish()
