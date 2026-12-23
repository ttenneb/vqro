"""Agent display policy shared by ordinary panes and Stack menus; no execution settings."""
MODES = ('show', 'summary', 'hide')
MODE_LABELS = {'show': 'Show', 'summary': 'Summary', 'hide': 'Hide'}
KINDS = ('thinking', 'tools', 'system')
# System remains a pane-local transcript filter, not a Stack profile axis.
PROFILE_AXES = {axis: list(MODES) for axis in ('tools', 'thinking')}
PROFILE_DEFAULTS = {'tools': 'summary', 'thinking': 'hide'}
# Stack's approved inline profile is deliberately narrower than an ordinary pane.
STACK_MODES = {'tools': ('summary', 'show'), 'thinking': MODES}
STACK_AXES = {axis: tuple(value for value in values if value in PROFILE_AXES[axis])
              for axis, values in STACK_MODES.items()}


def presentation_rows(values, axes, command, args, *, axis_arg='set'):
    """One View component: common labels, ordering and option pickers.

    Callers supply only applicable axes and their existing command/CAS context.
    Sender/summary filters remain pane-local; Stack-only settings follow this block.
    """
    order = list(KINDS) + [axis for axis in axes if axis not in KINDS]
    return [{'text': f'{axis.capitalize()}: {MODE_LABELS.get(values[axis], values[axis])}', 'command': command,
             'args': dict(args, **{axis_arg: axis}),
             'options': [{'label': MODE_LABELS.get(mode, mode), 'value': mode} for mode in axes[axis]]}
            for axis in order if axis in axes]


def profile_keys(entries):
    """Referenced documents, including extension-chosen keys outside collections/."""
    out = set()

    def walk(node):
        if not isinstance(node, dict):
            return
        profiles = node.get('profiles')
        if node.get('presentation') == 'stack' and isinstance(profiles, dict):
            key = profiles.get('agent-view')
            if isinstance(key, str):
                out.add(key)
        for child in node.get('children', []):
            walk(child)
        for tab in node.get('tabs', []):
            if isinstance(tab, dict):
                walk(tab.get('node'))

    for key, entry in entries.items():
        if key.startswith('layout/'):
            walk(entry.get('value'))
    return out


def placed_settings(entries, target, standalone):
    """One coherent workspace cut; all occurrences count, including inactive tabs.

    There is still just one publication per view. Conflicting occurrences use
    Show > Summary > Hide, never the first matching leaf. No native operation.
    """
    occurrences = []

    def walk(node, stacked=False, selected=None, depth=0):
        if not isinstance(node, dict) or depth > 32:
            return
        if node.get('presentation') == 'stack':
            stacked = True
            profiles = node.get('profiles')
            if isinstance(profiles, dict) and 'agent-view' in profiles:
                selected = profiles['agent-view']
        if node.get('view') == target:
            modes = dict(standalone)
            if stacked:
                record = entries.get(selected, {}).get('value') if isinstance(selected, str) else None
                values = record.get('values') if isinstance(record, dict) else None
                values = values if isinstance(values, dict) else {}
                modes.update({axis: values.get(axis) if values.get(axis) in choices else PROFILE_DEFAULTS[axis]
                              for axis, choices in STACK_AXES.items()})
            occurrences.append(modes)
        for child in node.get('children', []):
            walk(child, stacked, selected, depth + 1)
        for tab in node.get('tabs', []):
            if isinstance(tab, dict):
                walk(tab.get('node'), stacked, selected, depth + 1)

    for key, entry in entries.items():
        if key.startswith('layout/'):
            walk(entry.get('value'))
    out, conflicts = dict(standalone), []
    rank = {'hide': 0, 'summary': 1, 'show': 2}
    for axis in PROFILE_AXES:
        values = {item[axis] for item in occurrences}
        if values:
            out[axis] = max(values, key=rank.__getitem__)
        if len(values) > 1:
            conflicts.append(axis)
    return out, conflicts, len(occurrences)


def shadow_axes(key, value, defaults=None):
    if not isinstance(value, dict) or not isinstance(value.get('values'), dict):
        return {}
    legacy = value.get('view') if key == 'doc/settings/agents' else value
    if not isinstance(legacy, dict):
        return {}
    inherited = defaults.get('view') if isinstance(defaults, dict) else None
    inherited = inherited if isinstance(inherited, dict) and key != 'doc/settings/agents' else {}
    return {axis: old for axis, old, filtered in (('thinking', 'summary', 'hide'), ('tools', 'hide', 'summary'))
            if legacy.get(axis, inherited.get(axis)) == old and value['values'].get(axis) == filtered}


def proven_shadow(key, entry, history):
    """Only the exact adoption write (plus known axis-preserving cleanup) is proof.

    Shape alone is not provenance. Missing/evicted history or any other later
    write leaves the currently visible preference untouched.
    """
    value, version = entry['value'], entry['version']
    for txn in history:
        change = next((item for item in txn.get('changes', []) if item.get('key') == key), None)
        if change is None:
            continue
        # `author` is an opaque connection label, not extension provenance.
        # These reserved identities are core-derived, never caller-assertable.
        if (change.get('after_version') != version
                or txn.get('actor') != 'extension:agents'
                or txn.get('principal') != 'extension:agents'
                or txn.get('reverts') is not None):
            return {}
        before = change.get('before')
        if not isinstance(before, dict) or not isinstance(before.get('value'), dict):
            return {}
        previous = before['value']
        if txn.get('note') == 'agents: adopt standalone presentation profile values':
            if 'values' not in previous and {k: v for k, v in value.items() if k != 'values'} == previous:
                inherited = {}
                if key != 'doc/settings/agents':
                    # The same authenticated adoption cut proves the old inherited
                    # default. Later global choices are legitimate: remove the
                    # inserted pane axis (None), never freeze the old default.
                    global_change = next((item for item in txn.get('changes', [])
                                          if item.get('key') == 'doc/settings/agents'), {})
                    global_before = (global_change.get('before') or {}).get('value', {})
                    if isinstance(global_before, dict) and 'values' not in global_before:
                        inherited = global_before
                return {axis: old if axis in previous or key == 'doc/settings/agents' else None
                        for axis, old in shadow_axes(key, value, inherited).items()}
            return {}
        if txn.get('note') != 'agents: remove retired History label preferences':
            return {}
        cleaned = {k: v for k, v in previous.items() if k not in ('history', 'history_label')}
        for field in ('view', 'values'):
            if isinstance(cleaned.get(field), dict):
                cleaned[field] = {k: v for k, v in cleaned[field].items() if k not in ('history', 'history_label')}
        if cleaned != value:
            return {}
        value, version = previous, before.get('version')
    return {}
