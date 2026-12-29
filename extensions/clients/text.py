#!/usr/bin/env python3
"""vqro text client: a plain, line-based client of the `base` profile (D29), stdlib only.

It renders the workspace as text: an outline of the active layout, panels as numbered rows, menus, the command
palette and the shared recovery content (prefix menu, safe-mode chooser). It is meant for scripts, agents and
screen readers, and it is the second, independent implementation of the client contract (the model is
`vqro_client_model.py`, checked against `tests/fixtures/client/*.json`). It does not show terminal contents (no
`terminal` profile) and never answers terminal queries.

    vqro ui text                      interactive: type `help`
    vqro ui text -- --once 'show; p'  run commands, print, exit
"""
import json
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(1, os.path.dirname(HERE))  # vqro_ext.py beside the bundled extensions
import vqro_client_model as model  # noqa: E402
from vqro_client_transcript import projection as transcript_projection  # noqa: E402
from vqro_ext import Vqro, VqroError  # noqa: E402

FEATURES = model.BASE_FEATURES + ["icon_names", "current_when", "markdown", "pin", "composer", "multiline", "facets", "sort", "columns",
                                  "message", "fold", "card", "layout_stack", "status_chip@1"]
WIDTH = 100  # formatted text is laid out at this width
HELP = """commands (numbers refer to the last listing):
  show                    this client's layout: stacks, tabs and numbered panes (* = focused)
  stack <expand|collapse|focus|enter|reveal|next|prev|choose> [<stack id> [<entry id>]]
                          local Stack outline controls; focus selects a title, enter selects its body
  focus <pane>            focus a pane; `view` then shows it
  view [<pane>|<view id>] a pane's content: panel rows numbered; terminals are named only
  do <row>[.<chip>] [<value or text>]   activate a row (or chip) of the shown panel; on a composer, send the text
                          (`\\n` is a new line in composers and multi-line prompts)
  set <row> <arg> <value> choose a composer control's value (kept here until sent)
  history <row> up|down    recall previous/next submitted text as a draft; never sends
  page <n> | filter <text> | expand <row> | collapse <row>     panel display state
  facet <key> <value|all> | sort [<n>|given]   the shown panel's Show choices and sort (where it offers them)
  menu <pane|tab|tabbar|stack|stack_child|status> [<n>]  contributed items for the focused target, or run one
  p [<n>]                 the prefix menu: key bindings and recovery (always available); run row n
  commands [<filter>]     the command palette; run <name> [<json args>]
  safe [toggle <name> | apply | leave]  the safe-mode recovery chooser
  ?                       show/hide hints for the last listed picker/menu; otherwise help (never chooses)
  help | quit"""


def text_of(value):
    return value if isinstance(value, str) else ""


def current_gutter(item):
    when = item.get("current_when")
    return 2 if isinstance(when, dict) and isinstance(when.get("layout"), str) else 0


class TextClient:
    def __init__(self, socket_path, out=sys.stdout):
        self.out = out
        self.lock = threading.RLock()
        self.ws = model.Workspace()
        self.window = model.Window()  # the layout (workspace) this client shows: its own, never shared state
        self.focus = 0
        self.focus_last = None  # the pane focused before (client.focus {dir: last})
        self.seen = {}  # resource id -> what it reported when its tab was last shown (tab marks)
        self.shown = None          # the view whose rows were listed last (a pane's view or a popup)
        self.popup = None          # a view a command asked to show (reply hint), until closed
        self.state = {}            # per view: {page, filter, open}
        self.listed = []           # the last numbered rows of `self.shown`
        self.menu = []             # the last listed menu/prefix rows: (label, binding)
        self._hint_listing = None  # display-only labels/help, never action callbacks
        self._hint_shown = False
        self.safe_selected = set()
        self.composers = {}           # (view, composer row id) -> client-local control values
        self.vqro = Vqro(socket_path, self.on_message, recover_notifications=True)
        self.info = self.vqro.call("hello", model_hello())
        self.resync()

    # ---- protocol -------------------------------------------------------------------------------------------

    def resync(self):
        snap = self.load_snapshot()
        try:
            self.vqro.call("events.subscribe", {"from": snap["seq"], "epoch": snap["epoch"], "partial_resources": True})
        except VqroError as e:
            if e.kind != "conflict":  # already subscribed on this connection
                raise

    def load_snapshot(self):
        """Replace the cache with a fresh snapshot (events up to its `seq` are then ignored as already applied).
        Snapshots can be taken concurrently (a background resync and a command's refresh); one older than the cache
        (same epoch, lower seq) is dropped, so a late reply never rolls back newer state."""
        snap = self.vqro.call("workspace.snapshot")
        with self.lock:
            if snap.get("epoch") == self.ws.epoch and snap.get("seq", 0) < self.ws.seq:
                return snap
            was = self.ws.load(snap)
            self.safe_mode_changed(self.ws.safe_mode, was)
            self.settle_window()
            notices = self.reconcile_composers()
        for notice in notices:
            self.say(notice)
        return snap

    def on_message(self, method, params):
        if method == "missed":
            self.resync()
            return None
        if method != "event":
            return None
        with self.lock:
            changes = self.ws.apply(params)
            notices = self.reconcile_composers()
        for notice in notices:
            self.say(notice)
        for change, data in changes:
            if change == "resync":
                self.resync()
            elif change == "notify":
                self.say(("! " if data.get("style") in ("warn", "error") else "* ") + text_of(data.get("text")))
            elif change == "failed":
                self.say(f"! extension {data} failed (p lists its restart)")
            elif change == "safe_mode":
                self.safe_mode_changed(*data)
            elif change == "entries":
                with self.lock:
                    self.settle_window()
        return None

    def hint_listing(self, entries, lines, legacy=None, heading=None):
        """One optional disclosure used by option/control choices and contributed menus."""
        hints = []
        for entry in entries:
            value = entry.get('hint') if isinstance(entry, dict) else None
            value = model.cell_text(' '.join(value.split())) if isinstance(value, str) else ''
            if model._width(value) > WIDTH - 4:
                clipped, used = '', 0
                for char in value:
                    cells = model._cw(char)
                    if used + cells + 1 > WIDTH - 4:
                        break
                    clipped += char
                    used += cells
                value = clipped + '…'
            hints.append(value)
        self._hint_listing = (list(zip(lines, hints)), heading) if any(hints) else None
        self._hint_shown = False
        return self.hint_lines() if self._hint_listing else legacy if legacy is not None else lines

    def hint_lines(self):
        listing = getattr(self, '_hint_listing', None)
        if listing is None:
            return ['no hints for the last listed picker or menu']
        rows, heading = listing
        lines = [heading] if heading else []
        for label, hint in rows:
            lines.append(label)
            if getattr(self, '_hint_shown', False) and hint:
                lines.append('    ' + hint)
        return lines + ['  ?  hints']

    def toggle_hints(self):
        self._hint_shown = not getattr(self, '_hint_shown', False)
        return self.hint_lines()

    def option_choice(self, item, rest):
        options = item['options']
        option = options[int(rest) - 1] if rest.isdigit() and 0 < int(rest) <= len(options) else \
            next((o for o in options if isinstance(o, dict) and rest and (rest == text_of(o.get('label')) or rest == str(o.get('value')))), None)
        if isinstance(option, dict):
            self._hint_listing = None
            return option, None
        pairs = [(i, o) for i, o in enumerate(options) if isinstance(o, dict)]
        labels = [text_of(o.get('label')) or str(o.get('value')) for _, o in pairs]
        legacy = ['choose one (number, label or value): ' + '; '.join(f'{i + 1}) {label}' for (i, _), label in zip(pairs, labels))]
        lines = [f'{i + 1:>3}. {label}' for (i, _), label in zip(pairs, labels)]
        return None, self.hint_listing([o for _, o in pairs], lines, legacy=legacy, heading='choose one (number, label or value):')

    def settle_window(self):
        settled = self.window.settle(self.ws)
        self.settle_stacks()
        if isinstance(settled, dict) and "Closed" in settled:
            closed = settled["Closed"]
            self.say(f"* workspace {closed['was']} closed; showing {closed['now']}")

    def safe_mode_changed(self, on, was):
        if on and not was:
            self.safe_selected = set(self.ws.safe_mode_allow)
            self.say("! safe mode: nothing starts automatically. `safe` shows the recovery choices.")
        elif was and not on:
            self.say("* safe mode left")

    def say(self, line):
        with self.lock:
            print(line, file=self.out, flush=True)

    # ---- layout ---------------------------------------------------------------------------------------------

    def active_layout(self):
        """This client's layout: its own choice, starting from the shared default (vqro_client_model.Window)."""
        name = self.window.shown(self.ws)
        return name, self.ws.entries.get(f"layout/{name}") if name else None

    def layout_outline(self, hidden=False, layout=None):
        """One walk for the text outline, panes and occurrence contexts. Unknown presentation means tabs."""
        name, root = self.active_layout() if layout is None else (layout, self.ws.entries.get(f'layout/{layout}'))
        overrides = getattr(self, 'stack_open', {})

        def walk(node, path, depth, tab, stack, chain, relative, visible):
            if not isinstance(node, dict):
                return
            record = dict(node=node, path=path, depth=depth, tab=tab, stack=stack, visible=visible,
                          occurrence=[name, *chain, 'leaf', *map(str, relative)])
            if isinstance(node.get('view'), str):
                yield dict(record, kind='view', occurrence=record['occurrence'] + [node['view']])
            elif isinstance(node.get('children'), list):
                yield dict(record, kind='split')
                for i, child in enumerate(node['children']):
                    yield from walk(child, path + [i], depth + 1, tab, stack, chain, relative + [i], visible)
            elif isinstance(node.get('tabs'), list) and node['tabs']:
                if node.get('presentation') == 'stack':
                    yield dict(record, kind='stack')
                    for i, entry in enumerate(node['tabs']):
                        key = (name, node.get('id'), entry.get('id'))
                        expanded = overrides.get(key, entry.get('expanded', True))
                        child_stack = dict(id=node.get('id'), path=path, entry=entry.get('id'), key=key)
                        child_chain = [*chain, 'stack', node.get('id'), entry.get('id')]
                        yield dict(record, kind='entry', node=entry, path=path + [i], depth=depth + 1,
                                   stack=child_stack, expanded=expanded, occurrence=[name, *child_chain])
                        if expanded or hidden:
                            yield from walk(entry.get('node'), path + [i], depth + 2, tab, child_stack,
                                            child_chain, [], visible and expanded)
                else:
                    yield dict(record, kind='tabs')
                    active = node.get('active', 0)
                    active = max(0, min(active if type(active) is int else 0, len(node['tabs']) - 1))
                    for i in (range(len(node['tabs'])) if hidden else [active]):
                        yield from walk((node['tabs'][i] or {}).get('node'), path + [i], depth + 1,
                                        (path, i, node['tabs']), stack, chain, relative + [i], visible and i == active)
        return list(walk(root, [], 0, None, None, [], [], True))

    def leaves(self):
        """(view id, path, depth, nearest actual tab group) for visible ordinary panes."""
        return [(r['node']['view'], r['path'], r['depth'], r['tab'])
                for r in self.layout_outline() if r['kind'] == 'view']

    def declared_layout_records(self):
        return [r for key in self.ws.entries if key.startswith('layout/')
                for r in self.layout_outline(True, key[len('layout/'):])]

    def settle_stacks(self):
        declared = {r['stack']['key'] for r in self.declared_layout_records() if r['kind'] == 'entry'}
        self.stack_open = {key: value for key, value in getattr(self, 'stack_open', {}).items() if key in declared}
        active = {r['stack']['key'] for r in self.layout_outline() if r['kind'] == 'entry'}
        if getattr(self, 'stack_focus', None) not in active:
            self.stack_focus = None
        leaves = [r for r in self.layout_outline() if r['kind'] == 'view']
        occurrence = getattr(self, 'focus_occurrence', None)
        if occurrence:
            self.focus = next((i for i, r in enumerate(leaves) if r['occurrence'] == occurrence), 0)
            if self.focus < len(leaves):
                self.focus_occurrence = leaves[self.focus]['occurrence']

    def focus_body(self, index):
        leaves = [r for r in self.layout_outline() if r['kind'] == 'view']
        self.focus = max(0, min(index, len(leaves) - 1))
        self.focus_occurrence = leaves[self.focus]['occurrence'] if leaves else None
        self.stack_focus = None
        self.listed = []

    def view_title(self, view):
        v = self.ws.entries.get(f"view/{view}") or {}
        if isinstance(v.get("title"), str):
            return v["title"]
        r = self.ws.resources.get(v.get("resource")) or {}
        return text_of(r.get("name")) or (model.command_label(r) if r else view)

    def view_resource(self, view):
        v = self.ws.entries.get(f"view/{view}")
        return v.get("resource") if isinstance(v, dict) else None

    def tab_resource(self, tab):
        """The resource of a tab's only view (program titles), or None."""
        node = (tab or {}).get("node") if isinstance(tab, dict) else None
        view = node.get("view") if isinstance(node, dict) else None
        v = self.ws.entries.get(f"view/{view}") if isinstance(view, str) else None
        return self.ws.resources.get(v.get("resource")) if isinstance(v, dict) else None

    @staticmethod
    def occurrence_selector(record):
        node = record['node'].get('node', {}) if record['kind'] == 'entry' else record['node']
        if not isinstance(node.get('view'), str):
            return None  # structural context, never a first descendant
        chain = record['occurrence'][1:]
        entries = []
        at = 0
        while at + 2 < len(chain) and chain[at] == 'stack':
            entries.append({'stack_id': chain[at + 1], 'stack_entry_id': chain[at + 2]})
            at += 3
        return {'entries': entries, 'view': node['view']}

    def occurrence_matches(self, selector=None, view=None, hidden=False, layout=None):
        return [r for r in self.layout_outline(hidden, layout) if r['kind'] == 'view'
                and (view is None or r['node']['view'] == view)
                and (selector is None or self.occurrence_selector(r) == selector)]

    def ctx(self, index=None, record=None):
        """`args.context` for a pane or structural child title, as every client sends it."""
        records = self.layout_outline()
        title = None
        if record is not None:
            title = record if record['kind'] == 'entry' else None
        elif index is None:
            title = next((r for r in records if r['kind'] == 'entry'
                          and r['stack']['key'] == getattr(self, 'stack_focus', None)), None)
        leaves = [r for r in records if r['kind'] == 'view']
        index = self.focus if index is None else index
        if record is None:
            if title is None and not leaves:
                return {}
            record = title or leaves[max(0, min(index, len(leaves) - 1))]
        node = record['node'].get('node', {}) if title else record['node']
        view, path, tab = node.get('view'), record['path'], record['tab']
        name, _ = self.active_layout()
        v = self.ws.entries.get(f"view/{view}") or {}
        resource = v.get("resource") if isinstance(v.get("resource"), str) else None
        r = self.ws.resources.get(resource) or {}
        ctx = {"layout": name, "layout_version": self.ws.versions.get(f"layout/{name}"), "path": path, "view": view,
               "kind": v.get("kind"), "resource": resource, "resource_kind": r.get("kind"), "live": r.get("state") == "live",
               "title": self.view_title(view), "tab_title": None}
        if record['stack']:
            stack = record['stack']
            ctx.update(stack_id=stack['id'], stack_path=stack['path'], stack_entry_id=stack['entry'],
                       occurrence=self.occurrence_selector(record))
        entry_title = title or next((r for r in records if r['kind'] == 'entry' and r['path'] == path), None)
        if entry_title:
            ctx['title'] = entry_title['node'].get('title', '')
        if tab:
            tab_path, tab_index, tabs = tab
            ctx.update(tab_path=tab_path, tab_index=tab_index, tab_title=(tabs[tab_index] or {}).get("title"))
        if self.shown_of(view) != view:
            ctx["shown_view"] = self.shown_of(view)
        # A panel's live `menu_context` joins as `menu.<key>` (core-protocol.md, menus).
        extra = (self.panel_value(view) or {}).get("menu_context") if (self.ws.entries.get(f"view/{self.shown_of(view)}") or {}).get("kind") == "panel" else None
        if isinstance(extra, dict):
            ctx.update({f"menu.{k}": x for k, x in extra.items() if not isinstance(x, (dict, list))})
        return ctx

    def show(self):
        info = getattr(self, "info", {})
        notice = ["OWNER UNSET: " + str(info.get("owner_notice") or "bootstrap an explicit owner, then reconnect")] if info.get("owner_unset") else []
        name, root = self.active_layout()
        if root is None:
            return notice + ["no active layout (try `p` and reset layout)"]
        lines = notice + [f"layout {name}"]

        def tabs_line(node, depth):
            tabs = node["tabs"]
            active = node.get("active", 0) if isinstance(node.get("active"), int) else 0
            setting = self.ws.entries.get(model.TABS_ENTRY)
            style = model.tab_style(setting or {})
            name = lambda t: model.tab_title(setting, text_of((t or {}).get("title")) or "tab", self.tab_resource(t))

            def mark(i, t):
                """A mark on an inactive tab (model.tab_mark), as a word; showing a tab remembers its resources."""
                rids = [r for r in (self.view_resource(v) for v in model_views((t or {}).get("node"))) if r in self.ws.resources]
                for r in rids:
                    if i == active or r not in self.seen:
                        self.seen[r] = model.seen_of(self.ws.resources[r])
                    if i == active:
                        self.ws.reached.pop(r, None)
                found = None if i == active else model.tab_mark(setting, [self.ws.resources[r] for r in rids], [self.seen[r] for r in rids],
                                                                [self.ws.reached.get(r) for r in rids])
                return f" !{found}" if found else ""
            ended = lambda t: f" ({model.tab_state(t)})" if model.tab_state(t) else ""  # text's form of the dim style
            return "  " * depth + "tabs: " + "  ".join(f"[{model.tab_label(style, i, name(t)).strip()}{'*' if i == active else ''}{ended(t)}{mark(i, t)}]"
                                                      for i, t in enumerate(tabs))

        numbered = []
        # Stack-aware traversal keeps pane numbering identical to leaves(); collapsed entries still have titles.
        for record in self.layout_outline():
            node, depth, kind = record['node'], record['depth'] + 1, record['kind']
            pad = '  ' * depth
            if kind == 'stack':
                lines.append(pad + f"stack {node.get('title', '')} ({node.get('id', '')})")
            elif kind == 'entry':
                focused = record['stack']['key'] == getattr(self, 'stack_focus', None)
                child = node.get('node') or {}
                view = child.get('view')
                value = model.merged(self.shown_of(view), self.ws.entries, self.ws.live) if isinstance(view, str) else None
                status = ''
                if (value or {}).get('kind') == 'panel':
                    status = text_of(value.get('title_right'))
                elif (value or {}).get('kind') == 'terminal':
                    resource = self.ws.resources.get(value.get('resource')) or {}
                    if resource.get('available') is False or resource.get('stale') is True:
                        status = 'unavailable'
                    elif resource.get('available') is True and resource.get('state') == 'live':
                        status = 'running'
                    elif resource.get('state') == 'finished':
                        status = 'exited'
                if status:
                    status = '● ' + status.removeprefix('●').lstrip()
                lines.append(pad + ('*' if focused else ' ') + f" {node.get('title', '')} [{node.get('id', '')}] "
                             + ('expanded' if record['expanded'] else 'collapsed') + (f' · {status}' if status else ''))
            elif kind == 'tabs':
                lines.append(tabs_line(node, depth))
            elif kind == 'split':
                lines.append(pad + ('split stacked' if node.get('split') == 'v' else 'split side by side'))
            elif kind == 'view':
                n = len(numbered)
                numbered.append(node['view'])
                mark = '*' if n == self.focus and not getattr(self, 'stack_focus', None) else ' '
                lines.append(pad + f"{mark}pane {n + 1}: {self.view_title(node['view'])} ({self.kind_of(node['view'])})")
        if self.ws.safe_mode:
            lines.append("! safe mode is on: `safe` shows the recovery choices")
        return lines

    def shown_of(self, view):
        """The view drawn for `view`: itself, or its fallback when this client can't render it (D29)."""
        if view == model.SAFE_MODE_VIEW:
            return view
        shown, _ = model.shown_view(view, lambda v: model.merged(v, self.ws.entries, self.ws.live),
                                    lambda v: model.renders(v, ["panel", "terminal"], FEATURES))
        return shown or view

    def kind_of(self, view):
        if view == model.SAFE_MODE_VIEW:
            return "panel"
        return text_of((self.ws.entries.get(f"view/{self.shown_of(view)}") or {}).get("kind")) or "missing view"

    # ---- panels ---------------------------------------------------------------------------------------------

    def panel_value(self, view):
        if view == model.SAFE_MODE_VIEW:
            return model.safe_chooser(self.ws, self.safe_selected)
        view = self.shown_of(view)
        value = dict(self.ws.entries.get(f"view/{view}") or {})
        live = self.ws.live.get(view)
        if isinstance(live, dict):
            value.update(live)
        return model.mark_current(value, self.window.shown(self.ws))

    def icon(self, icon):
        """A row's icon as text: the active icon set's glyph for its names (feature icon_names), else its own text."""
        if isinstance(icon, str):
            return icon
        if not isinstance(icon, dict) or self.ws.safe_mode:
            return text_of((icon or {}).get("text")) if isinstance(icon, dict) else ""
        glyphs = (self.ws.entries.get("doc/settings/icons") or {}).get("glyphs") or {}
        names = icon.get("name") if isinstance(icon.get("name"), list) else [icon.get("name")]
        for n in names:
            g = glyphs.get(n) if isinstance(n, str) else None
            if isinstance(g, str) and g and g.isprintable() and len(g) <= 2:
                return g
        return text_of(icon.get("text"))

    def presentation_key(self, view, ctx=None):
        """Keep repeated Stack occurrences independent, without changing ordinary popup/view keys."""
        if ctx is None:
            identity = getattr(self, 'shown_identity', None)
        else:
            selector = ctx.get('occurrence')
            matches = self.occurrence_matches(selector, view, hidden=True, layout=ctx.get('layout')) if selector else []
            identity = matches[0]['occurrence'] if len(matches) == 1 else None
        return (view, tuple(identity)) if identity and identity[-1] == view else view

    @staticmethod
    def row_hint(item):
        if model.kind(item) in ('message', 'composer', 'separator'):
            return None
        for index, badge in enumerate(item.get('badges') or []):
            hint = badge.get('hint') if isinstance(badge, dict) else None
            if isinstance(badge, dict) and isinstance(badge.get('text'), str) and isinstance(hint, str) and hint.strip():
                return index, ' '.join(hint.split())
        hint = item.get('hint')
        return (None, ' '.join(hint.split())) if isinstance(hint, str) and hint.strip() else None

    def view_lines(self, view):
        kind = self.kind_of(view)
        self.shown_context = self.ctx() if not self.popup else {}
        matches = [r for r in self.layout_outline() if r['kind'] == 'view' and r['node']['view'] == view
                   and r['path'] == self.shown_context.get('path')] if self.shown_context.get('occurrence') else []
        self.shown_identity = matches[0]['occurrence'] if len(matches) == 1 else None
        self.shown, self.listed = view, []
        title = self.view_title(view) if view != model.SAFE_MODE_VIEW else "Safe mode recovery"
        if kind == "terminal":
            r = self.ws.resources.get((self.ws.entries.get(f"view/{self.shown_of(view)}") or {}).get("resource")) or {}
            return [f"{title}: terminal {text_of(r.get('id'))} ({text_of(r.get('state')) or 'unknown'}); this client does not show terminal contents"]
        if kind != "panel":
            return [f"{title}: view kind `{kind}` is not supported by this client"]
        value = self.panel_value(view)
        st = self.state.setdefault(self.presentation_key(view), {"page": 0, "filter": "", "open": {}})
        st.setdefault("facets", {})
        st.setdefault("sort", None)
        model.keep_page(value, st)
        lines = [f"== {text_of(value.get('title')) or title}"]
        missing = model.missing_for(value, FEATURES)
        if missing:
            return lines + [f"(missing: {', '.join(missing)}) this client cannot show this panel"]
        for item in model.status_items(value, st['page'], FEATURES) if 'status_chip@1' in FEATURES else []:
            lines.append('status: ' + text_of(item.get('text')))
            declared = model.status_action(item)
            action = {k: v for k, v in (declared or {}).items() if k not in ('display_hint', 'children', 'actions', 'type', 'requires', 'requires_absent', 'fallback')}
            actions = [dict(type='chips', chips=[action], id=str(item.get('id', 'status')))] if declared else []
            details = [{'id': str(item.get('id', 'status')) + '/details', 'text': 'Details', 'children': item['children'], 'expanded': False}] if item.get('children') else []
            for row in model.rows({'items': actions + details}, open=st['open'], features=FEATURES):
                if model.selectable(row['item']):
                    self.listed.append(row)
                line = self.row_line(len(self.listed), row, row['expanded'])
                if row['item'].get('type') == 'chips':
                    line += f'  (do {len(self.listed)}.1)'
                lines.append(line)
        pages = value.get("pages") if isinstance(value.get("pages"), list) else []
        if pages:
            lines.append("pages: " + "  ".join(f"[{i + 1}:{text_of(p.get('title'))}{'*' if i == min(st['page'], len(pages) - 1) else ''}]" for i, p in enumerate(pages)))
        if st["filter"]:
            lines.append(f"filter: {st['filter']}")
        for c in model.facet_counts(value, st["page"], st["filter"], st["facets"], FEATURES):
            chips = [("all", "All", c["all"], c["chosen"] is None)] + [(v["value"], v["label"], v["count"], c["chosen"] == v["value"]) for v in c["values"]]
            lines.append(f"{text_of(c['label'])} ({c['key']}): " + "  ".join(f"[{l} {n}]" + ("*" if on else "") for _, l, n, on in chips)
                         + f"   (facet {c['key']} <value|all>)")
        sorts = model.declared(value, st["page"], "sorts")
        if sorts:
            options = ["given"] + [text_of(s.get("label") or s.get("key")) for s in sorts if isinstance(s, dict)]
            chosen = 0 if st["sort"] is None else st["sort"] + 1
            lines.append("sort: " + "  ".join(f"[{i}:{o}]" + ("*" if i == chosen else "") for i, o in enumerate(options)) + "   (sort <n>)")
        shown_rows = model.rows(value, st["page"], st["filter"], st["open"], FEATURES, st["facets"], st["sort"])
        spec = model.declared(value, st["page"], "columns")
        self.widths = model.column_widths(spec, shown_rows, WIDTH - 20) if spec else None
        self.aligns = [isinstance(c, dict) and c.get("align") == "right" for c in spec or []]
        if self.widths and any(isinstance(c, dict) and c.get("label") for c in spec):
            lines.append("       " + self.cells([text_of(c.get("label")) if isinstance(c, dict) else "" for c in spec]))
        bottom = False
        row_hints = {}
        for r in shown_rows:
            if r.get("bottom") and not bottom:  # pin: "bottom" rows, below the list
                lines.append("    ===")
                bottom = True
            # Only rows you can act on get a number.
            if model.selectable(r["item"]):
                self.listed.append(r)
            hint = self.row_hint(r['item'])
            if hint:
                row_hints[len(lines)] = hint[1]
            lines.append(self.row_line(len(self.listed), r, st["open"].get(r["id"], r["item"].get("expanded") is True)))
        return self.hint_listing([{'hint': row_hints.get(i)} for i in range(len(lines))], lines, legacy=lines)

    def cells(self, cells):
        """Cells padded (or cut with …) to this panel's column widths, one space apart (feature columns)."""
        out = []
        for i, w in enumerate(self.widths or []):
            if w == 0:  # dropped for width (min_width/priority)
                continue
            c = cells[i] if i < len(cells) else ""
            c = c if len(c) <= w else c[:max(w - 1, 0)] + "…"
            out.append(c.rjust(w) if i < len(self.aligns) and self.aligns[i] else c.ljust(w))
        return " ".join(out).rstrip()

    def row_line(self, n, r, open_=False):
        rendered = self.row_line_content(n, r, open_)
        hint = self.row_hint(r['item'])
        if hint and hint[0] is None and model.kind(r['item']) == 'text' and (r['item'].get('format') == 'markdown' or model.fold(r['item']) is not None):
            rendered += ' ?'
        if current_gutter(r["item"]):
            # Plain text has no palette, but uses the same stable two-cell current-marker gutter.
            at = r["depth"] * 2 + 5
            marker = "* " if r["item"].get("current") is True else "  "
            rendered = "\n".join(line[:at] + (marker if i == 0 else "  ") + line[at:]
                                 for i, line in enumerate(rendered.split("\n")))
        return rendered

    def row_line_content(self, n, r, open_=False):
        item, pad = r["item"], "  " * r["depth"]
        gutter = current_gutter(item)
        k0 = model.kind(item)
        if k0 == "terminal":
            transcript = transcript_projection(item)
            if transcript is not None:
                return "\n".join((f"{pad}{n:>3}. " if i == 0 else pad + "     ") + line
                                 for i, line in enumerate(transcript['lines']))
        if k0 == "message" or (k0 == "text" and model.fold(item) is not None):
            # A message block (framed) or a folding text row: its lines, the first `fold` until `expand <row>`. A card
            # (feature `card`) has no background here: its sender line and body, framed only with `frame: true`.
            message = k0 == "message"
            framed = model.message_look(item, FEATURES)[1]
            body = text_of(item.get("body") if message and item.get("body") is not None else item.get("text"))
            width = WIDTH - 7 - len(pad) - gutter
            if item.get("format") == "markdown":
                shown = ["".join(t for t, _ in line) for line in model.markdown_lines(body, width)]
            else:
                shown = [l[i:i + width] or "" for l in body.split("\n") for i in range(0, max(len(l), 1), width)]
            label = model.fold_label(item, len(shown), open_)
            n_shown = len(shown) if open_ or model.fold(item) is None else model.fold(item)
            title = text_of(item.get('title') or item.get('text'))
            out = [f"{pad}{n:>3}. " + ((f"┏━ {title}" if framed else title) if message else shown[0] if shown else "")]
            rest = shown[:n_shown] if message else shown[1:n_shown]
            out += [pad + "     " + ("┃ " if framed else "") + l for l in rest]
            if label:
                out.append(pad + "     " + ("┃ " if framed else "") + label + f"  ({'collapse' if open_ else 'expand'} {n})")
            if framed:
                out.append(pad + "     ┗━")
            return "\n".join(out)
        if getattr(self, "widths", None) and isinstance(item.get("columns"), list):
            item = dict(item, text=self.cells([model.cell_text(c) for c in item["columns"]]))
        k = model.kind(item)
        if k == "separator":
            return f"{pad}    ---"
        if k == "composer":
            values = self.composer(r)["values"] if self.shown else {}
            controls = "  ".join(f"{c['arg']}={values.get(c['arg'])}" for c in model.composer_controls(item))
            return (f"{pad}{n:>3}. [composer] {text_of(item.get('placeholder')) or 'Message'}" + (f"  ({controls})" if controls else "")
                    + "  (do <row> <text> sends; set <row> <arg> <value>)")
        if k == "text" and item.get("format") == "markdown":  # formatted text: the shared layout, as plain lines
            shown = ["".join(t for t, _ in line) for line in model.markdown_lines(text_of(item.get("text")), WIDTH - 5 - len(pad) - gutter)]
            first = f"{pad}{n:>3}. " if model.selectable(item) else f"{pad}     "
            return "\n".join((first if i == 0 else pad + "     ") + l for i, l in enumerate(shown))
        icon = self.icon(item.get("icon"))
        hint = self.row_hint(item)
        text = (icon + " " if icon else "") + text_of(item.get("text"))
        if hint and hint[0] is None:
            text += ' ?'
        if k == "header":
            return f"{pad}    ## {text}"
        if k == "chips":
            chips = "  ".join(f"[{i + 1}:{'x ' if c.get('checked') else ''}{self.icon(c.get('icon'))}{text_of(c.get('text'))}]" for i, c in enumerate(item.get("chips") or []))
            return f"{pad}{n:>3}. " + (text + '  ' if text.strip() else '') + chips
        if k == "toggle":
            text = ("[x] " if item.get("checked") else "[ ] ") + text
        if k == "select":
            text += f": {item.get('value')}"
        if r["has_children"]:
            text = ("- " if r["expanded"] else "+ ") + text
        extra = [text_of(item.get("detail"))] + [text_of(b.get("text")) + (' ?' if hint and hint[0] == i else '')
                 for i, b in enumerate(item.get("badges") or []) if isinstance(b, dict)]
        line = f"{pad}{n:>3}. {text}" if model.selectable(item) else f"{pad}     {text}"
        line += "".join(f"  [{e}]" for e in extra if e)
        if isinstance(item.get("options"), list):
            line += "  (options: " + "; ".join(f"{i + 1}) " + (text_of(o.get("label")) or str(o.get("value"))) for i, o in enumerate(item["options"]) if isinstance(o, dict)) + ")"
        if item.get("input"):
            line += f"  (asks: {text_of(item['input'])})"
        if item.get("disabled"):
            line += "  (disabled)"
        if text_of(item.get("description")):
            line += "\n" + pad + "       " + item["description"]
        return line

    # ---- running things -------------------------------------------------------------------------------------

    def invoke(self, name, args, ctx, submission=None):
        """Run a command and settle only its own admission recovery; never infer delivery."""
        if name.startswith("client."):
            result = self.client_command(name, args or {}, ctx)
            self.settle_submission(submission, True)
            return result
        args = dict(args) if isinstance(args, dict) else {}
        args["context"] = self.window.invocation_context(self.ws, ctx)
        try:
            reply = self.vqro.call("command.invoke", {"name": name, "args": args})
        except VqroError as e:
            self.settle_submission(submission, isinstance((e.data or {}).get('queue_entry'), str))
            return [f"{name}: {e} ({e.kind})"]
        self.settle_submission(submission, True)
        out = [f"{name}: done"]
        hints = (reply or {}).get("client") if isinstance(reply, dict) else None
        layout = model.reply_layout(name, reply)
        if layout or isinstance(hints, dict):
            # The reply shows something, which must include the command's own changes (a view it just published,
            # entries it wrote). Their events can arrive after the reply and are applied only once this command
            # line finishes (it holds the lock), so take a snapshot, which is newer than the reply.
            try:
                self.load_snapshot()
            except VqroError as e:
                out.append(f"(could not refresh after {name}: {e}; what follows may be out of date)")
        if layout:
            ok, changed = self.window.show(self.ws, layout)
            if ok and changed:
                self.focus_body(0)
                out.append(f"showing layout {layout}")
        if isinstance(hints, dict):
            if isinstance(hints.get('reveal'), dict):
                out += self.stack_command(dict(hints['reveal'], action='reveal'), ctx)
            if isinstance(hints.get('composer'), dict):
                out += self.client_command('client.composer', hints['composer'], ctx)
            if hints.get("close"):
                self.popup = None
            popup = (hints.get("popup") or {}).get("view") if isinstance(hints.get("popup"), dict) else None
            if isinstance(popup, str):
                if self.kind_of(popup) == "terminal":
                    out.append("popup refused: terminals never pop up")
                else:
                    self.popup = popup
                    out += self.view_lines(popup)
            focus = hints.get('focus')
            if isinstance(focus, dict) and ('view' in focus or 'occurrence' in focus):
                out += self.focus_request(focus)
        return out

    def focus_request(self, args):
        selector, view = args.get('occurrence'), args.get('view')
        if selector is None and not isinstance(view, str):
            return ['focus target not visible; choose an exact leaf occurrence']
        if isinstance(selector, dict) and view is not None and selector.get('view') != view:
            return ['invalid focus target: view does not match occurrence']
        matches = self.occurrence_matches(selector, view, hidden=True)
        if len(matches) != 1:
            return ['conflict: exact focus target not found' if not matches else 'ambiguous focus target; choose an exact occurrence']
        leaves = [r for r in self.layout_outline() if r['kind'] == 'view']
        visible = next((i for i, r in enumerate(leaves) if r['occurrence'] == matches[0]['occurrence']), None)
        if visible is None:
            return ['focus target not visible; reveal that same occurrence first']
        self.focus_body(visible)
        self.popup = None
        return []

    def stack_command(self, args, ctx, title_focus=False):
        action = 'focus' if title_focus else args.get('action')
        if not title_focus and action not in ('next', 'prev', 'reveal', 'choose', 'expand', 'collapse', 'enter', 'scroll'):
            return []  # forward-compatible unknown actions
        records = self.layout_outline(True)
        selector = args.get('occurrence')
        selected = None
        selector_entry = {}
        if selector is not None:
            matches = self.occurrence_matches(selector, hidden=True)
            if len(matches) != 1:
                return ['Stack occurrence target not found or ambiguous']
            selected = matches[0]
            selector_entry = next((e for e in reversed(selector['entries'])
                                   if not args.get('stack_id') or e['stack_id'] == args['stack_id']), {})
        stack_id = args.get('stack_id') or selector_entry.get('stack_id') or ctx.get('stack_id')
        stacks = [r for r in records if r['kind'] == 'stack' and r['node'].get('id') == stack_id]
        if len(stacks) != 1:
            return ['Stack target not found or ambiguous; use stack <action> <stack id> <entry id>']
        entries = [r for r in records if r['kind'] == 'entry' and r['stack']['id'] == stack_id]
        if action == 'choose':
            return [f"{r['node'].get('title', '')} [{r['stack']['entry']}] "
                    + ('expanded' if r['expanded'] else 'collapsed') for r in entries]
        if action == 'scroll':
            return ['text outline has no outer scroll; use show or stack choose']
        entry_id = args.get('entry_id') or selector_entry.get('stack_entry_id') or (ctx.get('stack_entry_id') if ctx.get('stack_id') == stack_id else None)
        targets = [r for r in entries if r['stack']['entry'] == entry_id]
        if len(targets) != 1:
            return ['Stack entry target not found or ambiguous; specify its entry id']
        target = targets[0]
        if selected and selected['path'][:len(target['path'])] != target['path']:
            return ['Stack occurrence does not match the structural target']
        if action in ('next', 'prev'):
            target = entries[(entries.index(target) + (1 if action == 'next' else -1)) % len(entries)]
        for record in records:
            if record['kind'] != 'tabs' or target['path'][:len(record['path'])] != record['path']:
                continue
            tabs = record['node']['tabs']
            active = record['node'].get('active', 0)
            active = max(0, min(active if type(active) is int else 0, len(tabs) - 1))
            if target['path'][len(record['path'])] != active:
                return ['Stack target is not visible; select its ordinary tab first']
        # A hidden nested target is revealed through its own ancestor entries, never another occurrence.
        reveal_path = selected['path'] if selected and action in ('reveal', 'enter') else target['path']
        ancestors = [r for r in records if r['kind'] == 'entry' and r['path'] != target['path']
                     and reveal_path[:len(r['path'])] == r['path']]
        self.stack_open = getattr(self, 'stack_open', {})
        for ancestor in ancestors:
            self.stack_open[ancestor['stack']['key']] = True
        old_leaves = [r for r in self.layout_outline() if r['kind'] == 'view']
        old = old_leaves[self.focus]['occurrence'] if self.focus < len(old_leaves) else None
        if action in ('expand', 'collapse', 'reveal', 'enter'):
            self.stack_open[target['stack']['key']] = action != 'collapse'
        if action == 'collapse':
            # Retained declarations/drafts are untouched, but previously listed actions are no longer visible.
            self.listed = []
            self.shown = None
        collapsing_focus = action == 'collapse' and (getattr(self, 'stack_focus', None) == target['stack']['key']
                            or (old is not None and any(r['occurrence'] == old and r['path'][:len(target['path'])] == target['path']
                                                       for r in old_leaves)))
        if action in ('focus', 'next', 'prev', 'reveal', 'enter') or collapsing_focus:
            self.listed = []
            self.stack_focus = target['stack']['key']
            self.popup = None
        leaves = [r for r in self.layout_outline() if r['kind'] == 'view']
        if old is not None:
            self.focus = next((i for i, r in enumerate(leaves) if r['occurrence'] == old), 0)
        if self.focus < len(leaves):
            self.focus_occurrence = leaves[self.focus]['occurrence']
        if action == 'enter':
            candidates = [(i, r) for i, r in enumerate(leaves) if r['path'][:len(target['path'])] == target['path']
                          and (selected is None or r['occurrence'] == selected['occurrence'])]
            if not candidates:
                return ['No expanded body pane here; expand a child first']
            self.focus_body(candidates[0][0])
        return self.show()

    def client_command(self, name, args, ctx):
        if name == 'client.stack':
            return self.stack_command(args, ctx)
        if name == 'client.composer':
            return self.composer_command(args, ctx)
        if name == "client.quit":
            raise SystemExit(0)
        if name == "client.palette":
            return self.commands("")
        if name in ("client.prefix", "client.menu"):
            return self.prefix() if name == "client.prefix" else self.menu_lines(args.get("where", "pane"))
        if name == "client.focus":
            if 'view' in args or 'occurrence' in args:
                refused = self.focus_request(args)
                return refused or self.show()
            self.listed = []
            self.stack_focus = None
            leaves = [r['occurrence'] for r in self.layout_outline() if r['kind'] == 'view']
            here = leaves[self.focus] if self.focus < len(leaves) else None
            if args.get("dir") == "last":
                if self.focus_last not in leaves:
                    return ["no other pane was focused here"]
                self.focus = leaves.index(self.focus_last)
            else:
                n = len(leaves) or 1
                self.focus = (self.focus + (1 if args.get("dir") != "prev" else -1)) % n
            self.focus_last = here
            self.focus_body(self.focus)
            return self.show()
        if name == "client.safe_mode":
            if self.ws.safe_mode:
                return self.safe([])
            return self.invoke("vqro.safe_mode", {"on": True}, ctx)
        if name == "client.safe_mode.toggle":
            self.safe_selected ^= {args.get("name")}
            return self.view_lines(model.SAFE_MODE_VIEW)
        if name == "client.safe_mode.apply":
            names = [k[len("extension/"):] for k in self.ws.entries if k.startswith("extension/")]
            for n in names:
                try:
                    self.vqro.call("command.invoke", {"name": "vqro.safe_mode.allow", "args": {"name": n, "on": n in self.safe_selected}})
                except VqroError as e:
                    return [f"vqro.safe_mode.allow {n}: {e}"]
            return ["Safe-mode choices applied; enabled declarations were not changed"]
        if name == "client.safe_mode.leave":
            return self.invoke("vqro.safe_mode", {"on": False}, ctx)
        if name == "client.layout":
            ok, result = self.window.client_layout(self.ws, args)
            if not ok:
                return [result]
            self.focus_body(0)
            return self.show()
        if name == "client.none":
            return []
        return [f"{name}: not supported by this client"]

    def action_context(self):
        """Resolve the listed occurrence's CURRENT path, rather than borrowing another focused pane."""
        occurrence = getattr(self, 'shown_identity', None)
        if occurrence:
            leaves = [r for r in self.layout_outline() if r['kind'] == 'view']
            for i, record in enumerate(leaves):
                if record['occurrence'] == occurrence:
                    return self.ctx(i)
        return self.ctx()

    def listed_occurrence_current(self):
        occurrence = getattr(self, 'shown_identity', None)
        return not occurrence or any(r['kind'] == 'view' and r['occurrence'] == occurrence for r in self.layout_outline())

    def activate(self, spec, rest):
        if not self.listed:
            return ["nothing listed: `view` a panel first"]
        if not self.listed_occurrence_current():
            self.listed = []
            return ['Stack occurrence is hidden; reveal and view that same child before acting (nothing sent)']
        row, _, chip = spec.partition(".")
        try:
            r = self.listed[int(row) - 1]
        except (ValueError, IndexError):
            return [f"no row {spec}"]
        item = r["item"]
        if chip:
            try:
                item = (item.get("chips") or [])[int(chip) - 1]
            except (ValueError, IndexError):
                return [f"no chip {spec}"]
        elif not model.selectable(item):
            return [f"row {row} is not selectable"]
        if model.kind(item) == "terminal":
            return ["Read-only"]
        if model.kind(item) == "composer":
            return self.compose(r, rest)
        if not isinstance(item.get("command"), str):
            if r["has_children"] and not chip:
                self.state[self.presentation_key(self.shown)]["open"][r["id"]] = not r["expanded"]
                return self.view_lines(self.shown)
            return [f"row {spec} does nothing"]
        if item.get("disabled"):
            return [f"row {spec} is disabled"]
        args = dict(item.get("args") or {}) if isinstance(item.get("args"), dict) else {}
        options = item.get("options") if isinstance(item.get("options"), list) else None
        if options is not None:
            option, lines = self.option_choice(item, rest)
            if not isinstance(option, dict):
                return lines
            args["value"] = option.get("value")
            if option.get("input"):
                return [f"this option asks for text: use `run {item['command']} {json.dumps(dict(args, text='...'))}`"]
        elif item.get("input"):
            if not rest:
                return [f"asks: {item['input']} (give it after the row number)"]
            args["text"] = rest.replace("\\n", "\n") if item.get("multiline") is True else rest
        elif item.get("pick") == "resource":
            if rest not in self.ws.resources:
                return ["pick a resource id: " + ", ".join(sorted(self.ws.resources))]
            args["picked"] = rest
        ctx = self.action_context()
        if self.shown and self.shown == self.popup:
            ctx = dict(ctx, panel=self.shown, panel_view=self.shown)
        return self.invoke(item["command"], args, ctx)

    def composer_state(self, target, row, ctx=None):
        key = (self.presentation_key(target, ctx), row['id'])
        state = self.composers.get(key)
        if state is None:
            c = model.Composer(row['item'])
            state = self.composers[key] = {'values': c.values, 'editor': c.editor, 'recoveries': [], 'composer': c}
        return state

    def composer(self, r):
        return self.composer_state(self.shown, r)

    def reconcile_composers(self):
        notices = []
        declarations = {}
        declared = {tuple(r['occurrence']) for r in self.declared_layout_records() if r['kind'] == 'view'}
        for key, state in list(self.composers.items()):
            target, rid = key
            if isinstance(target, tuple):
                view, occurrence = target
                if occurrence not in declared:
                    if state['editor'].string() or state.get('recoveries'):
                        notices.append(f'{view}: local input discarded (its layout occurrence was removed)')
                    del self.composers[key]
                    self.listed = []
                    continue
                target = view
            if target not in declarations:
                declarations[target] = (model.declared_composers(self.panel_value(target), FEATURES)
                                        if self.kind_of(target) == 'panel' else {})
            if rid in declarations[target]:
                continue
            if state.get('recoveries'):
                notices.append(f'{target}: unconfirmed submitted text discarded (its input box closed)')
            elif state['editor'].string():
                notices.append(f'{target}: unsent draft discarded (its input box closed)')
            del self.composers[key]
            if self.shown == target:
                self.listed = []  # old row numbers must not activate a retired input
        return notices

    def settle_submission(self, submission, admitted):
        if submission is None:
            return
        key, state, identity = submission
        if self.composers.get(key) is not state:
            return  # a retired/replaced input cannot settle the replacement's copies
        if admitted:
            state['recoveries'] = [r for r in state['recoveries'] if r['id'] != identity]
        else:
            for recovery in state['recoveries']:
                if recovery['id'] == identity:
                    recovery['pending'] = False

    def composer_command(self, args, ctx):
        target = args.get('panel') or ctx.get('panel') or self.shown
        if not target or self.kind_of(target) != 'panel':
            return ['no composer here']
        if args.get('action') in ('previous', 'next'):
            selector = ctx.get('occurrence')
            if selector is not None and len(self.occurrence_matches(selector, target, layout=ctx.get('layout'))) != 1:
                return ['input occurrence is hidden or stale; reveal and view that same input first']
            if target == self.shown and not self.listed_occurrence_current():
                return ['listed input occurrence is hidden or stale; view that same input first']
        declarations = model.declared_composers(self.panel_value(target), FEATURES)
        rid = args.get('row') or next(iter(declarations), None)
        if rid not in declarations:
            return ['no composer here']
        state = self.composer_state(target, {'id': rid, 'item': declarations[rid]}, ctx or None)
        editor, recoveries = state['editor'], state['recoveries']
        action = args.get('action')
        if action == 'forget':
            state['recoveries'] = [r for r in recoveries if r['id'] != args.get('submission')]
            return ['Local recovery copy removed; queued input was not cancelled', *self.view_lines(target)]
        if action in ('previous', 'next'):
            c = state['composer']
            c.editor = editor
            outcome = c.navigate_history(-1 if action == 'previous' else 1)
            if outcome == 'refused':
                return ['history entry exceeds the input size limit; draft unchanged']
            return ['draft ready in input (use do on its row to send): ' + editor.string(), *self.view_lines(target)]
        if action not in ('edit', 'recover'):
            return ['composer action is not supported by this client']
        if action == 'recover' and args.get('submission') is None and len(recoveries) > 1:
            items = []
            for recovery in recoveries:
                common = {'panel': target, 'row': rid, 'submission': recovery['id']}
                items += [{'text': 'Edit ' + ('pending' if recovery['pending'] else 'unconfirmed') + ' submission · '
                                   + recovery['text'].replace('\n', ' ')[:70], 'command': 'client.composer',
                           'args': dict(common, action='recover')},
                          {'text': 'Remove local recovery copy (does not cancel a send)', 'command': 'client.composer',
                           'args': dict(common, action='forget')}]
            self.listed = model.rows({'items': items}, features=FEATURES)
            return ['Submitted text may already be queued; Edit never sends. Use do <row>.',
                    *[self.row_line(i, row) for i, row in enumerate(self.listed, 1)]]
        recovery = (next((r for r in recoveries if r['id'] == args.get('submission')), None)
                    if args.get('submission') is not None else next(iter(recoveries), None))
        value = recovery['text'] if action == 'recover' and recovery else args.get('text') if action == 'edit' else None
        if editor.string():
            return ['input already has a newer draft; keep or clear it first']
        if not isinstance(value, str):
            return ['no submitted text retained']
        state['composer'].editor = editor
        if state['composer'].insert(value) == 'refused':
            return ['text exceeds the input size limit']
        return ['draft ready in input (use do on its row to send): ' + editor.string(), *self.view_lines(target)]

    def compose(self, r, rest):
        """Send a composer row's text (with its controls' current values); nothing is sent without text."""
        item = r["item"]
        state = self.composer(r)
        c = state['composer']
        c.values.update(state['values'])
        c.editor = state.setdefault('editor', c.editor)
        if not rest.strip() and not c.editor.string().strip():
            return [f"composer: give the text after the row number (`\\n` for a new line); `set` chooses {', '.join(c['arg'] for c in model.composer_controls(item)) or 'controls'}"]
        if rest and c.insert(rest.replace("\\n", "\n")) == "refused":
            return ["too long: over the composer's size limit; nothing sent"]
        if c.submission_error():
            return [c.submission_error()]
        if not isinstance(item.get("command"), str):
            return ["this composer has no command"]
        ctx, args = self.action_context(), c.submit_args(item)
        submission = None
        if item.get('clear_on_submit') is True:
            copies = state['recoveries']
            text = c.editor.string()
            if len(copies) >= 16 or sum(len(r['text'].encode()) for r in copies) + len(text.encode()) > 256 * 1024:
                return ['submitted recovery list is full; edit or remove a recovery first; nothing sent']
            self._next_submission = getattr(self, '_next_submission', 0) + 1
            copies.append({'id': self._next_submission, 'text': text, 'pending': True})
            submission = ((self.presentation_key(self.shown), r['id']), state, self._next_submission)
            state['editor'] = model.Editor('', c.editor.max_bytes, 'C-Enter' if c.editor.submit_ctrl else 'Enter')
        c.record_submission(args['text'])
        result = self.invoke(item["command"], args, ctx, submission)
        if item.get('clear_on_submit') is not True and result[:1] == [item['command'] + ': done']:
            state['editor'] = model.Editor('', c.editor.max_bytes, 'C-Enter' if c.editor.submit_ctrl else 'Enter')
        return result

    def menu_lines(self, place, run=None):
        ctx = self.ctx()
        if place in ('stack', 'stack_child'):
            records = self.layout_outline()
            if place == 'stack':
                matches = [r for r in records if r['kind'] == 'stack' and r['node'].get('id') == ctx.get('stack_id')]
                if len(matches) != 1:
                    return ['no focused Stack menu target']
                record = matches[0]
                ctx = {key: ctx.get(key) for key in ('layout', 'layout_version', 'stack_id')}
                ctx.update(path=record['path'], stack_path=record['path'], occurrence=None, title=record['node'].get('title'))
            else:
                matches = [r for r in records if r['kind'] == 'entry' and r['stack']['id'] == ctx.get('stack_id')
                           and r['stack']['entry'] == ctx.get('stack_entry_id')]
                if len(matches) != 1:
                    return ['no focused Stack child menu target']
                ctx = self.ctx(record=matches[0])
        entries = self.ws.menu_entries(place, ctx)
        self.menu = [(text_of(e.get("label")) or text_of((e.get("icon") or {}).get("text") if isinstance(e.get("icon"), dict) else e.get("icon")), e) for e in entries]
        if run is not None:
            return self.run_listed(run, ctx)
        if not self.menu:
            return [f"no {place} menu items (are their extensions on?)"]
        return self.hint_listing([entry for _, entry in self.menu], [f"{i + 1:>3}. {label}" for i, (label, _) in enumerate(self.menu)])

    def prefix(self, run=None):
        self._hint_listing = None
        ctx = self.ctx()
        rows = model.prefix_rows(self.ws, ctx)
        self.menu = [(label, b) for _, label, b in rows]
        if run is not None:
            return self.run_listed(run, ctx)
        lines = ["prefix menu (keys are for keyboard clients; run a row with `p <n>`):"]
        lines += [f"{i + 1:>3}. {key or '-':<8} {label}" for i, (key, label, _) in enumerate(rows)]
        return lines

    def run_listed(self, spec, ctx):
        parts = spec.split(None, 1)
        try:
            label, b = self.menu[int(parts[0]) - 1]
        except (ValueError, IndexError):
            return [f"no row {spec}"]
        args = dict(b.get("args") or {}) if isinstance(b.get("args"), dict) else {}
        if isinstance(b.get('options'), list):
            option, lines = self.option_choice(b, parts[1] if len(parts) > 1 else '')
            if not isinstance(option, dict):
                return lines
            args['value'] = option.get('value')
            if option.get('input'):
                return [f"this option asks for text: use `run {b['command']} {json.dumps(dict(args, text='...'))}`"]
        elif b.get("input"):
            if len(parts) < 2:
                return [f"asks: {b['input']} (give it after the row number)"]
            args["text"] = parts[1]
        if b.get("pick") == "resource":
            if len(parts) < 2 or parts[1] not in self.ws.resources:
                return ["pick a resource id: " + ", ".join(sorted(self.ws.resources))]
            args["picked"] = parts[1]
        return self.invoke(b.get("command") or "", args, ctx)

    def commands(self, query):
        q = query.lower()
        rows = sorted((n, text_of(c.get("title"))) for n, c in self.ws.commands.items() if c.get("available") is True and (q in n.lower() or q in text_of(c.get("title")).lower()))
        return [f"  {n}  {t}" for n, t in rows] or ["no commands match"]

    def safe(self, args):
        if args[:1] == ["toggle"] and len(args) > 1:
            return self.client_command("client.safe_mode.toggle", {"name": args[1]}, {})
        if args[:1] in (["apply"], ["leave"]):
            return self.client_command("client.safe_mode." + args[0], {}, {})
        if not self.ws.safe_mode:
            return ["safe mode is off (`p` lists `safe mode / recovery choices`)"]
        self.popup = model.SAFE_MODE_VIEW
        return self.view_lines(model.SAFE_MODE_VIEW)

    # ---- the command line -----------------------------------------------------------------------------------

    def handle(self, line):
        words = line.strip().split(None, 1)
        if not words:
            return []
        cmd, rest = words[0], (words[1] if len(words) > 1 else "")
        with self.lock:
            if cmd == '?' and not rest and getattr(self, '_hint_listing', None) is not None:
                return self.toggle_hints()
            if cmd in ("help", "?"):
                return HELP.split("\n")
            self._hint_listing = None  # a new listing/action starts with hints hidden
            if cmd in ("quit", "exit", "q"):
                raise SystemExit(0)
            if cmd in ("show", "s"):
                return self.show()
            if cmd == 'stack':
                parts = rest.split()
                if not 1 <= len(parts) <= 3:
                    return ['stack <expand|collapse|focus|enter|reveal|next|prev|choose> [<stack id> [<entry id>]]']
                args = dict(zip(('action', 'stack_id', 'entry_id'), parts))
                return self.stack_command(args, self.ctx(), title_focus=parts[0] == 'focus')
            if cmd == "focus":
                n = len(self.leaves())
                if not rest.isdigit() or not 1 <= int(rest) <= n:
                    return [f"focus 1-{n}"]
                self.focus_body(int(rest) - 1)
                self.popup = None
                return self.show()
            if cmd in ("view", "v"):
                leaves = self.leaves()
                if not rest:
                    if self.popup:
                        return self.view_lines(self.popup)
                    if getattr(self, 'stack_focus', None):
                        return ['Stack title focused; use stack enter to focus its body']
                    if not leaves:
                        return ["no panes"]
                    return self.view_lines(leaves[min(self.focus, len(leaves) - 1)][0])
                if rest.isdigit():
                    if not 1 <= int(rest) <= len(leaves):
                        return [f"no pane {rest} ({len(leaves)} shown by `show`)"]
                    self.focus_body(int(rest) - 1)
                    self.popup = None
                    return self.view_lines(leaves[self.focus][0])
                self.popup = rest
                return self.view_lines(rest)
            if cmd == "close":
                self.popup = None
                return ["popup closed"]
            if cmd == "do":
                spec, _, arg = rest.partition(" ")
                return self.activate(spec, arg.strip())
            if cmd == "history":
                if not self.listed_occurrence_current():
                    self.listed = []
                    return ['Stack occurrence is hidden; reveal and view that same child before acting (nothing sent)']
                parts = rest.split()
                if len(parts) != 2 or not parts[0].isdigit() or not 0 < int(parts[0]) <= len(self.listed) or parts[1] not in ('up', 'down'):
                    return ['history <row> up|down']
                r = self.listed[int(parts[0]) - 1]
                if model.kind(r['item']) != 'composer':
                    return [f'row {parts[0]} is not a composer']
                return self.composer_command({'panel': self.shown, 'row': r['id'], 'action': 'previous' if parts[1] == 'up' else 'next'}, self.action_context())
            if cmd == "set":
                parts = rest.split(None, 2)
                if len(parts) < 2 or not parts[0].isdigit() or not 0 < int(parts[0]) <= len(self.listed):
                    return ["set <row> <arg> <value>"]
                r = self.listed[int(parts[0]) - 1]
                if model.kind(r["item"]) != "composer":
                    return [f"row {parts[0]} is not a composer"]
                if len(parts) == 2:
                    control = next((c for c in model.composer_controls(r['item']) if c['arg'] == parts[1]), None)
                    if isinstance(control, dict) and isinstance(control.get('options'), list):
                        return self.option_choice(control, '')[1]
                    return [f"control {parts[1]} has no choices; give its value"]
                self.composer(r)["values"][parts[1]] = parts[2]
                return self.view_lines(self.shown)
            if cmd in ("facet", "sort"):
                if not self.shown:
                    return ["`view` a panel first"]
                st = self.state.setdefault(self.presentation_key(self.shown), {"page": 0, "filter": "", "open": {}})
                st.setdefault("facets", {})
                value = self.panel_value(self.shown)
                if cmd == "facet":
                    key, _, want = rest.partition(" ")
                    keys = [f.get("key") for f in model.declared(value, st["page"], "facets") or [] if isinstance(f, dict)]
                    if key not in keys:
                        return [f"facets here: {', '.join(keys) or 'none'}"]
                    if want.strip() in ("", "all"):
                        st["facets"].pop(key, None)
                    else:
                        st["facets"][key] = want.strip()
                else:
                    sorts = model.declared(value, st["page"], "sorts") or []
                    if rest in ("", "given", "0"):
                        st["sort"] = None
                    elif rest.isdigit() and 1 <= int(rest) <= len(sorts):
                        st["sort"] = int(rest) - 1
                    else:
                        return [f"sort 0-{len(sorts)} (0: given order)"]
                return self.view_lines(self.shown)
            if cmd in ("page", "filter", "expand", "collapse"):
                if not self.shown:
                    return ["`view` a panel first"]
                st = self.state.setdefault(self.presentation_key(self.shown), {"page": 0, "filter": "", "open": {}})
                if cmd == "page" and rest.isdigit():
                    st["page"] = max(0, int(rest) - 1)
                elif cmd == "filter":
                    st["filter"] = rest
                elif cmd in ("expand", "collapse") and rest.isdigit() and 0 < int(rest) <= len(self.listed):
                    st["open"][self.listed[int(rest) - 1]["id"]] = cmd == "expand"
                return self.view_lines(self.shown)
            if cmd == "menu":
                place, _, n = rest.partition(" ")
                return self.menu_lines(place or "pane", n.strip() or None)
            if cmd == "p":
                return self.prefix(rest or None)
            if cmd == "commands":
                return self.commands(rest)
            if cmd == "run":
                name, _, raw = rest.partition(" ")
                try:
                    args = json.loads(raw) if raw.strip() else {}
                except ValueError as e:
                    return [f"args must be JSON: {e}"]
                return self.invoke(name, args, self.ctx())
            if cmd == "safe":
                return self.safe(rest.split())
            return [f"unknown command {cmd!r}; `help` lists them"]


def model_hello():
    principal = os.environ.get("VQRO_PRINCIPAL")
    identity = {"kind": "principal", "principal": principal} if principal and principal != "undeclared" else {"kind": "owner"}
    return {"client": "text", "version": "0.1.0", "profiles": ["base"], "features": FEATURES, "identity": identity}


def model_views(node):
    """Every view a layout node holds, depth-first."""
    if not isinstance(node, dict):
        return []
    out = [node["view"]] if isinstance(node.get("view"), str) else []
    for child in node.get("children") or []:
        out += model_views(child)
    for tab in node.get("tabs") or []:
        out += model_views((tab or {}).get("node"))
    return out


def main(argv):
    socket_path = os.environ.get("VQRO_SOCKET")
    if not socket_path:
        print("VQRO_SOCKET is not set: start this client with `vqro ui text`", file=sys.stderr)
        return 2
    client = TextClient(socket_path)
    if argv[:1] == ["--once"]:
        for command in " ".join(argv[1:]).split(";"):
            for line in client.handle(command):
                client.say(line)
        return 0
    interactive = sys.stdin.isatty()
    client.say(f"vqro text client · {client.info.get('server')} {client.info.get('version')} · `help` for commands, `p` for recovery")
    for line in client.show():
        client.say(line)
    while True:
        if interactive:
            print("vqro> ", end="", flush=True)
        line = sys.stdin.readline()
        if not line:
            return 0
        try:
            for out in client.handle(line):
                client.say(out)
        except SystemExit:
            return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
