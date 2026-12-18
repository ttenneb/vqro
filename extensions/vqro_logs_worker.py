# Dedicated diagnostic transport, never imported on an operation path.
import json
import time
from vqro_transport import connect_endpoint


def send_event(endpoint, hello, event, peer, next_attempt, unsupported):
    if unsupported or time.monotonic() < next_attempt:
        return False, peer, next_attempt, unsupported
    try:
        if peer is None:
            peer = connect_endpoint(endpoint, timeout=.2)
            request = {"jsonrpc": "2.0", "id": 1, "method": "hello", "params": hello}
            peer.sendall(json.dumps(request, separators=(",", ":")).encode() + b"\n")
            reply_file = peer.makefile("rb")
            line = reply_file.readline(65537)
            reply = json.loads(line) if len(line) <= 65536 else None
            if not isinstance(reply, dict) or reply.get("id") != 1:
                peer.close()
                return False, None, time.monotonic() + 1, unsupported
            info = reply.get("result")
            if not isinstance(info, dict):
                peer.close()
                return False, None, time.monotonic() + 1, unsupported
            if "ability/vqro.logs.emit@1" not in info.get("provides", []):
                peer.close()
                return False, None, next_attempt, True
        # Immutable validated params; never reserialize a caller's nested containers on this worker.
        peer.sendall(b'{"jsonrpc":"2.0","method":"logs.emit","params":' + event.rstrip(b"\n") + b"}\n")
        return True, peer, next_attempt, unsupported
    except Exception:
        if peer is not None:
            peer.close()
        return False, None, time.monotonic() + 1, unsupported
