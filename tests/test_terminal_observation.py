"""Explicit SDK opt-in, no inherited authority, and pre-dispatch-only shell choice."""
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from vqro_ext import Vqro, VqroError, observation_hello, observation_verified, spawn_shell, _resend_safe


def verified():
    return {'provides':['ability/vqro.terminal-observation@1'], 'observation':dict(
        verified=True, resource='r1', provider='fixture', terminal_incarnation='opaque-terminal', context_id='opaque-context', epoch='epoch')}


class ObservationSDK(unittest.TestCase):
    def test_helper_is_inert_without_both_explicit_environment_values(self):
        for env in ({}, {'VQRO_SOCKET':'endpoint'}, {'VQRO_OBSERVATION_CONTEXT':'proof'}):
            with patch.dict(os.environ, env, clear=True):
                self.assertIsNone(observation_hello())

    def test_helper_never_adopts_inherited_owner_supervisor_or_host(self):
        env = {'VQRO_SOCKET':'endpoint', 'VQRO_OBSERVATION_CONTEXT':'proof', 'VQRO_PRINCIPAL':'owner',
               'VQRO_EXTENSION':'extension', 'VQRO_EXTENSION_TOKEN':'supervisor', 'VQRO_HOST_CONTEXT':'host'}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(observation_hello({'client':'observer'}), {'client':'observer','observation_context':'proof'})
            for key in ('identity','host_context','extension','extension_token','bridge_token','token','resume_token'):
                self.assertIsNone(observation_hello({key:'mixed'}))

    def test_old_partial_and_truthy_not_boolean_hello_are_not_verification(self):
        self.assertTrue(observation_verified(verified()))
        for hello in ({}, {'provides':['ability/vqro.terminal-observation@1']}, {'observation':True},
                      {'provides':[], 'observation':verified()['observation']}):
            self.assertFalse(observation_verified(hello))
        for key in ('verified','resource','provider','terminal_incarnation','context_id','epoch'):
            hello=verified(); hello['observation'][key] = 'true' if key=='verified' else ''
            self.assertFalse(observation_verified(hello))

    def test_python_call_does_not_inject_owner_and_refuses_unverified_old_core(self):
        for response in (verified(), {}):
            client=Vqro.__new__(Vqro);client.principal='owner';client.lock=threading.Lock();client.waiting={};client.next=1
            sent=[]
            def send(msg):
                sent.append(msg)
                slot=client.waiting[msg['id']];slot[1]={'result':response};slot[0].set()
            client._send=send
            if response:
                self.assertEqual(client.call('hello',{'observation_context':'proof'}),response)
            else:
                with self.assertRaises(VqroError) as error:client.call('hello',{'observation_context':'proof'})
                self.assertEqual(error.exception.kind,'unsupported')
            self.assertNotIn('identity',sent[0]['params'])
            with self.assertRaises(VqroError):client.call('workspace.apply',{})
            self.assertEqual(len(sent),1)
        self.assertFalse(_resend_safe('hello',{'observation_context':'proof'}))
        self.assertFalse(_resend_safe('terminal.observe',{'v':1}))


class DiagnosticCopies(unittest.TestCase):
    def test_malformed_object_kind_cannot_bypass_value_or_key_redaction(self):
        from vqro_provider import ProviderError
        proof = 'obs1-' + 'b'*64
        for malformed in ({'echo':proof}, [proof], None, 7, False):
            error = ProviderError(malformed, 'refused', data={'VQRO_OBSERVATION_CONTEXT':proof})
            self.assertNotIn(proof, repr(error))
            self.assertEqual(error.diagnostic_data()['kind'], '<invalid kind>')
            self.assertIs(error.kind, malformed)  # diagnostics never alter raw evidence

    def test_literal_proof_keys_values_and_collision_entries_are_safe(self):
        from vqro_provider import ProviderError, diagnostic_data
        proof = 'obs1-' + 'a'*64
        raw = {'VQRO_OBSERVATION_CONTEXT':proof, 'nested':{
            proof:'drop-whole', 'prefix-'+proof:[{'deep-'+proof:proof}],
            '[redacted]':'keep-whole', 'prefix-[redacted]':'keep-prefix'}}
        error = ProviderError('refused', 'echo '+proof, data=raw)
        self.assertNotIn(proof, repr(error))
        copied = diagnostic_data(raw)
        self.assertEqual(copied['nested'], {'[redacted]':'keep-whole','prefix-[redacted]':'keep-prefix'})
        self.assertIn(proof, raw['nested'])
        self.assertEqual(raw['VQRO_OBSERVATION_CONTEXT'],proof)


class ShellChoice(unittest.TestCase):
    def client(self,error=None):
        class Client:
            def __init__(self):self.calls=[]
            def call(self,method,params):
                self.calls.append((method,params))
                if error is not None and len(self.calls)==1:raise error
                return {'resource':{'id':'shell','observation':'unsupported' if error else 'bound'}}
        return Client()

    def test_shell_opts_in_and_exact_pre_dispatch_refusal_selects_plain_once(self):
        client=self.client();spawn_shell(client,{'cwd':'/native'})
        self.assertTrue(client.calls[0][1]['observation']);self.assertEqual(len(client.calls),1)
        client=self.client(VqroError('unsupported','unsupported',data={
            'outcome':'rejected','reason':'observation_env_unsupported'}))
        result=spawn_shell(client,{'cwd':'/native'})
        self.assertEqual(result['resource']['observation'],'unsupported')
        self.assertEqual(client.calls,[('resource.spawn',{'cwd':'/native','observation':True}),('resource.spawn',{'cwd':'/native'})])

    def test_unknown_dispatched_or_wrong_reason_never_spawns_again(self):
        for kind,data in [('timeout',None),('unsupported',{'outcome':'indeterminate','reason':'observation_env_unsupported'}),
                          ('unsupported',{'outcome':'rejected','reason':'other'}),
                          ('unsupported',{'outcome':'rejected','reason':'observation_env_unsupported','effect':'e1'})]:
            client=self.client(VqroError('refusal',kind,data=data))
            with self.assertRaises(VqroError):spawn_shell(client)
            self.assertEqual(len(client.calls),1)
        client=self.client(VqroError('unsupported','unsupported',data={'outcome':'rejected','reason':'observation_env_unsupported'}))
        with self.assertRaises(VqroError):spawn_shell(client,{'env':{'OTHER':'required'}})
        self.assertEqual(len(client.calls),1)
