"""Private relay132 controller probe; never installed as a product extension.

Only ledger insertion is replayed. View selection and Dismiss use the real public
agents commands. The captured rejection is NOT described as a Pi-runtime result.
"""
import hashlib
import json
import os
from pathlib import Path
import sys

PROVENANCE = 'API-refusal / local-record replay'
REVISION_REFUSAL = ('agents.send: delivery modes changed; inspect the current declaration; nothing sent.')


def ledger_unchanged(before, after):
    for ids in (before, after):
        if (not isinstance(ids, list) or len(ids) > 32
                or any(not isinstance(value, str) or not 1 <= len(value) <= 128 for value in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('bounded observed ledger identities required')
    if set(before) != set(after):
        raise ValueError('live refusal changed the ledger; do not insert a replayed row')


def validate_capture(value):
    if not isinstance(value, dict) or value.get('provenance') != PROVENANCE:
        raise ValueError('explicit replay provenance required')
    ledger_unchanged(value.get('ledger_before'), value.get('ledger_after'))
    request, error = value.get('request'), value.get('error')
    if not isinstance(request, dict) or not isinstance(error, dict):
        raise ValueError('actual request and structured refusal required')
    data = error.get('data')
    if (not isinstance(data, dict) or data.get('kind') != 'invalid'
            or request.get('mode') != 'start' or type(request.get('caps_rev')) is not int
            or request['caps_rev'] != -1 or error.get('message') != REVISION_REFUSAL
            or data.get('outcome') != 'rejected'):
        raise ValueError('not the approved known-before-send_mode refusal')
    text, rid = request.get('text'), request.get('resource')
    if (not isinstance(text, str) or not text.strip() or len(text.encode()) > 65536
            or not isinstance(rid, str) or not rid):
        raise ValueError('bounded original body and real resource required')
    return request, error


def private_root(root, env):
    if sys.platform != 'linux':
        raise ValueError('private namespace fixture requires Linux')
    root = Path(root).resolve()
    if (not (root / '.private-e2e').is_file() or root.stat().st_mode & 0o077
            or root.stat().st_uid != os.getuid()):
        raise ValueError('private owned fixture root required')
    expected = {'HOME': root / 'home', 'VQRO_SOCKET': root / 'p.sock'}
    optional = {'VQRO_STATE_DIR': root / 'vqro', 'HC_SOCKET': root / 'h.sock'}
    if (any(not env.get(key) or Path(env[key]).resolve() != path for key, path in expected.items())
            or any(key in env and Path(env[key]).resolve() != path for key, path in optional.items())):
        raise ValueError('fixture must not connect to a live/default endpoint')
    if any(key.startswith('HERDR_') for key in env):
        raise ValueError('real Herdr identity must not be inherited')
    return root


def main():
    root = private_root(sys.argv[2], os.environ)
    extensions = Path(sys.argv[1]).resolve()
    if extensions != root / 'ext':
        raise ValueError('private installed extensions required')
    sys.path.insert(0, str(extensions))
    from agents import Agents
    from vqro_ext import Extension, VqroError
    ext = Extension('agents', event_types=['entries', 'resource', 'resource.removed', 'provider', 'view.content'],
                    view_content={'prefixes': ['agent-', 'coord-requests-']})
    controller = Agents(ext)
    replayed = {}

    def authorize():
        if (ext.caller() or {}).get('principal') != ext.owner():
            raise VqroError('private fixture owner only', 'forbidden')

    @ext.command('agents.fixture_replay_rejection', 'Private captured-refusal ledger fixture', execution={'script': True})
    def replay(args):
        authorize()
        slot = args.get('slot')
        if slot not in ('a', 'b') or slot in replayed:
            raise VqroError('unknown or already replayed fixture; never replay uncertain insertion', 'stale')
        path = root / ('captured-' + slot + '.json')
        capture = json.loads(path.read_text())
        request, error = validate_capture(capture)
        ext.fresh()
        resource = ext.resources.get(request['resource'])
        if not resource or resource.get('kind') != 'agent':
            raise VqroError('original real agent is unavailable', 'not_found')
        with controller.lock:
            record = controller.send_queue.admit(resource, request['text'], request['mode'], principal=ext.owner())
            controller.send_queue.update(record, 'rejected', error['message'],
                error_kind=error.get('data', {}).get('kind') or 'invalid', error_outcome='rejected')
            replayed[slot] = record['delivery']
            controller.publish_panel(resource)
            evidence = {'slot': slot, 'resource': resource['id'], 'delivery': record['delivery'],
                        'revision': controller.send_queue.revision(record), 'provenance': PROVENANCE,
                        'capture_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                        'live_ledger_before': capture['ledger_before'], 'live_ledger_after': capture['ledger_after'],
                        'native_runtime_rejection': False, 'native_send_executed': False}
            with (root / 'record-replays.jsonl').open('a') as output:
                output.write(json.dumps(evidence) + '\n')
            return evidence

    @ext.command('agents.fixture_record_status', 'Private read-only ledger fixture status', execution={'script': True})
    def status(args):
        authorize()
        with controller.lock:
            return {'replayed': dict(replayed), 'retained': [
                {'delivery': row['delivery'], 'resource': row['resource'],
                 'revision': controller.send_queue.revision(row), 'stage': row['stage']}
                for row in controller.send_queue.records.values()]}

    ext.run()


if __name__ == '__main__':
    main()
