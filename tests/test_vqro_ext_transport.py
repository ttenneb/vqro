"""Bounded SDK read buffering: deterministic I/O counts, not timing budgets."""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extensions'))
from vqro_ext import Vqro, MAX_RECORD_BYTES


class CountingInput(io.RawIOBase):
    def __init__(self, data):
        self.data, self.position, self.reads = data, 0, 0

    def readable(self):
        return True

    def readinto(self, destination):
        self.reads += 1
        take = min(len(destination), len(self.data) - self.position)
        destination[:take] = self.data[self.position:self.position + take]
        self.position += take
        return take


class InputBufferTests(unittest.TestCase):
    def test_oversize_reply_disconnects_before_json_or_handler(self):
        raw = CountingInput(b' ' * 129 + b'{"id":1}\n')
        client = Vqro.__new__(Vqro)
        client.file = io.BufferedReader(raw, buffer_size=64 * 1024)
        client._line = Mock()
        try:
            with patch('vqro_ext.MAX_RECORD_BYTES', 128), patch('vqro_ext.os._exit', side_effect=SystemExit(0)) as exit_process, patch('vqro_ext.json.loads') as decode:
                with self.assertRaises(SystemExit):
                    client._read()
            exit_process.assert_called_once_with(0)
            decode.assert_not_called()
            client._line.assert_not_called()
        finally:
            client.file.close()

    def test_large_reply_is_chunk_read_without_changing_line_or_send_order(self):
        first = b'{"result":"' + b'x' * (512 * 1024) + b'"}\n'
        second = b'{"method":"next"}\n'
        raw = CountingInput(first + second)
        sent = []
        class Socket:
            def makefile(self, mode, buffering):
                if mode != 'rb' or buffering != 64 * 1024:
                    raise AssertionError('SDK needs one bounded read-only input buffer')
                return io.BufferedReader(raw, buffer_size=buffering)
            def sendall(self, data):
                sent.append(data)
        with patch('vqro_ext.connect_endpoint', return_value=Socket()), patch('vqro_ext.threading.Thread.start'):
            client = Vqro('private-unused-endpoint', None)
        try:
            self.assertEqual(client.file.readline(MAX_RECORD_BYTES + 1), first)
            self.assertEqual(client.file.readline(MAX_RECORD_BYTES + 1), second)
            self.assertLessEqual(raw.reads, 10, 'one recv per byte must not return')
            self.assertFalse(client.file.writable())
            client._send({'jsonrpc': '2.0', 'id': 1, 'method': 'hello'})
            self.assertEqual(json.loads(sent[0]), {'jsonrpc': '2.0', 'id': 1, 'method': 'hello'})
            self.assertTrue(sent[0].endswith(b'\n'))
        finally:
            client.file.close()


class GuardedDispatchTests(unittest.TestCase):
    def test_absolute_producer_budget_is_rechecked_after_suspension_before_sendall(self):
        from vqro_ext import VqroError
        writes=[]
        class Socket:
            def makefile(self,*args,**kwargs):return io.BytesIO()
            def sendall(self,wire):writes.append(wire)
        with patch('vqro_ext.connect_endpoint',return_value=Socket()),patch('vqro_ext.threading.Thread.start'):
            client=Vqro('private-unused-endpoint',None)
        send=client._send
        def delayed(message):
            with patch('time.monotonic',return_value=12):return send(message)
        with patch('time.monotonic',return_value=10),client.budget(11),patch.object(client,'_send',side_effect=delayed):
            with self.assertRaises(VqroError) as error:
                client.call('resource.invoke',{'resource':'fixture','op':'agent.send','deadline_ms':1000})
        self.assertEqual(error.exception.data['outcome'],'rejected'); self.assertIs(error.exception.data['sent'],False)
        self.assertFalse(writes); self.assertFalse(client.waiting)

    def test_refusal_never_writes_and_partial_write_failure_is_not_retried(self):
        import contextlib
        from vqro_ext import VqroError
        for refuse in (True,False):
            with self.subTest(refuse=refuse):
                writes=[]; scope=[]
                class Socket:
                    def makefile(self,*args,**kwargs):return io.BytesIO()
                    def sendall(self,wire):writes.append(wire); raise OSError('private fixture write failure')
                with patch('vqro_ext.connect_endpoint',return_value=Socket()),patch('vqro_ext.threading.Thread.start'):
                    client=Vqro('private-unused-endpoint',None)
                @contextlib.contextmanager
                def guard():
                    if refuse:raise VqroError('revoked','conflict',data={'outcome':'rejected','sent':False})
                    scope.append(True)
                    try:yield
                    finally:scope.pop()
                with self.assertRaises(VqroError) as error:client.guarded_call('resource.invoke',{},guard)
                self.assertEqual(error.exception.data['outcome'],'rejected' if refuse else 'indeterminate')
                self.assertEqual(len(writes),0 if refuse else 1)
                self.assertFalse(scope); self.assertFalse(client.waiting)

    def test_local_guard_covers_only_the_physical_write_not_reply_wait(self):
        import contextlib
        from types import SimpleNamespace
        active=[]; writes=[]
        class Socket:
            def makefile(self,*args,**kwargs):return io.BytesIO()
            def sendall(self,wire):
                if not active:raise AssertionError('write escaped local guard')
                writes.append(wire)
        with patch('vqro_ext.connect_endpoint',return_value=Socket()),patch('vqro_ext.threading.Thread.start'):
            client=Vqro('private-unused-endpoint',None)
        @contextlib.contextmanager
        def guard():
            active.append(True)
            try:yield
            finally:active.pop()
        def reply(_timeout):
            self.assertFalse(active,'guard must be released before waiting for the reply')
            next(iter(client.waiting.values()))[1]={'result':{'outcome':'accepted'}}
            return True
        event=SimpleNamespace(is_set=lambda:False,wait=reply)
        with patch('vqro_ext.threading.Event',return_value=event):
            answer=client.guarded_call('resource.invoke',{'resource':'fixture','op':'agent.stop'},guard)
        self.assertEqual(answer,{'outcome':'accepted'}); self.assertEqual(len(writes),1)
        self.assertFalse(active); self.assertFalse(client.waiting)


if __name__ == '__main__':
    unittest.main()
