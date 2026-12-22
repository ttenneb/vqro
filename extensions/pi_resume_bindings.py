"""Account resume presentation over the existing protected physical attempt.

No native authority lives here. Finish only reads whole-set proofs; it never
retries a presentation claim or write, and cannot consume a native launch slot.
"""
import copy
from agent_restart_watch import identity
from pi_restart_bindings import capture, guards, recover, validate, operations, proofs, readback, remaining
from vqro_ext import VqroError, command_payload

LIVE = 'agent-resume-bindings'


class ResumePresentations:
    def __init__(self, pi):
        self.pi, self.ext, self.physical = pi, pi.ext, pi.restarts.physical
        self.attempts = {}
        self.ext.command('pi.resume.presentation.finish', 'Read back account resume panes; never replay')(self.finish)
        # Live content is only a discovery/status hint. Authority is always read
        # from this extension's protected journal, including after launcher loss.
        self.ext.vqro.call('operational.register', {'name':'pi-restart'})
        self.physical.registered = True
        self.restore()

    def restore(self):
        after, revision = None, None
        while True:
            params = {'domain':'pi-restart','limit':64}
            if after:params.update(after=after, revision=revision)
            page = self.ext.vqro.call('operational.list', params)
            revision = page.get('revision')
            for item in page.get('entries', []):
                value = item['entry']['value']
                self.physical.index_account(item['key'], value)  # observation lookup, never dispatch ACK authority
                if value.get('purpose') == 'error_account' and (value.get('binding_observed') or value.get('binding_attempted')):
                    self.attempts[item['key']] = value
            after = page.get('next')
            if not after:break
        self.publish()

    def publish(self):
        self.ext.publish(LIVE, {'attempts':[
            {'attempt':key, 'source':value['source']['id'], 'agent':value['binding_agent']}
            for key,value in self.attempts.items()]})

    def pin(self, source):
        return guards(capture(self.ext, source))

    def plan(self, source, pinned):
        bindings = recover(self.ext, pinned)
        # Accounts carries no selected-view authority. Treat every existing
        # pane equally; the helper then preserves each pane's local metadata.
        plan = {'source':source, 'bindings':bindings, 'view':None}
        validate(self.ext, plan)
        return plan

    def prepare(self, context, token):
        source = context['source']
        key, entry = self.physical.read(source)
        value = entry['value'] if entry else {}
        if (value.get('purpose') != 'error_account' or value.get('account_claim') != token
                or value.get('source') != source or value.get('binding_observed') or value.get('binding_attempted')):
            raise VqroError('Account presentation source is changed or already attempted; no replay.', 'conflict')
        if 'bindings' not in value:
            # Existing unused-slot recovery has no earlier pane cut. Pin before
            # consuming its launch; this never upgrades an already-used slot.
            saved = self.physical.write(key, entry['version'], dict(value, bindings=self.pin(source)),
                                        'pi: pin account recovery presentations before launch')
            value = saved['value']
        plan = self.plan(source, value['bindings'])
        return key, plan

    def observe(self, context, token, key, plan, result, rid):
        """Observation is not dispatch authority; retain it even if planning refuses."""
        result.update(binding_attempt=key, bound=False, bindings_committed=False, presentation_confirmed=False)
        self.pi.restarts.binding_status(plan, result, fresh=False)
        current_key, entry = self.physical.read(context['source'])
        value = (entry or {}).get('value') or {}
        if (current_key != key or value.get('source') != context['source']
                or value.get('account_claim') != token or value.get('purpose') != 'error_account'
                or value.get('state') != 'attempted' or value.get('launch_claimed') is not True
                or value.get('bindings') != guards(plan['bindings'])
                or value.get('binding_observed') or value.get('binding_attempted')):
            raise VqroError('Account presentation observation changed; no panes reconnected.', 'conflict')
        value = dict(value, binding_observed=True, binding_agent=rid, binding_proofs=[], binding_preconditions=[])
        self.attempts[key] = value
        try:
            return self.physical.write(key, entry['version'], value, 'pi: retain account presentation observation; no dispatch authority')
        finally:
            self.publish()

    def presenter(self, context, metadata, token, key, plan, result):
        source = copy.deepcopy(context['source_observation'])
        claim = context['claim']
        def show(rid):
            if result.get('binding_attempt'):
                raise VqroError('Account presentation acknowledgement is uncertain; never repeat it.', 'indeterminate')
            observed = self.observe(context, token, key, plan, result, rid)
            # Scan before any successor/planning read can refuse. The live status
            # derives current bindings; the journal retains only discovery pins.
            self.pi.restarts.binding_status(plan, result)
            from accounts_pi import confirm_resume
            from agent_restore import launch_record
            resumed = self.pi.restarts.resource(rid)
            answer = {'outcome':'observed','agent':rid,'host':resumed['host']}
            checked = confirm_resume(self.ext, claim, source, claim, answer)
            # The shared operations preserve per-view holds and metadata. There
            # is no fresh canonical pane and no selected-pane unpause here.
            record = launch_record(self.ext, resumed, 'Pi resume', metadata)
            record.update(notice_parent=None, resume_current_model=True)
            ops, preconditions = [], []
            if plan['bindings']:
                view = next(iter(plan['bindings']))
                panel = dict(plan['bindings'][view]['view']['value'], resource=rid, agent_binding=True,
                             agent_notice=[{'type':'text','style':'warn','text':checked['notice']}])
                ops, preconditions = operations(self.ext, plan, record, panel)
                # Account switches never inject testing. Preserve each pinned
                # saved selection as intent; do not relabel it from this launch.
                from pi_testing import testing_enabled
                try:
                    global_testing = testing_enabled(self.ext)
                except VqroError:
                    global_testing = None  # An unavailable hint cannot veto observed native/binding evidence.
                for target, saved in plan['bindings'].items():
                    previous = (saved['record'] or {}).get('value', {})
                    for op in ops:
                        if op['key'] == 'doc/agent-restore/views/' + target:
                            if 'testing_enabled' in previous:
                                op['value']['testing_enabled'] = copy.deepcopy(previous['testing_enabled'])
                            else:
                                op['value'].pop('testing_enabled', None)
                        elif (op['key'] == 'view/' + target and global_testing
                              and previous.get('testing_enabled') is True):
                            op['value']['agent_notice'].append({'type': 'text', 'style': 'dim',
                                'text': 'Testing hooks are not restored on an account switch'})
            else:
                validate(self.ext, plan)
            current_key, entry = self.physical.read(context['source'])
            value = (entry or {}).get('value') or {}
            if (current_key != key or value.get('source') != context['source']
                    or value.get('account_claim') != token or value.get('purpose') != 'error_account'
                    or value.get('state') != 'attempted' or value.get('launch_claimed') is not True
                    or entry['version'] != observed['version'] or value != observed['value']
                    or value.get('bindings') != guards(plan['bindings']) or value.get('binding_attempted')):
                raise VqroError('Account presentation claim changed; no panes reconnected.', 'conflict')
            plan.update(binding_proofs=proofs(ops), binding_preconditions=preconditions)
            value = dict(value, binding_attempted=True, binding_agent=rid, binding_host=resumed['host'],
                         binding_successor=identity(resumed), binding_proofs=plan['binding_proofs'],
                         binding_preconditions=preconditions)
            result.update(binding_attempt=key, bound=False, bindings_committed=False)
            # Retain uncertainty BEFORE the RPC; only an acknowledged winner
            # can dispatch the workspace transaction, even in this process.
            self.attempts[key] = value
            self.publish()
            self.physical.write(key, entry['version'], value, 'pi: claim account resume presentation once')
            try:
                if ops:self.ext.apply(ops, 'pi: account resume in all agent panes', preconditions=preconditions)
            except Exception:
                if not readback(self.ext, plan):raise
            result['bindings_committed'] = True
            self.pi.restarts.binding_status(plan, result)
            result['presentation_confirmed'] = result['bound']
            self.publish()
            return {}
        return show

    def finish(self, args):
        try:
            result = self.readback(args)
        except VqroError:
            result = {'available':False}
        if result.get('available') is False:
            text = 'Details are no longer available. Use Restart to reconnect the remaining panes.'
        else:
            text = result.get('binding_notice') or ('All its panes now show the resumed agent.' if result['bound'] else
                                                   'These panes may still show the old agent. Nothing was resent or retried.')
        items = [{'type':'text','text':text}]
        if result.get('remaining_views'):
            items.append({'type':'text','text':'Panes still showing the old agent: ' + ', '.join(result['remaining_views'])})
        self.ext.publish('pi-resume-presentation-details', {'title':'Account resume details','items':items})
        return dict(result,client={'popup':{'view':'pi-resume-presentation-details','width':76}})

    def readback(self, args):
        self.pi.restarts.owner()
        args = command_payload(args)
        if not isinstance(args,dict) or set(args) != {'attempt'} or not isinstance(args['attempt'],str):
            raise VqroError('Only the protected account presentation attempt is accepted.', 'invalid')
        saved = self.ext.vqro.call('operational.get', {'domain':'pi-restart','key':args['attempt']})
        value = ((saved or {}).get('entry') or {}).get('value') or {}
        if (saved.get('epoch') != self.ext.epoch or value.get('core_epoch') != self.ext.epoch
                or value.get('purpose') != 'error_account' or not (value.get('binding_observed') or value.get('binding_attempted'))
                or self.physical.key(value['source']) != args['attempt']):
            raise VqroError('Protected account presentation evidence is unavailable.', 'conflict')
        plan = {'source':value['source'], 'bindings':recover(self.ext, value['bindings']),
                'binding_proofs':value['binding_proofs'], 'binding_preconditions':value['binding_preconditions']}
        result = {'binding_attempt':args['attempt'], 'agent':value['binding_agent'],
                  'bindings_committed':bool(value.get('binding_attempted')) and (readback(self.ext, plan) if plan['bindings'] else True),
                  'bound':False}
        self.pi.restarts.binding_status(plan, result)
        self.attempts[args['attempt']] = value
        self.publish()
        return result
