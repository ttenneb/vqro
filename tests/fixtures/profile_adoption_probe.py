"""Private supervised-extension regression: seed old adoption, repair after restart."""
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from vqro_ext import Extension

ext = Extension('agents')
marker = Path(sys.argv[2])


def ready():
    global_key, pane_key = 'doc/settings/agents', 'doc/agents/view/r2'
    if not marker.exists():
        legacy = {global_key: {'view': {'thinking': 'summary', 'tools': 'summary'}},
                  pane_key: {'tools': 'summary'}}
        ext.apply([{'op': 'set', 'key': key, 'value': value} for key, value in legacy.items()],
                  'fixture: saved legacy preferences')
        ext.fresh()
        ext.apply([{'op': 'set', 'key': key, 'value': dict(value, values={
            'thinking': 'hide', 'tools': 'summary'})} for key, value in legacy.items()],
            'agents: adopt standalone presentation profile values')
        marker.write_text('seeded')
        phase = 'seed'
    else:
        from agents import Agents
        Agents(ext)
        phase = 'repair'
    ext.fresh()
    history = ext.vqro.call('workspace.history', {'limit': 500})['txns']
    adoption = next(txn for txn in history if txn.get('note') ==
                    'agents: adopt standalone presentation profile values')
    ext.publish('profile-proof', {'items': [], 'probe': {'phase': phase, 'adoption': adoption,
                'global': ext.value(global_key), 'pane': ext.value(pane_key)}})


ext.run(on_ready=ready)
