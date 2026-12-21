"""Private native regression: representative live preferences, across a core restart."""
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from vqro_ext import Extension

ext = Extension('agents')
marker = Path(sys.argv[2])
fixture = json.loads(Path(sys.argv[3]).read_text())
global_key, pane_key, direct_key = 'doc/settings/agents', 'doc/agents/view/r160', 'doc/agents/view/r134'


def ready():
    effective = None
    if not marker.exists():
        adoption = fixture['history']['txns'][0]
        legacy = {change['key']: change['before']['value'] for change in adoption['changes']
                  if change['key'] in (global_key, pane_key, direct_key)}
        ext.apply([{'op': 'set', 'key': key, 'value': value} for key, value in legacy.items()],
                  'fixture: saved legacy preferences')
        ext.fresh()
        inherited = legacy[global_key]['view']
        values = {}
        for key, value in legacy.items():
            selected = value['view'] if key == global_key else value
            values[key] = {'history': 'show',
                           'tools': selected.get('tools', inherited['tools']), 'thinking': 'hide'}
        ext.apply([{'op': 'set', 'key': key, 'value': dict(value, values=values[key])}
                   for key, value in legacy.items()], 'agents: adopt standalone presentation profile values')
        marker.write_text('seeded')
        phase = 'seed'
    else:
        # The historical automatic cleanup is allowed; the intervening owner
        # changes are made by the test through the real public owner connection.
        ops = []
        for key in (global_key, pane_key, direct_key):
            value = ext.value(key)
            if 'history' in value.get('values', {}):
                values = {axis: mode for axis, mode in value['values'].items() if axis != 'history'}
                ops.append({'op': 'set', 'key': key, 'value': dict(value, values=values)})
        ext.apply(ops, 'agents: remove retired History label preferences')
        ext.fresh()
        from agents import Agents
        effective = Agents(ext).view_of('r160')
        phase = 'repair'
    ext.fresh()
    history = ext.vqro.call('workspace.history', {'limit': 500})['txns']
    adoption = next(txn for txn in history if txn.get('note') ==
                    'agents: adopt standalone presentation profile values')
    ext.publish('profile-proof', {'items': [], 'probe': {'phase': phase, 'adoption': adoption,
                'global': ext.value(global_key), 'pane': ext.value(pane_key), 'direct': ext.value(direct_key),
                'user': ext.value('doc/agents/view/r276'), 'effective': effective}})


ext.run(on_ready=ready)
