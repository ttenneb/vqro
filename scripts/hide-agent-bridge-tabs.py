#!/usr/bin/env python3
"""Hide one agent's bridge-only tabs without stopping any program.

Usage: python3 scripts/hide-agent-bridge-tabs.py r205
Lookup uses workspace.snapshot only. Effects are existing tabs.close keep:true
commands (or panes.close keep:true inside mixed tabs), pinned to the observed
layout version and view/resource bindings. Stack children are left untouched. A last tab may become a new
shell under the existing tabs policy. No unknown effect is retried.
"""
import argparse
import json
import subprocess


def plan(snapshot, agent):
    resources = {row['id']: row for row in snapshot['resources']}
    selected = resources.get(agent) or {}
    host = selected.get('host')
    if selected.get('kind') != 'agent' or (resources.get(host) or {}).get('kind') != 'terminal':
        raise RuntimeError('That agent has no known bridge terminal; nothing closed.')
    entries = snapshot['entries']
    bridge_views = {key[5:] for key, row in entries.items() if key.startswith('view/')
                    and row['value'].get('kind') == 'terminal' and row['value'].get('resource') == host}
    targets, mixed = [], []

    def views(node):
        if node.get('presentation') == 'stack':
            return None  # An ancestor must not promote this subtree to a whole-tab close.
        nested = [views(child) for child in node.get('children', [])] + [
            views(tab['node']) for tab in node.get('tabs', [])]
        if any(shown is None for shown in nested):
            return None
        return ([node['view']] if 'view' in node else []) + [view for shown in nested for view in shown]

    def walk(node, layout, path):
        if node.get('presentation') == 'stack':
            return  # Stack children have their own explicit Remove action, not tabs.close.
        if node.get('view') in bridge_views:
            context = {'layout': layout, 'path': path, 'view': node['view']}
            targets.append({'command': 'panes.close', 'context': context, 'node': node,
                            'bindings': {node['view']: host}})
            mixed.append(context)
        for index, tab in enumerate(node.get('tabs', [])):
            shown = set(views(tab['node']) or [])
            context = {'layout': layout, 'tab_path': path, 'tab_index': index}
            if shown and shown <= bridge_views:
                targets.append({'command': 'tabs.close', 'context': context, 'node': tab['node'],
                                'bindings': {view: host for view in sorted(shown)}})
            else:
                walk(tab['node'], layout, path + [index])
        for index, child in enumerate(node.get('children', [])):
            walk(child, layout, path + [index])

    for key, row in sorted(entries.items()):
        if key.startswith('layout/'):
            walk(row['value'], key[7:], [])
    targets.sort(key=lambda row: (row['context']['layout'], row['context'].get('path',
                                 row['context'].get('tab_path', []) + [row['context'].get('tab_index', 0)])), reverse=True)
    return host, targets, mixed


def hide(agent, call, emit=print):
    host, targets, mixed = plan(call('workspace.snapshot'), agent)
    for row in targets:
        label = 'Bridge tab: ' if row['command'] == 'tabs.close' else 'Bridge pane (other panes stay): '
        emit(label + json.dumps(row['context'], sort_keys=True))
    if not targets:
        emit('No ordinary bridge tabs or panes to hide; the agent keeps running.')
    for target in targets:
        snapshot = call('workspace.snapshot')
        current_host, current, _ = plan(snapshot, agent)
        if current_host != host or target not in current:
            raise RuntimeError('The selected bridge tab changed; nothing else closed.')
        context = dict(target['context'])
        context['layout_version'] = snapshot['entries']['layout/' + context['layout']]['version']
        call(target['command'], {'keep': True, 'context': context,
                           '_close_targets': {'bindings': target['bindings'], 'resources': [host]}})
        emit('Hidden: ' + json.dumps(target['context'], sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('agent', help='Observed agent resource id, for example r205')
    parser.add_argument('--vqro', default='vqro', help='vqro executable (uses the selected endpoint)')
    args = parser.parse_args()

    def call(method, params=None):
        argv = ([args.vqro, 'call', method] if method == 'workspace.snapshot'
                else [args.vqro, 'run', method, json.dumps(params)])
        return json.loads(subprocess.check_output(argv, text=True))

    try:
        hide(args.agent, call)
    except (RuntimeError, subprocess.SubprocessError, ValueError, KeyError) as error:
        parser.exit(1, str(error) + '\nNothing is retried; inspect the current tabs.\n')


if __name__ == '__main__':
    main()
