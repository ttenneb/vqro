#!/usr/bin/env python3
"""vqro extension: settings, as a popup.

`settings.open` asks the invoking client to show `view/settings` as a popup. Its rows are live content
(`view.publish`: not saved, not in history) rebuilt whenever extensions or settings change, so toggles
update in place while the popup is open.

Extensions are switched with the core's `vqro.extension.enable|disable`; client options live in
`doc/settings/tui` and each client reads the ones it understands. The Theme page draws the `themes`
extension's live data and applies one with its `themes.apply` command; the Icons page does the same with
the `icons` extension (`icons.apply`), under the client's own Nerd Font choice. Every declared extension uses the
same static manifest and runtime facts; built-in recovery can enable settings again if this page is turned off.

Any extension can add its own page: it publishes live content `settings.page.<name>` = {title, items}
(rows whose commands are its own, over its own state), and Settings shows it after Interface, so the
same switches can live in the extension's own popup and here without a second copy of the state. The
page goes away when the extension stops (its live content is cleared).
"""
import json
import os
import shlex
import sys
import threading
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vqro_ext import Extension, VqroError  # noqa: E402
from vqro_display import label, key_labels, plain
from settings_catalogue import CATEGORIES, CATEGORY, PURPOSE, WHEN_OFF
from vqro_extension_names import projected_extension_key

PAGE_PREFIX = "settings.page."  # other extensions' own Settings pages (live content)
ext = Extension("settings", public_names=True, event_types=["entries", "view.content", "extension", "provider", "safe_mode", "command"],
                view_content={"names": ["themes", "icons", "keys"], "prefixes": [PAGE_PREFIX]})  # no resource events: not used here
TUI = "doc/settings/tui"
THEME = "doc/settings/theme"
ICONS = "doc/settings/icons"
OPTIONS = [
    ("mouse", "Capture the mouse", "off: your terminal handles the mouse and selects text", True),
    ("wheel_arrows", "Wheel scrolls full-screen programs", "sends arrow keys when a program has no mouse support", True),
    ("copy_on_select", "Copy selected text", "selecting in a terminal copies it through your terminal's clipboard (OSC 52)", True),
]
SCROLLBACK = [1000, 2000, 5000, 10000, 20000]  # the client bounds it to 100..20000
STATUS_STYLE = {"running": "ok", "failed": "error", "starting": "warn", "stopped-by-safe-mode": "warn", "provider-not-connected": "warn"}


def tui():
    return dict({k: d for k, _, _, d in OPTIONS}, **(ext.value(TUI) or {}))


def cells(glyph):
    """Terminal cells a glyph takes: 2 for East Asian Wide (emoji), else 1. Enough for previews; the
    client measures for real."""
    return 2 if glyph and unicodedata.east_asian_width(glyph[0]) in ("W", "F") else 1


def icon_rows():
    """The client's own-glyph choice, then the icons extension's sets, each with a preview of its glyphs."""
    rows = [{"type": "select", "text": "Own glyphs", "value": (ext.value(TUI) or {}).get("icons", "auto"),
             "command": "settings.set", "args": {"tui": "icons"},
             "description": "what an icon shows when the set has none for it, and with Default",
             "options": [{"label": "auto (Nerd Font in Ghostty, WezTerm)", "value": "auto"},
                         {"label": "Nerd Font", "value": "nerd"}, {"label": "plain text", "value": "text"}]},
            {"type": "separator"}]
    sets = ext.live.get("icons") or {}
    if not sets.get("data"):
        return rows + [{"type": "text", "text": "No icon sets listed: the icons extension is not running."},
                       {"type": "text", "text": "Icons keep their extensions' own glyphs."}]
    current = (ext.value(ICONS) or {}).get("name") or "default"
    for s in sets["data"]:
        on = s["name"] == current
        # Each glyph padded to the set's column, as the client lays them out.
        glyphs = [s["glyphs"][n] for n in sets.get("preview", []) if n in s.get("glyphs", {})]
        preview = " ".join(g + " " * max(0, s.get("width", 1) - cells(g)) for g in glyphs).rstrip()
        rows.append({"text": ("● " if on else "○ ") + s["title"], "style": "accent" if on else None,
                     "detail": preview, "detail_style": "plain",
                     "description": f"{s.get('description', '')} · {s.get('credit', '')}",
                     "command": "icons.apply", "args": {"name": s["name"]}})
    return rows


def theme_rows():
    """The themes extension's themes, the current one marked, each with colour swatches."""
    themes = ext.live.get("themes") or {}
    if not themes.get("data"):
        return [{"type": "text", "text": "No themes listed: the themes extension is not running."},
                {"type": "text", "text": "The current colours stay as they are."}]
    entry = ext.value(THEME) or {}
    current = entry.get("name") or "default"
    rows = []
    cur = next((t for t in themes["data"] if t["name"] == current), None)
    if cur and cur.get("accents"):
        accent = entry.get("accent") or cur.get("accent")
        rows += [{"type": "select", "text": "Accent", "value": accent, "command": "themes.accent",
                  "options": [{"label": n, "value": n} for n in cur["accents"]]},
                 {"type": "separator"}]
    for t in themes["data"]:
        on = t["name"] == current
        swatches = [{"text": "  ", "color": t["preview"][k]} for k in themes.get("preview", []) if k in t.get("preview", {})]
        rows.append({"text": ("● " if on else "○ ") + t["title"], "style": "accent" if on else None,
                     "description": t.get("credit"), "badges": swatches,
                     "command": "themes.apply", "args": {"name": t["name"]}})
    return rows


def manifest_text(manifest, key, fallback=""):
    value = manifest.get(key)
    return label(value, 4096) if isinstance(value, str) else label(fallback, 4096) if isinstance(fallback, str) else ""


def info_row(text, style=None):
    return {"type": "text", "text": label(text, 8192), "wrap": True, "focusable": True, "style": style}


def manifest_chunks(text):
    """Bound control-safe UTF-8 bytes before the 8 KiB row clamp; never split a character."""
    chunk, width = [], 0
    for char in plain(text):
        size = len(char.encode("utf-8"))
        if width + size > 4096:
            yield "".join(chunk)
            chunk, width = [], 0
        chunk.append(char)
        width += size
    if chunk:
        yield "".join(chunk)


def time_text(at_ms):
    if at_ms is None:
        return "unknown time"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(at_ms / 1000))
    except (TypeError, ValueError, OverflowError, OSError):
        return str(at_ms)


# Dependencies (docs/research/declarations-and-ui-clients.md): the core resolves and reports them in
# `extension.list`; this page shows them and asks once before switching. Nothing is switched silently.
NEED_TEXT = {"satisfied": "ok", "off": "off", "missing": "not installed", "version": "other version installed",
             "invalid": "invalid name", "lacking": "some clients lack it", "unknown": "client support unknown"}
NEED_STYLE = {"satisfied": "ok", "off": "warn", "missing": "warn", "version": "warn", "invalid": "error", "lacking": "warn"}
SWITCHABLE = ("off", "stopped-by-safe-mode")  # providers that turning on would start


def ext_title(states, name):
    return label(name or "?")


def need_who(states, need):
    """Who could provide a need: declared providers by title, else the suggested name, else the capability."""
    names = [p.get("name") for p in need.get("providers") or [] if isinstance(p, dict) and p.get("name") != "vqro"]
    if names:
        return " or ".join(ext_title(states, n) for n in names)
    return label(need.get("suggest") or need.get("cap") or "?")


def unmet(deps, field="needs"):
    return [n for n in (deps or {}).get(field) or [] if isinstance(n, dict) and not str(n.get("cap", "")).startswith("ui/")
            and n.get("status") != "satisfied"]


def to_enable(states, deps):
    """Providers to turn on with an extension: per unmet need the suggested provider if declared, else the first."""
    names = []
    for need in unmet(deps):
        offered = [p.get("name") for p in need.get("providers") or [] if (states.get(p.get("name")) or {}).get("display_status") in SWITCHABLE]
        pick = need.get("suggest") if need.get("suggest") in offered else (offered or [None])[0]
        if pick and pick not in names:
            names.append(pick)
    return names


def breaks(states, name, deps):
    """(broken, limited) extension names if `name` stops: enabled users of its capabilities with no other running provider."""
    broken, limited = [], []
    for use in (deps or {}).get("used_by") or []:
        user = use.get("name")
        if (states.get(user) or {}).get("display_status") in (None, "off", "stopped-by-safe-mode"):
            continue
        user_deps = (states.get(user) or {}).get("dependencies") or {}
        rows = [n for f in ("needs", "works_with") for n in user_deps.get(f) or [] if n.get("cap") == use.get("cap")]
        others = [p for r in rows for p in r.get("providers") or [] if p.get("name") not in (name,) and p.get("display_status") in ("running", "core")]
        if others:
            continue
        target = broken if use.get("hard") else limited
        if user not in target:
            target.append(user)
    return broken, [u for u in limited if u not in broken]


def switch_options(states, name, on, deps):
    """One pick-one confirmation when switching has dependency consequences, else None (switch directly)."""
    title = ext_title(states, name)
    if not on:
        needs = unmet(deps)
        if not needs:
            return None
        enable = to_enable(states, deps)
        rest = [need_who(states, n) + " (" + NEED_TEXT.get(n.get("status"), "unavailable") + ")" for n in needs
                if not set(p.get("name") for p in n.get("providers") or []) & set(enable)]
        options = []
        if enable:
            options.append({"label": f"Turn on {title} and {', '.join(ext_title(states, n) for n in enable)}", "value": "with"})
        only = f"Turn on {title} only" if enable else f"Turn on {title} anyway"
        if rest:
            only += "; still needs " + ", ".join(rest)
        return options + [{"label": only, "value": "only"}, {"label": "Cancel", "value": "cancel"}]
    broken, limited = breaks(states, name, deps)
    if not broken:  # optional users only lose extras (listed under Used by): no confirmation
        return None
    what = []
    if broken:
        what.append("breaks " + ", ".join(ext_title(states, n) for n in broken))
    if limited:
        what.append("limits " + ", ".join(ext_title(states, n) for n in limited))
    return [{"label": f"Turn off {title}: " + "; ".join(what), "value": "off"}, {"label": "Cancel", "value": "cancel"}]


# Extensions page: canonical ID and runtime badge once, purpose/impact/actions with technical tree rows
# closed under More. Filters and sort are generic per-window client state; nothing here is saved.
STATUS_ORDER = {"failed": 0, "provider-not-connected": 1, "starting": 2, "stopped-by-safe-mode": 3, "off": 4, "running": 5}
DETAILS = set()  # stable backings whose complete fallback popup has been requested
OPEN_SECTIONS = set()  # (backing, "more" or technical section id); derived, never persisted
MORE_LOCK = threading.RLock()
MAX_OPEN_SECTIONS = 8
CATALOGUE_BYTES = 512 * 1024


def kv(key, value, style=None):
    """A key: value fact as a two-column row (plain `key: value` text in clients without columns)."""
    value = label(str(value), 4096)
    row = {"id": "kv/" + key, "text": f"{key}: {value}", "columns": [key, value]}
    if style:
        row["style"] = style
    return row


def section(title, items, facets=None, sorts=None, columns=None, count=None):
    page = {"title": title if count is None else f"{title} {count}", "items": items or [info_row("None.", "dim")]}
    if facets:
        page["facets"] = facets
    if sorts:
        page["sorts"] = sorts
    if columns:
        page["columns"] = columns
    return page


KV_COLUMNS = [{"width": 14}, {"width": "fill"}]


def needs_page(states, deps):
    rows = []
    if isinstance(deps, dict):
        for field, relation in (("needs", "needs"), ("works_with", "works with")):
            for n in deps.get(field) or []:
                if not isinstance(n, dict) or str(n.get("cap", "")).startswith("ui/"):
                    continue
                status = NEED_TEXT.get(n.get("status"), label(n.get("status") or "?"))
                who, cap = need_who(states, n), label(n.get("cap", "?"))
                note = n.get("why") or (n.get("without") and "without it: " + n["without"]) or ""
                relation_label = "Hard" if field == "needs" else "Optional"
                rows.append({"text": f"{relation_label}: {who}: {cap} ({status})" + (" · " + label(note, 512) if note else ""),
                             "columns": [who, cap, relation, label(note, 512)],
                             "badges": [{"text": status, "style": NEED_STYLE.get(n.get("status"), "dim")}],
                             "facets": {"relation": relation, "status": status},
                             "sort": {"provider": who, "capability": cap, "status": STATUS_ORDER.get(n.get("status"), 9)}})
        ui = [n for n in deps.get("needs") or [] if isinstance(n, dict) and str(n.get("cap", "")).startswith("ui/")]
        lacking = sorted({c for n in ui for c in n.get("lacking_in") or []})
        if lacking:
            rows.append(info_row("Client features missing in: " + ", ".join(label(c) for c in lacking) + " (they show a fallback)", "warn"))
    count = sum(1 for r in rows if "facets" in r)
    return section("Needs", rows, [{"key": "relation", "label": "Show"}, {"key": "status", "label": "Status"}],
                   [{"key": "provider", "label": "provider"}, {"key": "capability", "label": "capability"}, {"key": "status", "label": "status"}],
                   [{"label": "provider", "width": 18}, {"label": "capability"}, {"label": "relation", "width": 10}, {"label": "why", "width": "fill"}], count)


def used_by_page(states, deps):
    rows = []
    for u in (deps or {}).get("used_by") or [] if isinstance(deps, dict) else []:
        user, cap = ext_title(states, u.get("name")), label(u.get("cap", "?"))
        relation = "needs" if u.get("hard") else "works with"
        status = u.get("display_status") or "unknown"
        rows.append({"text": f"{user} {relation} {cap} ({status})", "columns": [user, cap, relation],
                     "badges": [{"text": status, "style": STATUS_STYLE.get(status, "dim")}],
                     "facets": {"relation": relation}, "sort": {"extension": user, "capability": cap}})
    return section("Used by", rows, [{"key": "relation", "label": "Show"}],
                   [{"key": "extension", "label": "extension"}, {"key": "capability", "label": "capability"}],
                   [{"label": "extension", "width": 22}, {"label": "capability", "width": "fill"}, {"label": "relation", "width": 10}], len(rows))


def provides_page(manifest):
    rows = []
    for cap in manifest.get("provides") or [] if isinstance(manifest.get("provides"), list) else []:
        if not isinstance(cap, str):
            continue
        kind, _, name = label(cap).partition("/")
        rows.append({"text": label(cap), "columns": [kind, name or kind], "facets": {"kind": kind},
                     "sort": {"kind": f"{kind}/{name}", "name": name or kind}})
    return section("Provides", rows, [{"key": "kind", "label": "Show"}],
                   [{"key": "kind", "label": "kind, name"}, {"key": "name", "label": "name"}],
                   [{"label": "kind", "width": 9}, {"label": "name", "width": "fill"}], len(rows))


def runtime_page(state, status):
    rows = [kv("Status", status, STATUS_STYLE.get(status)), kv("Process", state.get("status", "stopped")),
            kv(f"Crashes ({state.get('crash_window_seconds', 300)} s)", state.get("crashes", 0)),
            kv("Total crashes", state.get("crashes_total", "unavailable")),
            kv("Last exit", state.get("last_exit") or "none recorded")]
    failure = state.get("failure") or {}
    if failure:
        rows += [kv("Failure at", f"{time_text(failure.get('at_ms'))}: {failure.get('reason', 'unknown reason')}", "error"),
                 kv("At failure", f"{failure.get('crashes', 0)} exits in {failure.get('window_seconds', 300)} s.")]
    if state.get("status") == "failed":
        rows.append(info_row("Stopped until explicitly restarted or changed. Use Restart here, or the built-in failed/recover badge and prefix menu; safe mode still controls admission.", "warn"))
    exits = sorted(state.get("last_exits") or [], key=lambda e: e.get("at_ms") or 0, reverse=True)
    rows += [kv(f"Exit {time_text(e.get('at_ms'))}", e.get("reason", "unknown"), "dim") for e in exits]
    rows.append(info_row("Total crashes count this declaration in this core; removal or a core restart resets them.", "dim"))
    return section("Runtime", rows, columns=[{"width": 22}, {"width": "fill"}])


def about_page(name, state, manifest, value, kind, commands, safe):
    rows = []
    if state.get("status") == "failed" or state.get("display_status") == "failed":
        # A failure is shown first, whichever section is open by default; Runtime has the history.
        reason = (state.get("failure") or {}).get("reason") or state.get("last_exit") or "unknown reason"
        rows.append(info_row(f"Failed: {reason} (Runtime has the exit history)", "error"))
    rows.append(info_row(manifest_text(manifest, "description", value.get("description") or "No description provided.")))
    if safe:
        rows.append(info_row("Safe-mode session choice only; the normal enabled declaration is unchanged.", "warn"))
    rows += [kv("Id", name), kv("Kind", kind), kv("Version", manifest_text(manifest, "version", "not provided"))]
    for field in ("author", "license", "homepage"):
        if manifest_text(manifest, field):
            rows.append(kv(field.title(), manifest_text(manifest, field)))
    rows.append(kv("Source", state.get("manifest_source") or "manifest not provided"))
    if state.get("manifest_error"):
        rows.append(kv("Manifest", state["manifest_error"], "warn"))
    requires = manifest.get("requires")
    if isinstance(requires, dict):
        rows.append(kv("Protocol", requires.get("protocol", "not specified")))
        features = requires.get("client_features")
        if isinstance(features, list):
            rows.append(kv("Client features", ", ".join(label(f) for f in features if isinstance(f, str))))
    log_root = ext.info.get("state_dir")
    log_name = state.get("backing") or name
    viewer = "View log above" if "logs.open" in commands else "turn on Extension logs to read it here"
    rows.append(kv("Log", f"{os.path.join(log_root, 'ext-'+log_name+'.log')} ({viewer})" if log_root else "location unavailable"))
    contributes = manifest.get("contributes") or {}
    if isinstance(contributes, dict) and any(isinstance(contributes.get(f), list) and contributes.get(f) for f in contributes):
        rows.append({"type": "header", "text": "Contributes (manifest summary)", "expanded": True, "children": [
            {"text": f"{field.replace('_', ' ')}: {label(s)}", "columns": [field.replace("_", " "), label(s)]}
            for field in ("commands", "keys", "menu_items", "panels", "settings") for s in contributes.get(field) or [] if isinstance(s, str)]})
    return section("About", rows, columns=KV_COLUMNS)


def ordinary_detail(items, owner, facets, tags):
    """A complete readable/actionable tree for clients without the optional list/detail enhancement."""
    rows = []
    for index, item in enumerate(items):
        # Plain rows already carry readable text. Repeating columns/sort data would both waste
        # the live-view byte budget and let the parent's one-column schema hide technical values.
        # The ordinary client uses the explicit action, not an unopened lazy subtree's heavy children.
        if "lazy_children" in (item.get("requires") or []) and isinstance(item.get("fallback"), dict):
            item = item["fallback"]
        row = {key: value for key, value in item.items() if key not in ("columns", "sort", "column_styles", "facets", "tags")}
        row["id"] = owner + "/" + str(index)
        row["facets"] = facets
        row["tags"] = [*tags, *item.get("tags", [])]
        if isinstance(item.get("children"), list):
            row["children"] = ordinary_detail(item["children"], row["id"], facets, tags)
        if isinstance(item.get("fallback"), dict):
            row["fallback"] = ordinary_detail([item["fallback"]], row["id"] + "/fallback", facets, tags)[0]
        rows.append(row)
    return rows


def ext_rows(states, commands=None, *, only=None, include_technical=False):
    """All declarations follow the same manifest-driven list/detail contract, including this extension."""
    commands = commands or set()
    rows = []
    for key in sorted(k for k in ext.entries if k.startswith("extension/")):
        name = key.split("/", 1)[1]
        if only is not None and name != only:
            continue
        value = ext.value(key) or {}
        state = states.get(name, {})
        safe = bool(state.get("safe_mode"))
        # The core's facts and this cache can briefly disagree; use the facts (same source as the status badge).
        on = bool(state.get("allowed_in_safe_mode")) if safe else state.get("enabled", value.get("enabled", True))
        manifest = state.get("manifest") or {}
        kind = manifest_text(manifest, "kind", value.get("kind", "other"))
        backing = state.get("backing") or name
        category = CATEGORY.get(backing, "Other")
        purpose = PURPOSE.get(backing) or manifest_text(manifest, "description", value.get("description") or "No description provided.")
        when_off = WHEN_OFF.get(backing) or manifest_text(manifest, "when_off", "Its contributed controls and services stop; backend-owned programs are not stopped.")
        summary = manifest_text(manifest, "summary", value.get("description") or "No summary provided.").replace("\n", " ")
        status = state.get("display_status") or ("off" if not on else {"running": "running", "failed": "failed", "safe_mode": "stopped-by-safe-mode", "disabled": "off"}.get(state.get("status"), "starting"))
        switch = "vqro.safe_mode.allow" if safe else "vqro.extension.disable" if on else "vqro.extension.enable"
        switch_args = {"name": name, "on": not on} if safe else {"name": name}
        deps = state.get("dependencies")
        confirm = switch_options(states, name, on, deps)
        switch_row = {"command": switch, "args": switch_args}
        if confirm:  # one confirmation, drawn over the popup; Esc cancels
            switch_row = {"command": "settings.switch", "args": {"name": name, "on": not on}, "options": confirm}
        actions = [{"text": "Turn off" if on else "Turn on", **switch_row},
                   {"text": "Restart", "command": "vqro.extension.restart", "args": {"name": name}, "disabled": not on}]
        settings_command = manifest_text(manifest, "settings_command")
        if settings_command:
            actions.append({"text": "Settings", "command": settings_command,
                            "disabled": status not in ("running", "provider-not-connected") or settings_command not in commands})
        if "logs.open" in commands:  # the logs extension's viewer, when it runs
            actions.append({"text": "Log", "command": "logs.open", "args": {"name": backing}})
        technical = []
        if include_technical or (backing, "more") in OPEN_SECTIONS:
            metadata = about_page(name, state, manifest, value, kind, commands, safe)
            metadata["title"] = "Compatibility & metadata"
            metadata["items"] += [kv("Stable backing", "extension/" + backing), kv("Authenticated principal", "extension:" + backing),
                                  kv("Saved enabled", value.get("enabled", True))]
            metadata["items"] += [kv("Legacy alias", alias) for alias in state.get("aliases") or [] if alias != name]
            declaration = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
            metadata["items"].append({"id": "manifest", "text": "Manifest declarations", "expanded": False,
                                      "children": [info_row(chunk) for chunk in manifest_chunks(declaration)]})
            sections = [needs_page(states, deps), used_by_page(states, deps), provides_page(manifest), runtime_page(state, status), metadata]
            technical = [{"id": "technical/" + p["title"].split()[0].lower(), "text": p["title"], "expanded": False,
                          "children": p["items"]} for p in sections]
        if include_technical:
            more_row = {"id": "more", "text": "More", "expanded": False, "children": technical}
        else:
            headers = []
            for section in technical:
                sid = section["id"].split("/", 1)[1]
                opened = (backing, sid) in OPEN_SECTIONS
                headers.append({"id": section["id"], "text": section["text"], "has_children": True,
                    "expanded": opened, "requires": ["lazy_children"],
                    "on_toggle": {"command": "settings.more", "args": {"name": name, "section": sid}},
                    "children": section["children"] if opened else [],
                    "fallback": {"text": section["text"], "command": "settings.more", "args": {"name": name, "popup": True}}})
            more_row = {"id": "more", "text": "More", "has_children": True, "requires": ["lazy_children"],
                "expanded": (backing, "more") in OPEN_SECTIONS,
                "on_toggle": {"command": "settings.more", "args": {"name": name, "section": "more"}},
                "children": headers,
                "menu": [{"label": "Open complete details", "command": "settings.more", "args": {"name": name, "popup": True}}],
                "fallback": {"text": "More", "command": "settings.more", "args": {"name": name, "popup": True}}}
        warnings = []
        if status == "failed":
            reason = (state.get("failure") or {}).get("reason") or state.get("last_exit") or "unknown reason"
            warnings.append(info_row("Failed: " + reason + " (More → Runtime has the exit history)", "error"))
        if safe:
            warnings.append(info_row("Safe-mode session choice only; the normal enabled declaration is unchanged.", "warn"))
        warnings += [info_row("Needs " + need_who(states, n) + ": " + NEED_TEXT.get(n.get("status"), "unavailable"), "warn") for n in unmet(deps)]
        if backing == "tasking":
            warnings.append(info_row("Experimental · off by default; native Windows/max-load safety not qualified", "warn"))
        if backing == "tmux-server":
            warnings.append(info_row("Stopping the owned server ends all its terminals and programs; explicit confirmation is required.", "warn"))
        if backing == "retention":
            warnings.append(info_row("Forgetting finished terminals is irreversible; live programs are not touched.", "warn"))
        if backing == "tmux" and sys.platform == "win32":
            warnings.append(info_row("Not supported on native Windows; run vqro inside WSL to use tmux.", "warn"))
        shown = name
        show = ["On" if on else "Off"]
        if status in ("failed", "provider-not-connected") or unmet(deps):
            show.append("Problems")
        sort = {"name": name, "kind": f"{kind}/{name}", "category": f"{category}/{name}", "status": STATUS_ORDER.get(status, 9)}
        sort.update({key + "-desc": val for key, val in list(sort.items())})
        # One dense row: no description line (the summary stays searchable through `summary`/`tags`).
        rows.append({"id": "extension/"+name, "type": "toggle", "text": shown,
            "columns": [name],
            "checked": on, "summary": summary, "tags": [name, kind, summary, status, purpose, *state.get("aliases", [])],
            "facets": {"show": show, "kind": kind if kind in ("provider", "runtime", "interface", "management") else "Other", "category": category},
            "sort": sort,
            "badges": [{"text": f"needs {need_who(states, n)} ({NEED_TEXT.get(n.get('status'), 'unavailable')})", "style": "warn"}
                       for n in unmet(deps)[:1]] + [{"text": status, "style": STATUS_STYLE.get(status, "dim")}],
            **switch_row,
            "menu": [{"label": a["text"], "command": a["command"], "args": a.get("args", {})} for a in actions
                     if not a.get("disabled") and not a.get("options")],
            "detail_panel": {"title": shown, "title_right": status, "title_right_style": STATUS_STYLE.get(status, "dim"),
                             "requires": ["items", "chips", "wrap", "tree"], "list_footer": False,
                             "items": [info_row(purpose), info_row("When off: " + when_off, "dim"), *warnings,
                                       {"type": "chips", "chips": actions},
                                       more_row]}})
        row = rows[-1]
        fallback = {key: value for key, value in row.items() if key != "detail_panel"}
        fallback["expanded"] = True
        fallback["children"] = ordinary_detail(row["detail_panel"]["items"], row["id"] + "/fallback", row["facets"], [name, *state.get("aliases", [])])
        # Important warnings also remain on the row while a text/facet filter narrows its children.
        fallback["description"] = " · ".join([r["text"] for r in warnings] + [purpose, "When off: " + when_off])
        row["requires"] = ["list_detail"]
        row["fallback"] = fallback
    return rows


def migration_notice():
    """Upgrade guidance only. No automatic rename, artifact install or transaction from Settings."""
    root = os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(root, "defaults.json"), encoding="utf-8") as stream:
            policy = json.load(stream).get("extension_names", {}).get("entries", [])
    except (OSError, ValueError, AttributeError):
        return []
    pending = [r for r in policy if "extension/" + r["backing"] in ext.entries and r["id"] != r["backing"]]
    if not pending:
        return []
    socket = ext.info.get("socket")
    if not socket:
        return [info_row(f"{len(pending)} extensions have new names; preview and apply the naming migration. Old names keep working.", "warn")]
    command = "python3 scripts/migrate-extension-names.py --socket " + shlex.quote(str(socket)) + " --bundled " + shlex.quote(root)
    return [info_row(f"{len(pending)} extensions have new names. Run {command} from the source checkout to preview; add --apply --expect-preview DIGEST --backup NEW_FILE to apply the reviewed preview. Old names keep working.", "warn")]


def extensions_page(states, commands):
    """One core-projected name per row; optional compact chrome, ordinary list/tree fallback."""
    return {"title": "Extensions", "compact_header": {"title": "Extensions"}, "compact_facets": True, "list_footer": False,
            "list_detail": {"requires": ["list_detail"]}, "items": ext_rows(states, commands),
            "facets": [{"key": "show", "label": "Show", "values": [{"value": s} for s in ("On", "Off", "Problems")]},
                       {"key": "kind", "label": "Kind", "values": [{"value": k} for k in ("provider", "runtime", "interface", "management", "Other")]},
                       {"key": "category", "label": "Category", "values": [{"value": c} for c in [*CATEGORIES, "Other"]]}],
            "sorts": [{"key": key + ("-desc" if desc else ""), "label": title + (" ↓" if desc else " ↑"), "desc": desc, "default": key == "name" and not desc}
                      for key, title in (("name", "Name"), ("status", "Status"), ("kind", "Kind"), ("category", "Category"))
                      for desc in (False, True)],
            "columns": [{"width": "fill"}]}


def backend_entries():
    """One coherent snapshot of provider declarations and the versions a pick must compare-and-set."""
    with ext.cache_lock:
        return [(key, entry.get("version", 0), dict(entry["value"]))
                for key, entry in sorted(ext.entries.items()) if key.startswith("extension/")
                and isinstance(entry.get("value"), dict) and entry["value"].get("kind") == "provider"]


def backends_page(states):
    providers = backend_entries()
    current = next((key.split("/", 1)[1] for key, _, value in providers if value.get("default") is True), "")
    options = [{"label": "None (normal fallback)", "value": ""}]
    for key, _, value in providers:
        name = key.split("/", 1)[1]
        title = ext_title(states, name)
        shown = title if title == name else f"{title} ({label(name)})"
        if name == current:
            shown += " · default"
        if value.get("enabled") is False:
            shown += " · disabled"
        options.append({"label": shown, "value": name})
    return {"title": "Backends", "items": [
        {"type": "select", "text": "Default backend", "value": current, "options": options,
         "command": "settings.default_backend",
         "description": "Changing declarations restarts enabled providers; disabled providers stay disabled. "
                        "None clears the explicit preference; the core's normal fallback still applies."}]}


# Keys page. Mirrors the client's key rules (src/tui/keys.rs, src/tui/mod.rs `rank`) to show
# which binding wins each key; the client stays the authority.
PREFIXES = ["C-g", "C-a", "C-b", "C-Space"]
NAMED = {n.lower(): n for n in ("Up", "Down", "Left", "Right", "Home", "End", "PageUp", "PageDown", "Insert",
                                "Delete", "Tab", "BackTab", "Enter", "Esc", "Backspace", "Space")}
NAMED.update({f"f{n}": f"F{n}" for n in range(1, 13)})
# The client's default keys (recovery ones stay reachable from the vqro badge whatever wins).
BUILTIN = [(":", "all commands"), ("o", "next pane"), ("O", "previous pane"), ("u", "undo last change"),
           ("R", "reset layout"), ("!", "safe mode"), ("q", "quit")] + [(str(n), f"tab {n}") for n in range(1, 10)]


def norm_key(s):
    """Canonical key name (`C-space` -> `C-Space`), or None if it isn't one."""
    # Full modifier labels are already accepted by the native key parser; keep stored ids canonical.
    mods, rest = set(), key_labels(s, "short")
    while len(rest) > 2 and rest[1] == "-" and rest[0].upper() in "CMS":
        mods.add(rest[0].upper())
        rest = rest[2:]
    if rest == " ":
        rest = "Space"
    elif len(rest) == 1:
        if "S" in mods:
            return None
        rest = rest.lower() if "C" in mods else rest
    elif rest.lower() in NAMED:
        rest = NAMED[rest.lower()]
    else:
        return None
    return "".join(m + "-" for m in "CMS" if m in mods) + rest


def prefix_key():
    k = norm_key(str(tui().get("prefix") or ""))
    return k if k and (k[:2] in ("C-", "M-") or (k[0] == "F" and len(k) > 1)) else "C-g"


def binding_on(b, titles):
    """Whether a client would use this binding: its owner is on and its command available.
    (No need to check safe mode: this extension isn't running then.)"""
    owner = b.get("owner")
    if owner and not (ext.value(f"extension/{owner}") or {"enabled": False}).get("enabled", True):
        return False
    cmd = b.get("command", "")
    return cmd.startswith("client.") or cmd in titles


def key_rows():
    """Profile and prefix, then every binding grouped by key, the winner first."""
    titles = {}
    try:
        titles = {c["name"]: c["title"] for c in ext.vqro.call("command.list")["commands"] if c.get("available")}
    except Exception:
        pass
    mode = tui().get("key_labels")
    prefix = key_labels(prefix_key(), mode)
    rows = []
    live = ext.live.get("keys") or {}
    if live.get("profiles"):
        rows.append({"type": "select", "text": "Profile", "value": live.get("profile"), "options": live["profiles"],
                     "command": "keys.profile", "description": "a keymap; its keys override extensions' own"})
    current = tui().get("prefix") or "C-g"
    options = [{"label": key_labels(p, mode), "value": p} for p in PREFIXES]
    if current not in PREFIXES:
        options.append({"label": key_labels(current, mode), "value": current})
    options.append({"label": "custom…", "input": f"Prefix key (e.g. {key_labels('C-a', mode)}, {key_labels('M-Space', mode)}, F12)", "prefill": current})
    rows.append({"type": "select", "text": "Prefix", "value": current, "options": options, "command": "settings.prefix",
                 "description": f"falls back to {key_labels('C-g', mode)} if unusable; press it twice to send it to the program"})
    rows += [{"type": "separator"}, {"type": "header", "text": f"Keys after {prefix} (first wins)"}]

    groups = {}
    for k, d in BUILTIN:
        groups.setdefault(k, []).append(((0, 0, ""), {"key": k, "label": d, "owner": "client"}, True))
    for k in sorted(k for k in ext.entries if k.startswith("binding/")):
        bv = ext.value(k)
        raw = bv.get("key", "?")
        scope = bv.get("scope") if bv.get("scope") in ("pane", "composer") else None
        group = f"{raw} on {bv.get('where', 'pane')}" if raw.startswith("mouse.") else (f"{scope}:" if scope else "") + (norm_key(raw) or raw)
        on = binding_on(bv, titles)
        groups.setdefault(group, []).append(((-int(bv.get("priority") or 0), 1, k), bv, on))
    for group in sorted(groups, key=lambda g: (g.startswith("mouse."), g)):
        cands = sorted(groups[group], key=lambda c: (not c[2], c[0]))
        for n, (_, bv, on) in enumerate(cands):
            cmd = bv.get("command")
            what = bv.get("label") or titles.get(cmd, cmd)
            if cmd == "client.none":
                what = "unbound"
            if isinstance(bv.get("when"), dict) and bv["when"]:
                # Conditional keys apply only on matching panes; elsewhere the key falls through.
                what += " (only where " + ", ".join(f"{k.replace('_', ' ')} is {v}" for k, v in bv["when"].items()) + ")"
            if group.startswith("mouse."):
                shown = group.replace("mouse.", "").replace(" on ", "-click on ")
            elif group.startswith(("pane:", "composer:")):  # keys without the prefix (D29)
                where, name = group.split(":", 1)
                shown = f"{key_labels(name, mode)} ({'in the pane' if where == 'pane' else 'while typing'})"
            else:
                shown = f"{prefix} {key_labels(group, mode)}"
            row = {"text": shown if n == 0 else "  ↳ " + shown, "detail": bv.get("owner") or "workspace", "description": what}
            if not on:
                row.update(style="dim", detail=f"{row['detail']} · off")
            elif n > 0:
                row.update(style="dim", detail=f"{row['detail']} · overridden")
            elif len(cands) > 1:
                row["badges"] = [{"text": "wins", "style": "ok"}]
            rows.append(row)
    return rows


def refresh(*_):
    with MORE_LOCK:
        return refresh_content()


def refresh_content(*, preview=False):
    states = ext.vqro.call("extension.list")["extensions"]
    installed = {state.get("backing") or name for name, state in states.items()}
    OPEN_SECTIONS.intersection_update(key for key in list(OPEN_SECTIONS) if key[0] in installed)
    commands = {c["name"] for c in ext.vqro.call("command.list")["commands"] if c.get("available")}
    t = tui()
    interface = [{"type": "toggle", "text": label, "description": desc, "checked": bool(t[k]),
                  "command": "settings.toggle", "args": {"tui": k}} for k, label, desc, _ in OPTIONS]
    interface.append({"type":"select", "text":"Key labels", "value":"short" if t.get("key_labels")=="short" else "full",
                      "options":[{"label":"Full (Ctrl-g, Alt-x)","value":"full"},{"label":"Short (C-g, M-x)","value":"short"}],
                      "command":"settings.set", "args":{"tui":"key_labels"},
                      "description":"Display names only; configured key syntax stays unchanged."})
    interface.append({"type": "select", "text": "Terminal engine", "value": t.get("terminal_engine", "libghostty"),
                      "options": [{"label": "libghostty (Ghostty's emulator)", "value": "libghostty"},
                                  {"label": "vt100 (built-in fallback)", "value": "vt100"}],
                      "command": "settings.set", "args": {"tui": "terminal_engine"},
                      "description": "what draws terminal panes; open panes switch and repaint from the backend's history. If the "
                                     "chosen engine can't start, panes use vt100 and the status line says why"})
    interface.append({"type": "select", "text": "Scrollback lines", "value": t.get("scrollback_lines", 2000),
                      "options": [{"label": f"{n:,}", "value": n} for n in SCROLLBACK],
                      "command": "settings.set", "args": {"tui": "scrollback_lines"},
                      "description": "per terminal pane; up to about 6 MB per 1,000 lines at 200 columns; panes opened or reattached after a change use it"})
    info = ext.info
    about = [
        {"text": "vqro", "detail": f"{info.get('server')} {info.get('version')} · protocol {info.get('protocol')}", "disabled": True, "style": "plain"},
        {"text": "socket", "detail": str(info.get("socket")), "disabled": True, "style": "plain"},
        {"text": "state", "detail": str(info.get("state_dir")), "disabled": True, "style": "plain"},
        {"type": "separator"},
        {"type": "text", "text": "Everything here is an extension; see docs/decisions.md D17."},
    ]
    extra = [{"title": label(str(page.get("title") or name[len(PAGE_PREFIX):]), 40), "items": page.get("items") or []}
             for name, page in sorted(ext.live.items()) if name.startswith(PAGE_PREFIX) and isinstance(page, dict)
             and isinstance(page.get("items"), list)]
    content = {"title": "Settings", "toolbar": migration_notice(), "requires": ["pages", "menu", "input", "tree"], "pages": [
        extensions_page(states, commands),
        {"title": "Interface", "items": interface}, *extra,
        {"title": "Theme", "items": theme_rows()},
        {"title": "Icons", "items": icon_rows()},
        {"title": "Keys", "items": key_rows()},
        {"title": "About", "items": about},
        backends_page(states),
    ]}
    if preview:
        return content
    if OPEN_SECTIONS and encoded_bytes(content) > CATALOGUE_BYTES:
        OPEN_SECTIONS.clear()
        content = refresh_content(preview=True)
        ext.vqro.call("ui.notify", {"text": "Advanced sections closed to keep Settings within its view budget. Open complete details from More's menu.", "style": "warn"})
    ext.publish("settings", content)
    for backing in list(DETAILS):
        name = next((n for n, state in states.items() if (state.get("backing") or n) == backing), None)
        if name is None:
            ext.publish("settings.details." + backing, None)
            DETAILS.discard(backing)
        else:
            publish_detail(name, states, commands)
    return content


@ext.on_event
def on_event(t, d):
    if t in ("extension", "provider", "missed", "safe_mode", "command") or (t == "view.content" and (d.get("view") in ("themes", "icons", "keys")
                                                                                                or str(d.get("view", "")).startswith(PAGE_PREFIX))) \
            or (t == "entries" and any(c["key"].startswith(("extension/", TUI, THEME, ICONS, "binding/")) for c in d["changes"])):
        refresh()


@ext.command("settings.open", "Open settings")
def open_settings(args):
    refresh()
    return {"client": {"popup": {"view": "settings", "width": 140}}}


@ext.command("settings.default_backend", "Choose the default backend (args: value = provider extension id, or empty for none)")
def set_default_backend(args):
    chosen = args.get("value")
    if not isinstance(chosen, str):
        raise VqroError("choose a provider extension or None", "invalid")

    def attempt():
        ext.fresh()
        providers = backend_entries()
        if chosen and not any(key == f"extension/{chosen}" for key, _, _ in providers):
            raise VqroError("that provider extension is no longer declared", "invalid")
        ops, changed = [], False
        for key, version, old in providers:
            value = dict(old)
            if key == f"extension/{chosen}":
                value["default"] = True
            else:
                value.pop("default", None)
            changed = changed or value != old
            ops.append({"op": "set", "key": key, "value": value, "expect": version})
        if not changed:
            return {"unchanged": True}
        # Fence all known provider flags in one undoable transaction, including unchanged peers.
        return ext.apply(ops, "settings: default backend")
    return ext.retrying(attempt, attempts=8)


@ext.command("settings.set", "Set a client option (args: tui, value)")
def set_option(args):
    key, value = args.get("tui"), args.get("value")
    if not key:
        raise VqroError("needs `tui`", "invalid")
    t = dict(ext.value(TUI) or {}, **{key: value})
    ext.apply([{"op": "set", "key": TUI, "value": t, "expect": ext.version(TUI)}], f"settings: {key}")


def canonical_name(states, name):
    if not isinstance(name, str) or not name:
        raise VqroError("needs an extension name", "invalid")
    requested = name
    with ext.cache_lock:
        name = projected_extension_key("extension/" + name, {"entries": ext.entries}, canonical=True).split("/", 1)[1]
    if name not in states:
        name = next((public for public, state in states.items()
                     if requested in (public, state.get("backing"), *(state.get("aliases") or []))), None)
    if name not in states:
        raise VqroError("that extension is no longer declared", "not_found")
    return name


def encoded_bytes(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def publish_detail(name, states, commands):
    row = ext_rows(states, commands, only=name, include_technical=True)[0]
    detail = row["detail_panel"]
    backing = states[name].get("backing") or name
    view = "settings.details." + backing
    technical = detail["items"][-1]["children"]
    key = "view/" + view
    existing = ext.value(key)
    if existing and existing.get("owner") != ext.name:
        raise VqroError("that detail view belongs to another contributor", "conflict")
    ext.contribute({key: {"kind": "panel", "title": "Extension details", "items": [info_row("Details unavailable: Settings is stopped.")]}}, exclusive=False)
    content = {key: value for key, value in detail.items() if key != "items"}
    content["items"] = ordinary_detail(detail["items"][:-1] + technical, view, {}, [name])
    ext.publish(view, content)
    DETAILS.add(backing)
    return view


@ext.command("settings.more", "Read an extension's advanced details (args: name)")
def more(args):
    with MORE_LOCK:
        ext.fresh()
        states = ext.vqro.call("extension.list")["extensions"]
        name = canonical_name(states, args.get("name"))
        if args.get("popup"):
            commands = {c["name"] for c in ext.vqro.call("command.list")["commands"] if c.get("available")}
            view = publish_detail(name, states, commands)
            return {"client": {"popup": {"view": view, "width": 120}}}
        section = args.get("section", "more")
        if section not in ("more", "needs", "used", "provides", "runtime", "compatibility"):
            raise VqroError("unknown technical section", "invalid")
        backing = states[name].get("backing") or name
        before = set(OPEN_SECTIONS)
        if args.get("open"):
            OPEN_SECTIONS.update(((backing, "more"), (backing, section)))
        elif section == "more":
            OPEN_SECTIONS.difference_update(key for key in list(OPEN_SECTIONS) if key[0] == backing)
        else:
            OPEN_SECTIONS.discard((backing, section))
        refused = len(OPEN_SECTIONS) > MAX_OPEN_SECTIONS
        content = None if refused else refresh_content(preview=True)
        refused = refused or encoded_bytes(content) > CATALOGUE_BYTES
        if refused:
            OPEN_SECTIONS.clear()
            OPEN_SECTIONS.update(before)
            content = refresh_content(preview=True)
            ext.vqro.call("ui.notify", {"text": "Close another advanced section, or use More's menu to open complete details.", "style": "warn"})
        ext.publish("settings", content)
        return {"open": bool(args.get("open")) and not refused, "section": section, "refused": refused}


@ext.command("settings.switch", "Turn an extension on or off after its dependency confirmation (args: name, on, value)")
def switch(args):
    """`value` is the confirmed choice: `with` also turns on needed providers, `only`/`off` switches just this one,
    `cancel` does nothing. Each extension is switched by the core's own command (or the safe-mode allowance)."""
    name, on, choice = args.get("name"), bool(args.get("on")), args.get("value")
    if not name or choice not in ("with", "only", "off", "cancel"):
        raise VqroError("needs `name` and a confirmed `value`", "invalid")
    if choice == "cancel":
        return {"cancelled": True}
    states = ext.vqro.call("extension.list")["extensions"]
    name = canonical_name(states, name)
    safe = bool(states[name].get("safe_mode"))
    names = (to_enable(states, (states.get(name) or {}).get("dependencies")) if on and choice == "with" else []) + [name]
    done = []
    for n in names:
        if safe:
            ext.invoke("vqro.safe_mode.allow", {"name": n, "on": on})
        else:
            ext.invoke("vqro.extension.enable" if on else "vqro.extension.disable", {"name": n})
        done.append(n)
    return {"switched": done, "on": on}


@ext.command('settings.inspect', 'Inspect an entry and its recent writers from bounded history (args: key or text; limit 1–100). Example: {"key":"workspace/active"}',
             input='Entry key (e.g. workspace/active)')
def inspect_command(args):
    from entry_inspector import open_inspector
    return open_inspector(ext, args)


@ext.command("settings.toggle", "Toggle an extension (args: extension) or a client option (args: tui)")
def toggle(args):
    if "extension" in args:
        name = args["extension"]
        on = (ext.value(f"extension/{name}") or {}).get("enabled", True)
        return ext.invoke("vqro.extension.disable" if on else "vqro.extension.enable", {"name": name})
    if "tui" in args:
        t = tui()
        name = args["tui"]
        if not isinstance(name, str) or name not in t or type(t[name]) is not bool:
            raise VqroError("invalid tui: choose a declared boolean client option", "invalid")
        t[name] = not t[name]
        return ext.apply([{"op": "set", "key": TUI, "value": t, "expect": ext.version(TUI)}], "settings: interface")
    raise VqroError("missing extension or tui", "invalid")


@ext.command("settings.prefix", "Set the client prefix key (args: value or text)", input="Prefix key (e.g. C-g)")
def set_prefix(args):
    want = (args.get("value") or args.get("text") or "").strip()
    key = norm_key(want)
    if not key or not (key[:2] in ("C-", "M-") or (key[0] == "F" and len(key) > 1)):
        raise VqroError(f"{want!r} can't be a prefix: use {key_labels('C-a or M-Space', tui().get('key_labels'))} or F1-F12", "invalid")
    t = dict(ext.value(TUI) or {}, prefix=key)
    ext.apply([{"op": "set", "key": TUI, "value": t, "expect": ext.version(TUI)}], "settings: prefix")


ext.contribute({
    "view/settings": {"kind": "panel", "title": "Settings", "items": [{"type": "text", "text": "no content: the settings extension is starting or stopped"}]},
    "menu/settings.open": {"where": "status", "label": "settings", "icon": {"name": "settings", "text": "⚙"},
                           "command": "settings.open", "order": 90},
    "binding/settings.open": {"key": ",", "command": "settings.open", "label": "settings"},
})
refresh()
# Default-on workflow policy belongs to management, never core. Safe mode skips it.
def migrate_notices_default():
    from agent_notices_setup import migrate_default
    return migrate_default(ext)

ext.run(on_ready=migrate_notices_default)
