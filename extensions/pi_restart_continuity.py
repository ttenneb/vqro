"""Trusted Pi-side composition of the protected notice restart protocol.

No owner proof is retained, no spawn occurs here, and no ordinary launch receipt
is fabricated. Only the shared launch's immediate callback supplies the witness.
"""
import copy
import uuid
from vqro_ext import VqroError


class PiRestartContinuity:
    def __init__(self, flow):
        self.flow, self.ext = flow, flow.ext

    def operation(self, action, args):
        window = self.ext.invoke('coordination.inbox.window', {})
        op = window['epoch'] + ':pi-restart:' + uuid.uuid4().hex
        return self.ext.invoke('coordination.notice.restart.' + action, dict(args, op=op))

    def get(self, **args):
        return self.ext.invoke('coordination.notice.restart.get', args)

    @staticmethod
    def guard(plan):
        source = plan['source']
        return {'provider': source['provider'], 'instance': source['instance'],
                'incarnation': source.get('incarnation') or '',
                'principal': source.get('principal') or source['tool_principal'], 'host': source['host'],
                'epoch': source['epoch'], 'session': source['session']['id']}

    def authorize(self, args):
        if set(args) != {'ticket'}:
            raise VqroError('Restart authorization accepts only its prepared ticket.', 'invalid')
        ticket = args['ticket']
        plan, _ = self.flow.current(ticket)
        self.flow.requester(plan)  # never a waiting worker / copied callback identity
        with self.flow.lock:
            saved = self.flow.tickets.get(ticket)
            if saved is None or saved['state'] != 'prepared':
                raise VqroError('Restart cancelled before authorization; nothing stopped.', 'conflict')
            if saved.get('continuity_intent'):
                return {'state': 'authorized', 'ticket': ticket}
            authorization = saved.get('continuity_authorization')
            if authorization:
                if isinstance(authorization.get('intent'), str):
                    # A refreshed local alias reuses the acknowledged intent;
                    # this receipt is metadata, never retained owner authority.
                    saved['continuity_intent'] = authorization['intent']
                    return {'state': 'authorized', 'ticket': ticket}
                raise VqroError('Restart authorization is running or unconfirmed; do not repeat it.', 'conflict')
            # Exactly one protected prepare per ticket. Keep this fence after
            # an uncertain reply: retrying could create an untracked intent.
            # No callback/owner proof is retained, and no RPC holds this lock.
            saved['continuity_authorization'] = {'state': 'preparing'}
        physical = self.flow.claim(plan)
        with self.flow.lock:
            saved = self.flow.tickets.get(ticket)
            retained = saved is not None and saved['state'] == 'prepared'
            if retained:
                saved['physical_claim'] = copy.deepcopy(physical)
        if not retained:
            self.flow.physical.cancel(physical)
            raise VqroError('Restart cancelled before authorization; nothing dispatched.', 'conflict')
        guard = self.guard(plan)
        answer = self.operation('prepare', {'source': plan['source']['id'], 'attempt': ticket,
                                          'launcher': 'pi', 'guard': guard,
                                          **({'authority': copy.deepcopy(plan['requester_authority'])}
                                             if plan.get('requester_authority') else {})})
        if (answer.get('state') != 'prepared' or not isinstance(answer.get('intent'), str)
                or answer.get('source') != plan['source']['id'] or answer.get('attempt') != ticket
                or answer.get('guard') != guard):
            raise VqroError('Protected restart authorization did not match the confirmed source; nothing stopped.', 'indeterminate')
        with self.flow.lock:
            saved = self.flow.tickets.get(ticket)
            retained = saved is not None and saved['state'] == 'prepared'
            if retained:
                saved['continuity_authorization'] = {'state': 'prepared', 'intent': answer['intent']}
                saved['continuity_intent'] = answer['intent']
        if not retained:
            # The late reply positively identifies unconsumed metadata. Cancel
            # it as the verified launcher (no owner grant needed), outside the
            # ticket lock. Never reserve, stop or reconstruct a lost ticket.
            self.operation('cancel', {'intent': answer['intent']})
            self.flow.physical.cancel(physical)
            raise VqroError('Restart cancelled while authorization was recorded; nothing stopped.', 'conflict')
        return {'state': 'authorized', 'ticket': ticket}

    def reserve(self, plan):
        intent = plan['continuity_intent']
        answer = self.operation('reserve', {'intent': intent})
        reservation = answer.get('reservation')
        if answer.get('state') != 'reserved' or not isinstance(reservation, str):
            raise VqroError('Exact notice relation reservation is unconfirmed; nothing stopped.', 'indeterminate')
        plan['continuity_reservation'] = reservation
        record = self.get(reservation=reservation)
        if (record.get('intent') != intent or record.get('attempt') != plan['ticket']
                or record.get('source', {}).get('id') != plan['source']['id']
                or record.get('pin', {}).get('epoch') != plan['source']['epoch']
                or record.get('pin', {}).get('session') != plan['source']['session']['id']):
            raise VqroError('Protected reservation did not bind this restart attempt.', 'conflict')
        return {'state': 'reserved', 'reservation': reservation, 'relations': answer.get('relations')}

    def stop_admitted(self, plan):
        answer = self.operation('stop_admitted', {'reservation': plan['continuity_reservation']})
        if answer.get('state') != 'stopping':
            raise VqroError('Protected stop admission is unconfirmed; nothing stopped.', 'indeterminate')

    def witness(self, plan, spawn):
        if spawn.get('outcome') != 'observed' or not isinstance(spawn.get('effect'), str):
            raise VqroError('Only the immediate observed spawn reply can witness restart.', 'indeterminate')
        return self.operation('spawn_observed', {'reservation': plan['continuity_reservation'],
            'spawn': spawn['resource']['id'], 'effect': spawn['effect']})

    def attest(self, plan, resumed):
        reservation = plan['continuity_reservation']
        record = self.get(reservation=reservation)
        if record.get('state') == 'active':
            if record.get('successor', {}).get('id') != resumed['id']:
                raise VqroError('An already active successor is not this observed agent.', 'conflict')
            return {'state': 'active', 'reservation': reservation, 'lineage': record['lineage']}
        answer = self.operation('attest', {'reservation': reservation, 'child': resumed['id']})
        if answer.get('state') != 'active':
            raise VqroError('Notice successor activation is unconfirmed; no attestation retry.', 'indeterminate')
        return answer

    def recover(self, args):
        if set(args) != {'reservation'}:
            raise VqroError('Recovery accepts only the protected observed restart reservation.', 'invalid')
        reservation = args['reservation']
        record = self.get(reservation=reservation)
        from agent_restart_caller import requester
        authority = record.get('authority') or {}
        if authority.get('kind') == 'launching_principal':
            expected_requester = authority.get('principal')
            if not isinstance(expected_requester, str) or not expected_requester:
                raise VqroError('Protected launcher recovery principal is unavailable.', 'forbidden')
            owner, principal = requester(self.ext, expected_requester, owner_override=True)
        else:
            owner = self.flow.owner()  # v1/compact audits retain their owner-only recovery
            principal = expected_requester = owner['value']
        if record.get('state') == 'cancelled':
            # Compact final audit has no executable source pin. Its protected
            # cancelled state is inspection-only, not a new native action.
            return {'state':'skipped','resource':record.get('source_id') or (record.get('source') or {}).get('id'),
                    'stop_requested':False,'notices':{'state':'cancelled','reservation':reservation},
                    'reason':'Protected no-effect restart was already cancelled; nothing replayed.'}
        descriptor = record['source']
        key = self.flow.attempt_key(descriptor)
        saved = self.ext.vqro.call('operational.get', {'domain':'pi-restart','key':key})
        if saved.get('epoch') != self.ext.epoch:
            raise VqroError('Protected Pi readback expectations belong to another core epoch.', 'conflict')
        journal = ((saved.get('entry') or {}).get('value') or {})
        paused_recovery = journal.get('purpose') == 'paused_restore_recovery'
        proof = journal.get('paused_restore_recovery')
        if paused_recovery or proof is not None:
            if (not self.flow.valid_paused_recovery(journal, self.ext.epoch)
                    or journal.get('owner') != owner or authority.get('kind') == 'launching_principal'
                    or journal.get('requester_authority') or expected_requester != owner['value']
                    or journal.get('requester', owner['value']) != owner['value']):
                raise VqroError('Protected owner paused-recovery purpose/proof changed; nothing repeated.', 'conflict')
            if journal.get('binding_acknowledged') is True:
                versions = journal.get('binding_ack_versions')
                keys = [row.get('key') for row in journal.get('binding_proofs', [])]
                if (not isinstance(versions, dict) or not keys
                        or any(type(versions.get(key)) is not int or versions[key] <= 0 for key in keys)):
                    raise VqroError('Protected paused-recovery binding ACK is incomplete; nothing repeated.', 'conflict')
        if authority.get('kind') == 'launching_principal' and (
                journal.get('requester') != expected_requester or journal.get('requester_authority') != authority
                or journal.get('owner') != owner):
            raise VqroError('Protected launcher recovery scope or owner changed; nothing replayed.', 'conflict')
        expected = journal.get('source') or {}
        if (journal.get('state') not in ('attempted', 'rejected') or journal.get('continuity_reservation') != reservation
                or journal.get('continuity_intent') != record['intent'] or journal.get('ticket') != record['attempt']
                or any(expected.get(name) != descriptor[name] for name in ('id','provider','instance','incarnation'))
                or expected.get('host') != record['source']['host']['id']
                or expected.get('tool_principal') != descriptor['principal']
                or (expected.get('session') or {}).get('id') != record['pin']['session']):
            raise VqroError('No matching protected Pi restart journal; mutable restore metadata is not authority.', 'conflict')
        if journal['state'] == 'rejected':
            if record['state'] in ('reserved', 'stopping'):
                cleaned = self.operation('cancel', {'reservation':reservation,'no_effect':{'outcome':'rejected'}})
            elif record['state'] == 'cancelled':
                cleaned = {'state':'cancelled','reservation':reservation}
            else:
                raise VqroError('No-effect journal conflicts with a witnessed successor; inspect without replay.', 'conflict')
            return {'state':'skipped','resource':descriptor['id'],'stop_requested':False,'notices':cleaned,
                    'reason':'Not restarted; exact hold cleanup confirmed from the protected positive no-effect journal.'}
        if record.get('state') not in ('witnessed', 'active') or not record.get('witness'):
            raise VqroError('No immediate local spawn witness exists; never reconstruct it or respawn.', 'indeterminate')
        host = record['witness']['host']
        rows = self.ext.vqro.call('resource.list', {'host':host}).get('resources', [])
        live = [row for row in rows if row.get('kind') == 'agent' and row.get('available') is True
                and row.get('state') == 'live' and (row.get('data') or {}).get('agent', {}).get('lifecycle') == 'live']
        if len(live) != 1:
            raise VqroError('The witnessed host has no unique live successor yet; no spawn is replayed.', 'unavailable')
        source = {name:copy.deepcopy(expected.get(name)) for name in ('id','host','provider','instance','incarnation','principal')}
        source['data'] = {'agent':{name:copy.deepcopy(expected.get(name)) for name in ('epoch','session','tool_principal','account')}}
        view = journal['view']
        prefix = 'doc/agent-restore/views/'
        binding = self.ext.vqro.call('workspace.get', {'key':'view/'+view})
        restored = self.ext.vqro.call('workspace.get', {'key':prefix+view})
        # Presentation is not notice authority. If a human changed it, retain the
        # original CAS expectations so complete() cannot overwrite that change.
        plan = {'source':expected,'view':view,'owner':owner,'ticket':journal['ticket'],
                'requester':expected_requester,
                'requester_authority':copy.deepcopy(authority) if authority.get('kind') == 'launching_principal' else None,
                'owner_recovery':principal == owner['value'] and principal != expected_requester,
                'unplaced_source':journal.get('unplaced_source', False),
                'canonical_restore':journal.get('canonical_restore', False),
                'canonical_source':copy.deepcopy(journal.get('canonical_source')),
                **({'paused_restore_recovery': copy.deepcopy(journal['paused_restore_recovery'])}
                   if journal.get('paused_restore_recovery') else {}),
                'continuity_intent':record['intent'],'continuity_reservation':reservation,
                'record':copy.deepcopy((restored or {}).get('value') or {}),
                'entries':{'view/'+view:{'version':journal['binding_version'],'value':copy.deepcopy((binding or {}).get('value') or {})},
                           prefix+view:{'version':journal['restore_version'],'value':copy.deepcopy((restored or {}).get('value') or {})}}}
        from pi_restart_bindings import recover
        if 'bindings' in journal:
            plan['bindings'] = recover(self.ext, journal['bindings'])
        for field in ('binding_proofs', 'binding_preconditions'):
            if field in journal:
                plan[field] = copy.deepcopy(journal[field])
        # The journal is protected Pi attempt data, not a caller label or mutable
        # launch record. Carry only its verified public binding references.
        from agent_restore import account_observation, binding_conflicts
        if 'effective_account' in journal:
            plan['record'].update(account=copy.deepcopy(journal['effective_account']), account_unknown=False,
                                  account_observation=copy.deepcopy(journal.get('effective_account_observation')),
                                  session=copy.deepcopy(expected['session']),
                                  model=copy.deepcopy(expected['session']['model']))
        elif binding_conflicts(plan['record'].get('account'), account_observation(source)):
            raise VqroError('Verified current account binding is absent from this older attempt; inspect the running agent.', 'indeterminate')
        if journal.get('purpose') == 'manual_account':
            for name in ('manual_account','expected_model','expected_account_observation'):
                if not isinstance(journal.get(name), dict):
                    raise VqroError('Protected manual account expectations are incomplete; inspect the running agent.', 'indeterminate')
                plan[name] = copy.deepcopy(journal[name])
            plan['record']['model'] = copy.deepcopy(plan['expected_model'])
        already_bound = self.flow.binding_readback(plan, live[0]['id'], host,
                                                  (live[0].get('data') or {}).get('agent', {}).get('session'))
        result = {'state':'failed','resource':expected['id'],'view':view,'host':host,'agent':live[0]['id'],
                  'stopped':True,'resumed':False,'bound':False,'bindings_committed':already_bound,
                  'path':journal.get('path','observed prior restart'),
                  'old_exit_evidence':'protected local spawn witness after the original exit gate',
                  'binding_attempted':journal.get('binding_attempted') is True}
        if plan.get('paused_restore_recovery'):
            proof = plan['paused_restore_recovery']
            if (not isinstance(proof, dict) or proof.get('core_epoch') != self.ext.epoch
                    or proof.get('view') != view or proof.get('binding_version') != journal['binding_version']
                    or proof.get('restore_version') != journal['restore_version']
                    or expected_requester != owner['value']):
                raise VqroError('Protected owner paused-recovery proof is incomplete; nothing repeated.', 'conflict')
            result.update(paused_restore_recovery=True,
                          binding_acknowledged=journal.get('binding_acknowledged') is True)
            if result['binding_acknowledged'] is not True:
                result['bindings_committed'] = False  # readback is not an acknowledged recovery handoff
        if plan.get('canonical_restore'):
            result['configuration_carried'] = already_bound
        if journal.get('unplaced_source'):
            result.update(unplaced_source=True, running_agent=live[0]['id'], pane_placement='offered')
        elif journal.get('open_pane'):
            from pi_restart import NOTICE
            # The previous launcher may have attempted placement before losing
            # its reply. Recover binding/readback, never repeat that UI effect.
            result.update(pane_placement='unconfirmed', notice=NOTICE +
                          ' Previous pane placement is unconfirmed and not replayed; inspect the bound agent view.')
        try:
            if already_bound:
                self.flow.binding_status(plan, result)
            self.flow.complete(plan, source, {'outcome':'observed','host':host,'agent':live[0]['id'],'ready':True}, result)
            result['account'] = journal.get('account_label', 'see verified public account binding')
        except Exception as error:
            result.update(state='failed',reason=str(error),error=getattr(error,'kind','unknown'))
            if getattr(error, 'kind', None) == 'busy' and (not result.get('binding_attempted') or result.get('bindings_committed')):
                # A pure observation is not a final failed attempt. Retain the
                # protected route (also after launcher loss), never a new spawn.
                result.update(state='pending', finish_reservation=reservation,
                              reason='The replacement is busy. Finish restart after its current turn.')
        return self.flow.presentation_outcome(result)

    def cancel(self, plan):
        intent_id = plan.get('continuity_intent') or (plan.get('continuity_authorization') or {}).get('intent')
        if not intent_id:
            return {'state': 'not reserved'}
        reservation = plan.get('continuity_reservation')
        if not reservation:
            intent = self.get(intent=intent_id)
            reservation = intent.get('reservation')
        if reservation:
            record = self.get(reservation=reservation)
            if record.get('intent') != intent_id or record.get('attempt') != plan['ticket']:
                raise VqroError('Cancellation does not own this exact continuity attempt.', 'conflict')
            return self.operation('cancel', {'reservation': reservation, 'no_effect': {'outcome': 'rejected'}})
        return self.operation('cancel', {'intent': intent_id})
