#!/usr/bin/env python3
"""Helpers organization over real Stack children. Layout owns order and references.

Documents contain only parent/launch/work annotations and presentation preferences.
No native execution, send, forget, polling or automatic notice arming lives here.
"""
import copy
from pathlib import Path
import sys
import threading
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vqro_ext import Extension, VqroError, replace_at, views_in, first_tabs
from vqro_command_args import node_at
from vqro_views import ended
from agent_view_settings import presentation_rows
from collections_state import (COLLECTIONS, MEMBERS, SETTINGS, PROFILE, PROFILE_DEFAULTS, PROFILE_AXES,
                               MAX_MEMBERS, mapping, text, walk, same_owner, parent_identity,
                               prepare_launch, receipt_member, same_identity, annotation_matches, authenticated_principal,
                               same_parent_occurrence, occurrence, new_view_binding, body_rows, tail_lines, entry)


COLLAPSED_MIGRATION = 'doc/collections/default-collapsed-migration'
COLLAPSED_PLAN = 'doc/collections/default-collapsed-plan'
COLLAPSED_MIGRATION_NOTE = 'collections: collapse children by default (undo restores)'


def collapsed_plan(value):
    """An unknown/partial journal is never permission to reconstruct migration intent."""
    if (not isinstance(value, dict) or type(value.get('version')) is not int or value.get('version') != 1 or
            value.get('status') not in ('pending', 'done') or not isinstance(value.get('layouts'), dict)):
        return None
    if any(not isinstance(key, str) or not key.startswith('layout/') or
           type(version) is not int or version < 1 for key, version in value['layouts'].items()):
        return None
    return copy.deepcopy(value)


def migrate_collapsed_defaults(ext):
    """Finish untouched planned layouts, never re-collapse an edited or undone layout."""
    ext.fresh()

    def begin():
        with ext.cache_lock:
            marker, saved = ext.value(COLLAPSED_MIGRATION), ext.value(COLLAPSED_PLAN)
            if marker is not None or saved is not None:
                plan = collapsed_plan(saved)
                # Old marker-only installs have no trustworthy before-version cut. No backfill,
                # including an old process interrupted while upgrading to this plan-aware code.
                # Install this fix first on already-migrated state; it protects later replacements.
                if marker != {'version': 1} or plan is None:
                    if saved is not None:
                        ext.log('collections: collapsed-default plan unavailable; not reconstructed')
                    return None
                return plan
            layouts = {key: ext.version(key) for key in sorted(ext.entries) if key.startswith('layout/')}
            plan = {'version': 1, 'status': 'pending', 'layouts': layouts}
            marker_version, plan_version = ext.version(COLLAPSED_MIGRATION), ext.version(COLLAPSED_PLAN)
        # Persist the observed eligibility cut separately from each layout's Undo. No unbounded
        # per-layout preconditions here: an intervening edit fails its ORIGINAL-version CAS below.
        ext.apply([{'op': 'set', 'key': COLLAPSED_MIGRATION, 'value': {'version': 1}, 'expect': marker_version},
                   {'op': 'set', 'key': COLLAPSED_PLAN, 'value': plan, 'expect': plan_version}],
                  'collections: collapsed-default migration marker')
        return plan

    plan = ext.retrying(begin, attempts=8)
    if plan is None or plan['status'] == 'done':
        return
    # A workspace.apply receipt is not a cache refresh. Pin the durable journal, not a guessed version.
    ext.fresh()
    with ext.cache_lock:
        if ext.value(COLLAPSED_PLAN) != plan or ext.value(COLLAPSED_MIGRATION) != {'version': 1}:
            return
        fences = [{'key': COLLAPSED_PLAN, 'expect': ext.version(COLLAPSED_PLAN)},
                  {'key': COLLAPSED_MIGRATION, 'expect': ext.version(COLLAPSED_MIGRATION)}]
    for key, original_version in plan['layouts'].items():
        def collapse():
            with ext.cache_lock:
                if (ext.value(COLLAPSED_PLAN) != plan or ext.value(COLLAPSED_MIGRATION) != {'version': 1} or
                        any(ext.version(fence['key']) != fence['expect'] for fence in fences)):
                    return
                if ext.version(key) != original_version:
                    ext.log('collections: collapsed-default layout no longer eligible (version changed): ' + key)
                    return
                root = copy.deepcopy(ext.value(key))
                changed = False
                for node, _ in walk(root):
                    if node.get('presentation') == 'stack':
                        for row in node['tabs']:
                            if row.get('expanded') is not False:
                                row['expanded'] = False
                                changed = True
            if changed:
                return ext.apply([{'op': 'set', 'key': key, 'value': root, 'expect': original_version}],
                                 COLLAPSED_MIGRATION_NOTE, preconditions=fences)
        # Only known conflicts refresh/recheck. Conversion, Undo and recreation all advance
        # the store's monotonic version, so none can restore eligibility after an uncertain write.
        ext.retrying(collapse, attempts=8)

    ext.fresh()
    def close():
        with ext.cache_lock:
            if (ext.value(COLLAPSED_PLAN) != plan or ext.value(COLLAPSED_MIGRATION) != {'version': 1} or
                    any(ext.version(fence['key']) != fence['expect'] for fence in fences)):
                return
            version = ext.version(COLLAPSED_PLAN)
        ext.apply([{'op': 'set', 'key': COLLAPSED_PLAN, 'value': dict(plan, status='done'), 'expect': version}],
                  'collections: collapsed-default migration complete', preconditions=[fences[1]])
    ext.retrying(close, attempts=8)


class Collections:
    PANELS = {'view/' + view: {'kind': 'panel', 'title': title, 'items': []} for view, title in (
        ('collections-add-existing', 'Add existing'), ('collections-settings', 'Collection settings'),
        ('collections-profile-picker', 'Choose Stack occurrence'), ('collections-agent-view', 'Agent view'))}

    def __init__(self, ext):
        self.ext = ext
        self.lock = threading.RLock()
        ext.contribute(self.PANELS, exclusive=False)
        for name in ('list', 'get', 'observe', 'add_existing', 'done', 'archive', 'unarchive', 'remove', 'configure', 'settings', 'apply_defaults', 'agent_view'):
            ext.command('collections.' + name, 'Collections: ' + name.replace('_', ' '),
                        **({'execution': {'script': True}} if name == 'observe' else {}))(getattr(self, name))

        ext.command('collections.create', 'Create a Stack from existing agent views',
                    execution={'script': True},
                    description='Create one Stack in an existing ordinary tab group; keep selection and programs unchanged.',
                    args_schema={'type': 'object', 'properties': {
                        'layout': {'type': 'string'}, 'title': {'type': 'string'},
                        'agents': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1, 'maxItems': 64}},
                        'required': ['layout', 'title', 'agents']},
                    examples=[{'args': {'layout': 'main', 'title': 'Workers', 'agents': ['r2']}}],
                    careful='Existing exact agent views only. Duplicate title in this layout refuses; no launch, focus or retry.')(self.create)
        ext.command('collections.rename', 'Rename an exact Stack occurrence',
                    execution={'script': True}, description='Change only a Stack title in one undoable transaction.',
                    args_schema={'type': 'object', 'properties': {
                        'stack_id': {'type': 'string'}, 'context': {'type': 'object'}, 'title': {'type': 'string'}},
                        'required': ['title']},
                    examples=[{'args': {'stack_id': 'stack-id', 'title': 'Review'}}],
                    careful='Ambiguous or stale occurrences refuse. Programs, child order and focus are unchanged.')(self.rename)

    def script_title(self, args):
        try:
            return text(args.get('title'), 'title')
        except VqroError as error:
            self.ext.refuse(str(error), 'Supply a nonempty printable title of at most 128 bytes.')

    def create(self, args):
        with self.lock:
            self.fresh()
            self.principal()
            title = self.script_title(args)
            layout = args.get('layout')
            if not isinstance(layout, str) or not layout or len(layout.encode()) > 256:
                self.ext.refuse('layout is required', 'Choose an existing layout and pass its exact name.')
            key = 'layout/' + layout
            layout_row = self.auth_entries.get(key, {})
            value, version = layout_row.get('value'), layout_row.get('version', 0)
            if not isinstance(value, dict):
                self.ext.refuse('layout is unavailable', 'Inspect the existing layouts; nothing was created.', kind='not_found')
            existing = [node['id'] for node, _ in walk(value)
                        if node.get('presentation') == 'stack' and node.get('title') == title]
            if existing:
                self.ext.refuse('a Stack with this title already exists in this layout',
                                'Use existing stack_id ' + existing[0] + ' in layout ' + layout + ', or choose a different title.',
                                kind='conflict', layout=layout, stack_id=existing[0] if len(existing) == 1 else None,
                                stack_ids=existing)
            agents = args.get('agents')
            if (not isinstance(agents, list) or not 1 <= len(agents) <= 64
                    or any(not isinstance(rid, str) or not rid for rid in agents)):
                self.ext.refuse('agents must be a nonempty list of at most 64 resource IDs',
                                'Pass existing agent resource IDs in agents.')
            if len(set(agents)) != len(agents):
                self.ext.refuse('duplicate agent resource', 'Pass each existing agent once.')
            if sum(name.startswith(MEMBERS) for name in self.ext.entries) + len(agents) > MAX_MEMBERS:
                self.ext.refuse('collection annotation limit reached', 'Remove obsolete organization before trying again.', kind='too_large')
            selected = []
            for rid in agents:
                resource = self.ext.resources.get(rid)
                if (not resource or resource.get('kind') != 'agent' or resource.get('available') is not True
                        or resource.get('stale') or ended(resource)
                        or mapping(mapping(resource.get('data')).get('agent')).get('lifecycle') == 'ended'):
                    self.ext.refuse('agent unavailable or ended: ' + rid,
                                    'Inspect current resources and pass a live existing agent.', kind='unavailable')
                views = [(name[5:], row['value'], row['version']) for name, row in self.auth_entries.items()
                         if name.startswith('view/') and mapping(row.get('value')).get('resource') == rid]
                if len(views) != 1:
                    self.ext.refuse('existing agent view missing or ambiguous: ' + rid,
                                    'Choose an agent with one exact existing view binding; nothing was created.', kind='conflict')
                selected.append((resource, *views[0]))
            root = copy.deepcopy(value)
            group = first_tabs(root)
            if group is None:
                eligible = sorted(name[7:] for name, row in self.auth_entries.items()
                                  if name.startswith('layout/') and first_tabs(mapping(row.get('value'))) is not None)
                next_step = ('Use layout ' + eligible[0] + ' and its existing ordinary tab group.' if eligible else
                             'In layout ' + layout + ', create an ordinary tab group with the Tabs menu, then retry.')
                self.ext.refuse('layout has no ordinary tab group', next_step, kind='conflict', layouts=eligible)
            sid = 'collection-' + uuid.uuid4().hex
            profile_key = 'doc/collections/profiles/' + sid
            children, ops = [], []
            from vqro_views import resource_identity
            for resource, view, declaration, view_version in selected:
                label = text(declaration.get('title') or resource.get('name') or resource['id'])
                child = entry(self.ext, view, label)
                binding = self.bound_view(view, resource['id'], declaration, ops, expect=view_version)
                member = {'manual': True, 'view_binding': binding, 'stack': sid, 'entry': child['id'],
                          'label': label, 'work': None,
                          'identity': resource_identity(resource, self.ext.entries, getattr(self.ext, 'epoch', None))}
                ops.append({'op': 'set', 'key': MEMBERS + child['id'], 'value': member, 'expect': 0})
                children.append(child)
            stack = {'presentation': 'stack', 'id': sid, 'title': title, 'tabs': children, 'active': 0,
                     'profiles': {PROFILE: profile_key}}
            group['tabs'].append({'title': title, 'node': stack})
            ops.extend([{'op': 'set', 'key': profile_key, 'value': {'values': dict(PROFILE_DEFAULTS)}, 'expect': 0},
                        {'op': 'set', 'key': key, 'value': root, 'expect': version}])
            result = self.commit(ops, 'collections: create Stack from existing agents (no execution or focus)')
            return dict(result, stack_id=sid, layout=layout, state='created')

    def rename(self, args):
        with self.lock:
            self.fresh()
            self.principal()
            title = self.script_title(args)
            try:
                key, version, root, stack, path = self.locate(args)
            except VqroError as error:
                self.ext.refuse(str(error), 'Pass the exact stack_id and context.layout from the visible Stack menu.', kind=error.kind)
            expected = mapping(args.get('context')).get('layout_version', args.get('expect_layout', version))
            if type(expected) is not int or expected != version:
                self.ext.refuse('Stack layout changed', 'Inspect the Stack again before renaming.', kind='conflict')
            annotation = self.annotation(stack['id'])
            if annotation.get('purpose') == 'helpers':
                self.authorize(annotation)
            if stack['title'] == title:
                return {'stack_id': stack['id'], 'title': title, 'state': 'unchanged'}
            old_title = stack['title']
            if path:
                parent = node_at(root, path[:-1])
                tabs = parent.get('tabs')
                if isinstance(tabs, list) and tabs[path[-1]].get('title') == old_title:
                    tabs[path[-1]]['title'] = title
            stack['title'] = title
            result = self.commit([{'op': 'set', 'key': key, 'value': root, 'expect': version}],
                                 'collections: rename Stack and matching tab (execution unchanged)')
            return dict(result, stack_id=stack['id'], title=title, state='renamed')

    def fresh(self):
        self.ext.fresh()
        if getattr(self.ext, 'degraded', None):
            raise VqroError('collection observations have a gap; refresh before editing', 'unavailable')
        with self.ext.cache_lock:
            self.auth_entries = dict(self.ext.entries)
        self.auth_keys = {'doc/principals/owner'}
        self.binding_guards = {}

    def principal(self):
        return authenticated_principal(self.ext)

    def authorize(self, annotation):
        stack_id = mapping(annotation).get('stack')
        if isinstance(stack_id, str):
            self.auth_keys.add(COLLECTIONS + stack_id)
        principal = self.principal()
        if principal == self.ext.owner():
            return principal
        owner = parent_identity(self.ext, required=True)
        if not same_owner(mapping(annotation).get('owner'), owner):
            raise VqroError('only workspace owner or this exact parent may edit Helpers', 'forbidden')
        # Organization is a layout edit, not a coordination membership change.
        # Exact parent ownership + normal workspace-write admission suffice;
        # Helpers never changes reports_to, grants or request routing.
        return principal

    def commit(self, ops, note, *, extra=()):
        # A concurrent authorization edit refuses. A transient/unknown write is
        # never retried; the UI can inspect the existing resource/transaction.
        self.principal()
        guards = {key: self.auth_entries.get(key, {}).get('version', 0) for key in self.auth_keys}
        guards.update(self.binding_guards)
        guards.update(extra)
        if len(guards) > 1024:
            raise VqroError('authorization snapshot exceeds 1024 guards; use workspace owner recovery', 'too_large')
        result = self.ext.vqro.call('workspace.apply', {'ops': ops, 'preconditions': [
            {'key': key, 'expect': version} for key, version in guards.items()], 'note': note})
        versions = {row['key']: row.get('version') for row in result.get('changes', [])}
        with self.ext.cache_lock:
            for op in ops:
                version = versions.get(op['key'])
                if version is not None and self.ext.version(op['key']) <= version:
                    if op['op'] == 'delete':
                        self.ext.entries.pop(op['key'], None)
                    else:
                        self.ext.entries[op['key']] = {'value': copy.deepcopy(op['value']), 'version': version}
        return result

    def bound_view(self, view, resource, value, ops, *, expect=None):
        key = 'view/' + view
        self.binding_guards[key] = self.ext.version(key) if expect is None else expect
        version = mapping(value.get('collections_binding'))
        if version.get('resource') != resource or not isinstance(version.get('version'), str) or not version['version']:
            version = new_view_binding(resource)
        bound = dict(value, collections_binding=version)
        if self.ext.value(key) != bound:
            ops.append({'op':'set','key':key,'value':bound,'expect':self.binding_guards[key]})
        return dict(version, view=view)

    def locate(self, args, *, changing=False):
        context = mapping(args.get('context'))
        stack_id = args.get('stack_id', context.get('stack_id'))
        layout = context.get('layout', args.get('layout'))
        matches = []
        for key, row in self.ext.entries.items():
            if not key.startswith('layout/') or layout and key != 'layout/' + layout:
                continue
            for node, path in walk(row.get('value')):
                if node.get('presentation') != 'stack' or stack_id and node.get('id') != stack_id:
                    continue
                if not stack_id:
                    leaf_path = context.get('path')
                    if not isinstance(leaf_path, list) or leaf_path[:len(path)] != path:
                        continue
                matches.append((key, row, node, path))
        if not stack_id and matches:
            depth = max(len(match[3]) for match in matches)
            matches = [match for match in matches if len(match[3]) == depth]
        if len(matches) != 1:
            raise VqroError('Stack occurrence missing or ambiguous; choose an occurrence', 'conflict')
        key, row, _, path = matches[0]
        expected = context.get('layout_version', args.get('expect_layout'))
        if changing and (type(expected) is not int or row['version'] != expected):
            raise VqroError('Stack layout changed; select the child again', 'conflict')
        root = copy.deepcopy(row['value'])
        return key, row['version'], root, node_at(root, path), path

    def list(self, args):
        self.fresh()
        return {'stacks': [{'id': node['id'], 'title': node['title'], 'context': {
            'layout': key[7:], 'layout_version': row['version'], 'stack_path': path, 'stack_id': node['id']}}
            for key, row in self.ext.entries.items() if key.startswith('layout/')
            for node, path in walk(row.get('value')) if node.get('presentation') == 'stack']}

    def annotation(self, stack_id):
        return mapping(self.ext.value(COLLECTIONS + stack_id))

    def get(self, args):
        self.fresh()
        _, version, _, stack, _ = self.locate(args)
        children = []
        for child in stack['tabs']:
            annotation = mapping(self.ext.value(MEMBERS + child['id']))
            work = annotation.get('work') if annotation_matches(self.ext, child, annotation) else None
            children.append(dict(copy.deepcopy(child), work=work))
        return {'id': stack['id'], 'title': stack['title'], 'version': version, 'children': children}

    def observe(self, args):
        with self.lock:
            self.fresh()
            prepared = mapping(args.get('_helpers'))
            if not prepared:
                prepared = mapping(prepare_launch(self.ext, {}).get('_helpers'))
            if not prepared:
                raise VqroError('automatic Helpers requires an observed parent', 'invalid')
            owner = copy.deepcopy(mapping(prepared.get('owner')))
            if not isinstance(owner.get('principal'), str) or not isinstance(mapping(owner.get('identity')).get('resource'), str):
                raise VqroError('captured parent identity is unavailable', 'invalid')
            if self.principal() != self.ext.owner() and not same_owner(owner, parent_identity(self.ext, required=True)):
                raise VqroError('launching parent changed; use the existing resource', 'stale')
            annotation = {'purpose': 'helpers', 'owner': owner}
            self.authorize(annotation)
            from collections_state import verified_launch
            protected = verified_launch(self.ext, owner, args.get('resource'))
            member = receipt_member(self.ext, args.get('resource'), args.get('view'))
            member['launch_receipt'] = protected
            key = 'layout/' + str(prepared.get('layout'))
            if self.ext.version(key) != prepared.get('expect'):
                raise VqroError('launch destination changed; use the existing resource', 'conflict')
            root = copy.deepcopy(self.ext.value(key))
            path = prepared.get('path')
            if not isinstance(path, list) or any(type(i) is not int or i < 0 for i in path):
                raise VqroError('invalid captured Helpers path', 'invalid')
            target = node_at(root, path)
            if target is None:
                raise VqroError('launch destination is gone', 'conflict')
            child = entry(self.ext, args['view'], member['label'])
            sid = prepared.get('stack_id')
            ops = []
            if sid:
                if target.get('presentation') != 'stack' or target.get('id') != sid:
                    raise VqroError('Helpers destination changed', 'conflict')
                saved = self.annotation(sid)
                if saved.get('purpose') != 'helpers' or not same_parent_occurrence(saved.get('owner'), owner):
                    raise VqroError('Helpers ownership changed', 'conflict')
                for container, _ in walk(target):
                    for existing in container.get('tabs', []):
                        annotation_row = mapping(self.ext.value(MEMBERS + existing['id']))
                        if (args['view'] in views_in(existing['node']) and annotation_row.get('identity') == member['identity']
                                and annotation_row.get('receipt') == member['receipt']):
                            return {'state': 'recorded', 'stack_id': sid, 'entry_id': existing['id'], 'view': args['view']}
                target['tabs'].append(child)  # active/focus/other expansion defaults stay untouched
            else:
                if (mapping(self.ext.value('view/' + str(target.get('view')))).get('resource') != mapping(owner.get('identity')).get('resource')
                        or owner.get('view') != target.get('view') or owner.get('layout') != prepared.get('layout')
                        or owner.get('path') != path or owner.get('occurrence') != occurrence(root, path, target.get('view'))):
                    raise VqroError('parent occurrence changed', 'conflict')
                sid = 'helpers-' + uuid.uuid4().hex
                profile_key = 'doc/collections/profiles/' + sid
                stack = {'presentation': 'stack', 'id': sid, 'title': 'Helpers', 'tabs': [child], 'active': 0,
                         'profiles': {PROFILE: profile_key}}
                root = replace_at(root, path, {'split': 'h', 'children': [target, stack], 'sizes': [1, 1]})
                owner['path'] = path + [0]
                owner['occurrence'] = occurrence(root, owner['path'], owner['view'])
                annotation['owner'] = owner
                ops.append({'op': 'set', 'key': COLLECTIONS + sid, 'expect': 0,
                            'value': dict(annotation, stack=sid)})
                ops.append({'op': 'set', 'key': profile_key, 'expect': 0,
                            'value': {'values': dict(PROFILE_DEFAULTS)}})
            if sum(key.startswith(MEMBERS) for key in self.ext.entries) >= MAX_MEMBERS:
                raise VqroError('collection annotation limit reached', 'too_large')
            self.auth_keys.add(COLLECTIONS + sid)
            member.update(stack=sid, entry=child['id'])
            view_key = 'view/' + args['view']
            existing_view = self.ext.value(view_key)
            if existing_view is not None and existing_view.get('resource') != args['resource']:
                raise VqroError('ordinary view now binds another resource', 'conflict')
            if existing_view is None:
                value = {'kind': 'terminal', 'resource': args['resource']}
                if member['identity']['kind'] == 'agent':
                    value = {'kind': 'panel', 'owner': 'agents', 'resource': args['resource'], 'agent_binding': True,
                             'title': member['label'], 'items': [{'type': 'text', 'text': 'Loading this agent…'}]}
            else:
                value = existing_view
            member['view_binding'] = self.bound_view(args['view'], args['resource'], value, ops)
            ops.append({'op': 'set', 'key': MEMBERS + child['id'], 'value': member, 'expect': 0})
            ops.append({'op': 'set', 'key': key, 'value': root, 'expect': prepared['expect']})
            result = self.commit(ops, 'collections: observed worker in Helpers (execution unchanged)', extra=[
                ('doc/agent-restore/views/' + args['view'], self.ext.version('doc/agent-restore/views/' + args['view']))])
            return dict(result, state='recorded', stack_id=sid, entry_id=child['id'], view=args['view'])

    def add_existing(self, args):
        """Manual organization needs ordinary workspace-write admission, not a launch grant."""
        with self.lock:
            self.fresh()
            self.principal()
            key, version, root, stack, _ = self.locate(args, changing=True)
            rid = args.get('resource', args.get('picked'))
            view = args.get('view')
            if not rid and not view:
                offset = args.get('offset', 0)
                if type(offset) is not int or offset < 0:
                    raise VqroError('resource offset must be nonnegative', 'invalid')
                choices = sorted((resource for resource in self.ext.resources.values()
                                  if resource.get('kind') in ('agent', 'terminal')
                                  and resource.get('available') is True and not resource.get('stale')),
                                 key=lambda resource: resource['id'])
                items = [{'text': text(resource.get('name') or resource['id']) + ' · ' + resource['kind'],
                          'command': 'collections.add_existing', 'args': dict(args, resource=resource['id'])}
                         for resource in choices[offset:offset + 24]]
                if offset + 24 < len(choices):
                    items.append({'text': 'More resources…', 'command': 'collections.add_existing',
                                  'args': dict(args, offset=offset + 24)})
                self.ext.publish('collections-add-existing', {'title': 'Add existing to ' + stack['title'],
                    'items': items or [{'type': 'text', 'text': 'No observed resources available.'}]})
                return {'client': {'popup': {'view': 'collections-add-existing'}}}
            resource = self.ext.resources.get(rid) if rid else None
            if rid and (not resource or resource.get('kind') not in ('agent', 'terminal')
                        or resource.get('available') is not True or resource.get('stale')):
                raise VqroError('selected existing resource unavailable; nothing launched', 'unavailable')
            if view is None:
                view = ('agents-' if resource['kind'] == 'agent' else 'term-') + rid
            text(view, 'view ID', 256)
            value = self.ext.value('view/' + view)
            ops = []
            if value is None:
                if not resource:
                    raise VqroError('existing view is gone', 'not_found')
                value = {'kind': 'terminal', 'resource': rid}
                if resource['kind'] == 'agent':
                    value = {'kind': 'panel', 'owner': 'agents', 'resource': rid, 'agent_binding': True,
                             'title': resource.get('name') or 'Agent',
                             'items': [{'type': 'text', 'text': 'Loading this agent…'}]}
            elif rid and value.get('resource') != rid:
                raise VqroError('selected view now binds another resource', 'conflict')
            label = text(args.get('title') or value.get('title') or (resource or {}).get('name') or view)
            child = entry(self.ext, view, label)
            stack['tabs'].append(child)
            if resource:
                binding = self.bound_view(view, rid, value, ops)
                from vqro_views import resource_identity
                member = {'manual': True, 'view_binding': binding, 'stack': stack['id'], 'entry': child['id'], 'label': label, 'work': None,
                          'identity': resource_identity(resource, self.ext.entries, getattr(self.ext, 'epoch', None))}
                # Ordinary restore metadata can follow a confirmed native restore,
                # but is never launch authority for this manual organization.
                record = self.ext.value('doc/agent-restore/views/' + view)
                if isinstance(record, dict) and record.get('resource') == rid:
                    member['receipt'] = {'view': view, 'record': record}
                if sum(key.startswith(MEMBERS) for key in self.ext.entries) >= MAX_MEMBERS:
                    raise VqroError('collection annotation limit reached', 'too_large')
                ops.append({'op': 'set', 'key': MEMBERS + child['id'], 'value': member, 'expect': 0})
            ops.append({'op': 'set', 'key': key, 'value': root, 'expect': version})
            result = self.commit(ops, 'collections: add existing occurrence (no launch, grant or input)')
            return dict(result, view=view, entry_id=child['id'], client={'close': True})

    def selected(self, args):
        key, version, root, stack, path = self.locate(args, changing=True)
        eid = args.get('entry_id', mapping(args.get('context')).get('stack_entry_id'))
        child = next((child for child in stack['tabs'] if child['id'] == eid), None)
        if child is None:
            raise VqroError('Stack child is gone', 'conflict')
        annotation_key = MEMBERS + eid
        annotation = copy.deepcopy(mapping(self.ext.value(annotation_key)))
        if not annotation:
            raise VqroError('child has no worker annotation', 'invalid')
        if not annotation_matches(self.ext, child, annotation):
            raise VqroError('child annotation no longer matches this exact view binding; no name-based adoption', 'conflict')
        holder = mapping(annotation.get('binding')) or annotation
        bound_view = holder['view_binding']['view']
        self.binding_guards['view/' + bound_view] = self.ext.version('view/' + bound_view)
        if annotation.get('manual') is True:
            self.principal()  # manual organization has the normal workspace-write admission
        else:
            self.authorize(self.annotation(annotation.get('stack', stack['id'])))
        # Confirmations bind the annotation version too, so restored/rebound
        # workers cannot inherit an old confirmation prepared against an old run.
        expected = args.get('annotation_version', self.ext.version(annotation_key))
        if type(expected) is not int or self.ext.version(annotation_key) != expected:
            raise VqroError('worker binding/annotation changed', 'conflict')
        return key, version, root, stack, path, child, annotation_key, annotation

    def done(self, args):
        with self.lock:
            self.fresh()
            key, version, root, stack, _, child, annotation_key, annotation = self.selected(args)
            flag = args.get('done', True)
            if type(flag) is not bool:
                raise VqroError('done must be boolean', 'invalid')
            actor = self.principal()
            annotation['work'] = {'state': 'done', 'by': actor, 'label': 'done by ' + actor} if flag else None
            child['title'] = annotation['label'] + (' · done by ' + actor if flag else '')
            return self.commit([
                {'op': 'set', 'key': key, 'value': root, 'expect': version},
                {'op': 'set', 'key': annotation_key, 'value': annotation, 'expect': self.ext.version(annotation_key)}],
                'collections: explicitly record work done (not runtime state)')

    def archive(self, args):
        if args.get('cancel') is True:
            return {'client': {'close': True}}
        with self.lock:
            self.fresh()
            key, version, root, stack, _, child, annotation_key, annotation = self.selected(args)
            holder = mapping(annotation.get('binding')) or annotation
            identity = mapping(holder.get('identity'))
            resource = self.ext.resources.get(identity.get('resource'))
            current = resource is not None and same_identity(identity, resource, self.ext.entries, getattr(self.ext, 'epoch', None))
            native = mapping(mapping((resource or {}).get('data')).get('agent'))
            running = not current or not ended(resource) and native.get('lifecycle') != 'ended'
            if running and args.get('confirm') is not True:
                popup = 'collections-archive-' + child['id']
                saved = dict(args, annotation_version=self.ext.version(annotation_key))
                self.ext.contribute({'view/' + popup: {'kind': 'panel', 'title': 'Archive worker?', 'items': []}}, exclusive=False)
                self.ext.publish(popup, {'title': 'Archive ' + annotation['label'] + '?', 'items': [
                    {'type': 'text', 'style': 'warn', 'text': annotation['label'] + ' is still running or unavailable; this will not stop it.'},
                    {'type': 'text', 'text': 'Move from ' + stack['title'] + ' to Archived. Undo restores the organization, not execution.'},
                    {'text': 'Cancel', 'command': 'collections.archive', 'args': dict(saved, cancel=True)},
                    {'text': 'Archive ' + annotation['label'], 'command': 'collections.archive', 'args': dict(saved, confirm=True)}]})
                return {'client': {'popup': {'view': popup, 'width': 72}}, 'state': 'confirmation opened; not archived'}
            archived = next((row for row in stack['tabs'] if mapping(row.get('node')).get('id') == stack['id'] + '-archived'), None)
            stack['tabs'].remove(child)
            child['expanded'] = False  # A new slot in Archived, retaining its body request.
            if archived is None:
                archived = {'id': 'entry-' + uuid.uuid4().hex, 'title': 'Archived', 'expanded': False, 'size': 1,
                            'node': {'presentation': 'stack', 'id': stack['id'] + '-archived', 'title': 'Archived', 'tabs': [child], 'active': 0}}
                stack['tabs'].append(archived)
            else:
                archived['node']['tabs'].append(child)
            stack['active'] = min(stack.get('active', 0), len(stack['tabs']) - 1)
            # Annotation stores origin identity, never an ordered roster or a
            # second archived flag. The child's actual location is the layout.
            annotation['archive_origin'] = stack['id']
            return self.commit([
                {'op': 'set', 'key': key, 'value': root, 'expect': version},
                {'op': 'set', 'key': annotation_key, 'value': annotation, 'expect': self.ext.version(annotation_key)}],
                'collections: archive child (still running; no stop)')

    def unarchive(self, args):
        with self.lock:
            self.fresh()
            key, version, root, source, source_path, child, annotation_key, annotation = self.selected(args)
            destination = next((node for node, _ in walk(root) if node.get('presentation') == 'stack'
                                and node.get('id') == annotation.get('archive_origin')), None)
            if destination is None or source is destination:
                raise VqroError('archive origin is unavailable; use Move child', 'conflict')
            source['tabs'].remove(child)
            if not source['tabs']:
                parent = node_at(root, source_path[:-1])
                if parent is not destination:
                    raise VqroError('archived subtree moved; use Move child', 'conflict')
                destination['tabs'].pop(source_path[-1])
            else:
                source['active'] = min(source.get('active', 0), len(source['tabs']) - 1)
            child['expanded'] = False  # A new slot back in the destination, not a runtime rebind.
            destination['tabs'].append(child)
            destination['active'] = min(destination.get('active', 0), len(destination['tabs']) - 1)
            annotation.pop('archive_origin', None)
            return self.commit([
                {'op': 'set', 'key': key, 'value': root, 'expect': version},
                {'op': 'set', 'key': annotation_key, 'value': annotation, 'expect': self.ext.version(annotation_key)}],
                'collections: unarchive child (execution unchanged)')

    def remove(self, args):
        """Remove one layout occurrence; never stop/forget a resource or delete its view."""
        if args.get('cancel') is True:
            return {'client': {'close': True}}
        with self.lock:
            self.fresh()
            self.principal()
            key, version, root, stack, _ = self.locate(args, changing=True)
            eid = args.get('entry_id', mapping(args.get('context')).get('stack_entry_id'))
            matches = [(index, child) for index, child in enumerate(stack['tabs']) if child.get('id') == eid]
            if len(matches) != 1:
                self.ext.refuse('Stack child missing or ambiguous', 'Select the exact child again.', kind='conflict')
            index, child = matches[0]
            annotation_key = MEMBERS + eid
            annotation = mapping(self.ext.value(annotation_key))
            self.auth_keys.add(annotation_key)
            if annotation and not annotation_matches(self.ext, child, annotation):
                self.ext.refuse('child binding changed', 'Select the exact child again.', kind='conflict')
            if annotation.get('manual') is not True and self.annotation(stack['id']).get('purpose') == 'helpers':
                self.authorize(self.annotation(stack['id']))
            from vqro_views import resource_identity
            bindings, identities, running = {}, {}, False
            for view in views_in(child['node']):
                declaration = self.ext.value('view/' + view)
                bindings[view] = self.ext.version('view/' + view)
                self.binding_guards['view/' + view] = bindings[view]
                rid = mapping(declaration).get('resource')
                resource = self.ext.resources.get(rid) if rid else None
                identities[view] = resource_identity(resource, self.ext.entries, getattr(self.ext, 'epoch', None)) if resource else None
                if declaration is None or rid and (resource is None or not ended(resource)
                        and mapping(mapping(resource.get('data')).get('agent')).get('lifecycle') != 'ended'):
                    running = True
            if args.get('confirm') is True:
                if (args.get('annotation_version') != self.ext.version(annotation_key)
                        or args.get('bindings') != bindings or args.get('identities') != identities):
                    self.ext.refuse('confirmation binding changed', 'Select the child and confirm again.', kind='conflict')
            elif running:
                saved = {'layout': key[7:], 'expect_layout': version, 'stack_id': stack['id'], 'entry_id': eid,
                         'bindings': bindings, 'identities': identities,
                         'annotation_version': self.ext.version(annotation_key)}
                popup = 'collections-remove-' + eid
                self.ext.contribute({'view/' + popup: {'kind': 'panel', 'title': 'Remove from collection?', 'items': []}}, exclusive=False)
                self.ext.publish(popup, {'title': 'Remove ' + str(child.get('title') or 'child') + ' from ' + stack['title'] + '?', 'items': [
                    {'type': 'text', 'wrap': True, 'focusable': False,
                     'text': 'Programs keep running. This only removes the child from this collection; no program, view or conversation is stopped or deleted.'},
                    {'text': 'Cancel', 'command': 'collections.remove', 'args': dict(saved, cancel=True)},
                    {'text': 'Remove from collection', 'command': 'collections.remove', 'args': dict(saved, confirm=True)}]})
                return {'state': 'confirmation opened; nothing removed', 'client': {'popup': {'view': popup, 'width': 72}}}
            stack['tabs'].pop(index)
            if not stack['tabs']:
                from vqro_empty_tabs import EMPTY_PANEL, EMPTY_VIEW, placeholder_tab
                from vqro_extension_names import extension_backing
                from tab_stacks import stack_entry
                owner = extension_backing('tabs', dict(getattr(self.ext, 'snapshot_header', {}) or {}, entries=self.ext.entries))
                if self.ext.value('view/' + EMPTY_VIEW) != dict(EMPTY_PANEL, owner=owner):
                    self.ext.refuse('existing tabs placeholder is unavailable or modified',
                                    'Restore the tabs-owned empty placeholder before removing the last child.', kind='unavailable')
                self.binding_guards['view/' + EMPTY_VIEW] = self.ext.version('view/' + EMPTY_VIEW)
                stack['tabs'] = [stack_entry(placeholder_tab(), [])]
                stack['active'] = 0
            else:
                active = stack.get('active', 0)
                stack['active'] = min(active - 1 if active >= index and active > 0 else active, len(stack['tabs']) - 1)
            result = self.commit([{'op': 'set', 'key': key, 'value': root, 'expect': version}],
                                 'collections: remove occurrence only (programs keep running; Undo restores)')
            return dict(result, removed_entry=eid, state='removed', client={'close': True})

    def configure(self, args):
        with self.lock:
            self.fresh()
            if self.principal() != self.ext.owner():
                raise VqroError('workspace owner changes collection defaults', 'forbidden')
            lines = args.get('expanded_tail_lines', args.get('text'))
            if 'expanded_tail_lines' not in args and isinstance(lines, str) and lines.isascii() and lines.isdigit():
                lines = int(lines)
            if type(lines) is not int or not 1 <= lines <= 100:
                raise VqroError('expanded_tail_lines must be an integer 1–100', 'invalid')
            expected = args.get('expect', self.ext.version(SETTINGS))
            value = dict(mapping(self.ext.value(SETTINGS)), expanded_tail_lines=lines)
            result = self.commit([{'op': 'set', 'key': SETTINGS, 'value': value, 'expect': expected}],
                                 'collections: expanded output preference (existing sizes unchanged)')
            return dict(result, expanded_tail_lines=lines, client={'close': True})

    def settings(self, args):
        self.fresh()
        self.ext.publish('collections-settings', {'title': 'Collection settings', 'items': [
            {'type': 'text', 'text': 'Expanded tail rows: ' + str(tail_lines(self.ext)) + ' · desired output density, not a size guarantee.'},
            {'text': 'Expanded tail rows… (1–100)', 'command': 'collections.configure', 'input': 'Rows',
             'args': {'expect': self.ext.version(SETTINGS)}, 'prefill': str(tail_lines(self.ext))},
            {'type': 'text', 'text': 'Future Helper bodies use tail rows + 4 for input/disclosure. Manually resized bodies do not change.'},
            {'text': 'Apply to existing Helper bodies', 'command': 'collections.apply_defaults', 'args': args}]})
        return {'client': {'popup': {'view': 'collections-settings', 'width': 72}}}

    def apply_defaults(self, args):
        with self.lock:
            self.fresh()
            key, version, root, stack, _ = self.locate(args, changing=True)
            annotation = self.annotation(stack['id'])
            self.authorize(annotation)
            if annotation.get('purpose') != 'helpers':
                raise VqroError('select a Helpers Stack', 'invalid')
            for node, _ in walk(stack):
                if node.get('presentation') == 'stack':
                    for child in node['tabs']:
                        if self.ext.value(MEMBERS + child['id']) is not None:
                            child['size'] = {'cells': body_rows(self.ext)}
            return self.commit([{'op': 'set', 'key': key, 'value': root, 'expect': version}],
                               'collections: explicitly apply output default to existing Helper bodies')

    def agent_view(self, args):
        with self.lock:
            self.fresh()
            try:
                key, version, root, stack, path = self.locate(args)
            except VqroError:
                if 'axis' in args:
                    raise
                choices = self.list({})['stacks']
                view = 'collections-profile-picker'
                self.ext.publish(view, {'title': 'Agent view — choose Stack occurrence', 'items': [
                    {'text': row['title'], 'command': 'collections.agent_view', 'args': {'context': row['context']}}
                    for row in choices] or [{'type': 'text', 'text': 'No Stack occurrence available.'}]})
                return {'client': {'popup': {'view': view}}}
            profile_key = mapping(stack.get('profiles')).get(PROFILE)
            profile_stack = stack
            # A nested Stack without an explicit binding inherits its nearest
            # explicit Stack ancestor, including that record's edit authority.
            if not profile_key:
                ancestors = [(ancestor, ancestor_path) for ancestor, ancestor_path in walk(root)
                             if ancestor.get('presentation') == 'stack' and ancestor_path != path
                             and path[:len(ancestor_path)] == ancestor_path
                             and mapping(ancestor.get('profiles')).get(PROFILE)]
                if ancestors:
                    profile_stack, _ = max(ancestors, key=lambda pair: len(pair[1]))
                    profile_key = profile_stack['profiles'][PROFILE]
            profile_key = profile_key or 'doc/collections/profiles/' + stack['id']
            defaults = dict(PROFILE_DEFAULTS)
            for axis, value in mapping(mapping(self.ext.value(profile_key)).get('values')).items():
                if axis in PROFILE_AXES and value in PROFILE_AXES[axis]:
                    defaults[axis] = value
            if 'axis' in args:
                self.authorize(self.annotation(profile_stack['id']))
                axis, value = args.get('axis'), args.get('value')
                if not isinstance(axis, str) or axis not in PROFILE_AXES or value not in PROFILE_AXES[axis]:
                    raise VqroError('unknown presentation axis/value; no execution settings here', 'invalid')
                expected = args.get('expect')
                if type(expected) is not int:
                    raise VqroError('profile edits require the selected version', 'invalid')
                defaults[axis] = value
                ops = [{'op': 'set', 'key': profile_key, 'value': {'values': defaults}, 'expect': expected}]
                if not mapping(stack.get('profiles')).get(PROFILE) and profile_key.endswith('/' + stack['id']):
                    stack.setdefault('profiles', {})[PROFILE] = profile_key
                    ops.append({'op': 'set', 'key': key, 'value': root, 'expect': version})
                self.commit(ops, 'collections: all agent children presentation only', extra=[(key, version)])
            context = {'layout': key[7:], 'layout_version': self.ext.version(key), 'stack_id': stack['id'], 'stack_path': path}
            items = [{'type': 'text', 'text': 'View settings apply to all agent children. Current and future descendants inherit.'}]
            items.extend(presentation_rows(defaults, PROFILE_AXES, 'collections.agent_view',
                         {'context': context, 'expect': self.ext.version(profile_key)}, axis_arg='axis'))
            items.append({'text': 'Collection settings…', 'command': 'collections.settings', 'args': {'context': context}})
            popup = 'collections-agent-view'
            self.ext.publish(popup, {'title': 'Agent view for ' + stack['title'], 'items': items})
            return {'client': {'popup': {'view': popup, 'width': 64}}}


def main():
    ext = Extension('collections', event_types=['entries', 'resource', 'resource.removed', 'provider'])
    Collections(ext)
    ext.contribute({
        **Collections.PANELS,
        'menu/collections.add-existing': {'where': 'stack', 'label': 'Add existing…', 'command': 'collections.add_existing', 'order': 5},
        'menu/collections.agent-view': {'where': 'stack', 'label': 'Agent view…', 'command': 'collections.agent_view', 'order': 10},
        # Stack menu context carries stack_id; client.stack uses that exact target.
        'menu/collections.expand-all': {'where': 'stack', 'label': 'Expand all', 'command': 'client.stack', 'args': {'action': 'expand_all'}, 'order': 11},
        'menu/collections.collapse-all': {'where': 'stack', 'label': 'Collapse all', 'command': 'client.stack', 'args': {'action': 'collapse_all'}, 'order': 12},
        'menu/collections.settings': {'where': 'stack', 'label': 'Collection settings…', 'command': 'collections.settings', 'order': 20},
        'menu/collections.to-tabs': {'where': 'stack', 'label': 'Convert this Stack to tabs', 'command': 'tabs.convert_to_tabs', 'order': 30},
        'menu/collections.move-child': {'where': 'stack_child', 'label': 'Move child to Stack or tab group…', 'command': 'tabs.move_stack_child', 'order': 30},
        'menu/collections.done': {'where': 'stack_child', 'label': 'Mark work done (by me)', 'command': 'collections.done', 'order': 40},
        'menu/collections.archive': {'where': 'stack_child', 'label': 'Archive… (does not stop)', 'command': 'collections.archive', 'order': 50},
        'menu/collections.remove': {'where': 'stack_child', 'label': 'Remove from collection…', 'command': 'collections.remove', 'order': 52},
        'menu/collections.unarchive': {'where': 'stack_child', 'label': 'Unarchive', 'command': 'collections.unarchive', 'order': 51},
    }, exclusive=True)
    try:
        migrate_collapsed_defaults(ext)
    except VqroError as error:
        ext.notify('Collection folding migration did not finish: ' + str(error), 'warn')
    ext.run()


if __name__ == '__main__':
    main()
