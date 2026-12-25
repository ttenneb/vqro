"""The renderer-independent client model in Python (stdlib only): the second implementation of the `base` client
profile (D29). It follows the same contract as the Rust model (`src/ui_model`), written independently from the
spec and checked against the shared fixtures `tests/fixtures/client/*.json`:

- `Workspace`: the snapshot/event cache and contributions (visible menus and bindings, key precedence, gestures);
- `rows`, `missing_for`: panel flattening and `requires`;
- `prefix_rows`, `safe_chooser`: the shared recovery content;
- `Window`, `reply_layout`, `mark_current`: which layout (workspace) a window shows, its invocation context and
  `current_when` marks.
"""

BASE_FEATURES = ["items", "pages", "tree", "toolbar", "badges", "description", "menu", "input", "options", "select",
                 "chips", "icon", "wrap"]
BUILTIN = "builtin:"
SAFE_MODE_VIEW = "@vqro-safe-mode"
NAMED = ["Up", "Down", "Left", "Right", "Home", "End", "PageUp", "PageDown", "Insert", "Delete", "Tab", "BackTab",
         "Enter", "Esc", "Backspace", "Space"]


# ---- key names ------------------------------------------------------------------------------------------------

def normalize(name):
    """Canonical key name (`C-space` -> `C-Space`, `Ctrl-a` -> `C-a`), or None if it isn't one."""
    s = name
    for word, short in (("ctrl-", "C-"), ("control-", "C-"), ("alt-", "M-"), ("meta-", "M-"), ("option-", "M-"), ("shift-", "S-")):
        while True:
            lower = s.lower()
            i = lower.find(word)
            # Only at the front or after another modifier, and only if something follows.
            while i != -1 and not ((i == 0 or lower[:i].endswith("-")) and len(lower) > i + len(word)):
                i = lower.find(word, i + 1)
            if i == -1:
                break
            s = s[:i] + short + s[i + len(word):]
    ctrl = alt = shift = False
    rest = s
    while len(rest) > 2 and rest[1] == "-" and rest[0].upper() in "CMS":
        ctrl, alt, shift = ctrl or rest[0].upper() == "C", alt or rest[0].upper() == "M", shift or rest[0].upper() == "S"
        rest = rest[2:]
    if len(rest) == 1:
        if rest == " ":
            base = "Space"
        elif shift:
            return None  # a character already carries Shift
        else:
            base = rest.lower() if ctrl else rest
    else:
        lower = rest.lower()
        if lower[:1] == "f" and lower[1:].isdigit() and 1 <= int(lower[1:]) <= 12:
            base = "F" + str(int(lower[1:]))
        else:
            base = next((n for n in NAMED if n.lower() == lower), None)
            if base is None:
                return None
    return ("C-" if ctrl else "") + ("M-" if alt else "") + ("S-" if shift else "") + base


# ---- panels -----------------------------------------------------------------------------------------------------

def kind(item):
    """A row's type; a missing or non-string `type` is a plain item (as in Rust and TypeScript)."""
    t = item.get("type") if isinstance(item, dict) else None
    return t if isinstance(t, str) else "item"


def message_look(item, features):
    """A `message` row's look for a client rendering `features`: (on the card background, frame drawn). `look: "card"`
    (feature `card`) sets the block on the palette's `card` with a padding line above and below and drops the frame
    unless `frame: true`; otherwise it is the framed block."""
    if kind(item) != "message":
        return (False, False)
    card = item.get("look") == "card" and "card" in features
    return (card, not card or item.get("frame") is True)


def selectable(item):
    k = kind(item)
    return (k not in ("header", "separator", "text") or (k == "text" and (item.get("focusable") is True or fold(item) is not None))) \
        and item.get("disabled") is not True


def fold(item):
    """`fold: N` on a text row or message block (feature fold): its first N lines show until unfolded."""
    n = item.get("fold")
    if kind(item) in ("text", "message") and isinstance(n, int) and not isinstance(n, bool) and n >= 0:
        return min(max(n, 1), 10000)
    return None


def fold_label(item, total, open_):
    n = fold(item)
    if n is None or total <= n:
        return None
    return "▾ less" if open_ else f"▸ {total - n} more line{'' if total - n == 1 else 's'}"


def missing_for(value, features):
    """Features a panel's outer `requires` names that a client rendering `features` lacks."""
    return [f for f in value.get("requires") or [] if isinstance(f, str)
            and f not in features and not (f.startswith("vqro.") and f[5:] in features)]


def _matches(item, f):
    hay = " ".join(str(item.get(k) or "") for k in ("text", "detail", "description", "summary"))
    hay += " " + " ".join(str(item.get(k) or "") for k in ("title", "body"))
    hay += " " + " ".join(t for t in item.get("tags") or [] if isinstance(t, str))
    return f in hay.lower()


ROW_TYPES = ["item", "toggle", "header", "separator", "text", "chips", "select"]
MAX_CHAIN = 4


def _superseded(item, features):
    """`requires_absent`: content standing in for an enhancement, dropped by a client with any of those features."""
    absent = item.get("requires_absent")
    return isinstance(absent, list) and any(f in features for f in absent if isinstance(f, str))


def _native(item, features):
    return (kind(item) in ROW_TYPES or kind(item) in features) and not missing_for(item, features)


def _chips(item, features):
    if kind(item) != "chips" or not isinstance(item.get("chips"), list):
        return item
    shown = []
    for chip in item["chips"]:
        # Each chip reached (the declared one, then each fallback) is checked for `requires_absent` first.
        for depth in range(5):
            if isinstance(chip, dict) and _superseded(chip, features):
                chip = None
                break
            if depth == 4 or not isinstance(chip, dict) or not missing_for(chip, features):
                break
            fb = chip.get("fallback")
            if fb == "drop":
                chip = None
                break
            if not isinstance(fb, dict):
                break
            chip = fb
        if chip is not None:
            shown.append(chip)
    return dict(item, chips=shown)


def expand(item, rid, features, depth=0):
    """Element fallback: [(row, id)] shown for one item (D29)."""
    own = item["id"] if isinstance(item.get("id"), str) else rid
    if _superseded(item, features):
        return []
    if depth >= 4 or _native(item, features) or "fallback" not in item:
        return [(_chips(item, features), own)]
    fb = item["fallback"]
    if fb == "drop":
        return []
    if isinstance(fb, dict):
        return expand(fb, own, features, depth + 1)
    if isinstance(fb, list):
        out = []
        for n, row in enumerate(fb):
            if isinstance(row, dict):
                out += expand(row, own if len(fb) == 1 else f"{own}~{n}", features, depth + 1)
        return out
    return [(_chips(item, features), own)]


def _shown(items, prefix, features):
    return [pair for i, item in enumerate(items) if isinstance(item, dict) for pair in expand(item, f"{prefix}{i}", features)]


def declared_composers(value, features=BASE_FEATURES):
    """Declared input lifetime, independent of the selected page, filtering or folded children."""
    result = {}
    def walk(items, prefix=''):
        for item, rid in _shown(items, prefix, features):
            if kind(item) == 'composer':
                result[rid] = item
            walk(item.get('children') or [], rid + '/')
    walk(value.get('toolbar') or [], 'toolbar/')
    pages = value.get('pages')
    for page in pages if isinstance(pages, list) else [value]:
        if isinstance(page, dict):
            walk(page.get('items') or [])
    return result


def _row_ok(item, f, chosen):
    """A row's own match: the text filter (lower case) and every chosen facet."""
    return (not f or _matches(item, f)) and all(has_facet(item, k, w) for k, w in chosen)


def _subtree(item, rid, f, features, chosen=()):
    return _row_ok(item, f, chosen) or any(_subtree(c, cid, f, features, chosen) for c, cid in _shown(item.get("children") or [], rid + "/", features))


# ---- facets, sort, columns (features `facets`, `sort`, `columns`) --------------------------------------------------

def _page_value(value, page=0):
    pages = value.get("pages")
    if isinstance(pages, list) and pages:
        p = pages[min(page, len(pages) - 1)]
        return p if isinstance(p, dict) else value
    return value


def declared(value, page, field):
    """Where a panel declares `facets`, `sorts` or `columns`: on the current page, else on the panel."""
    own = _page_value(value, page).get(field)
    if isinstance(own, list):
        return own
    top = value.get(field)
    return top if isinstance(top, list) else None


def has_facet(item, key, want):
    v = (item.get("facets") or {}).get(key) if isinstance(item.get("facets"), dict) else None
    return v == want if isinstance(v, str) else isinstance(v, list) and want in v


def chosen_facets(value, page, facets, features):
    if "facets" not in features or not facets:
        return []
    keys = [f.get("key") for f in declared(value, page, "facets") or [] if isinstance(f, dict)]
    return sorted((k, w) for k, w in facets.items() if k in keys and isinstance(w, str))


def chosen_sort(value, page, sort, features):
    if "sort" not in features or sort is None:
        return None
    sorts = declared(value, page, "sorts") or []
    if not 0 <= sort < len(sorts) or not isinstance(sorts[sort].get("key"), str):
        return None
    return sorts[sort]["key"], sorts[sort].get("desc") is True


def _sort_key(item, key, desc):
    v = (item.get("sort") or {}).get(key) if isinstance(item.get("sort"), dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return None
    return (0, v) if isinstance(v, (int, float)) else (1, v.lower())


def _sorted(pairs, by):
    """One sibling list, stably sorted within each run between header and separator rows; keyless rows last."""
    if not by:
        return pairs
    key, desc = by
    out, run = [], []

    def flush():
        keyed = [p for p in run if _sort_key(p[0], key, desc) is not None]
        rest = [p for p in run if _sort_key(p[0], key, desc) is None]
        out.extend(sorted(keyed, key=lambda p: _sort_key(p[0], key, desc), reverse=desc) + rest)
        run.clear()
    for pair in pairs:
        if kind(pair[0]) in ("header", "separator"):
            flush()
            out.append(pair)
        else:
            run.append(pair)
    flush()
    return out


def facet_counts(value, page=0, filter="", facets=None, features=BASE_FEATURES):
    """The facet line: [{key, label, chosen, all, values: [{value, label, count}]}]. A count is the rows that would
    show if that value were chosen, given the text filter and the other choices; headers, separators, toolbar and
    pin: "bottom" rows don't count; rows without the key count only under All."""
    decl = declared(value, page, "facets") if "facets" in features else None
    if not decl:
        return []
    f, chosen, items = filter.lower(), chosen_facets(value, page, facets, features), []

    def walk(lst, prefix):
        for item, rid in _shown(lst, prefix, features):
            if kind(item) not in ("header", "separator"):
                items.append(item)
            walk(item.get("children") or [], rid + "/")
    walk([i for i in page_items(value, page) if not ("pin" in features and isinstance(i, dict) and i.get("pin") == "bottom")], "")
    out = []
    for d in decl:
        if not isinstance(d, dict) or not isinstance(d.get("key"), str):
            continue
        key = d["key"]
        pool = [i for i in items if _row_ok(i, f, [c for c in chosen if c[0] != key])]
        if isinstance(d.get("values"), list):
            values = [(x["value"], x.get("label") or x["value"]) for x in d["values"] if isinstance(x, dict) and isinstance(x.get("value"), str)]
        else:
            values = []
            for i in items:
                v = (i.get("facets") or {}).get(key) if isinstance(i.get("facets"), dict) else None
                for s in ([v] if isinstance(v, str) else [x for x in v if isinstance(x, str)] if isinstance(v, list) else []):
                    if s not in [x for x, _ in values]:
                        values.append((s, s))
        out.append({"key": key, "label": d.get("label") or key, "chosen": dict(chosen).get(key), "all": len(pool),
                    "values": [{"value": v, "label": l, "count": sum(1 for i in pool if has_facet(i, key, v))} for v, l in values]})
    return out


def sort_label(value, page=0, sort=None):
    sorts = declared(value, page, "sorts")
    if not sorts:
        return None
    chosen = sorts[sort] if isinstance(sort, int) and 0 <= sort < len(sorts) else None
    return (chosen.get("label") or chosen.get("key")) if chosen else "given order"


def column_widths(spec, shown_rows, width):
    """Column widths in `width` cells (one-cell gaps between shown columns): numbers fixed, absent the widest cell
    (capped at a third), "fill" shares what is left. While a column with `min_width` would get less, the shown
    column with the lowest `priority` is dropped (width 0); columns without `priority` are never dropped."""
    if not spec:
        return []
    shown = [True] * len(spec)
    while True:
        w = _widths_for(spec, shown_rows, width, shown)
        short = any(shown[i] and isinstance(c, dict) and isinstance(c.get("min_width"), int) and not isinstance(c.get("min_width"), bool)
                    and w[i] < c["min_width"] for i, c in enumerate(spec))
        victims = [(c["priority"], -i, i) for i, c in enumerate(spec)
                   if shown[i] and isinstance(c, dict) and isinstance(c.get("priority"), (int, float)) and not isinstance(c.get("priority"), bool)]
        if not short or not victims:
            return w
        shown[min(victims)[2]] = False


def cell_text(cell):
    """A table cell as drawn: always one line (same rule as the Rust and TypeScript models). A line break shows as
    "⏎" (CRLF once, trailing breaks dropped), any other control character as a space. Only the drawn text changes:
    the row's `columns`, `detail` and copy keep the full value."""
    if not isinstance(cell, str):
        return ""
    text = _re.sub(r"\r\n|[\r\n\u2028\u2029]", "⏎", cell.rstrip("\r\n"))
    return "".join(" " if _ud.category(c) == "Cc" else c for c in text)


def _widths_for(spec, shown_rows, width, shown):
    def cell(r, i):
        c = r["item"].get("columns")
        # Terminal cells, not characters: wide (CJK, emoji) text takes two each.
        return _width(cell_text(c[i])) if isinstance(c, list) and i < len(c) else 0
    w = []
    for i, c in enumerate(spec):
        cw = c.get("width") if isinstance(c, dict) else None
        if not shown[i]:
            w.append(0)
        elif isinstance(cw, int) and not isinstance(cw, bool):
            w.append(cw)
        elif cw == "fill":
            w.append(None)
        else:
            label = c.get("label") if isinstance(c, dict) and isinstance(c.get("label"), str) else ""
            w.append(max(1, min(width // 3, max([cell(r, i) for r in shown_rows] + [_width(cell_text(label))]))))
    fills = sum(1 for x in w if x is None)
    left = max(0, width - sum(x for x in w if x is not None) - (sum(shown) - 1))
    k, out = 0, []
    for x in w:
        if x is None:
            x = left // max(fills, 1) + (1 if k < left % max(fills, 1) else 0)
            k += 1
        out.append(x)
    return out


def keep_page(value, st):
    """Keep showing the same page when a panel's pages change (another extension's page appears or goes): `st` holds
    `page` and `seen_pages` (the titles when last shown); the page shown last time is found by its title."""
    pages = value.get("pages") if isinstance(value.get("pages"), list) else []
    titles = [str(p.get("title", "page")) if isinstance(p, dict) else "page" for p in pages]
    seen = st.get("seen_pages") or []
    if titles != seen:
        page = st.get("page", 0)
        if page < len(seen) and seen[page] in titles:
            st["page"] = titles.index(seen[page])
        st["seen_pages"] = titles


def page_items(value, page=0):
    pages = value.get("pages")
    if isinstance(pages, list):
        if not pages:
            return []
        return pages[min(page, len(pages) - 1)].get("items") or []
    return value.get("items") or []


def is_status(item):
    return isinstance(item, dict) and item.get('display_hint') == 'status'


def status_action(item):
    action = (item.get('actions') or [{}])[0]
    if isinstance(action.get('command'), str):
        return dict(action, text=action.get('label') or action.get('text') or 'Open')
    return dict(item, text='Open') if isinstance(item.get('command'), str) else None


def status_items(value, page=0, features=BASE_FEATURES):
    items = [dict(item, id=rid) for item, rid in _shown(page_items(value, page), '', features) if is_status(item)]
    return sorted(reversed(items), key=lambda i: 0 if i.get('style') == 'error' else 1)


def rows(value, page=0, filter="", open=None, features=BASE_FEATURES, facets=None, sort=None):
    """Visible rows after toolbar, pages, element fallbacks, facets and filtering, sort, tree expansion and pin:
    dicts {item, depth, id, parent, has_children, expanded, pinned}. `open` is the user's expansion by row id,
    `facets` the chosen value per facet key, `sort` the chosen entry of `sorts`."""
    open, f, out = open or {}, filter.lower(), []
    chosen, by = chosen_facets(value, page, facets, features), chosen_sort(value, page, sort, features)

    def one(item, rid, depth, parent, f, bottom):
        mine = [] if bottom else chosen  # pin: "bottom" rows are never filtered
        narrowed = bool(f) or bool(mine)
        if narrowed and not _subtree(item, rid, f, features, mine):
            return
        children = item.get("children") or []
        expanded = bool(children) and (narrowed or open.get(rid, item.get("expanded") is True))
        shown = {k: v for k, v in item.items() if k != "children"}
        me = len(out)
        out.append({"item": shown, "depth": depth, "id": rid, "parent": parent, "has_children": bool(children),
                    "expanded": expanded, "pinned": False, "bottom": bottom})
        if expanded:
            for child, cid in _sorted(_shown(children, rid + "/", features), by):
                one(child, cid, depth + (kind(item) != "header"), me, f, bottom)

    for item, rid in _shown(value.get("toolbar") or [], "toolbar/", features):
        out.append({"item": item, "depth": 0, "id": rid, "parent": None, "has_children": False, "expanded": False,
                    "pinned": True, "bottom": False})
    top = [(i, rid) for i, rid in _shown(page_items(value, page), "", features)
           if not ('status_chip@1' in features and is_status(i))]
    pin = "pin" in features  # pin: "bottom" rows (feature pin) come last, never filtered out
    for item, rid in _sorted([pr for pr in top if not (pin and pr[0].get("pin") == "bottom")], by):
        one(item, rid, 0, None, f, False)
    for item, rid in top:
        if pin and item.get("pin") == "bottom":
            one(item, rid, 0, None, "", True)
    return out


def search(value, query, page=0, filter="", features=BASE_FEATURES, facets=None, sort=None):
    """Search (feature search): matching selectable rows on the page, collapsed ones included, in display order (sort
    included), as (id, ids to open). Toolbar and bottom-pinned rows are not searched; the filter and facets apply."""
    q, f, out = query.lower(), filter.lower(), []
    chosen, by = chosen_facets(value, page, facets, features), chosen_sort(value, page, sort, features)
    if not q:
        return out

    def walk(items, path):
        for item, rid in _sorted(items, by):
            if (f or chosen) and not _subtree(item, rid, f, features, chosen):
                continue
            if _matches(item, q) and selectable(item):
                out.append((rid, list(path)))
            if item.get("children"):
                walk(_shown(item["children"], rid + "/", features), path + [rid])

    pin = "pin" in features
    walk([(i, r) for i, r in _shown(page_items(value, page), "", features) if not (pin and i.get("pin") == "bottom")], [])
    return out


# ---- view-kind fallback -----------------------------------------------------------------------------------------

def merged(view, entries, live):
    """A view's entry with its live content merged over it, or None (`entries` maps `view/<id>` to values)."""
    v = entries.get(f"view/{view}")
    if not isinstance(v, dict):
        return None
    return dict(v, **live[view]) if isinstance(live.get(view), dict) else dict(v)


def renders(v, kinds, features):
    return v.get("kind") in kinds and not missing_for(v, features)


def shown_view(view, value, can_render):
    """(view to draw or None for the placeholder, views visited) following `fallback` (D29)."""
    chain, current = [], view
    while len(chain) <= MAX_CHAIN and current not in chain:
        chain.append(current)
        v = value(current)
        if v is None:
            return None, chain
        if can_render(v):
            return current, chain
        if not isinstance(v.get("fallback"), str):
            return None, chain
        current = v["fallback"]
    return None, chain


# ---- workspace cache and contributions ----------------------------------------------------------------------

def scope(binding):
    """`prefix` (default), `pane` or `composer`."""
    s = binding.get("scope")
    return s if isinstance(s, str) else "prefix"


def when_holds(entry, ctx):
    when = entry.get("when")
    return not isinstance(when, dict) or all(ctx.get(k) == v for k, v in when.items())


def rank(eid, b):
    priority = b.get("priority") if isinstance(b.get("priority"), int) and not isinstance(b.get("priority"), bool) else 0
    return (-priority, not eid.startswith(BUILTIN), eid)


def resolve(cands):
    """Canonical key -> index of the winning binding in `cands` [(id, binding)]; unparsable keys are ignored."""
    won = {}
    for i, (eid, b) in enumerate(cands):
        key = normalize(b["key"]) if isinstance(b.get("key"), str) else None
        if key is not None and (key not in won or rank(eid, b) < rank(*cands[won[key]])):
            won[key] = i
    return won


def builtin_bindings():
    b = [{"key": ":", "command": "client.palette", "label": "all commands", "recovery": True},
         {"key": "o", "command": "client.focus", "args": {"dir": "next"}, "label": "next pane"},
         {"key": "O", "command": "client.focus", "args": {"dir": "prev"}, "label": "previous pane", "hidden": True},
         {"key": "u", "command": "vqro.revert", "label": "undo last change", "recovery": True},
         {"key": "R", "command": "vqro.layout.reset", "label": "reset layout", "recovery": True},
         {"key": "!", "command": "client.safe_mode", "label": "safe mode / recovery choices", "recovery": True},
         {"key": "q", "command": "client.quit", "label": "quit this UI", "recovery": True}]
    return b + [{"key": str(n), "command": "client.tab", "args": {"to": n}, "label": f"tab {n}", "hidden": True} for n in range(1, 10)]


class Workspace:
    def __init__(self):
        self.load({})

    def load(self, snap):
        """Replace the cache with a snapshot; returns whether safe mode was on before."""
        was = getattr(self, "safe_mode", False)
        self.epoch, self.seq = snap.get("epoch", ""), snap.get("seq", 0)
        self.entries = {k: e.get("value") for k, e in (snap.get("entries") or {}).items()}
        self.versions = {k: e.get("version", 0) for k, e in (snap.get("entries") or {}).items()}
        before = getattr(self, "resources", {})
        self.resources = {r["id"]: r for r in snap.get("resources") or [] if isinstance(r.get("id"), str)}
        # Finishes (done/error) resources reached since their tab was last shown (tab marks); kept across a reload.
        self.reached = {k: v for k, v in getattr(self, "reached", {}).items() if k in self.resources}
        # A snapshot can cover a finish whose event then arrives as already seen: compare with what was cached.
        # A resource never seen before (first load) latches nothing.
        for rid, record in self.resources.items():
            finish = reached(before[rid], record) if rid in before else None
            if finish:
                self.reached[rid] = latch(self.reached.get(rid), finish)
        self.commands = {c["name"]: c for c in snap.get("commands") or [] if isinstance(c.get("name"), str)}
        self.extensions = dict(snap.get("extensions") or {})
        self.safe_mode = snap.get("safe_mode") is True
        self.safe_mode_allow = set(snap.get("safe_mode_allow") or [])
        self.provider_extensions = set(snap.get("provider_extensions") or [])
        self.live = dict(snap.get("live") or {})
        return was

    def apply(self, ev):
        """Apply one event record; returns a list of (change, data) for the renderer, ("resync", None) when the
        cache cannot follow."""
        if ev.get("epoch") != self.epoch:
            return [("resync", None)]
        if ev.get("seq", 0) <= self.seq:
            return []
        self.seq = ev["seq"]
        t, d, out = ev.get("type"), ev.get("data") or {}, []
        if t == "entries":
            for c in d.get("changes") or []:
                if c.get("value") is None:
                    self.entries.pop(c["key"], None)
                    self.versions.pop(c["key"], None)
                else:
                    self.entries[c["key"]] = c["value"]
                    self.versions[c["key"]] = c.get("version", 0)
            out.append(("entries", d))
        elif t == "resource":
            record = d
            if ev.get("partial"):
                base = self.resources.get(d.get("id"))
                if base is None:
                    return [("resync", None)]
                record = dict(base, **d)
            finish = reached(self.resources.get(record["id"]), record)
            if finish:
                self.reached[record["id"]] = latch(self.reached.get(record["id"]), finish)
            self.resources[record["id"]] = record
        elif t == "resource.removed":
            self.resources.pop(d.get("id"), None)
            self.reached.pop(d.get("id"), None)
        elif t == "command":
            if d.get("available") is False:
                self.commands.pop(d.get("name"), None)
            else:
                self.commands[d["name"]] = d
        elif t == "extension":
            state = dict(d.get("state") or {})
            if state.get("dependencies") is None and d.get("name") in self.extensions:
                state["dependencies"] = self.extensions[d["name"]].get("dependencies")
            self.extensions[d["name"]] = state
            if state.get("status") == "failed":
                out.append(("failed", d["name"]))
        elif t == "safe_mode":
            was, self.safe_mode = self.safe_mode, d.get("on") is True
            self.safe_mode_allow = set(d.get("allow") or [])
            self.provider_extensions = set(d.get("provider_extensions") or [])
            out.append(("safe_mode", (self.safe_mode, was)))
        elif t == "view.content":
            if d.get("content") is None:
                self.live.pop(d.get("view"), None)
            else:
                self.live[d["view"]] = d["content"]
        elif t == "notify":
            out.append(("notify", d))
        return out

    def visible(self, e):
        owner = e.get("owner")
        if isinstance(owner, str):
            key = f"extension/{owner}"
            decl = self.entries.get(key)
            on = key in self.entries and not (isinstance(decl, dict) and decl.get("enabled") is False)
            if (owner not in self.safe_mode_allow) if self.safe_mode else not on:
                return False
        cmd = e.get("command") if isinstance(e.get("command"), str) else ""
        return cmd.startswith("client.") or (self.commands.get(cmd) or {}).get("available") is True

    def menu_entries(self, place, ctx):
        found = [(v["order"] if isinstance(v.get("order"), int) and not isinstance(v.get("order"), bool) else 50, k, v) for k, v in self.entries.items()
                 if k.startswith("menu/") and isinstance(v, dict) and v.get("where") == place and self.visible(v) and when_holds(v, ctx)]
        return [v for _, _, v in sorted(found, key=lambda x: (x[0], x[1]))]

    def key_candidates(self, ctx):
        found = [(BUILTIN + b["key"], b) for b in builtin_bindings()]
        found += [(k, v) for k, v in sorted(self.entries.items()) if k.startswith("binding/") and isinstance(v, dict)
                  and scope(v) == "prefix" and not str(v.get("key", "")).startswith("mouse.") and self.visible(v) and when_holds(v, ctx)]
        return found

    def scoped_binding(self, key, scope_name, ctx):
        """The binding a key runs without the prefix: scope "pane" (not typing) or "composer" (typing); never in
        terminal panes."""
        if (ctx or {}).get("kind") == "terminal":
            return None
        found = [(rank(k, b), b) for k, b in self.entries.items() if k.startswith("binding/") and isinstance(b, dict)
                 and scope(b) == scope_name and self.visible(b) and when_holds(b, ctx)
                 and isinstance(b.get("key"), str) and normalize(b["key"]) == key]
        if not found:
            return None
        b = min(found, key=lambda x: x[0])[1]
        return None if b.get("command") == "client.none" else b

    def binding_for(self, key, ctx):
        cands = self.key_candidates(ctx)
        i = resolve(cands).get(key)
        if i is None or cands[i][1].get("command") == "client.none":
            return None
        return cands[i][1]

    def gesture(self, key, place):
        found = [(rank(k, b), b) for k, b in self.entries.items() if k.startswith("binding/") and isinstance(b, dict)
                 and b.get("key") == key and b.get("where", "pane") == place and self.visible(b)]
        if not found:
            return None
        b = min(found, key=lambda x: x[0])[1]
        return None if b.get("command") == "client.none" else b

    def binding_label(self, b):
        cmd = b.get("command") or ""
        if cmd == "vqro.safe_mode" and self.safe_mode:
            return "leave safe mode"
        return b.get("label") or (self.commands.get(cmd) or {}).get("title") or cmd


# ---- recovery content -------------------------------------------------------------------------------------------

def prefix_rows(ws, ctx):
    """The prefix menu: winning binding per key (client defaults first), restart rows for failed extensions after
    the first row, then every recovery action no key reaches any more. Rows are (key or None, label, binding)."""
    cands = ws.key_candidates(ctx)
    winners = resolve(cands)
    out = []
    for i, (_, b) in enumerate(cands):
        key = normalize(b["key"]) if isinstance(b.get("key"), str) else None
        if key is not None and winners.get(key) == i and b.get("command") != "client.none" and b.get("hidden") is not True:
            out.append((key, ws.binding_label(b), b))
    failed = []
    for name, state in sorted(ws.extensions.items()):
        if (state or {}).get("status") != "failed":
            continue
        if ws.safe_mode:
            allowed = name in ws.safe_mode_allow
        else:
            key = f"extension/{name}"
            decl = ws.entries.get(key)
            allowed = key in ws.entries and not (isinstance(decl, dict) and decl.get("enabled") is False)
        label = f"restart {name} (failed)" if allowed else f"clear failure: {name} (stays stopped)"
        failed.append((None, label, {"command": "vqro.extension.restart", "args": {"name": name}}))
    at = min(len(out), 1)
    out[at:at] = failed
    for b in builtin_bindings():
        if b.get("recovery") and not any(r[2].get("command") == b["command"] for r in out):
            out.append((None, ws.binding_label(b), b))
    return out


def needs_text(dependencies):
    out = []
    for need in (dependencies or {}).get("needs") or []:
        cap = need.get("cap")
        if not isinstance(cap, str) or cap.startswith("ui/"):
            continue
        who = [p.get("name") for p in need.get("providers") or [] if isinstance(p.get("name"), str)]
        if "vqro" in who:
            continue
        text = " or ".join(who) if who else (need.get("suggest") or cap)
        if text not in out:
            out.append(text)
    return ", ".join(out)[:120]


def safe_chooser(ws, selected):
    """The safe-mode chooser as panel data (the same content as every other client shows)."""
    declared = sorted((k[len("extension/"):], v) for k, v in ws.entries.items() if k.startswith("extension/"))
    items = [{"type": "text", "text": "Nothing starts automatically. Choose this session's recovery set; saved enabled settings are unchanged."}]
    for provider, title in ((True, "Providers / backends"), (False, "UI extensions")):
        items.append({"type": "header", "text": title})
        count = 0
        for name, value in declared:
            value = value if isinstance(value, dict) else {}
            if (value.get("kind") == "provider" or name in ws.provider_extensions) != provider:
                continue
            argv = value.get("argv") if isinstance(value.get("argv"), list) else []
            description = (value.get("description") if isinstance(value.get("description"), str)
                           else argv[0] if argv and isinstance(argv[0], str) else "Declared extension")[:160]
            state = ws.extensions.get(name)
            if state is not None:
                if state.get("status") == "failed":
                    description += " -- failed: " + (state.get("last_exit") if isinstance(state.get("last_exit"), str) else "unknown failure")
                needs = needs_text(state.get("dependencies"))
                if needs:
                    description += " -- needs " + needs
            items.append({"id": f"safe/{name}", "text": ("[x] " if name in selected else "[ ] ") + name, "description": description,
                          "command": "client.safe_mode.toggle", "args": {"name": name}})
            count += 1
        if not count:
            items.append({"type": "text", "text": "(none declared)"})
    items += [{"type": "separator"}, {"id": "safe/apply", "text": "Enable selected", "command": "client.safe_mode.apply"},
              {"id": "safe/leave", "text": "Leave safe mode", "command": "client.safe_mode.leave"}]
    return {"title": "Safe mode recovery", "items": items}


# ---- the window's layout ---------------------------------------------------------------------------------------

def default_layout(ws):
    """The existing shared default, else existing main. Never creates state."""
    active = ws.entries.get("workspace/active")
    name = active.get("layout") if isinstance(active, dict) else None
    if isinstance(name, str) and f"layout/{name}" in ws.entries:
        return name
    return "main" if "layout/main" in ws.entries else None


class Window:
    """Which layout this window shows: window state, never workspace state. It starts on the shared default and
    then moves only on its own switches (a reply's `{"client": {"layout"}}`, `client.layout`, its own reset) or
    when its layout is deleted (then it falls back to the existing default, else existing main)."""

    def __init__(self, pinned=None):
        self.pinned = pinned

    def _exists(self, ws, name):
        return isinstance(name, str) and f"layout/{name}" in ws.entries

    def shown(self, ws):
        return self.pinned if self._exists(ws, self.pinned) else default_layout(ws)

    def settle(self, ws):
        """After a snapshot and every `entries` event: "Same", {"Took": name} or {"Closed": {"was", "now"}}."""
        if self._exists(ws, self.pinned):
            return "Same"
        now = default_layout(ws)
        now = now if self._exists(ws, now) else None
        if self.pinned is not None:
            was, self.pinned = self.pinned, now
            return {"Closed": {"was": was, "now": now}}
        if now is None:
            return "Same"
        self.pinned = now
        return {"Took": now}

    def show(self, ws, name):
        """Show `name` here only: (True, changed) or (False, message)."""
        if not self._exists(ws, name):
            return False, f"no layout {name}"
        changed, self.pinned = self.pinned != name, name
        return True, changed

    def client_layout(self, ws, args):
        name = (args or {}).get("name") or (args or {}).get("layout")
        if not isinstance(name, str):
            name = default_layout(ws)
            if name is None:
                return False, "client.layout: no layout to show"
        return self.show(ws, name)

    def context(self, ws):
        layout = self.shown(ws)
        settings = ws.entries.get(f"doc/layout/{layout}") if layout else None
        title = settings.get("title") if isinstance(settings, dict) and isinstance(settings.get("title"), str) else layout
        return {"layout": layout, "layout_version": ws.versions.get(f"layout/{layout}") if layout else None, "layout_title": title}

    def invocation_context(self, ws, ctx):
        """The context an invocation carries: the place's own, with this window's layout when it names none."""
        ctx = dict(ctx) if isinstance(ctx, dict) else {}
        if ctx.get("layout") is None:
            window = self.context(ws)
            ctx["layout"], ctx["layout_version"] = window["layout"], window["layout_version"]
        return ctx


def reply_layout(command, reply):
    """The layout a reply asks the invoking window to show (its hint), or `main` after this window's own reset."""
    hints = reply.get("client") if isinstance(reply, dict) else None
    layout = hints.get("layout") if isinstance(hints, dict) else None
    if isinstance(layout, str):
        return layout
    return "main" if command == "vqro.layout.reset" else None


def mark_current(value, layout):
    """Annotate current rows without changing label styles; renderers reserve a two-cell marker gutter.
    Returns a marked copy; panel content is shared by every window."""
    import copy
    value = copy.deepcopy(value)

    def rows(items):
        for row in items if isinstance(items, list) else []:
            if not isinstance(row, dict):
                continue
            when = row.get("current_when")
            if layout is not None and isinstance(when, dict) and when.get("layout") == layout:
                row["current"] = True
            if "children" in row:
                rows(row["children"])
    if isinstance(value, dict):
        rows(value.get("items"))
        rows(value.get("toolbar"))
        for page in value.get("pages") or []:
            if isinstance(page, dict):
                rows(page.get("items"))
    return value


# ---- tab bar (doc/settings/tabs; ui_model::tabbar) --------------------------------------------------------------

TABS_ENTRY = "doc/settings/tabs"
_SUB = "₀₁₂₃₄₅₆₇₈₉"
_SUP = "⁰¹²³⁴⁵⁶⁷⁸⁹"


def tab_style(setting):
    """(numbers, before, chips) from the shared tabs setting; missing: subscript after the name in chips;
    unknown numbers: plain; unknown position: after."""
    numbers, before, chips = "subscript", False, True
    if isinstance(setting, dict):
        n = setting.get("numbers")
        if isinstance(n, str):
            numbers = n if n in ("subscript", "superscript", "none", "plain") else "plain"
        before = setting.get("position") == "before"
        if isinstance(setting.get("chips"), bool):
            chips = setting["chips"]
    return numbers, before, chips


def tab_label(style, index, title):
    numbers, before, chips = style
    digits = str(index + 1)
    number = {"subscript": "".join(_SUB[int(d)] for d in digits), "superscript": "".join(_SUP[int(d)] for d in digits),
              "plain": digits, "none": ""}[numbers]
    if not number:
        return f" {title} "
    if not before:
        return f" {title}{' ' if numbers == 'plain' else ''}{number} "
    joiner = "" if numbers == "superscript" else (":" if numbers == "plain" and not chips else " ")
    return f" {number}{joiner}{title} "


def command_label(resource):
    """Reported command: absent/null is unknown; [] is known default input."""
    argv = resource.get("argv")
    return (argv[0] if argv else "default shell") if isinstance(argv, list) else "unknown command"


PROGRAM_TITLE_MAX = 24


def tab_title(setting, title, resource):
    """The name a tab shows (ui_model::tabbar::tab_title): with `program_titles` (default on) a tab still named
    after its only terminal's command shows the program's own title; renamed tabs and named resources keep theirs."""
    on = setting.get("program_titles") if isinstance(setting, dict) and isinstance(setting.get("program_titles"), bool) else True
    if not on or not isinstance(resource, dict):
        return title
    program = resource.get("title").strip() if isinstance(resource.get("title"), str) else ""
    named = isinstance(resource.get("name"), str) and resource["name"] != ""
    command = command_label(resource).rsplit("/", 1)[-1]
    if not program or named or command is None or title != command:
        return title
    if len(program) > PROGRAM_TITLE_MAX:
        program = program[:PROGRAM_TITLE_MAX - 1] + "…"
    return program


def tab_state(tab):
    """A tab's lifecycle hint (ui_model::tabbar::tab_state): "ended" or "gone", drawn dim; unknown values: None."""
    state = tab.get("state") if isinstance(tab, dict) else None
    return state if state in ("ended", "gone") else None


TAB_MARKS = ["blocked", "error", "done", "activity"]


def seen_of(resource):
    """What a client remembers about a resource when its tab is shown (ui_model::tabbar::seen_of): its title."""
    return {"title": resource.get("title")}


def _state(resource):
    status = resource.get("status") if isinstance(resource, dict) and isinstance(resource.get("status"), dict) else {}
    return status.get("state") if isinstance(status.get("state"), str) else None


def reached(old, new):
    """The finish an update reaches (ui_model::tabbar::reached): done/error when the status state turns into it."""
    state, was = _state(new), _state(old)
    return state if state in ("done", "error") and state != was else None


def latch(held, new):
    """The more urgent of two latched finishes (error over done)."""
    return "error" if held == "error" else new


def tab_mark(setting, now, seen, reached_since):
    """The mark an inactive tab shows (ui_model::tabbar::tab_mark): blocked while an agent waits; error/done reached
    since last shown (latched from events); activity when a program title changed since. Off unless `marks` is true."""
    if not (isinstance(setting, dict) and setting.get("marks") is True):
        return None
    found = []
    for i, r in enumerate(now):
        was = seen[i] if i < len(seen) else None
        finish = reached_since[i] if i < len(reached_since) else None
        if _state(r) == "blocked":
            found.append("blocked")
        elif finish in ("error", "done"):
            found.append(finish)
        elif isinstance(was, dict) and isinstance(r.get("title"), str) and r.get("title") != was.get("title"):
            found.append("activity")
    return min(found, key=TAB_MARKS.index) if found else None


def tab_bar(setting, titles, active):
    style = tab_style(setting)
    return {"labels": [tab_label(style, i, t) for i, t in enumerate(titles)], "active": active,
            "gap": 1 if style[2] else 0, "chips": style[2]}


# ---- formatted text (format: "markdown", feature markdown) ---------------------------------------------------

import re as _re
import unicodedata as _ud


def _cw(c):
    if _ud.combining(c):
        return 0
    return 2 if _ud.east_asian_width(c) in ("W", "F") else 1


def _width(s):
    return sum(_cw(c) for c in s)


def _md_quote(line):
    s = line.lstrip()
    return s[2:] if s.startswith("> ") else s[1:] if s.startswith(">") else None


def _md_cells(line):
    cells, cell, code, pipes, i = [], "", False, 0, 0
    s = line.strip()
    while i < len(s):
        c = s[i]
        if _ud.category(c) == "Cc":
            i += 1
            continue
        if c == "\\" and s[i + 1:i + 2] == "|":
            cell += "|"
            i += 2
            continue
        if c == "`":
            code = not code
        if c == "|" and not code:
            cells.append(cell.strip())
            cell = ""
            pipes += 1
        else:
            cell += c
        i += 1
    cells.append(cell.strip())
    if not pipes:
        return None
    if s.startswith("|"):
        cells.pop(0)
    if s.endswith("|") and cells and not cells[-1]:
        cells.pop()
    return cells or None


def _md_alignment(line):
    cells = _md_cells(line)
    if cells is None:
        return None
    out = []
    for s in cells:
        dashes = s.removeprefix(":").removesuffix(":")
        if len(dashes) < 3 or any(c != "-" for c in dashes):
            return None
        out.append("center" if s.startswith(":") and s.endswith(":") else "right" if s.endswith(":") else "left")
    return out


def _md_parse(text):
    blocks, para, in_item, i = [], None, False, 0
    lines = text.replace("\r", "").replace("\t", "    ").split("\n")

    def flush():
        nonlocal para
        if para is not None:
            blocks.append(("para", para))
            para = None
    while i < len(lines):
        line = lines[i]
        i += 1
        trimmed = line.lstrip()
        if trimmed.startswith("```"):
            flush()
            code = []
            while i < len(lines):
                l = lines[i]
                i += 1
                if l.lstrip().startswith("```"):
                    break
                code.append(l)
            blocks.append(("code", code))
            in_item = False
            continue
        if not line.strip():
            flush()
            if blocks and blocks[-1][0] != "blank":
                blocks.append(("blank", None))
            in_item = False
            continue
        if line.strip() == "---":
            flush()
            blocks.append(("rule", None))
            in_item = False
            continue
        quote = _md_quote(line)
        if quote is not None:
            flush()
            quoted = [quote]
            while i < len(lines) and _md_quote(lines[i]) is not None:
                quoted.append(_md_quote(lines[i]))
                i += 1
            blocks.append(("quote", quoted))
            in_item = False
            continue
        header = _md_cells(line)
        align = _md_alignment(lines[i]) if header is not None and i < len(lines) else None
        if align is not None and len(align) == len(header):
            flush()
            source, rows = [line, lines[i]], [header]
            i += 1
            while i < len(lines):
                cells = _md_cells(lines[i])
                if cells is None:
                    break
                source.append(lines[i])
                rows.append(cells)
                i += 1
            blocks.append(("table", (rows, align, source)))
            in_item = False
            continue
        hashes = len(line) - len(line.lstrip("#"))
        if 1 <= hashes <= 6 and line[hashes:].startswith(" "):
            flush()
            blocks.append(("heading", line[hashes:].strip()))
            in_item = False
            continue
        indent = len(line) - len(trimmed)
        marker = None
        if trimmed.startswith(("- ", "* ")):
            marker = ("•", 2)
        else:
            m = _re.match(r"([0-9]{1,9})\. ", trimmed)
            if m:
                marker = (m.group(1) + ".", len(m.group(1)) + 2)
        if marker:
            flush()
            blocks.append(("item", [min(indent // 2, 4), marker[0], trimmed[marker[1]:].strip()]))
            in_item = True
            continue
        if in_item and indent >= 2:
            blocks[-1][1][2] += " " + line.strip()
            continue
        in_item = False
        para = line.strip() if para is None else para + " " + line.strip()
    flush()
    return blocks


def _md_bold(style):
    return {"h": "h", "hi": "hi", "i": "bi", "bi": "bi", "dim": "db", "db": "db", "di": "dbi", "dbi": "dbi"}.get(style, "b")


def _md_italic(style):
    return {"h": "hi", "hi": "hi", "b": "bi", "bi": "bi", "dim": "di", "di": "di", "db": "dbi", "dbi": "dbi"}.get(style, "i")


def _md_role(role, current):
    bold = current in ("h", "hi", "b", "bi", "db", "dbi")
    italic = current in ("i", "hi", "bi", "di", "dbi")
    return role + ("b" if bold else "") + ("i" if italic else "")


def _md_link(s):
    if not s.startswith("["):
        return None
    label_end = s.find("](")
    if label_end <= 1:
        return None
    start, depth = label_end + 2, 1
    for i in range(start, len(s)):
        c = s[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return (s[1:label_end], i + 1) if i > start else None
        elif c.isspace():
            return None
    return None


def _md_url(s):
    """The HTTP(S) part of the Rust terminal-link detector: same breaks/trailing punctuation."""
    if not s.startswith(("http://", "https://")):
        return None
    token = _re.split(r'''[\s`<>'"|]''', s, maxsplit=1)[0]
    while token:
        c = token[-1]
        unmatched = any(c == close and token.count(op) < token.count(close) for op, close in (("(", ")"), ("[", "]"), ("{", "}")))
        if c in ".,;:!?" or unmatched:
            token = token[:-1]
        else:
            break
    return token if len(token) > (8 if token.startswith("https://") else 7) else None


def _md_italic_end(s, marker):
    pos, bold = 1, False
    while pos < len(s):
        i = s.find(marker, pos)
        if i == -1:
            return None
        if marker == "*" and s.startswith("**", i):
            if bold and s.startswith("***", i):
                return i + 2
            bold = not bold
            pos = i + 2
        else:
            return i if i > 1 else None
    return None


def _md_inline(s, plain, depth=0):
    if depth >= 16:
        return [(s, plain)]
    out, buf = [], ""
    while s:
        if s.startswith("`"):
            end = s.find("`", 1)
            if end != -1:
                if buf:
                    out.append((buf, plain))
                    buf = ""
                out.append((s[1:end], _md_role("c", plain)))
                s = s[end + 1:]
                continue
        matched = False
        for marker, style in (("***", _md_italic(_md_bold(plain))), ("**", _md_bold(plain))):
            if not s.startswith(marker):
                continue
            end = s.find(marker, len(marker))
            if end <= len(marker):
                continue
            if marker == "**" and s.startswith("***", end) and s[2:end].count("*") % 2 == 1:
                end += 1
            if buf:
                out.append((buf, plain))
                buf = ""
            out.extend(_md_inline(s[len(marker):end], style, depth + 1))
            s = s[end + len(marker):]
            matched = True
            break
        if matched:
            continue
        c = s[0]
        if c in "*_" and not s.startswith("**"):
            boundary = c != "_" or not buf or not buf[-1].isalnum()
            end = _md_italic_end(s, c)
            if end is not None and boundary:
                if buf:
                    out.append((buf, plain))
                    buf = ""
                out.extend(_md_inline(s[1:end], _md_italic(plain), depth + 1))
                s = s[end + 1:]
                continue
        image = _md_link(s[1:]) if s.startswith("!") else None
        if image is not None:
            consumed = image[1] + 1
            buf += s[:consumed]
            s = s[consumed:]
            continue
        link = _md_link(s)
        if link is not None:
            if buf:
                out.append((buf, plain))
                buf = ""
            out.append((link[0], _md_role("link", plain)))
            s = s[link[1]:]
            continue
        url = _md_url(s)
        if url:
            if buf:
                out.append((buf, plain))
                buf = ""
            out.append((url, _md_role("link", plain)))
            s = s[len(url):]
            continue
        buf += c
        s = s[1:]
    if buf:
        out.append((buf, plain))
    return out


def _md_merge(line):
    out = []
    for t, s in line:
        if out and out[-1][1] == s:
            out[-1] = (out[-1][0] + t, s)
        else:
            out.append((t, s))
    return out


def _md_wrap(spans, w):
    w = max(1, w)
    units, space = [], True
    for text, style in spans:
        word = ""
        for c in text:
            if c.isspace():
                if word:
                    if space or not units:
                        units.append([(word, style)])
                    else:
                        units[-1].append((word, style))
                    word = ""
                space = True
            else:
                word += c
        if word:
            if space or not units:
                units.append([(word, style)])
            else:
                units[-1].append((word, style))
            space = False
    out, line, used = [], [], 0
    for unit in units:
        uw = sum(_width(t) for t, _ in unit)
        if used > 0 and used + 1 + uw > w:
            out.append(line)
            line, used = [], 0
        if used > 0:
            prev = line[-1][1] if line else ""
            line.append((" ", prev if prev == unit[0][1] else ""))
            used += 1
        for text, style in unit:
            for c in text:
                cw = _cw(c)
                if used + cw > w and used > 0:
                    out.append(line)
                    line, used = [], 0
                line.append((c, style))
                used += cw
    if line or not out:
        out.append(line)
    return [_md_merge(l) for l in out]


def _md_cut(s, w):
    out, used = "", 0
    for c in s:
        if used + _cw(c) > max(0, w - 1):
            break
        out += c
        used += _cw(c)
    return out + "…"


def _md_graphemes(text):
    """Conservative stdlib clusters for fixture-qualified combining/variation/emoji forms, not full UAX-29."""
    cluster, regional = "", 0
    for c in text:
        cp = ord(c)
        flag = 0x1F1E6 <= cp <= 0x1F1FF
        extend = (_ud.category(c).startswith("M") or 0x1F3FB <= cp <= 0x1F3FF or 0xE0020 <= cp <= 0xE007F
                  or c == "\u200d" or cluster.endswith("\u200d") or flag and regional % 2 == 1)
        if cluster and not extend:
            yield cluster
            cluster = ""
        cluster += c
        regional = regional + 1 if flag else 0
    if cluster:
        yield cluster


def _md_width(text):
    """Whole-prefix width for table layout/cuts; rare scripts may differ from Rust (see the spec)."""
    width = 0
    for cluster in _md_graphemes(text):
        visible = [c for c in cluster if _ud.category(c) not in ("Mn", "Me", "Cf")]
        emoji = any(0x1F000 <= ord(c) <= 0x1FAFF for c in visible)
        presentation = "\ufe0f" in cluster and any(c in "#*0123456789" or _ud.category(c) == "So" for c in visible)
        if presentation or emoji and ("\u200d" in cluster or any(0x1F3FB <= ord(c) <= 0x1F3FF for c in cluster)):
            width += 2
        else:
            width += sum(_cw(c) for c in visible)
    return width


def _md_spans_width(spans):
    return _md_width("".join(t for t, _ in spans))


def _md_cut_cell(spans, w):
    text = "".join(t for t, _ in spans)
    if _md_width(text) <= w:
        return spans
    prefix = ""
    for cluster in _md_graphemes(text):
        candidate = prefix + cluster
        if _md_width(candidate + "…") > w:
            break
        prefix = candidate
    out, consumed, style = [], 0, ""
    for text, style in spans:
        keep = min(max(0, len(prefix) - consumed), len(text))
        if keep:
            out.append((text[:keep], style))
        if keep < len(text):
            break
        consumed += len(text)
    return _md_merge(out + [("…", style)])


def _md_table(table, w):
    source_rows, align, source = table
    n = len(align)
    if w < 6 * n - 1:
        return [[(s, "")] for s in source]
    rows = [[_md_inline(cells[c] if c < len(cells) else "", "b" if r == 0 else "") for c in range(n)] for r, cells in enumerate(source_rows)]
    widths = [max(3, max(_md_spans_width(row[c]) for row in rows)) for c in range(n)]
    budget = w + 1 - 3 * n
    total = sum(widths)
    while total > budget:
        col = max(range(n), key=lambda c: (widths[c], -c))
        widths[col] -= 1
        total -= 1
    out = []
    for r, cells in enumerate(rows):
        line = []
        for c, spans in enumerate(cells):
            if c > 0:
                line.append(("│", "border"))
            shown = _md_cut_cell(spans, widths[c])
            spare = max(0, widths[c] - _md_spans_width(shown))
            left = spare // 2 if align[c] == "center" else spare if align[c] == "right" else 0
            line += [(" " * (left + 1), "")] + shown + [(" " * (spare - left + 1), "")]
        out.append(_md_merge(line))
        if r == 0:
            out.append([("┼".join("─" * (cw + 2) for cw in widths), "border")])
    return out


def markdown_lines(text, width):
    """Formatted text laid out at `width` cells: a list of lines, each a list of (text, style) spans."""
    w = max(1, width)
    out, prev_item, gap = [], False, False
    for kind_, value in _md_parse(text):
        if kind_ == "blank":
            gap = True
            continue
        is_item = kind_ == "item"
        if out and (gap or not (prev_item and is_item)):
            out.append([])
        gap, prev_item = False, is_item
        if kind_ == "heading":
            out += _md_wrap(_md_inline(value, "h"), w)
        elif kind_ == "para":
            out += _md_wrap(_md_inline(value, ""), w)
        elif kind_ == "item":
            level, marker, text_ = value
            prefix = "  " * level + marker + " "
            pw = _width(prefix)
            for n, l in enumerate(_md_wrap(_md_inline(text_, ""), max(1, w - pw))):
                out.append(_md_merge([(prefix if n == 0 else " " * pw, "")] + l))
        elif kind_ == "quote":
            for text_ in value:
                if w <= 2:
                    out.append([("│", "dim")])
                else:
                    out += [_md_merge([("│ ", "dim")] + l) for l in _md_wrap(_md_inline(text_, "dim"), w - 2)]
        elif kind_ == "rule":
            out.append([("─" * w, "border")])
        elif kind_ == "table":
            out += _md_table(value, w)
        elif kind_ == "code":
            for l in value:
                shown = "  " + l
                out.append([(_md_cut(shown, w) if _width(shown) > w else shown, "pre")])
    return out


# ---- composer and multi-line prompts (features composer, multiline) --------------------------------------------

DEFAULT_MAX_BYTES, MAX_BYTES = 16 * 1024, 64 * 1024


class Editor:
    """A multi-line text buffer with a cursor (a character index); key handling shared by every client."""

    def __init__(self, text="", max_bytes=None, submit=None):
        self.text = list(text)
        self.cursor = len(self.text)
        self.max_bytes = min(int(max_bytes), MAX_BYTES) if isinstance(max_bytes, int) and not isinstance(max_bytes, bool) else DEFAULT_MAX_BYTES
        self.submit_ctrl = submit == "C-Enter"

    def string(self):
        return "".join(self.text)

    def insert(self, s):
        s = s.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
        clean = [c for c in s if c == "\n" or _ud.category(c) != "Cc"]
        if not clean:
            return "ignored"
        if len(self.string().encode()) + len("".join(clean).encode()) > self.max_bytes:
            return "refused"
        self.text[self.cursor:self.cursor] = clean
        self.cursor += len(clean)
        return "edit"

    def _start(self, at):
        i = at
        while i > 0 and self.text[i - 1] != "\n":
            i -= 1
        return i

    def _end(self, at):
        i = at
        while i < len(self.text) and self.text[i] != "\n":
            i += 1
        return i

    def key(self, key):
        if (key == "Enter" and not self.submit_ctrl) or (key == "C-Enter" and self.submit_ctrl):
            return "ignored" if not self.string().strip() else "submit"
        if key in ("Enter", "S-Enter", "M-Enter", "C-j"):
            return self.insert("\n")
        if key == "Esc":
            return "leave"
        if key == "Backspace":
            if self.cursor == 0:
                return "ignored"
            self.cursor -= 1
            del self.text[self.cursor]
            return "edit"
        if key == "Delete":
            if self.cursor >= len(self.text):
                return "ignored"
            del self.text[self.cursor]
            return "edit"
        if key == "Left":
            if self.cursor == 0:
                return "ignored"
            self.cursor -= 1
            return "edit"
        if key == "Right":
            if self.cursor >= len(self.text):
                return "ignored"
            self.cursor += 1
            return "edit"
        if key == "Home":
            self.cursor = self._start(self.cursor)
            return "edit"
        if key == "End":
            self.cursor = self._end(self.cursor)
            return "edit"
        if key in ("Up", "Down"):
            start = self._start(self.cursor)
            column = self.cursor - start
            if key == "Up":
                if start == 0:
                    return "ignored"
                target = self._start(start - 1)
            else:
                end = self._end(self.cursor)
                if end >= len(self.text):
                    return "ignored"
                target = end + 1
            self.cursor = min(target + column, self._end(target))
            return "edit"
        if key == "Space":
            return self.insert(" ")
        if len(key) == 1:
            return self.insert(key)
        return "ignored"


def composer_controls(row):
    return [c for c in row.get("controls") or [] if isinstance(c, dict) and isinstance(c.get("arg"), str) and c.get("type") in ("select", "chips")]


class Composer:
    """A composer row's client-local state: draft, cursor and control values, until Send."""

    def __init__(self, row):
        self.values = {}
        for c in composer_controls(row):
            if c.get("type") == "chips":
                self.values[c["arg"]] = next((x.get("value") for x in c.get("chips") or [] if isinstance(x, dict) and x.get("checked") is True), None)
            else:
                self.values[c["arg"]] = c.get("value")
        self.editor = Editor(row.get("prefill") if isinstance(row.get("prefill"), str) else "", row.get("max_bytes"), row.get("submit"))
        self.history = []
        self.history_index = None
        self.history_draft = None

    def exit_history(self):
        self.history_index = self.history_draft = None

    def record_submission(self, text):
        if len(text.encode()) > MAX_BYTES:
            return
        self.exit_history()
        # ECMAScript String.trim (Pi), not Python's additional control whitespace.
        text = text.strip('\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff')
        if text and (not self.history or self.history[-1] != text):
            self.history.append(text)
            self.history = self.history[-100:]

    def navigate_history(self, direction):
        current = len(self.history) if self.history_index is None else self.history_index
        next_index = current + direction
        if direction not in (-1, 1) or not 0 <= next_index <= len(self.history) or current == len(self.history) and direction == 1:
            return 'ignored'
        text = self.history_draft[0] if next_index == len(self.history) and self.history_draft else self.history[next_index]
        if len(text.encode()) > self.editor.max_bytes:
            return 'refused'
        if self.history_index is None:
            self.history_draft = (self.editor.string(), self.editor.cursor)
        self.editor.text = list(text)
        self.editor.cursor = self.history_draft[1] if next_index == len(self.history) else 0 if direction == -1 else len(self.editor.text)
        if next_index == len(self.history):
            self.exit_history()
        else:
            self.history_index = next_index
        return 'edit'

    def submission_error(self):
        return 'text exceeds the input size limit; nothing sent' if len(self.editor.string().encode()) > self.editor.max_bytes else None

    def insert(self, text):
        outcome = self.editor.insert(text)
        if outcome == 'edit':
            self.exit_history()
        return outcome

    def key(self, key):
        if key == 'Up' and self.editor._start(self.editor.cursor) == 0:
            PI_TWO_STAGE_UP = True  # One-line switch, not a user setting.
            if not PI_TWO_STAGE_UP or self.history_index is not None or self.editor.cursor == 0:
                return self.navigate_history(-1)
            return self.editor.key('Home')
        if key == 'Down' and self.editor._end(self.editor.cursor) == len(self.editor.text):
            return self.navigate_history(1) if self.history_index is not None else self.editor.key('End')
        editing = key in ('Backspace', 'Delete', 'Space', 'S-Enter', 'M-Enter', 'C-j') or len(key) == 1 or key == 'Enter' and self.editor.submit_ctrl
        outcome = self.editor.key(key)
        if outcome == 'submit' and self.submission_error():
            return 'refused'
        if outcome == 'edit' and editing:
            self.exit_history()
        return outcome

    def submit_args(self, row):
        args = dict(row["args"]) if isinstance(row.get("args"), dict) else {}
        for k, v in self.values.items():
            if v is not None:
                args[k] = v
        args["text"] = self.editor.string()
        return args
