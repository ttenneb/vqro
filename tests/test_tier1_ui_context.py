"""Real SDK layout encoding at the tier-1 restore boundary; synthetic backend only."""
import copy
import io
import json
import sys
import unittest
from unittest.mock import patch

import test_tier1 as fixture
from vqro_ext import Vqro, VqroError


@unittest.skipIf(sys.platform == 'win32', 'tier-1 restore is not supported on Windows')
class RestoreUIContext(unittest.TestCase):
    def setUp(self):
        self.f=fixture.Tier1Tests();self.f.setUp()
        self.addCleanup(self.f.doCleanups);self.addCleanup(self.f.tearDown)
        self.frames=[]
        owner=self
        class Socket:
            def makefile(self,*_,**__):return io.BytesIO()
            def sendall(self,wire):
                message=json.loads(wire);owner.frames.append(copy.deepcopy(message))
                slot=owner.sdk.waiting[message['id']];p=message['params']
                try:slot[1]={'result':owner.f.core.handlers[p['name']](p['args'])}
                except VqroError as error:slot[1]={'error':{'message':str(error),'data':{'kind':error.kind}}}
                slot[0].set()
        with patch('vqro_ext.connect_endpoint',return_value=Socket()),patch('vqro_ext.threading.Thread.start'):
            self.sdk=Vqro('private-unused-endpoint',None)
        self.addCleanup(self.sdk.file.close)
        self.sdk._command_context.layout='fixture-window'

    def invoke(self,args,name='tier1.restore'):
        return self.sdk.call('command.invoke',{'name':name,'args':args})

    def test_full_plugin_restore_accepts_sdk_envelope_and_keeps_durable_record_checks(self):
        record=self.f.record()
        self.f.core.entries['doc/agent-restore/views/term-old']={'version':1,'value':copy.deepcopy(record)}
        with patch.object(self.f.ext,'confirm_restore',return_value={'outcome':'resumed'}):
            result=self.invoke({'view':'term-old','record':record})
        self.assertEqual(result['outcome'],'resumed')
        self.assertEqual(len(self.f.spawns()),1)
        self.assertEqual(self.frames[-1]['params']['args']['context'],{'layout':'fixture-window'})
        self.assertEqual(self.frames[-1]['params']['args']['record'],record)

    def test_identity_restore_uses_same_envelope_boundary_without_replacing_identity_cut(self):
        args={'view':'term-old','record':{'integration':'identity-only'},'identity':{'opaque':'fixture-cut'}}
        with patch.object(self.f.ext,'restore_identity',return_value={'outcome':'delegated'}) as restore:
            self.assertEqual(self.invoke(args,'terminal-agents.restore'),{'outcome':'delegated'})
        restore.assert_called_once_with(args)
        self.assertFalse(self.f.spawns())

    def test_unknown_semantic_fields_and_nonobject_context_still_refuse_without_spawn(self):
        for extra in ({'unexpected':'owner'},{'context':'owner'}):
            with self.subTest(extra=extra),self.assertRaises(VqroError) as caught:
                self.invoke(dict(view='term-old',record={},**extra))
            self.assertEqual(caught.exception.kind,'invalid')
            self.assertFalse(self.f.spawns())
