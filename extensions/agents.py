#!/usr/bin/env python3
"""Runtime-neutral agent panels and native capability-driven controls. No launcher."""
import base64
import binascii
import collections
import copy
import hashlib
import heapq
import json
import shlex
from pathlib import Path
import sys
import threading
import time
import uuid
import weakref

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vqro_command_args import context_fields, required
from vqro_ext import Extension, VqroError, node_at, views_in
from vqro_display import label, plain
from vqro_views import ended, resource_identity, unknown_since, redeclare_view
from vqro_items import ItemView, encoded_size
from agent_request_routes import REQUEST_ROUTES, request_key
import agent_transcript
from agent_wording import COMMAND_HELP, auto_words, delivery_label, delivery_option, delivery_words, send_words, status_icon
from agent_view_settings import PROFILE_AXES, PROFILE_DEFAULTS, placed_settings, presentation_rows, profile_keys, shadow_axes, proven_shadow
import agent_display
import agent_work
import agent_context
from agent_restart_caller import requester as _stop_requester
from coordination_launch_notices import binding as _stop_binding, pin as _stop_pin, native as _stop_native
from coordination_policy import OWNER as _STOP_OWNER, Policy as _StopPolicy, PolicyError as _StopPolicyError
import agent_model_settings
import agent_session
import agent_saved_session
from agent_send_queue import SendQueue, RETENTION_NOTE, CAPTIONS, DISMISS_STATES, DISMISS_DEFAULT_STATES, MAX_ENTRIES, CONCISE_COLUMNS, queue_columns
import agent_native_queue
from coordination_store import OperationalStore
import vqro_send_timing

EFFECTS = {"prompt": "Prompt (start)", "steer": "Steer (boundary)", "follow_up": "Queue (settle)", "abort": "Abort",
           "clear_queue": "Clear queue", "answer": "Answer pending request"}

# Agent standard v0 (docs/spec/agent-v0.md): legacy pane actions map onto declared delivery modes and ops.
# A provider that declares the v0 op is driven with it; otherwise the legacy op (provider-v0 section 6) is used.
V0_MODE = {"prompt": "start", "steer": "boundary", "follow_up": "settle"}
V0_OP = {"prompt": "send", "steer": "send", "follow_up": "send", "abort": "interrupt", "clear_queue": "queue",
         "answer": "respond"}
# Tier-1 status (agents.status): a plugin without a tty (Claude Code hooks) reports its own terminal's state.
# Lossy like OSC 7501: kept in memory, last writer by seq, gone with the terminal or an extension restart.
TIER1_STATES = {"idle": "idle", "running": "working", "requires_action": "blocked", "unknown": "unknown"}
# Bounds keep the whole published table under the core's 1 MiB live-value cap (src/limits.rs): a worst-case entry
# without facts (64-char id, 64 printable 4-byte characters of app twice, maximum seq) encodes to 700 B, and 1024 of
# them fit TIER1_BYTES with room to spare. With up to TIER1_FACTS_BYTES of facts an entry is about 1.8 KB, so about
# 520 such entries fit; the byte check at admission refuses the rest (`overloaded`).
TIER1_MAX = 1024
TIER1_BYTES = 1024 * 1024 - 64 * 1024
TIER1_SEQ_MAX = 2 ** 53 - 1  # exact in every JSON reader
# Optional view facts a tier-1 plugin reads from its runtime (agent-v0 section 2.3 shapes): at most this many encoded
# bytes per terminal, counted in TIER1_BYTES; with facts, fewer terminals fit the table before `overloaded`.
TIER1_FACTS_BYTES = 1024


def tier1_facts(value):
    """Validate agents.status `facts` {session?: {cwd?, model?}, usage?}: the agent-v0 view-fact shapes. Unknown keys
    are dropped (forward compatible); a known key with the wrong shape is refused, never coerced."""
    def text(v, most, name):
        if not isinstance(v, str) or not v or len(v) > most or not v.isprintable():
            raise VqroError(f"{name} must be 1 to {most} printable characters", "invalid")
        return v

    def count(v, name):
        if type(v) is not int or not 0 <= v <= TIER1_SEQ_MAX:
            raise VqroError(f"{name} must be a non-negative integer", "invalid")
        return v

    def section(v, name, fields, required=()):
        if not isinstance(v, dict):
            raise VqroError(f"{name} must be an object", "invalid")
        out = {key: check(v[key], f"{name}.{key}") for key, check in fields.items() if key in v}
        missing = [key for key in required if key not in out]
        if missing:
            raise VqroError(f"{name} needs {', '.join(missing)}", "invalid")
        return out

    def amount(v, name):
        if type(v) not in (int, float) or v != v or not 0 <= v < 1e15:
            raise VqroError(f"{name} must be a non-negative number", "invalid")
        return v

    def basis(v, name):
        if v not in ("reported", "estimated"):
            raise VqroError(f"{name} must be reported or estimated", "invalid")
        return v
    model = lambda v, name: section(v, name, {"id": lambda x, n: text(x, 256, n), "label": lambda x, n: text(x, 256, n),
                                               "effort": lambda x, n: text(x, 64, n)}, ("id",))
    session = lambda v, name: section(v, name, {"cwd": lambda x, n: text(x, 512, n), "model": model})
    usage = lambda v, name: section(v, name, {
        "context": lambda x, n: section(x, n, {"used": count, "window": count, "limit": count}, ("window",)),
        "tokens": lambda x, n: section(x, n, {"input": count, "output": count, "cache_read": count, "cache_write": count},
                                       ("input", "output")),
        "cost": lambda x, n: section(x, n, {"amount": amount, "currency": lambda y, m: text(y, 16, m), "basis": basis,
                                            "plan": lambda y, m: text(y, 64, m)}, ("amount", "currency", "basis")),
        "at_ms": count, "source": lambda x, n: text(x, 256, n)})
    facts = section(value, "facts", {"session": session, "usage": usage})
    if len(json.dumps(facts, ensure_ascii=False, separators=(",", ":")).encode()) > TIER1_FACTS_BYTES:
        raise VqroError(f"facts exceed {TIER1_FACTS_BYTES} encoded bytes; nothing recorded", "invalid")
    return facts
MODE_ORDER = ("start", "boundary", "settle", "admit", "preempt")
MODE_SHORT = {"start": "Prompt", "boundary": "Steer", "settle": "Queue", "admit": "Admit", "preempt": "Interrupt and send"}


def data(resource):
    value = resource.get("data")
    return value if isinstance(value, dict) else {}


def status(resource):
    lifecycle = agent_facts(resource).get("lifecycle")
    if isinstance(lifecycle, str) and lifecycle != "live":
        return label(lifecycle)  # agent v0 section 7: stopping, disconnected, unknown, ended
    state = agent_facts(resource).get("state")
    completion = agent_facts(resource).get('completion')
    # A failed last turn is distinct presentation, not a new activity/admission state.
    # No rate-limit/HTTP class is inferred from error prose (including text containing 429).
    if state == 'idle' and isinstance(completion, dict) and completion.get('reason') == 'error':
        return 'turn failed'
    if isinstance(state, str):
        return label(state.replace("_", " "))
    value = resource.get("status")
    return label(value.get("state", "unknown")) if isinstance(value, dict) else "unknown"


def availability_label(resource):
    """Only a declared block changes the frame. Retry delay is a reported snapshot, not a ticking clock or clear."""
    availability = agent_facts(resource).get("availability")
    if not isinstance(availability, dict) or availability.get("state") != "blocked":
        return None
    reason = availability.get("reason")
    labels = {"rate_limited": "rate limited", "quota": "quota", "auth": "login", "_retrying": "retrying"}
    reason = labels.get(reason) if isinstance(reason, str) else None
    text = "blocked" + (" · " + reason if reason else "")
    delay = availability.get("retry_after_ms")
    if type(delay) is int and delay >= 0:
        text += f" · retry in {(delay + 999) // 1000}s"
    return text


def view(rid):
    return "agents-"+rid


def agent_facts(resource):
    """The resource's `data.agent` object (agent v0 section 2.3), or {}."""
    value = data(resource).get("agent")
    return value if isinstance(value, dict) else {}


def caps(resource):
    """This resource's own capabilities (`data.agent.caps`, agent v0 section 2.4), or {}."""
    value = agent_facts(resource).get("caps")
    return value if isinstance(value, dict) else {}


def mode_evidence(mode, descriptor, stage=None):
    """Presentation evidence, never an ETA or an inferred receipt. Missing declaration fields stay unknown."""
    return {"mode": mode, "label": MODE_SHORT.get(mode, mode), "trigger": descriptor.get("point"),
            "idle": descriptor.get("idle"), "busy": descriptor.get("busy"), "receipt_stage": stage}


def mode_label(mode, descriptor):
    """Shared short UI label; delivery_words retains exact policy in Technical details."""
    return delivery_option(mode, descriptor)['label']


def busy(resource):
    """Only explicit, current idle evidence is idle (agent v0 sections 2.3, 7). A missing, cut or unknown state, or
    a missing, cut or non-live lifecycle, counts as busy; the coarse OSC-compatible status is never used for a v0
    agent."""
    facts = agent_facts(resource)
    incomplete = facts.get("incomplete")
    if isinstance(incomplete, list) and ("state" in incomplete or "lifecycle" in incomplete):
        return True
    return facts.get("lifecycle") != "live" or facts.get("state") != "idle"


DISCLOSURE_BYTES = 16 * 1024  # a whole request as shown; legal summaries (<= 2 KiB, escaped <= 4x) always fit
DISCLOSURE_ROW_BYTES = 512


def head(text, size=200):
    """At most `size` bytes of `text` from its start, marked with … when cut (short labels only, never the question)."""
    wire = text.encode()
    return text if len(wire) <= size else wire[:size - 3].decode("utf-8", errors="ignore") + "…"


def disclosure(parts):
    """A request's question shown whole: `parts` are (prefix, value) pairs, rendered control-safe (plain) and split
    across rows at line breaks and every DISCLOSURE_ROW_BYTES, never clipped. Returns (rows, complete); when the
    whole presentation would exceed DISCLOSURE_BYTES, complete is False and the request must not be approvable."""
    rows, total = [], 0
    for prefix, value in parts:  # an explicit null is shown ("null"); absent fields are simply not in `parts`
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        for line in (prefix + text).split("\n"):
            line = plain(line)
            total += len(line.encode()) + 1
            if total > DISCLOSURE_BYTES:
                return rows, False
            wire = line.encode()
            while True:
                cut = len(wire) if len(wire) <= DISCLOSURE_ROW_BYTES else DISCLOSURE_ROW_BYTES
                while cut < len(wire) and (wire[cut] & 0xC0) == 0x80:  # never split a character
                    cut -= 1
                rows.append({"type": "text", "wrap": True, "style": "muted", "text": wire[:cut].decode()})
                wire = wire[cut:]
                if not wire:
                    break
    return rows, True


def effect_words(choice):
    effect = choice.get("effect")
    return str(effect).replace("_", " ") if isinstance(effect, str) else None


def choice_label(n, choice):
    """A menu label that keeps what tells choices apart: its number and effect first, then the label (head-cut)."""
    effect = effect_words(choice)
    return head(f"{n}. " + (effect.capitalize() + ": " if effect else "") + plain(str(choice.get("label") or choice.get("id"))))


def choices_of(q):
    choices = q.get("choices")
    return [c for c in choices if isinstance(c, dict) and isinstance(c.get("id"), str)] if isinstance(choices, list) else []


def request_parts(q):
    """What a v0 request asks (agent v0 section 5): its title, every native param except presentation hints (an
    explicit null included), and every choice whole with its id and effect; all in one completeness budget."""
    params = q.get("params") if isinstance(q.get("params"), dict) else {}
    return [("", q.get("title") or q["request"])] + [
        (f"Choice {n} ({', '.join(x for x in (effect_words(c), 'id ' + c['id']) if x)}): ", c.get("label") or c["id"])
        for n, c in enumerate(choices_of(q), 1)] + [
        ("" if key == "message" else key.replace("_", " ")+": ", value)
        for key, value in params.items() if key != "multiline"]


def legacy_parts(request):
    """What a provider-v0 request asks: its prompt, message, prefill and options (shown whole)."""
    detail = request.get("data") if isinstance(request.get("data"), dict) else {}
    return [("", request.get("prompt") or request["id"])] + [
        (prefix, detail[key]) for key, prefix in (("message", ""), ("prefill", "Prefilled: "), ("options", "Options: "))
        if key in detail]  # absent optional fields are skipped; an explicit null is shown


REQUESTS_BYTES = 256 * 1024  # one requests popup, well under the core's 1 MiB live-value cap
REQUESTS_CANCEL_MAX = 256


def bounded_requests(rid, prefix, groups):
    """The requests popup, bounded for every runtime (v0 and provider-v0): requests are shown whole, in order, while
    they fit REQUESTS_BYTES; the rest are listed by Cancel only (bounded), never dropped silently. `groups` are
    (rows, cancel_row) per request."""
    items, size, rest = list(prefix), len(json.dumps(prefix).encode()), []
    for rows, cancel in groups:
        cost = len(json.dumps(rows + [cancel]).encode())  # ASCII-escaped: an over-count, never an under-count
        if not rest and size + cost <= REQUESTS_BYTES:
            items += rows + [cancel]
            size += cost
        else:
            rest.append(cancel)
    if rest:
        items.append({"type": "text", "style": "warn", "text": f"{len(rest)} more requests don't fit here. Answer the ones "
                      "above first (they then make room), or cancel these; nothing is answered for you:"})
        items += rest[:REQUESTS_CANCEL_MAX]
        if len(rest) > REQUESTS_CANCEL_MAX:
            items.append({"type": "text", "style": "warn", "text": f"… and {len(rest) - REQUESTS_CANCEL_MAX} more."})
    if not items:
        items = [{"type": "text", "text": "No pending requests."}]
    # `wrap` is required: a client that can't wrap would cut the question at the pane edge.
    return {"title": "Requests: "+rid, "requires": ["menu", "input", "wrap"], "items": items}


def owns_lifecycle(resource):
    """False only when the agent's facts say its host does not own the runtime's lifecycle (agent v0 section 1)."""
    host = agent_facts(resource).get("host")
    return not (isinstance(host, dict) and host.get("owns_lifecycle") is False)


def advertised(resource, field):
    """Agent standard v0 section 6.3: the resource's `data.agent.commands` / `data.agent.config` (or [])."""
    agent = data(resource).get("agent")
    rows = agent.get(field) if isinstance(agent, dict) else None
    key = "name" if field == "commands" else "id"
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get(key), str)] if isinstance(rows, list) else []


def panel_key(key):
    return key.startswith("view/agents-r") and key[len("view/agents-r"):].isdigit()


# Owned per-agent derived views, longest prefix first ("agents-" would also match the others).
# Keys in an agent pane without the prefix (AS10b/AS10 keyboard flow; D29 pane-scoped bindings). All are ordinary
# bindings, so Settings → Keys and keymap profiles can change them; the prefix key always comes first.
AGENT_PANE = {"resource_kind": "agent"}
PANE_KEYS = {
    "binding/agents.copy": {"key": "y", "scope": "pane", "when": AGENT_PANE, "command": "client.copy",
                            "label": "copy the selected message or tool output"},
    "binding/agents.compose": {"key": "i", "scope": "pane", "when": AGENT_PANE, "command": "client.composer",
                               "args": {"action": "focus"}, "label": "write a message"},
    **{f"binding/agents.toggle.{kind}": {"key": key, "scope": "pane", "when": AGENT_PANE, "command": "agents.view",
                                         "args": {"set": kind, "value": "cycle"}, "label": f"{kind}: show / summary / hide"}
       for kind, key in (("thinking", "t"), ("tools", "T"), ("system", "s"))},
    "binding/agents.send.steer": {"key": "M-s", "scope": "composer", "when": AGENT_PANE, "command": "client.composer",
                                  "args": {"action": "send", "set": {"mode": "boundary"}}, "label": "send as steer"},
    "binding/agents.send.follow_up": {"key": "M-f", "scope": "composer", "when": AGENT_PANE, "command": "client.composer",
                                      "args": {"action": "send", "set": {"mode": "settle"}}, "label": "send as follow-up"},
}
# The message box starts at one line and grows with the draft up to this many lines (mockup: about a third of the pane),
# then scrolls; clients that can't grow draw it at this height.
COMPOSER_ROWS = 8
COMPOSER_COMMAND_HELP = COMMAND_HELP
COMPOSER_AUTO_HELP = auto_words()['summary']
# Public Pi TUI registry, inspected for these exact versions; UI guidance only.
# Source/artifact citations: docs/research/pi-terminal-commands.md.
PI_TERMINAL_COMMAND_VERSIONS = frozenset(("0.87.0", "1.5.2"))
PI_TERMINAL_COMMANDS = frozenset(("settings", "model", "tree", "thinking", "scoped-models", "export", "import",
    "share", "bug", "copy", "name", "session", "changelog", "hotkeys", "fork", "clone", "trust", "login",
    "logout", "new", "compact", "resume", "reload", "quit"))


def pi_terminal_message(name):
    prefix = f"Not sent: /{name} is a Pi terminal command — next: "
    if name == "login":
        return prefix + "use Accounts → Sign in…"
    if name in ("model", "thinking", "scoped-models", "settings"):
        return prefix + "use Agent settings or Pi's terminal."
    return prefix + "use Pi's terminal."

def parent_notice(ext, resource):
    """Shared live policy projection, never a fabricated native runtime setting."""
    content = ext.live.get('agent-notices') or {}
    projection = content.get('data') if isinstance(content, dict) else None
    if not isinstance(projection, dict) or projection.get('default') is not True:
        return None
    rows = projection.get('agents') or {}
    row = rows.get(resource['id']) if isinstance(rows, dict) else None
    row = row if isinstance(row, dict) else {}
    enabled = row.get('enabled', True) is not False
    state, reason = row.get('state', 'not set up'), row.get('reason', 'no recorded parent or notice capacity reached')
    capability = (agent_facts(resource).get('caps') or {}).get('agent.settled')
    if not enabled:
        state, reason = 'off', row.get('reason', 'off')
    elif not isinstance(capability, dict) or capability.get('v') != 0:
        state, reason = 'not set up', 'runtime settled transition not supported'
    elif resource.get('available') is not True:
        state, reason = 'not set up', 'agent unavailable'
    if state not in ('armed', 'not set up', 'off', 'skipped: gap', 'skipped: parent busy',
                      'skipped: parent state unknown', 'skipped: native refusal'):
        state, reason = 'not set up', 'unknown notice status'
    separator = ' ' if str(reason).startswith('after restore: ') else ': '
    text = state + (separator + label(str(reason), 256) if state == 'not set up' else '')
    if row.get('skipped') == 'gap' and state == 'armed':
        text += '; skipped: gap before this baseline'
    if state == 'off' and reason != 'off':
        text += '; ' + label(str(reason), 256)
    return {'enabled': enabled, 'state': state, 'text': text}


VIEW_DEFAULTS = "doc/settings/agents"  # {"view": {...}}: defaults for new agent panes (agent_transcript.view_settings)
VIEW_PANE = "doc/agents/view/"  # + rid: standalone presentation preferences (Stack bindings resolve locally)
VIEW_PROFILE = "agent-view"
VIEW_AXES = PROFILE_AXES
VIEW_AXIS_DEFAULTS = PROFILE_DEFAULTS
PROFILE_ADOPTION_PASSES = 4
PROFILE_ADOPTION_DOCS = 128
PROFILE_ADOPTION_BYTES = 128 * 1024


def view_axes(view):
    """Translate legacy standalone labels; Stack records use only the public axes."""
    return {axis: view[axis] for axis in VIEW_AXES if view.get(axis) in VIEW_AXES[axis]}


OWNED_PREFIXES = ("view/agents-requests-", "view/agents-settings-", "view/agents-session-", "view/agents-stop-", "view/agents-queue-dismiss-", "view/agents-send-edit-", "view/agents-send-", "view/agents-pane-",
                  "view/agents-tool-output-", "view/agents-tools-", "view/agents-thinking-", "view/agents-children-", "view/agents-")


def host_of(resources, r):
    """The agent's bridge terminal resource, or None when it has none vqro knows."""
    host = resources.get(r.get("host")) if r.get("host") else None
    return host if host and host.get("kind") == "terminal" else None


def unknown_badge(ext, r):
    """Badge for an unavailable agent: "unknown since HH:MM" when the core says when it lost it."""
    since = unknown_since(ext, r)
    return {"text": "unknown since "+since if since else "unknown", "style": "warn"}


# A viewer's own ceiling: provider declarations are taken only up to these (review P2-2), so one agent can't make
# this extension hold unbounded state.
VIEW_MAX_ENTITIES = 4096
VIEW_MAX_ENTITY_BYTES = 4 * 1024 * 1024
LOGGED_MAX = 256  # agents' last logged failures kept for de-duplication (Agents.log_failure)
LIVE_NOTICES = 3  # the newest live notice records (agent-v0 section 4) a pane shows
# agent-v0 section 4 "Incompatible stream": a rejection that repeats on reattach backs off, then stops and is reported.
INCOMPATIBLE_BACKOFF_S = (2.0, 10.0)  # waits after the 1st and 2nd identical rejection
INCOMPATIBLE_STOP = len(INCOMPATIBLE_BACKOFF_S) + 1  # the 3rd identical rejection stops automatic reattaching


class AgentItemView(ItemView):
    """A bounded *display* window, not a complete inventory reconstruction.

    The SDK still validates records, sequence and retained revisions. Only retention differs:
    oldest timeline positions leave first, and updates to history no longer in the window
    advance the display cursor without recreating that history. No evicted-id ledger grows
    with session length. Non-timeline loss revokes native inventory readiness.
    """
    TIMELINE = frozenset(('message', 'tool', 'plan', 'compaction', 'notice', 'receipt', '_content_chunk'))

    def __init__(self, **bounds):
        super().__init__(**bounds)
        self.window = self._window()
        self.pending_window = None

    @staticmethod
    def _window():
        return {'dropped': 0, 'state_dropped': 0, 'unshown': 0, 'clipped': set(), 'inventory_complete': True,
                'timeline': collections.OrderedDict(), 'state': collections.OrderedDict(),
                'timeline_bytes': 0, 'state_bytes': 0, 'heap': [], 'serial': 0}

    @classmethod
    def timeline(cls, key, value):
        return (key[0] in ('notice', 'receipt', '_content_chunk') or isinstance(value, dict) and type(value.get('position')) is int
                and (key[0] in cls.TIMELINE or agent_transcript.generic_kind(key[0])))

    @property
    def state_dropped(self):
        return self.window['state_dropped']

    @property
    def dropped(self):
        return self.window['dropped']

    @property
    def inventory_complete(self):
        return self.window['inventory_complete']

    def stream_ended(self):
        super().stream_ended()
        self.pending_window = None

    @staticmethod
    def _forget(window, key):
        for family in ('timeline', 'state'):
            entry = window[family].pop(key, None)
            if entry is not None:
                window[family + '_bytes'] -= entry[-1]
        window['clipped'].discard(key)

    def _drop(self, window, entities, family, pending=False, unshown=False):
        index = window[family]
        if family == 'timeline' and pending:
            while True:
                position, serial, key = heapq.heappop(window['heap'])
                if key in index and index[key][:2] == (position, serial):
                    break
        else:
            key = next(iter(index))
        self._forget(window, key)
        entities.pop(key)
        window['unshown' if unshown else 'dropped' if family == 'timeline' else 'state_dropped'] += 1
        if family == 'state':
            window['inventory_complete'] = False

    @staticmethod
    def _body_note(value, size):
        # Preserve scope, attribution, position and every other envelope field.
        # Remove whole body fields only, never truncate an action's arguments.
        body = {'content', 'text', 'output', 'body', 'input', 'details', 'result', 'arguments'}
        metadata = {field: item for field, item in value.items() if field not in body} if isinstance(value, dict) else {}
        note = f'Content too long to show in full ({size} bytes); body not shown (view limit).'
        metadata['content'] = [{'type': 'text', '_display_note': True, 'text': note}]
        return metadata

    def _store(self, entities, total, key, rev, value):
        pending = self._pending is not None
        window = self.pending_window if pending else self.window
        family = 'timeline' if self.timeline(key, value) else 'state'
        index = window[family]
        window['clipped'].discard(key)
        size = encoded_size(value)
        limit = self.max_entity_bytes if family == 'timeline' else self.max_entity_bytes // 2
        if size > limit:
            value = self._body_note(value, size)
            size = encoded_size(value)
            window['clipped'].add(key)
            if family == 'state':
                window['inventory_complete'] = False
        other = 'state' if family == 'timeline' else 'timeline'
        previous = window[other].pop(key, None)
        if previous is not None:
            window[other + '_bytes'] -= previous[-1]
        old = index.get(key)
        window[family + '_bytes'] += size - (old[-1] if old else 0)
        window['serial'] += 1
        position = value.get('position', 0) if isinstance(value, dict) else 0
        entry = (position, window['serial'], size)
        index[key] = entry  # updating a retained body preserves its live age
        entities[key] = (rev, value)
        if family == 'timeline' and pending:
            heapq.heappush(window['heap'], (position, entry[1], key))
            # Duplicate snapshot puts cannot grow an unbounded stale-entry heap.
            if len(window['heap']) > max(16, 2 * len(index)):
                window['heap'] = [(item[0], item[1], eid) for eid, item in index.items()]
                heapq.heapify(window['heap'])
        # Live entities retain first-publication order, including notices and
        # receipts without positions. New output must not evict itself because
        # its optional position is absent; retained updates keep their age.
        # State has its own half-cap, leaving count/bytes for a live tail. Its
        # loss revokes invocation readiness, never stream/display progress.
        while len(window['state']) > self.max_entities // 2 or window['state_bytes'] > self.max_entity_bytes // 2:
            self._drop(window, entities, 'state')
        def pressured():
            return len(entities) > self.max_entities or window['timeline_bytes'] + window['state_bytes'] > self.max_entity_bytes
        while pressured():
            if len(window['timeline']) > 1:
                self._drop(window, entities, 'timeline', pending)
            elif window['state']:
                self._drop(window, entities, 'state')
            else:
                # Even the scoped/attributed omission envelope cannot fit.
                # Disclose that separately, never mislabel it as older history.
                self._drop(window, entities, 'timeline', pending, unshown=True)
        return window['timeline_bytes'] + window['state_bytes']

    @staticmethod
    def _readable_append(r):
        if type(r.get('base')) is not int or not isinstance(r.get('field'), str) or not r['field'].startswith('/'):
            return False
        if ('text' in r) == ('bytes' in r):
            return False
        if 'text' in r:
            return isinstance(r['text'], str)
        if not isinstance(r['bytes'], str):
            return False
        try:
            base64.b64decode(r['bytes'], validate=True)
            return True
        except (binascii.Error, ValueError):
            return False

    def _apply(self, r):
        # A display cursor may follow appends for deliberately evicted bodies. The SDK
        # cannot validate an absent body/base, but framing, shape and sequence still must
        # be readable. Retained, uncut entities always take the strict SDK path.
        key = (r.get('kind'), r.get('id'))
        valid_key = all(isinstance(part, str) for part in key)
        current = self.entities.get(key) if valid_key else None
        losses = self.dropped + self.state_dropped + self.window['unshown']
        omitted = valid_key and (key in self.window['clipped'] or current is None and losses)
        if (r.get('op') == 'remove' and valid_key and current is None and losses
                and self._pending is None and self.epoch is not None
                and type(r.get('seq')) is int and r['seq'] == self.seq + 1 and type(r.get('rev')) is int):
            self.seq = r['seq']
            self.records += 1
            return None
        if (r.get('op') == 'append' and self._pending is None and self.epoch is not None
                and omitted and type(r.get('seq')) is int and r['seq'] == self.seq + 1
                and type(r.get('rev')) is int):
            if not self._readable_append(r):
                return self._loss('bad_record')
            if key[0] not in self.TIMELINE:
                # Once this display cannot reconstruct a non-timeline body, it
                # cannot witness complete native inventory on this attachment.
                self.window['inventory_complete'] = False
            if current is not None:
                if current[0] != r['base']:
                    return self._loss('stale_base')
                self.entities[key] = (r['rev'], current[1])
            self.seq = r['seq']
            self.records += 1
            return None
        starts, snapshots = self.snapshot_starts, self.snapshots
        result = super()._apply(r)
        if self.snapshot_starts != starts:
            self.pending_window = self._window()
        if self.snapshots != snapshots:
            self.window, self.pending_window = self.pending_window, None
            # One positional sort at the completed cut; live head eviction is O(1).
            self.window['timeline'] = collections.OrderedDict(sorted(self.window['timeline'].items(), key=lambda item: item[1][:2]))
            self.window['heap'].clear()
        if valid_key and r.get('op') == 'remove' and key not in self.entities:
            self._forget(self.window, key)
        if (self.dropped or self.state_dropped or self.window['unshown'] or self.window['clipped']) and self.coverage == 'all_retained':
            self.coverage = 'tail'
        return result


class Conversation:
    """One agent's item stream (agent-v0 section 4) and its reconstruction. The SDK calls the sink on its reader
    thread: it only feeds bytes and wakes the worker, never calls the core."""

    def __init__(self, rid, wake, bounds):
        self.rid, self.wake = rid, wake
        self.view = AgentItemView(**bounds)
        self.lock = threading.Lock()
        self.stream = None
        # Retained SDK display state is not proof that THIS attachment reconstructed valid inventory.
        self.reconstruction_ready = False
        self.reconstruction_clean = False
        self.generation = 0  # bumped when a stream ends, so a late attach reply can't revive it
        self.clamped = False  # the provider declared more than this viewer keeps
        self.notices = collections.deque(maxlen=LIVE_NOTICES)  # (at_ms, value): live notice records, newest last
        # Incompatible stream (agent-v0 section 4): consecutive identical rejections, the wait before the next attach,
        # and, once stopped, the rejection reported (no automatic reattach until shown again or bounds change).
        self.rejections, self.rejected_at, self.retry_at, self.incompatible = 0, None, 0.0, None
        self.compat = None  # the provider's declared items bounds when it stopped
        self.retry_scheduled = False  # one pending backoff timer at a time
        self.counted_generation = None  # the stream whose rejection was counted: one attempt per stream, however chunked
        self.declared = {}  # the provider's declared bounds this view was built from (shown when clamped)

    def data(self, data, generation=None):
        with self.lock:
            if generation is not None and generation != self.generation:
                return  # late bytes of a stream already closed: never applied or counted against the current one
            now, epoch = int(time.time() * 1000), self.view.epoch
            rejected_before = self.view.rejection
            received = []
            # Observe each complete SDK record separately, even when a transport chunk contains an error and
            # a later snapshot end. The SDK remains the only parser/bounded byte buffer; its display recovery
            # semantics are unchanged. An unfinished fragment stays in the SDK until a later call.
            pieces = data.split(b"\n")
            for index, piece in enumerate(pieces):
                chunk = piece + b"\n" if index < len(pieces) - 1 else piece
                if not chunk:
                    continue
                starts, snapshots = self.view.snapshot_starts, self.view.snapshots
                errors = sum(self.view.errors.values())
                received.extend(self.view.feed(chunk, epochs=True))
                invalid = sum(self.view.errors.values()) != errors
                if self.view.snapshot_starts != starts:
                    self.reconstruction_clean = not invalid
                if self.view.snapshot_pending:
                    self.reconstruction_ready = False
                if invalid:
                    self.reconstruction_clean = False
                    self.reconstruction_ready = False
                if self.view.snapshots != snapshots:
                    self.reconstruction_ready = self.reconstruction_clean and not invalid and not self.view.broken
            if self.view.epoch != epoch:  # a new epoch or session: earlier live notices are about something else
                self.notices.clear()
            # Only notices of the epoch now installed, judged per record, so chunk boundaries never matter (#97).
            self.notices.extend((now, n) for at, n in received if at == self.view.epoch)
            broken = self.view.broken
            rejection = self.view.rejection if broken and self.view.rejection is not rejected_before else None
            if rejection is not None and self.counted_generation != self.generation:
                self.counted_generation = self.generation  # this stream's attempt; more bytes of it add nothing
                self.rejected(rejection)
            elif not broken and self.rejections and not self.incompatible and self.passed_rejection():
                self.rejections, self.rejected_at = 0, None  # real progress: the warning no longer applies
        # Invalid non-lossy display records revoke invocation readiness, but do not invent a reset/retry
        # loop. A clean producer resynchronization or a later attachment can restore the witness.
        self.wake(self.rid, reattach=broken)

    def passed_rejection(self):
        """The view moved past the rejected position: a new epoch, or a record applied beyond it. A reset snapshot back
        at the same cut is not progress (the same rejection then still counts)."""
        _, _, epoch, seq = self.rejected_at or (None, None, None, None)
        return self.view.epoch is not None and (self.view.epoch != epoch or self.view.seq > seq)

    def rejected(self, rejection):
        """Count an incompatible rejection (under the lock). The same cause at the same position again is not
        progress; anything else starts a new count. Never skips, relaxes bounds or moves the cursor."""
        at = (rejection.get("kind"), rejection.get("op"), self.view.epoch, self.view.seq)
        self.rejections = self.rejections + 1 if at == self.rejected_at else 1
        self.rejected_at = at
        if self.rejections >= INCOMPATIBLE_STOP:
            self.incompatible = dict(rejection, attempts=self.rejections)
        else:
            self.retry_at = time.monotonic() + INCOMPATIBLE_BACKOFF_S[self.rejections - 1]

    def compatible_again(self):
        """Shown again, or the producer's bounds changed: allow attaching (the rejection count starts over)."""
        self.rejections, self.rejected_at, self.retry_at, self.incompatible, self.compat = 0, None, 0.0, None, None

    def error(self, error):
        pass

    def ended(self, kind, reason, generation=None):
        with self.lock:
            if generation is not None and generation != self.generation:
                return  # an old stream's end never ends the current one
            self.view.stream_ended()
            self.reconstruction_ready = self.reconstruction_clean = False
            self.stream = None
            self.generation += 1
        self.wake(self.rid, reattach=True)


class StreamSink:
    """The sink of ONE attached stream: it forwards to its conversation only while that stream is current (the
    generation it was attached in), so bytes or an end the SDK still delivers after a close are dropped."""

    def __init__(self, conversation, generation):
        self.conversation, self.generation = conversation, generation

    def data(self, data):
        self.conversation.data(data, self.generation)

    def error(self, error):
        self.conversation.error(error)

    def ended(self, kind, reason):
        self.conversation.ended(kind, reason, self.generation)


def incompatible_note(c):
    """The visible incompatible-stream report (agent-v0 section 4): the cause and the limit it ran into, and whether
    the view is backing off or has stopped. Called under the conversation lock."""
    r = c.incompatible or (c.view.rejection or {})
    limits, kind = r.get("limits") or {}, r.get("kind")
    at = f" at seq {r['seq']}" if type(r.get("seq")) is int else ""
    if kind == "oversize":
        cause = f"it sent a record larger than this view's limit of {limits.get('record_bytes')} bytes"
    elif r.get("unknown_op"):
        cause = f"it sent an unknown operation \"{label(str(r.get('op')), 64)}\"{at}, perhaps from a newer agent"
    else:
        cause = f"it sent a record this view can't read (bad_record{', op ' + label(str(r['op']), 64) if r.get('op') else ''}){at}"
    if c.incompatible:
        tail = (f" The conversation stopped updating after {c.incompatible.get('attempts')} identical attempts. "
                "Show the agent again from the Agents list to retry.")
    else:
        tail = f" Retrying after a pause (attempt {c.rejections} of {INCOMPATIBLE_STOP})."
    return "Incompatible stream: " + cause + "." + tail


def broken_panel(r, error):
    """An agent pane whose drawing failed: says so, bounded, in that pane only (the other agents' panes keep updating).
    Nothing is sent to the agent; showing it again or the next update redraws it."""
    return {"title": label(r.get("name") or r.get("title") or "Agent") + " " + str(r.get("id")), "items": [
        {"type": "text", "style": "error", "text": "This agent's pane couldn't be drawn ("
         + label(f"{type(error).__name__}: {error}", 300) + "). Other agents are unaffected; it redraws on the next update."}]}


def selected_panel(content):
    """Pin dialog actions to their displayed resource without interpreting view names.

    Walk panel structure only, never command args/option values or other user data.
    Inline pane content is not passed here: its actions follow the current binding.
    """
    content = copy.deepcopy(content)
    def mark(node):
        if isinstance(node, list):
            for item in node:
                mark(item)
        elif isinstance(node, dict):
            args = node.get('args')
            if (str(node.get('command') or '').startswith('agents.') and isinstance(args, dict)
                    and isinstance(args.get('resource'), str) and args['resource']):
                node['args'] = dict(args, selected_resource=args['resource'])
            for key in ('items', 'children', 'menu', 'actions', 'column_actions', 'toolbar', 'options', 'fallback',
                        'rows', 'pages', 'buttons', 'chips', 'title_actions', 'composer_buttons'):
                if key in node:
                    mark(node[key])
    mark(content)
    return content


def _stop_owner_command(rid):
    """Explicit human POSIX-shell opt-in, not automatic retry or identity proof."""
    lookup = 'vqro call workspace.get ' + shlex.quote('{"key":"doc/principals/owner"}')
    reader = ('import json,sys;v=json.load(sys.stdin).get("value");'
              'assert isinstance(v,str) and v not in ("","undeclared","owner-unset");sys.stdout.write(v)')
    args = json.dumps({'resource': rid, 'how': 'auto', 'confirm': True}, separators=(',', ':'))
    return ('VQRO_PRINCIPAL="$(' + lookup + ' | python3 -c ' + shlex.quote(reader)
            + ')" vqro run agents.stop ' + shlex.quote(args))


def _stop_refuse(ext, resource):
    name = label(resource.get('name') or resource.get('id') or 'Agent')
    next_step = 'ask its owner or launcher to stop it'
    try:
        caller = ext.caller()
    except Exception:
        caller = None
    # This identifies an unbound Core client callback, NOT a human. A declared/ambiguous
    # agent gets no identity-borrowing recipe. Deliberate owner borrowing is outside AS6.
    if (isinstance(caller, dict) and caller.get('principal') == 'undeclared'
            and caller.get('actor') == 'undeclared' and caller.get('initiator') in (None, 'undeclared')
            and isinstance(caller.get('author'), str) and caller['author'].startswith('client:')):
        next_step = _stop_owner_command(resource['id'])
    ext.refuse(name + ' was started by someone else', next_step, kind='not_authorized')


def _stop_current(descriptor, resources, providers):
    for endpoint in (descriptor, descriptor.get('host')):
        if endpoint is None:
            continue
        row = resources.get(endpoint['id'], {})
        provider = providers.get(endpoint['provider'], {})
        if (not endpoint.get('incarnation') or provider.get('connected') is not True
                or provider.get('synced') is not True
                or type(row.get('provider_generation')) is not int
                or type(provider.get('generation')) is not int
                or row['provider_generation'] != provider['generation']
                or provider.get('instance') != endpoint.get('instance')):
            return False
    return True


def _stop_own_endpoint(principal, rid, resources, providers):
    observed = []
    for other, resource in resources.items():
        if resource.get('kind') != 'agent':
            continue
        native = _stop_native(resource)
        try:
            descriptor = _stop_binding(resources, other)
        except _StopPolicyError as error:
            if error.kind == 'conflict' and principal in (resource.get('principal'), native.get('principal'),
                    native.get('tool_principal'), resources.get(resource.get('host'), {}).get('principal')):
                return False
            continue
        if descriptor.get('principal') == principal:
            if other == rid and not _stop_current(descriptor, resources, providers):
                return False
            observed.append(other)
    return observed == [rid]


def _stop_authorize(ext, targets):
    """Fresh cooperative C2 cuts, not process authentication or a cached grant.

    Kept in this mapped Agents-layer module so installed copies use the same code.
    The caller checks again before dispatch; popup confirmation is consent only.
    """
    targets = list(targets)
    if not targets:
        return
    ext.fresh()
    try:
        owner_entry, principal = _stop_requester(ext)
    except VqroError:
        _stop_refuse(ext, targets[0])
    with ext.cache_lock:
        entries, resources, providers = copy.deepcopy((ext.entries, ext.resources, ext.providers))
        epoch = getattr(ext, 'epoch', None)
    for selected in targets:
        actual = resources.get(selected['id'])
        if actual is None or resource_identity(actual, entries, epoch) != resource_identity(selected, entries, epoch):
            raise VqroError('selected agent/session changed before Stop; nothing sent', 'stale')
    if principal == owner_entry['value']:
        return  # D15: no grant parser or optional coordinator can remove owner recovery.
    if entries.get(_STOP_OWNER) != owner_entry:
        _stop_refuse(ext, targets[0])  # the former owner cannot borrow Policy's implicit owner right
    policy = None
    for resource in targets:
        rid = resource['id']
        if _stop_own_endpoint(principal, rid, resources, providers):
            continue
        try:
            if policy is None:
                policy = _StopPolicy(entries, resources, time.time_ns() // 1_000_000)
            if policy.has(principal, 'stop', rid):
                continue
        except _StopPolicyError:
            pass  # malformed ordinary config never creates a grant
        try:
            expected_pin = _stop_pin(resources, _stop_binding(resources, rid), epoch)
            proof = ext.invoke('coordination.notice.restart.check', {'source': rid})
        except Exception:
            proof = None  # read-only uncertainty is not authority; no effect to replay
        if (isinstance(proof, dict) and proof.get('kind') == 'launching_principal'
                and proof.get('principal') == principal and isinstance(proof.get('receipt'), str)
                and proof['receipt'] and proof.get('child_pin') == expected_pin):
            continue
        _stop_refuse(ext, resource)


class Agents:
    def __init__(self, ext):
        self.ext, self.lock = ext, threading.RLock()
        self.send_timing = vqro_send_timing.Reporter.extension(ext)
        self.send_queue = SendQueue(ext.live, ext.entries, resources=lambda: self.ext.resources)
        from agent_context import HELP as INBOX_HELP, Inbox
        self.inbox = Inbox(self)
        ext.command('agents.inbox', 'Read your incoming messages. ' + INBOX_HELP,
                    description='Read-only list/read by n or locator; only the workspace owner may select agent. Native take is not yet safe.',
                    args_schema={'type': 'object', 'properties': {'action': {'type': 'string'}, 'agent': {'type': 'string'},
                                 'n': {'type': 'integer'}, 'locator': {'type': 'object'}}},
                    execution={'script': True}, examples=[{'args': {}}, {'args': {'action': 'read', 'n': 1}}])(self.inbox.run)
        self.queue_retire_at = self.queue_retire_timer = None
        # strict: a render failure raises instead of becoming that pane's error row (tests set it, so a masked render
        # bug still fails them); logged: the last failure logged per (agent, step), to log each distinct one once.
        self.strict, self.logged, self.log_lock = bool(getattr(ext, "strict_render", False)), {}, threading.Lock()
        self.open_requests = set()
        self.open_send_queues = set()
        self.send_queue_focus = {}  # resource -> public delivery; shared like the existing gear/tools popups
        self.queue_pages = {}  # (resource, view) -> existing TablePager, independent of transcript epochs
        self.open_children = {}  # parent resource -> selected native child scope (read-only popup)
        self.open_settings = set()
        self.settings_inventory = {}
        self.open_pane, self.published_pane = set(), {}
        self.open_thinking, self.published_thinking = {}, {}
        self.thinking_scopes = {}
        self.open_tools, self.published_tools = {}, {}  # rid -> the run its open tools table shows; last published  # ⚙ popups shown (republished as the view or agent changes)
        self.open_tool_output, self.published_tool_output = {}, {}  # derived popup selection, no copied tool ledger
        self.open_startup, self.published_startup = {}, {}  # rid -> open read-only categories; (rid, category) -> content
        self.table_pages = {}  # resource -> (stream epoch, shared derived in-pane table cursors)
        self.published = {}  # Only current agents; suppress unchanged derived panel RPCs.
        self.published_aliases = {}
        self.profile_offers = None  # bounded protected pass claims, outside workspace Undo
        self.profile_adoption_disabled = self.profile_adoption_noted = False
        self.display = agent_display.Publisher(ext, self.publication_targets, self.publication_changed)
        # Conversations from item streams; a worker attaches, reattaches and republishes (coalesced).
        self.conversations, self.conv_lock, self.conv_event = {}, threading.Lock(), threading.Event()
        self.conv_dirty, self.conv_attach = set(), set()
        threading.Thread(target=self.conversation_worker, daemon=True, name="agents-conversations").start()
        self.list_open = False
        self.tier1 = {}  # terminal id -> {app, state, seq, at_ms, status}
        self.tier1_size = {}  # terminal id -> encoded bytes of its published entry
        self.tier1_lock = threading.Lock()
        self.tier1_dirty = self.tier1_publishing = False
        ext.command("agents.status", "Report a tier-1 agent's state for its terminal (args: terminal, app, state, seq, facts?)")(self.report_status)
        ext.command("agents.context", 'Read your bound identity and all evidenced resource/view/layout associations (read-only). Example: {}', execution={'script': True})(lambda args: agent_context.query(ext))
        from agent_launch_wait import finish, remember
        remember(ext)
        ext.command('agents.finish_launch', 'Finish an observed launch under your authority (host); never spawn or send a prompt', execution={'script': True})(lambda args: finish(ext, args))
        for name, fn, title in [("list", self.list_agents, "Show agents"), ("show", self.show, 'Show an agent in a tab (resource or context.resource). Example: {"resource":"r2"}'),
                                ("refresh_history", self.refresh_history, "Refresh the agent's reported history (read-only; never resends input)"),
                                ("reload_saved_history", self.reload_saved_history, "Reload saved history in the view only; native context and send fence stay unchanged"),
                                ("bind", self.bind, "Bind an agent to an existing agent view (args: view, resource)"),
                                ("child_view", self.child_view, "Open an observed child's endpoint or read-only scoped view"),
                                ("config", self.settings, "Agent settings and commands (popup)"),
                                ("configure", self.configure, 'Change a declared agent setting (args: resource, id, value; inspect agents.config first). Example: {"resource":"r2","id":"model","value":"p/b"}'),
                                ("command", self.command, "Run an agent command (args: name, text?)"),
                                ("send", self.send, 'Send literal data using a delivery mode declared by the recipient (args: resource, mode?, text?, delivery?). Inspect its capabilities first. Agent callers should explicitly use mode auto: start when ready, otherwise use only the declared native Queue option. Pi example, only if settle is declared: {"resource":"r2","mode":"settle","text":"Hello"}. While Pi is working, this queues in Pi itself; follow its declared idle policy. start requires evidenced readiness and does not wait. Scripts require explicit mode; auto may refuse and never opens a script chooser. Interactively, omit mode to choose how to send. Pass delivery to look up an existing send\'s status without sending again.'),
                                ("delivery_status", self.delivery_status, "Read your own retained delivery status, or any as workspace owner, without sending (args: resource, delivery); unknown never proves not delivered"),
                                ("compose", self.compose, "Queue a message-box submission; delivery evidence arrives separately"),
                                ("send_queue", self.show_send_queue, "Show retained message submissions and their current outcomes"),
                                ("queue_dismiss", self.queue_dismiss, "Clear local message rows or command reports; never native work"),
                                ("send_retry", self.send_retry, "Explicitly send retained text again (a new delivery)"),
                                ("send_edit", self.send_edit, "Edit a retained queue row without sending"),
                                ("send_edit_cancel", self.send_edit_cancel, "Cancel editing without sending"),
                                ("send_edit_save", self.send_edit_save, "Save a locally held message without sending"),
                                ("send_choose", self.send_choose, "Choose a retained submission's native delivery mode"),
                                ("send_cancel", self.send_cancel, "Cancel a submission awaiting a mode choice"),
                                ("view", self.set_view, "Show, summarise or hide parts of an agent pane (args: set, value)"),
                                ("stop", self.stop, "Stop an agent: kill its bridge terminal and the runtime in it (asks first)"),
                                ("pane", self.pane_menu, "The agent pane's ⚙ popup: view filters, settings, bridge terminal, stop"),
                                ("tools", self.tools_table, "One turn's tools as a table (args: run = the turn's first tool id)"),
                                ("tool_output", self.tool_output, "Read-only tool command/output popup (args: tool, epoch)"),
                                ("thinking", self.thinking_table, "One turn's thinking as a table (args: run = its first thinking message id)"),
                                ("thinking_detail", self.thinking_detail, "Open, collapse or page retained Thinking text; read-only"),
                                ("startup", self.startup, "Retained start-up details as a read-only table (args: category)"),
                                ("table_page", self.table_page, "Page an in-pane agent table (args: group, direction)"),
                                ("forget", self.forget, "Forget an unavailable agent's cached facts (its process is not touched)")]:
            ext.command("agents."+name, title,
                description='Send literal data only in a mode declared by the target agent; delivery lookup never resends.' if name == 'send' else None,
                args_schema={'type':'object','properties':{key:{'type':'string'} for key in
                    ('resource','mode','text','delivery')}} if name == 'send' else None,
                examples=[{'args':{'resource':'r2','mode':'auto','text':'Hello'},
                           'description':'Recommended agent send: select declared start or native settle; missing capabilities refuse.'},
                          {'args':{'resource':'r2','mode':'settle','text':'Hello'},
                           'description':'Illustrative Pi recipient: inspect capabilities and use settle only if declared.'}] if name == 'send' else None,
                careful='Requires an explicit mode in scripts; auto may refuse rather than open a chooser. Delivery lookup never resends.' if name == 'send' else None,
                **({'execution': {'script': True}} if name in ('send', 'delivery_status', 'show') else {}))(self.guarded(fn))
        for op, title in EFFECTS.items():
            fn = self.answer if op == "answer" else lambda args, op=op: self.effect(op, args)
            ext.command("agents."+op, title, input="Message" if op in V0_MODE else None)(self.guarded(fn))
        self.signature = self.current_signature()
        declarations = {"binding/agents.list": {"key": "A", "command": "agents.list", "label": "agents"},  # off the tab bar
                        "view/agents-list": {"kind": "panel", "title": "Agents", "items": []},
                        # Prefix p: prompt the agent in the focused pane. `when` keeps it off other
                        # panes (the key falls through there), so no text is typed only to fail.
                        "binding/agents.prompt": {"key": "p", "command": "agents.prompt", "input": "Prompt agent",
                                                  "label": "prompt agent", "when": {"resource_kind": "agent"}},
                        # Prefix P (Shift-p): Agent settings for the agent in the focused pane.
                        "binding/agents.config": {"key": "P", "command": "agents.config", "label": "agent settings",
                                                  "when": {"resource_kind": "agent"}},
                        **PANE_KEYS}
        declarations.update(self.declarations())
        # Provider inventory may not be restored yet. Referenced panels must
        # remain valid across extension disable/re-enable and core restart.
        for key, entry in ext.entries.items():
            if panel_key(key) and entry["value"].get("owner") == "agents":
                declarations.setdefault(key, self.declaration_fallback(key,
                    {k: v for k, v in entry["value"].items() if k != "owner"} | {"resource": key[len("view/agents-"):]}))
        ext.contribute(declarations)  # reconciles removed/moved launcher entries
        self.migrate_view_profiles()
        from agent_restart import AgentRestarts
        self.restarts = AgentRestarts(ext, publish_resource=lambda rid:
            self.publish_panel(self.ext.resources[rid]) if rid in self.ext.resources else None)
        self.sessions = agent_session.AgentSessions(self)
        ext.on_event(self.event)
        self.publish_panels()
        self.refresh(prune_views=True)
        self.sync_conversations()

    def streams_items(self, r):
        """The agent's runtime publishes an item stream and the agent is reachable now."""
        return (r.get("kind") == "agent" and r.get("available") is not False and not ended(r)
                and isinstance(self.provider_caps(r).get("items.stream"), dict))

    def later(self, delay, rid):
        """One delayed reattach of `rid` (a daemon timer; tests replace this)."""
        timer = threading.Timer(delay, self.retry_due, (rid,))
        timer.daemon = True
        timer.start()

    def schedule_queue_retirement(self):
        """One bounded, one-shot reporting timer; never sends native input or changes workspace state."""
        due = self.send_queue.next_retirement()
        if due == self.queue_retire_at:
            return
        if self.queue_retire_timer is not None:
            self.queue_retire_timer.cancel()
        self.queue_retire_at, self.queue_retire_timer = due, None
        if due is not None:
            ref = weakref.ref(self)
            def expire():
                app = ref()
                if app is not None:
                    app.retire_queue_due(due)
            timer = threading.Timer(max(0.001, (due - time.monotonic_ns()) / 1_000_000_000), expire)
            timer.daemon = True
            self.queue_retire_timer = timer
            timer.start()

    def retire_queue_due(self, due):
        with self.lock:
            if due != self.queue_retire_at:
                return  # a cancelled earlier timer cannot clear a newer report's deadline
            if self.queue_retire_timer is not None:
                self.queue_retire_timer.cancel()
            self.queue_retire_at = self.queue_retire_timer = None
            for rid in self.send_queue.retire_due():
                if rid in self.ext.resources:
                    self.publish_panel(self.ext.resources[rid])
            self.schedule_queue_retirement()

    def fresh_view(self, rid):
        """An ItemView built from the provider's CURRENT items declaration, clamped to this viewer's own ceiling:
        (view, clamped, declared). Used when a conversation starts, is shown again, or its declaration changes."""
        r = self.ext.resources.get(rid)
        bounds = (self.provider_caps(r).get("items.stream") if r is not None else None) or {}
        declared = {k: bounds[f] for k, f in (("max_entities", "entities"), ("max_entity_bytes", "entity_bytes"))
                    if type(bounds.get(f)) is int and bounds[f] > 0}
        kept = {k: min(v, VIEW_MAX_ENTITIES if k == "max_entities" else VIEW_MAX_ENTITY_BYTES) for k, v in declared.items()}
        return AgentItemView(**kept), kept != declared, declared

    def renew(self, c, rid):
        """Allow attaching again with a view built from the current declaration (under c.lock)."""
        c.compatible_again()
        c.view, c.clamped, c.declared = self.fresh_view(rid)

    def retry_due(self, rid):
        """A backoff timer fired: it is no longer pending (even if it fired a hair early, so the next attach can
        schedule another instead of leaving the pane with neither a stream nor a timer)."""
        c = self.conversations.get(rid)
        if c is not None:
            with c.lock:
                c.retry_scheduled = False
        self.wake(rid, reattach=True)

    def items_bounds(self, rid):
        r = self.ext.resources.get(rid)
        caps = self.provider_caps(r).get("items.stream") if r is not None else None
        return json.dumps(caps, sort_keys=True) if isinstance(caps, dict) else None

    def wake(self, rid, reattach=False):
        with self.conv_lock:
            self.conv_dirty.add(rid)
            if reattach:
                self.conv_attach.add(rid)
        self.conv_event.set()

    def sync_conversations(self):
        """Follow the resources: a conversation for every agent with an item stream; a gone agent's is dropped, an
        unavailable one's stream is closed but its last state is kept (shown as stale)."""
        self.open_send_queues.intersection_update(self.ext.resources)
        self.send_queue_focus = {rid: delivery for rid, delivery in self.send_queue_focus.items()
                                 if rid in self.ext.resources}
        self.queue_pages = {key: pager for key, pager in self.queue_pages.items()
                            if key[0] in self.ext.resources and (key[1] == view(key[0]) or
                                (self.ext.value('view/' + key[1]) or {}).get('resource') == key[0])}
        for r in list(self.ext.resources.values()):
            if self.streams_items(r):
                bounds = self.provider_caps(r)["items.stream"]
                if r["id"] not in self.conversations:
                    c = self.conversations[r["id"]] = Conversation(r["id"], self.wake, {})
                    c.view, c.clamped, c.declared = self.fresh_view(r["id"])
                    self.wake(r["id"], reattach=True)
                elif self.conversations[r["id"]].stream is None:
                    c = self.conversations[r["id"]]
                    if c.incompatible and c.compat is not None and c.compat != self.items_bounds(r["id"]):
                        with c.lock:  # a compatibility change (the producer's declared bounds) retries, with them
                            self.renew(c, r["id"])
                    self.wake(r["id"], reattach=True)
        for rid, c in list(self.conversations.items()):
            r = self.ext.resources.get(rid)
            if r is None or not self.streams_items(r):
                if c.stream is not None:
                    self.ext.close_stream(c.stream)
                    with c.lock:
                        c.view.stream_ended()
                        c.stream = None
                        c.generation += 1
                self.reconcile_queue(rid)
                if r is None:
                    del self.conversations[rid]
            else:
                self.reconcile_queue(rid)  # resource/epoch changes are lifecycle facts, not drawing effects

    def attach(self, rid):
        c, r = self.conversations.get(rid), self.ext.resources.get(rid)
        if c is None or r is None or not self.streams_items(r):
            return
        # Lock order: never call the SDK (close_stream and attach_items are synchronous RPCs whose replies the reader
        # thread delivers) while holding c.lock. That reader may be blocked on c.lock delivering an old stream's
        # callback, and could then never read the reply. Decide and detach under the lock; call the SDK after.
        with c.lock:
            waiting = c.retry_at - time.monotonic()
            stop = bool(c.incompatible or waiting > 0 or c.stream is not None and not c.view.broken)
            if stop:
                old = None
                if (c.incompatible or waiting > 0) and c.stream is not None and c.view.broken:
                    old, c.stream = c.stream, None  # stop the rejected stream now; never read past the rejection
                    c.view.stream_ended()
                    c.generation += 1  # its late callbacks are now non-current: its StreamSink drops them
                if c.incompatible:
                    c.compat = c.compat or self.items_bounds(rid)
                elif waiting > 0 and not c.retry_scheduled:  # back off: one delayed reattach, never a tight loop
                    c.retry_scheduled = True
                    self.later(waiting, rid)
            else:
                c.retry_scheduled = False
                old, c.stream = c.stream, None
                # After lost records, start over from a fresh snapshot: simple, bounded, and right whatever the loss
                # was (vqro_items keeps after() at the last record applied).
                if old is not None:
                    c.view.stream_ended()
                    c.generation += 1
                # Every new attachment needs its own valid reconstruction, not retained cursor continuation.
                # This is a read-only reset snapshot request; old entities remain available for labelled display.
                c.reconstruction_ready = c.reconstruction_clean = False
                after, generation = None, c.generation
        if old is not None:
            self.ext.close_stream(old)  # outside the lock (see above)
        if stop:
            return
        try:
            reply = self.ext.attach_items(rid, StreamSink(c, generation), after)
        except VqroError:
            self.later(1.0, rid)
            return
        late = None
        with c.lock:
            if c.generation == generation and isinstance(reply.get("stream"), int):
                c.stream = reply["stream"]
            elif isinstance(reply.get("stream"), int):
                late = reply["stream"]  # the conversation moved on while this attach was in flight: nobody reads it
        if late is not None:
            self.ext.close_stream(late)  # outside the lock (see above); otherwise the core keeps it open, using credit

    def reconcile_queue(self, rid):
        """Worker/lifecycle reporting only: never call the SDK from the stream reader."""
        with self.lock:
            r, c = self.ext.resources.get(rid), self.conversations.get(rid)
            if r is None:
                self.send_queue.resource_gone(rid)
            elif c is None:
                self.send_queue.reconcile(r, {}, False)
            else:
                with c.lock:
                    # A later display rejection cannot erase already absorbed exact receipts.
                    # Inventory/echo readiness stays separate from this historical reporting fact.
                    self.send_queue.reconcile(r, c.view.entities, self.stream_current(c, r),
                                              receipts_current=isinstance(c.view.epoch, str) and
                                              c.view.epoch == agent_facts(r).get('epoch'))

    def flush_conversations(self):
        """One worker pass: reporting first, then (re)attach and publish independently."""
        with self.conv_lock:
            attach, dirty = self.conv_attach, self.conv_dirty
            self.conv_attach, self.conv_dirty = set(), set()
        for rid in dirty | attach:
            self.isolated(rid, "queue reporting", self.reconcile_queue, rid)
        for rid in attach:
            self.isolated(rid, "attach", self.attach, rid)
        remaining = set(dirty)
        try:
            for rid in dirty:
                r = self.ext.resources.get(rid)
                if r is None or self.isolated(rid, "publish", self.publish_conversation, r):
                    remaining.discard(rid)
        finally:
            # Preserve failed work (and unvisited work if strict/debug mode raises).
            with self.conv_lock:
                self.conv_dirty.update(remaining)

    def publish_conversation(self, r):
        """One agent's entire derived publication belongs to one isolation boundary."""
        self.publish_panel(r)
        rid = r["id"]
        if rid in self.open_settings:
            stamp = self.invocation_inventory(r)[0]
            if self.settings_inventory.get(rid) != stamp:
                self.publish("agents-settings-" + rid, self.settings_panel(r))
                self.settings_inventory[rid] = stamp

    def isolated(self, rid, what, fn, *args):
        """Run one agent's step so that its failure never stops the others' (review: one agent's render bug stalled
        every pane). The failure is logged; publish_panel already shows it in that agent's own pane."""
        try:
            fn(*args)
            return True
        except Exception as error:  # noqa: BLE001 - any bug in one agent's step
            if self.strict:
                raise
            self.log_failure(rid, what, error)
            return False

    def log_failure(self, rid, what, error):
        """Log an agent's failure once per distinct error: `logged` keeps the LAST line logged per (agent, step), so a
        failing pane that redraws several times a second logs once, a different error logs again, and the same error
        after a good draw (which forgets it) logs again. Entries go when the agent goes; at most LOGGED_MAX are kept
        (oldest dropped)."""
        line = f"agents: {what} failed for {rid}: {type(error).__name__}: {str(error)[:300]}"
        with self.log_lock:  # the worker logs while the event thread prunes (publish_gone)
            if self.logged.get((rid, what)) == line:
                return
            self.logged.pop((rid, what), None)
            self.logged[(rid, what)] = line
            while len(self.logged) > LOGGED_MAX:
                self.logged.pop(next(iter(self.logged)))
        print(line, file=sys.stderr, flush=True)

    def conversation_worker(self):
        while True:
            self.conv_event.wait()
            time.sleep(0.15)  # coalesce a burst of streamed text into one publication
            self.conv_event.clear()
            try:
                self.flush_conversations()
            except Exception as error:  # report, keep the worker alive
                print(f"agents: conversation update failed: {error}", file=sys.stderr, flush=True)

    def profile_adoption_note(self, reason):
        if self.profile_adoption_noted:
            return
        self.profile_adoption_noted = True
        text = ('optional view preference adoption limited (' + label(str(reason), 80)
                + '); remaining legacy preferences may use global defaults until explicitly edited. Removed history labels stay ignored.')
        try:
            print('agents: ' + text, file=sys.stderr, flush=True)
        except Exception:
            pass
        try:
            self.ext.notify(text, 'warn')
        except Exception:
            pass  # optional diagnostics must not prevent ordinary agent controls

    def migrate_view_profiles(self):
        """Optional, bounded adoption. A failed offer/write never blocks controls."""
        if self.profile_adoption_disabled:
            return
        try:
            self._repair_view_profile_shadows()
            self._drop_history_preferences()
            self._adopt_view_profile_passes()
        except Exception as error:
            self.profile_adoption_disabled = True
            self.profile_adoption_note(getattr(error, 'kind', type(error).__name__))

    def profile_store(self):
        if self.profile_offers is None:
            store = OperationalStore(self.ext.vqro.call, domain='agents', requested_bytes=512 * 1024)
            store.register()
            self.profile_offers = store
        return self.profile_offers

    def _repair_view_profile_shadows(self):
        with self.ext.cache_lock:
            defaults_entry = self.ext.entries.get(VIEW_DEFAULTS)
            defaults = defaults_entry.get('value') if defaults_entry else None
            conflicts = {key for key, entry in self.ext.entries.items()
                         if (key == VIEW_DEFAULTS or key.startswith(VIEW_PANE)) and
                         shadow_axes(key, entry.get('value'), defaults)}
            candidates = {key: entry for key, entry in self.ext.entries.items()
                          if key in conflicts or (key.startswith(VIEW_PANE)
                              and isinstance(entry.get('value'), dict)
                              and isinstance(entry['value'].get('values'), dict)
                              and any(axis not in entry['value'] and entry['value']['values'].get(axis) == filtered
                                      for axis, filtered in (('thinking', 'hide'), ('tools', 'summary'))))}
        self.unrepaired_view_modes = len(conflicts)
        if not candidates:
            return
        try:
            # The core retains at most 500 transactions / 8 MiB, with no TTL.
            history = self.ext.vqro.call('workspace.history', {'limit': 500}).get('txns', [])
        except VqroError:
            return  # retained history is optional evidence, never permission to guess
        store = self.profile_store()
        for key, entry in sorted(candidates.items()):
            restored = proven_shadow(key, entry, history)
            if not restored:
                continue
            if key not in conflicts:
                self.unrepaired_view_modes += 1
            claim = 'view-mode-shadow/v1/' + hashlib.sha256(key.encode()).hexdigest()
            if store.get(claim) is not None:
                continue  # Undo and uncertain outcomes never replay a repair
            values = dict(entry['value']['values'])
            for axis, mode in restored.items():
                if mode is None:
                    values.pop(axis, None)  # restore inheritance of the current global
                else:
                    values[axis] = mode
            value = {**entry['value'], 'values': values}
            op = {'op': 'set', 'key': key, 'value': value, 'expect': entry['version']}
            if encoded_size(op) > PROFILE_ADOPTION_BYTES:
                continue
            store.apply([{'op': 'set', 'key': claim, 'value': {'key': key, 'version': entry['version']}, 'expect': 0}],
                        note='agents: offer proven view-mode shadow repair')
            self.ext.apply([op], 'agents: restore transaction-proven legacy view modes')
            self.unrepaired_view_modes -= 1

    def _drop_history_preferences(self):
        """One-time undoable cleanup; one protected cursor, no replay after Undo/unknown."""
        def cleaned(value):
            if not isinstance(value, dict):
                return value
            out = {key: item for key, item in value.items() if key not in ('history', 'history_label')}
            for field in ('values', 'view'):
                if isinstance(out.get(field), dict):
                    out[field] = {key: item for key, item in out[field].items() if key not in ('history', 'history_label')}
            return out

        with self.ext.cache_lock:
            entries = dict(self.ext.entries)
        pending = sorted((key, entry, cleaned(entry.get('value'))) for key, entry in entries.items()
                         if (key == VIEW_DEFAULTS or key.startswith(VIEW_PANE) or key.startswith('doc/collections/profiles/'))
                         and cleaned(entry.get('value')) != entry.get('value'))
        if not pending:
            return
        store, claim = self.profile_store(), 'history-axis-removal/v1'
        previous = store.get(claim)
        state = previous.get('value', {}) if previous else {}
        if state.get('complete') is True:
            return
        if state and (state.get('state') not in ('offered', 'done') or not isinstance(state.get('through'), str)):
            raise ValueError('invalid history removal cursor')
        pending = [item for item in pending if item[0] > state.get('through', '')]
        while pending:
            ops, size = [], 2
            for key, entry, value in pending:
                op = {'op': 'set', 'key': key, 'value': value, 'expect': entry['version']}
                cost = encoded_size(op) + 1
                # One large existing document is processed alone, never silently skipped.
                if ops and (len(ops) >= PROFILE_ADOPTION_DOCS or size + cost > PROFILE_ADOPTION_BYTES):
                    break
                ops.append(op)
                size += cost
            through = ops[-1]['key']
            cut = [(op['key'], op['expect']) for op in ops]
            digest = hashlib.sha256(json.dumps(cut, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
            state = {'state': 'offered', 'through': through, 'digest': digest, 'covered': len(ops)}
            store.apply([{'op': 'set', 'key': claim, 'value': state,
                          'expect': previous['version'] if previous else 0}], note='agents: offer history preference removal')
            self.ext.apply(ops, 'agents: remove retired History label preferences')
            previous = store.get(claim)
            state = {**state, 'state': 'done'}
            store.apply([{'op': 'set', 'key': claim, 'value': state, 'expect': previous['version']}],
                        note='agents: history preference removal batch finished')
            previous = store.get(claim)
            pending = pending[len(ops):]
        # A frontier includes offered-but-unconfirmed ranges. Never replay them.
        store.apply([{'op': 'set', 'key': claim, 'value': {**state, 'complete': True},
                      'expect': previous['version'] if previous else 0}], note='agents: history preference removal finished')

    def _adopt_view_profile_passes(self):
        # Every pass claims an ordered key range BEFORE its undoable workspace
        # transaction. A digest records the offered key/version cut; the cursor
        # prevents Undo/restart/unknown outcomes from replaying that range.
        with self.ext.cache_lock:
            entries = dict(self.ext.entries)
        global_ = entries.get(VIEW_DEFAULTS, {}).get('value')
        legacy = global_.get('view') if isinstance(global_, dict) else None
        inherited = {**VIEW_AXIS_DEFAULTS, **view_axes(legacy if isinstance(legacy, dict) else {})}
        if isinstance(global_, dict) and isinstance(global_.get('values'), dict):
            inherited.update({axis: value for axis, value in global_['values'].items()
                              if axis in VIEW_AXES and value in VIEW_AXES[axis]})
        candidates = []
        for key, entry in entries.items():
            if key != VIEW_DEFAULTS and not key.startswith(VIEW_PANE):
                continue
            own = entry.get('value')
            if not isinstance(own, dict) or 'values' in own:
                continue
            fields = own.get('view') if key == VIEW_DEFAULTS else own
            mapped = view_axes(fields if isinstance(fields, dict) else {})
            if mapped:
                token = ('0:' if key == VIEW_DEFAULTS else '1:') + key
                candidates.append((token, key, entry, mapped))
        if not candidates:
            return
        offered = self.profile_store().view()
        prefix, frontier, used = 'view-profile-pass/', '', set()
        for claim, row in offered.items():
            if claim.startswith(prefix):
                value = row.get('value')
                if not isinstance(value, dict) or type(value.get('pass_id')) is not int \
                        or value['pass_id'] not in range(PROFILE_ADOPTION_PASSES) \
                        or claim != prefix + str(value['pass_id']) or value.get('state') not in ('offered', 'done') \
                        or not isinstance(value.get('through'), str):
                    raise ValueError('invalid profile adoption pass')
                used.add(value['pass_id'])
                frontier = max(frontier, value['through'])
        pending = sorted(item for item in candidates if item[0] > frontier
                         and 'view-profile-offered/' + item[1] not in offered)
        for pass_id in range(PROFILE_ADOPTION_PASSES):
            if pass_id in used or not pending:
                continue
            batch, pending = pending[:PROFILE_ADOPTION_DOCS], pending[PROFILE_ADOPTION_DOCS:]
            ops, size = [], 2
            for _, key, entry, mapped in batch:
                op = {'op': 'set', 'key': key, 'value': {**entry['value'], 'values': {**inherited, **mapped}},
                      'expect': entry['version']}
                cost = encoded_size(op) + 1
                if size + cost <= PROFILE_ADOPTION_BYTES:
                    ops.append(op)
                    size += cost
            cut = [(key, entry['version']) for _, key, entry, _ in batch]
            digest = hashlib.sha256(json.dumps(cut, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
            key = prefix + str(pass_id)
            value = {'pass_id': pass_id, 'state': 'offered', 'through': batch[-1][0],
                     'digest': digest, 'covered': len(batch), 'selected': len(ops)}
            self.profile_offers.apply([{'op': 'set', 'key': key, 'value': value, 'expect': 0}],
                                      note='agents: offer bounded profile adoption pass')
            if ops:
                self.ext.apply(ops, 'agents: adopt standalone presentation profile values')
            version = self.profile_offers.get(key)['version']
            self.profile_offers.apply([{'op': 'set', 'key': key, 'value': {**value, 'state': 'done', 'adopted': len(ops)}, 'expect': version}],
                                      note='agents: bounded profile adoption pass finished')
            if len(ops) != len(batch):
                self.profile_adoption_note('bounded pass size')
        if pending:
            self.profile_adoption_disabled = True
            self.profile_adoption_note('bounded pass limit')

    def view_of(self, rid, entries=None):
        defaults = self.ext.value(VIEW_DEFAULTS) if entries is None else entries.get(VIEW_DEFAULTS, {}).get('value')
        own = self.ext.value(VIEW_PANE + rid) if entries is None else entries.get(VIEW_PANE + rid, {}).get('value')

        def legacy_axes(record):
            values = record.get('values') if isinstance(record, dict) and isinstance(record.get('values'), dict) else {}
            out = {axis: value for axis, value in values.items() if axis in ('tools', 'thinking')}
            return out

        return agent_transcript.view_settings({'thinking': 'hide'},
            defaults.get('view') if isinstance(defaults, dict) else None, legacy_axes(defaults), own, legacy_axes(own))

    def effective_view(self, rid, target=None):
        # Layouts and profile documents are observed atomically, not fetched one
        # at a time. The entries event republishes after any concurrent change.
        with self.ext.cache_lock:
            entries = dict(self.ext.entries)
            standalone = self.view_of(rid, entries)
        return placed_settings(entries, target or view(rid), standalone)

    def presentation_of(self, rid):
        """Fixed declaration defaults; nearest explicit Stack bindings resolve locally."""
        own = self.ext.value(VIEW_PANE + rid)
        # Only a generic values record declares an active own profile. Legacy
        # records not adopted (or restored by Undo) keep using global defaults;
        # their old fields stay available for an explicit settings edit.
        has_profile = isinstance(own, dict) and 'values' in own
        key = VIEW_PANE + rid if has_profile else VIEW_DEFAULTS
        return {"profile": VIEW_PROFILE, "axes": VIEW_AXES, "defaults": dict(VIEW_AXIS_DEFAULTS), "settings": key}

    def stack_view_context(self, args):
        """Recognize modern and legacy tab-fallback contexts without choosing an occurrence.

        The collections command revalidates layout/version and resolves the nearest
        profile. Missing/ambiguous context is never replaced with a first view match.
        """
        context = args.get("context")
        if context is None:
            context = {}
        if not isinstance(context, dict):
            raise VqroError("invalid occurrence context; choose the view again", "conflict")
        occurrence = context.get("occurrence")
        if context.get("stack_id") or "stack_path" in context or (isinstance(occurrence, dict) and occurrence.get("entries")):
            return True
        path = context.get("path")
        layout = context.get("layout")
        if isinstance(layout, str) and path is not None:
            if not isinstance(path, list) or len(path) > 32 or any(type(i) is not int or i < 0 for i in path):
                raise VqroError("invalid occurrence path; choose the view again", "conflict")
            root = self.ext.value("layout/" + layout)
            for length in range(len(path) + 1):
                try:
                    node = node_at(root, path[:length])
                except (KeyError, IndexError, TypeError):
                    node = None
                if not isinstance(node, dict):
                    raise VqroError("occurrence changed; choose the view again", "conflict")
                if node.get("presentation") == "stack":
                    return True
            return False  # an explicitly identified standalone occurrence
        rid = args.get("resource", context.get("resource"))
        candidates = {context["view"]} if isinstance(context.get("view"), str) else set()
        if isinstance(rid, str):
            candidates.add(view(rid))
            candidates.update(key[5:] for key, entry in self.ext.entries.items()
                              if key.startswith("view/") and isinstance(entry.get("value"), dict)
                              and entry["value"].get("resource") == rid)

        def stacked(node):
            if not isinstance(node, dict):
                return False
            if node.get("presentation") == "stack" and candidates.intersection(views_in(node)):
                return True
            return any(stacked(child) for child in node.get("children", [])) or any(
                stacked(tab.get("node")) for tab in node.get("tabs", []) if isinstance(tab, dict))

        # A view/resource-only legacy invocation may name several occurrences. Let
        # collections show its picker; never edit the first matching child's source.
        return any(stacked(entry.get("value")) for key, entry in self.ext.entries.items() if key.startswith("layout/"))

    def set_view(self, args):
        """agents.view {resource, set, value}: one view setting of this agent pane (a workspace setting, so it is
        undoable). `set` is thinking|tools|system (show|summary|hide),
        density, sender (toggles that sender),
        summary (toggles a summary field), or defaults (this pane's settings become the default for new panes)."""
        if self.stack_view_context(args):
            return self.ext.invoke("collections.agent_view", {"context": args.get("context") or {}})
        r = self.agent(args, inspect=True)
        rid, what, value = r["id"], args.get("set"), args.get("value")
        current = self.view_of(rid)
        if what in agent_transcript.KINDS and rid not in self.conversations:
            raise VqroError(f"{label(r.get('name') or rid)} doesn't stream its conversation, so there is nothing to show or "
                            "hide here", "unsupported")
        if what in agent_transcript.KINDS and value == "cycle":
            modes = VIEW_AXES.get(what, agent_transcript.MODES)
            change = {what: modes[(modes.index(current[what]) + 1) % len(modes)] if current[what] in modes else modes[0]}
        elif what in agent_transcript.KINDS and value in agent_transcript.MODES:
            change = {what: value}
        elif what == "density" and value in ("detailed", "compact"):
            change = {"density": value}  # old cached controls may write it; rendering ignores it
        elif what == "sender" and isinstance(value, str):
            hidden = [k for k in current["hidden_senders"] if k != value] + ([] if value in current["hidden_senders"] else [value])
            change = {"hidden_senders": hidden}
        elif what == "summary" and value in agent_transcript.SUMMARY_FIELDS:
            fields = current["summary"]
            change = {"summary": [f for f in fields if f != value] + ([] if value in fields else [value])}
        elif what == "defaults":
            key, entry = VIEW_DEFAULTS, {"view": {k: v for k, v in current.items() if k != "hidden_senders"},
                                         "values": view_axes(current)}
            self.ext.retrying(lambda: self.ext.apply([{"op": "set", "key": key, "value": entry, "expect": self.ext.version(key)}],
                                                     "agents: default view for agent panes"))
            return {"ok": True}
        else:
            raise VqroError("unknown view setting; nothing changed", "invalid")
        key = VIEW_PANE + rid

        def write():
            own = self.ext.value(key) if isinstance(self.ext.value(key), dict) else {}
            values = own.get("values") if isinstance(own.get("values"), dict) else {}
            values = {**values, **view_axes({**current, **change})}
            # Cached legacy controls can still select old summary/hide modes. They
            # must not leave a contradictory newer axis shadowing that saved value.
            for axis in ("tools", "thinking"):
                if axis in change and change[axis] not in VIEW_AXES[axis]:
                    values.pop(axis, None)
            return self.ext.apply([{"op": "set", "key": key, "value": {**own, **change, "values": values}, "expect": self.ext.version(key)}],
                                  "agents: agent pane view")
        self.ext.retrying(write)
        return {"ok": True}

    def view_rows(self, rid, view, seen):
        """The pane's view filters: show/summary/hide, senders and summary fields."""
        def row(text, what, options):
            return {"text": text, "command": "agents.view", "args": {"resource": rid, "set": what}, "options": options}
        hidden = view["hidden_senders"]
        axes = {kind: VIEW_AXES.get(kind, agent_transcript.MODES) for kind in agent_transcript.KINDS}
        return [
            *presentation_rows(view, axes, 'agents.view', {'resource': rid}),
            row("Senders: All" if not set(hidden) & set(seen) else f"Senders: {len(set(hidden) & set(seen))} hidden", "sender",
                [{"label": ("hidden: " if key in hidden else "shown: ") + name, "value": key} for key, name in seen.items()]
                or [{"label": "no senders yet", "value": ""}]),
            dict(row("Summary…", "summary",
                     [{"label": ("✓ " if f in view["summary"] else "  ") + f, "value": f} for f in agent_transcript.SUMMARY_FIELDS]),
                 detail=", ".join(view["summary"]) or "title only"),
            {"text": "Make these the default for agent panes", "command": "agents.view", "args": {"resource": rid, "set": "defaults"}}]

    def gear_panel(self, r):
        """The ⚙ popup (the human, relay-11: everything but the conversation and the message box lives here): the view
        filters, then this agent's settings, its bridge terminal and Stop (also in the pane menu, D15)."""
        rid = r["id"]
        items = [{"type": "header", "text": "View", "style": "heading"}]
        c = self.conversations.get(rid)
        if c is not None:
            with c.lock:
                attribution = self.send_queue.transcript_attribution(r, c.view.entities) if self.stream_current(c, r) else {}
                seen = agent_transcript.senders(c.view.entities, agent_transcript.Names(
                    self.ext.resources, rid, self.ext.owner(), attribution=attribution))
            items += self.view_rows(rid, self.view_of(rid), seen)
            effective, conflicts, count = self.effective_view(rid)
            if conflicts:
                items.append({'type': 'text', 'style': 'dim', 'wrap': True,
                              'text': 'Shared view has disagreeing occurrences (' + str(count) + '): ' +
                                      ', '.join(axis + '=' + effective[axis] for axis in conflicts) +
                                      '. One publication uses Show > Summary > Hide.'})
        else:
            items.append({"type": "text", "style": "dim", "text": "This agent doesn't stream its conversation."})
        if getattr(self, 'unrepaired_view_modes', 0):
            items.append({'type': 'text', 'style': 'dim', 'wrap': True,
                          'text': str(self.unrepaired_view_modes) + ' saved view-mode conflicts lack retained adoption proof; '
                                  'current visible choices were kept. Choose Summary again to change them.'})
        items.append({"type": "header", "text": "Agent", "style": "heading"})
        if self.has_settings(r) and r.get("available"):
            items.append({"text": "Agent settings…", "command": "agents.config", "args": {"resource": rid}})
        elif agent_session.reported(r):
            items.append(agent_session.settings_row(r))
        items.append({"type": "text", "style": "dim", "wrap": True, "text": COMPOSER_COMMAND_HELP})
        auto_help = {"id": "auto-help", "type": "text", "style": "dim", "wrap": True,
                     "text": COMPOSER_AUTO_HELP, "expanded": False,
                     "children": [{"text": "Technical details", "expanded": False, "children": auto_words()['technical']}]}
        modes = self.modes(r)
        queue = agent_facts(r).get("queue")
        delivery = [auto_help] + [{"id": "delivery-mode-" + mode, "type": "text", "style": "dim", "wrap": True,
                     "text": delivery_words(mode, descriptor)['summary'], "expanded": False,
                     "children": [{"text": "Technical details", "expanded": False,
                                   "children": delivery_words(mode, descriptor)['technical']}]}
                    for mode, descriptor in modes.items()]
        delivery.append({'text': 'Technical details', 'expanded': False, 'children': [
            {'id': 'send-retention', 'type': 'text', 'style': 'dim', 'wrap': True, 'text': RETENTION_NOTE}]})
        items.append({'text': 'Message queue…', 'command': 'agents.send_queue', 'args': {'resource': rid}})
        if isinstance(queue, list) and queue:  # Native diagnostics, not human-composer submissions.
            held = [q for q in queue[:64] if isinstance(q, dict)]
            noun = 'message' if len(queue) == 1 else 'messages'
            delivery.append({"id": "queue", "text": f"{len(queue)} {noun} waiting in {plain(str(r.get('name') or rid))}", "style": "dim",
                          "children": [{"type": "text", "style": "muted", "text": head(plain(f"{delivery_label(q['mode'], modes.get(q['mode'], {})) if q.get('mode') else 'Waiting'}: {q.get('preview') or ''}"), 300)}
                                       for q in held], "expanded": False,
                          "menu": [{"label": "Clear agent's queue", "command": "agents.clear_queue", "args": {"resource": rid}}]
                                  if self.supported(r, "clear_queue") else []})
        items.append({'id': 'delivery-details', 'text': 'Delivery details', 'expanded': False, 'children': delivery})
        usage_note = agent_transcript.usage_note(agent_facts(r))
        if usage_note:
            items.append({'id': 'usage-details', 'text': 'Usage details', 'expanded': False, 'children': [usage_note]})
        host = self.ext.resources.get(r.get("host"))
        if host and host.get("kind") == "terminal":
            items.append({"text": "Bridge terminal (" + label(host.get("name") or host["id"], 60) + ")", "command": "agents.pane",
                          "args": {"resource": rid, "value": "bridge"}})
        if self.can_stop(r):
            items.append({"text": "Restart agent…", "command": "agents.restart", "args": {"resource": rid}})
            items.append({"text": "Stop agent…", "style": "warn", "command": "agents.stop", "args": {"resource": rid}})
        return selected_panel({"title": label(r.get("name") or "Agent") + " " + rid, "requires": ["menu"], "items": items})

    def pane_menu(self, args):
        """agents.pane {resource}: open the ⚙ popup; {value: bridge}: show the agent's bridge terminal (from it)."""
        if args.get("value") != "bridge" and self.stack_view_context(args):
            return self.ext.invoke("collections.agent_view", {"context": args.get("context") or {}})
        # This is derived UI: the event-fed caches already supply its facts. A full workspace
        # snapshot also copies every live transcript, making a small popup scale with all agents.
        # Actions selected here validate their target again in their own command handlers.
        if args.get("value") == "bridge":
            self.ext.fresh()
        try:
            r = self.agent(args, inspect=True)
        except VqroError:
            if args.get("value") == "bridge":
                raise
            # A just-created resource may not have reached the event cache yet.
            self.ext.fresh()
            r = self.agent(args, inspect=True)
        if args.get("value") == "bridge":
            host = self.ext.resources.get(r.get("host"))
            if not host or host.get("kind") != "terminal":
                raise VqroError("this agent has no bridge terminal", "not_found")
            result = self.ext.invoke("tabs.show", {"resource": host["id"]})
            return {**(result if isinstance(result, dict) else {}), "client": {"close": True}}
        target = "agents-pane-" + r["id"]
        with self.lock:
            self.open_pane.add(r["id"])
            content = self.gear_panel(r)
            self.publish(target, content)
            self.published_pane[r["id"]] = content
        return {"client": {"popup": {"view": target, "width": 60}}}

    def tools_panel(self, r, run_id):
        """The ⊞ Table popup of one turn's tools (mockup Screen C), from the conversation as it is now."""
        c = self.conversations.get(r["id"])
        session = agent_facts(r).get("session") if isinstance(agent_facts(r).get("session"), dict) else {}
        title = "Tools · " + label(r.get("name") or "Agent") + " " + r["id"] + " · this turn"
        if c is None:
            return {"title": title, "items": [{"type": "text", "style": "dim", "text": "This agent doesn't stream its conversation."}]}
        cwd = session.get("cwd") if isinstance(session.get("cwd"), str) else None
        with c.lock:
            _, runs, available = agent_transcript.table_context(agent_work.transcript_entities(c.view.entities), r["id"], cwd)
            run = runs.get(run_id, [])
            epoch = c.view.epoch
        return selected_panel(agent_transcript.tools_table(run, title, cwd, resource=r["id"], available=available, epoch=epoch))

    def tools_table(self, args):
        """agents.tools {resource, run}: open the turn's tools table (republished while open, like the ⚙ popup)."""
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        run = args.get("run")
        if not isinstance(run, str) or not run or len(run) > 256:
            raise VqroError("which turn? (run: its first tool id)", "invalid")
        row = args.get("row")
        if row is not None and (not isinstance(row, str) or not row or len(row) > 512):
            raise VqroError("row must be a nonempty row id (at most 512 characters)", "invalid")
        target = "agents-tools-" + r["id"]
        with self.lock:
            self.open_tools[r["id"]] = run
            content = self.tools_panel(r, run)
            self.publish(target, content)
            self.published_tools[r["id"]] = content
        present = {item.get("id") for item in content.get("items", [])}
        return {"client": {"popup": {"view": target, "width": 120, **({"reveal": row} if row in present and row is not None else {})}}}

    def tool_output_panel(self, r, tool, epoch):
        c = self.conversations.get(r['id'])
        missing = {'title': 'Tool output', 'items': [{'type': 'text', 'style': 'dim',
            'text': 'This tool output is no longer in the retained conversation. Nothing was run.'}]}
        if c is None:
            return missing
        with c.lock:
            if c.view.epoch != epoch:
                return missing
            current_epoch = agent_facts(r).get('epoch')
            if not isinstance(current_epoch, str) or not current_epoch:
                return {'title': 'Tool output', 'items': [{'type': 'text', 'style': 'dim',
                    'text': 'Current session is unavailable. Nothing was run.'}]}
            if current_epoch != epoch:
                return {'title': 'Tool output', 'items': [{'type': 'text', 'style': 'dim',
                    'text': 'This output is from an earlier session. Nothing was run.'}]}
            value = c.view.entities.get(('tool', tool), (None, None))[1]
            if not isinstance(value, dict):
                return missing
            return agent_transcript.tool_payload(value)

    def tool_output(self, args):
        """Read only the exact clicked stream epoch/tool; never invoke the tool or native agent."""
        self.ext.fresh()
        expected = args.get('resource')
        if not isinstance(expected, str) or not expected:
            raise VqroError('tool output needs its exact resource selection', 'invalid')
        # Resolve the CURRENT pane binding without the explicit-row bypass, then
        # compare it with the recorded selection instead of retargeting the tool.
        r = self.agent(dict(args, selected_resource=None), inspect=True)
        if r['id'] != expected:
            raise VqroError('this pane now shows another agent; reopen its tool output', 'conflict')
        tool, epoch = args.get('tool'), args.get('epoch')
        if (not isinstance(tool, str) or not tool or len(tool) > 512 or
                not isinstance(epoch, str) or not epoch or len(epoch) > 512):
            raise VqroError('tool output needs a tool id and stream epoch', 'invalid')
        target = 'agents-tool-output-' + r['id']
        with self.lock:
            self.open_tool_output[r['id']] = (tool, epoch)
            content = self.tool_output_panel(r, tool, epoch)
            self.publish(target, content)
            self.published_tool_output[r['id']] = content
        return {'client': {'popup': {'view': target, 'width': 120}}}

    def thinking_pager(self, r, conversation):
        saved = self.table_pages.get(r["id"])
        if saved is None or saved[0] != conversation.view.epoch:
            saved = (conversation.view.epoch, agent_transcript.TablePager(r["id"]))
            self.table_pages[r["id"]] = saved
        return saved[1]

    def thinking_detail(self, args):
        """Existing lazy_children callback. Reads retained records only; never calls the native runtime."""
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        message, stamp = args.get("message"), args.get("stamp")
        opened, page, popup = args.get("open", True), args.get("page", 0), args.get("popup", False)
        if (not isinstance(message, str) or not message or len(message) > 256 or
                not isinstance(stamp, str) or len(stamp) != 64 or type(opened) is not bool or
                type(popup) is not bool or type(page) is not int or not 0 <= page < 4096):
            raise VqroError("thinking detail needs its exact message/stamp and a bounded page", "invalid")
        # SDK author is the core-resolved immediate caller connection (the callback's caller alias),
        # not an identity asserted in args. A pane-menu and its Thinking popup keep this identity.
        caller = self.ext.caller() or {}
        author = caller.get("author")
        if not isinstance(author, str) or not author or len(author.encode()) > 256:
            raise VqroError("Thinking detail needs a core-resolved caller connection", "unsupported")
        client = hashlib.sha256(author.encode()).hexdigest()
        with self.lock:
            conversation = self.conversations.get(r["id"])
            if conversation is None:
                raise VqroError("this thinking is no longer retained here", "not_found")
            with conversation.lock:
                epoch = agent_facts(r).get("epoch")
                if conversation.view.epoch is None or isinstance(epoch, str) and epoch != conversation.view.epoch:
                    raise VqroError("the thinking stream changed; reopen it", "conflict")
                record = conversation.view.entities.get(("message", message))
                if record is None or not isinstance(record[1], dict):
                    raise VqroError("this thinking is no longer retained here", "not_found")
                value = record[1]
                if agent_transcript.thinking_stamp(value) != stamp:
                    raise VqroError("this thinking changed; reopen it", "conflict")
                scope = value.get("child")
                turns, _ = agent_transcript.thinking_turns(agent_work.transcript_entities(conversation.view.entities, scope))
                run = next((run for run, steps in turns.items() if any(eid == message for eid, _ in steps)), None)
                if run is None:
                    raise VqroError("this thinking is no longer retained here", "not_found")
                pager = self.thinking_pager(r, conversation)
                if not pager.thinking_toggle(message, stamp, client, opened, page, popup):
                    raise VqroError("too many Thinking detail viewers; close another detail and reopen", "overloaded")
                if popup:
                    self.thinking_scopes[r["id"]] = scope
                    self.open_thinking[r["id"]] = run
            self.publish_panel(r)
        return {"client": {"popup": {"view": "agents-thinking-" + r["id"], "width": 120, "reveal": "th:" + message}}} if popup else {}

    def thinking_panel(self, r, run_id):
        """The Thinking popup uses the same retained conversation and table component as Activity."""
        conversation = self.conversations.get(r["id"])
        steps, available = [], {}
        facts = agent_facts(r)
        session = facts.get("session") if isinstance(facts.get("session"), dict) else {}
        cwd = session.get("cwd") if isinstance(session.get("cwd"), str) else None
        if conversation is not None:
            with conversation.lock:
                scope = self.thinking_scopes.get(r["id"])
                turns, _, available = agent_transcript.table_context(agent_work.transcript_entities(conversation.view.entities, scope), r["id"], cwd)
                pager = self.thinking_pager(r, conversation)
                steps = [(eid, pager.thinking_value(eid, value, popup=True)) for eid, value in turns.get(run_id, [])]
        return selected_panel(agent_transcript.thinking_table(steps, "Thinking · " + label(r.get("name") or "Agent") + " " + r["id"],
                                                             resource=r["id"], available=available))

    def thinking_table(self, args):
        """agents.thinking {resource, run}: one turn's live, read-only Thinking table."""
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        run = args.get("run")
        if not isinstance(run, str) or not run or len(run) > 256:
            raise VqroError("which turn? (run: its first thinking message id)", "invalid")
        row = args.get("row")
        if row is not None and (not isinstance(row, str) or not row or len(row) > 512):
            raise VqroError("row must be a nonempty row id (at most 512 characters)", "invalid")
        target = "agents-thinking-" + r["id"]
        with self.lock:
            self.open_thinking[r["id"]] = run
            self.thinking_scopes.pop(r["id"], None)
            content = self.thinking_panel(r, run)
            self.publish(target, content)
            self.published_thinking[r["id"]] = content
        present = {item.get("id") for item in content.get("items", [])}
        return {"client": {"popup": {"view": target, "width": 120, **({"reveal": row} if row in present and row is not None else {})}}}

    def startup_panel(self, r, category):
        """A retained category's ordinary table/detail popup; never invokes the native runtime."""
        conversation = self.conversations.get(r["id"])
        value, stale = None, False
        if conversation is not None:
            with conversation.lock:
                value = conversation.view.entities.get(("startup", "current"), (None, None))[1]
                stale = not self.view_ready(conversation, r)
                target = 'agents-startup-' + category + '-' + r['id']
                key = (r['id'], target)
                saved = self.table_pages.get(key)
                if saved is None or saved[0] != conversation.view.epoch:
                    saved = (conversation.view.epoch, agent_transcript.TablePager(r['id'], target))
                    self.table_pages[key] = saved
                content = agent_transcript.startup_table(value, category, "Start-up · " + label(r.get("name") or r["id"]),
                                                        pager=saved[1])
        else:
            content = agent_transcript.startup_table(None, category)
        if category != "identity":
            content["toolbar"] = content.get('toolbar', []) + [{"text": "Full start-up details and sources…", "command": "agents.startup",
                                   "args": {"resource": r["id"], "category": "identity"}}]
        else:
            content["toolbar"] = [{"text": title + "…", "command": "agents.startup",
                                   "args": {"resource": r["id"], "category": key}}
                                  for key, title in agent_transcript.STARTUP_CATEGORIES.items()]
        if stale:
            content["items"].insert(0, {"type": "text", "style": "warn", "text": "Retained start-up details may be stale; waiting for valid reconstruction on this stream."})
        return selected_panel(content)

    def startup(self, args):
        """agents.startup {resource, category}: the Activity table mechanism, for native facts."""
        category = args.get("category")
        if category not in (*agent_transcript.STARTUP_CATEGORIES, "identity"):
            raise VqroError("unknown start-up category; nothing opened", "invalid")
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        target = "agents-startup-" + category + "-" + r["id"]
        with self.lock:
            self.open_startup.setdefault(r["id"], set()).add(category)
            content = self.startup_panel(r, category)
            self.publish(target, content)
            self.published_startup[(r["id"], category)] = content
        return {"client": {"popup": {"view": target, "width": 120}}}

    def compaction_presentation(self, r):
        """Current applied native observations only; retained command phases are never activity authority."""
        empty = {'active': False, 'delivery': None, 'before': None, 'after': None}
        c = self.conversations.get(r['id'])
        if c is None or r.get('stale') or agent_facts(r).get('lifecycle') != 'live':
            return empty
        with c.lock:
            if not self.stream_current(c, r):
                return empty
            notices = [value for (kind, _), (_, value) in c.view.entities.items()
                       if kind == 'notice' and isinstance(value, dict) and isinstance(value.get('native'), dict)
                       and value.get('historical') is not True and value.get('display_hint') == 'status'
                       and value['native'].get('kind') == 'compaction']
            if len(notices) > 1:
                return empty  # No native ordering witness between independent notices.
            latest = notices[0] if notices else {}
            active = (latest.get('native', {}).get('type') in ('compaction_start', 'auto_compaction_start')
                      and agent_facts(r).get('state') == 'running')
            result = dict(empty, active=active)
            if active or notices:
                # Native notices have no operation link to a retained command result. Do not
                # guess ordering/ownership or resurrect its estimate after another native compact.
                return result
            for record in reversed(list(self.send_queue.records.values())):
                if record['resource'] != r['id'] or record.get('command') != 'compact' or not self.send_queue.matches(record, r):
                    continue
                # A newer pending/unknown compact cannot revive an older successful estimate.
                if not self.send_queue.command_ok(record):
                    return result
                control = c.view.entities.get(('_control', record.get('operation')), (None, None))[1]
                if (not isinstance(control, dict) or control.get('command') != 'compact'
                        or control.get('source_epoch') != agent_facts(r).get('epoch')
                        or control.get('native_success') is not True or control.get('value_evidence') == 'unknown'):
                    return result
                native = control.get('native') if isinstance(control.get('native'), dict) else {}
                report = native.get('result') if not native.get('incomplete') and isinstance(native.get('result'), dict) else {}
                def count(key):
                    value = report.get(key)
                    return value if type(value) is int and 0 <= value < 2 ** 53 else None
                return dict(result, delivery=record['delivery'], before=count('tokensBefore'), after=count('estimatedTokensAfter'))
        return empty

    def frame(self, r):
        """The pane's frame: name · folder as the title, the live state at its right end (feature-free fallback: the
        plain title). Only what the agent reports; nothing guessed."""
        name = label(r.get("name") or r.get("title") or "Agent") + " " + r["id"]
        session = agent_facts(r).get("session") if isinstance(agent_facts(r).get("session"), dict) else {}
        folder = session.get("cwd") if isinstance(session.get("cwd"), str) and session["cwd"] else None
        folder = agent_transcript.home_short(folder) if folder else None
        blocked = availability_label(r)
        state = blocked or status(r)
        requests = bool(self.requests_v0(r) if self.v0(r, "respond") else None)
        waiting = bool(blocked) or state == "blocked" or requests
        if ended(r) or agent_facts(r).get("lifecycle") == "ended":
            style = "dim"
        elif not r.get("available") or agent_facts(r).get("lifecycle") not in (None, "live") or state in ("error", "failed", "turn failed", "unavailable"):
            style, state = "error", "unavailable" if not r.get("available") else state
        elif waiting:
            style = "warn"
            if requests and not blocked:
                state = "needs answer"
        elif state in ("idle", "available", "settled"):
            style = "ok"
        else:
            style = "accent" if state in ("running", "working") else "dim"
        if not waiting and self.compaction_presentation(r)['active']:
            state, style = 'Compacting', 'accent'
        transform = agent_facts(r).get("input_transform")
        note = []
        if isinstance(transform, dict) and transform.get("state") == "may":
            names = agent_transcript.transform_names(transform.get("names"))
            # Unknown hooks do not identify any extension as an input rewriter (Pi's command inventory
            # only proves those extensions loaded). Keep named native hook evidence from other runtimes.
            if names != "extensions (unknown which)":
                if transform.get("names_complete") is not True:
                    names += " and others"
                note = ["Extensions can rewrite your messages before the model sees them: " + names]
        return {"title": " · ".join([name] + ([head(plain(folder), 80)] if folder else []) + note),
                "title_right": "● " + state, "title_right_style": style}

    def request_presentation(self, r, waiting):
        configured = self.ext.value(REQUEST_ROUTES + r['id'])
        if configured is None or configured == {'route': 'human'}:
            return True, None
        if not isinstance(configured, dict) or configured.get('route') not in ('human', 'coordinator', 'both'):
            return True, 'Invalid request route; human fallback'
        if configured['route'] == 'human':
            return True, None
        route = self.ext.live.get('coord-requests-' + r['id'])
        keys = {request_key(r, question) for question in waiting}
        projected = route.get('request_keys') if isinstance(route, dict) else None
        if (not isinstance(projected, list) or any(not isinstance(key, str) for key in projected)
                or route.get('version') != self.ext.version(REQUEST_ROUTES + r['id'])
                or None in keys or keys != set(projected)):
            return True, 'Request routing unavailable or catching up; human fallback'
        return route.get('human') is not False, route.get('fallback_reason')

    def composer_row_id(self, r, stream_epoch):
        """Draft identity follows the evidenced target, not revisions or display facts.

        Reuse the normal resource observation identity. A changed session, provider
        incarnation or native stream epoch retires this composer declaration; clients
        must retain any old draft copy-only instead of moving it to the new target.
        """
        target = resource_identity(r, self.ext.entries, getattr(self.ext, 'epoch', None))
        target['stream_epoch'] = stream_epoch
        encoded = json.dumps(target, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
        return 'compose:' + hashlib.sha256(encoded).hexdigest()

    def bottom_rows(self, r, target=None):
        """Pinned under the conversation (feature `pin`; otherwise simply last): what the runtime holds, what waits
        for you, the composer. The facts line follows."""
        rid, name = r["id"], plain(str(r.get("name") or r["id"]))
        target = target or view(rid)
        pager = self.queue_pages.setdefault((rid, target), agent_transcript.TablePager(rid, target))
        pager.begin()
        if not hasattr(pager, 'queue_observation'):
            pager.queue_observation = {}
        matched = agent_native_queue.matches(r, agent_facts(r), self.send_queue.records.values(), pager.queue_observation)
        native = agent_native_queue.rows(r, agent_facts(r), pager, can_clear=self.supported(r, 'clear_queue'),
                                         matched=matched, owner=self.ext.owner(), max_items=None, resources=self.ext.resources)
        native_visible = any(child.get('id', '').startswith('native-item:')
                             for group in native for child in group.get('children', []))
        groups = self.send_queue.rows(rid, self.modes(r), section='pinned', pager=pager,
                                      manage_pager=False, native_items_visible=native_visible,
                                      matched_deliveries={record['delivery'] for record in matched.values()}, owner=self.ext.owner())
        feedback = self.send_queue.rows(rid, self.modes(r), section='feedback', pager=pager)
        pager.finish()
        self.schedule_queue_retirement()
        statuses = self.send_queue.status_rows(rid)
        unobserved_name = native[0].pop('_unobserved', None) if native else None
        # Reports are History, never a second count or native occurrence. The header has one hint.
        had_reports = any(row.get('id') == 'send-reports' for row in groups)
        groups = [row for row in groups if row.get('id') != 'send-reports']
        history = {'text': 'History', 'command': 'agents.send_queue', 'args': {'resource': rid, 'all': True}}
        if native and unobserved_name is not None:
            native[0]['actions'] = [dict(history)]
            native[0]['menu'] = [dict(history, label='History')]
        compact_ids = {'send:' + record.get('row_id', record['delivery']) for record in self.send_queue.records.values()
                       if record['resource'] == rid and record.get('command') == 'compact'}
        local = next((row for row in groups if row.get('id') == 'send-queue'), None)
        if local and not any(child.get('id', '').startswith('send:') and child.get('id') not in compact_ids
                             for child in local.get('children', [])):
            groups = [row for row in groups if row is not local]
            local = None  # /compact alone is activity, not an empty Queue 0 wrapper.
        if native_visible or local:
            # One table of independent observed/local entries, not deduplicated
            # work. Earlier positive reports are outside this waiting count.
            local_count = local.pop('_waiting_count', 0) if local else 0
            count = local_count + (len(agent_facts(r)['queue']) if native_visible else 0)
            local_only = bool(local and not isinstance(agent_facts(r).get('queue'), list))
            if native and not native_visible:
                local_only = True  # stale/incomplete/over-cap is not a usable total
            children, menus, actions = [], [], []
            if native:
                if native_visible:
                    children.extend(native[0]['children'])
                menus.extend(native[0].get('menu', []))
            if local:
                for child in local['children']:
                    if child.get('table_header') or child.get('id') in compact_ids:
                        continue
                    children.append(child)
                menus.extend(local.get('menu', []))
                actions.extend(local.get('actions', []))
            # Older-untracked counters stay in History. Presentation never evicts or clears records.
            children = [row for row in children if row.get('id') not in ('send-reports', 'send-native-queue', 'send-gap')]
            count = (len(agent_facts(r)['queue']) if native_visible else 0) + sum(
                row.get('id', '').startswith('send:') for row in children)
            known_queue = isinstance(agent_facts(r).get('queue'), list) and not local_only
            if len(children) > 5:
                older, children = children[:-5], children[-5:]
                # Keep the fold bounded: older local lines open the existing full-message view,
                # rather than duplicating every action/choice/detail tree in this status strip.
                records = {'send:' + record.get('row_id', record['delivery']): record
                           for record in self.send_queue.records.values() if record['resource'] == rid}
                folded = []
                for row in older:
                    record = records.get(row.get('id'))
                    if record is not None:
                        row = {key: value for key, value in row.items()
                               if key in ('id', 'type', 'text', 'style', 'wrap', 'focusable')}
                        row.update(command='agents.send_queue', args={'resource': rid, 'delivery': record['delivery']})
                    folded.append(row)
                children.append({'id': 'send-queue-more', 'text': f'{len(older)} more queued',
                                 'style': 'dim', 'expanded': False, 'children': folded})
            combined = {'id': 'send-queue', 'type': 'header', 'focusable': False, 'pin': 'bottom', 'expanded': True,
                        'text': f'Queue {count}' if known_queue else 'Queue unknown',
                        **({'hint': 'Queue not reported. See History.'} if not known_queue else
                           {'hint': 'Some may repeat your earlier sends.'} if had_reports else {}),
                        'children': children, 'child_table': {'columns': copy.deepcopy(CONCISE_COLUMNS)},
                        'menu': menus + [dict(history, label='History')], 'actions': actions + [dict(history)]}
            groups = [row for row in groups if row is not local and row.get('id') != 'send-reports']
            native = [combined]
        # /compact is activity and one settled report, never a queued message or a timer's No answer row.
        feedback = [row for row in feedback if row.get('id') not in compact_ids or any(
            record.get('command') == 'compact' and self.send_queue.command_settled(record)
            and record.get('stage') != 'unknown' and row.get('id') == 'send:' + record.get('row_id', record['delivery'])
            for record in self.send_queue.records.values())]
        compaction = self.compaction_presentation(r)
        for row in feedback:
            if compaction['delivery'] and row.get('id') == 'send:' + compaction['delivery']:
                text = 'Compacted'
                if compaction['before'] is not None and compaction['after'] is not None:
                    text += ' · ' + agent_transcript.amount(compaction['before']) + ' → ~' + agent_transcript.amount(compaction['after'])
                detail = {'text': 'Details', 'command': 'agents.send_queue',
                          'args': {'resource': rid, 'delivery': compaction['delivery']}}
                row.update(text=text, icon=status_icon('done'), icon_style='ok', style='dim', expanded=False, children=[], actions=[detail])
                row['menu'] = row.get('menu', []) + [dict(detail, label='Details')]
                for key in ('columns', 'column_styles', 'column_sort'):
                    row.pop(key, None)
        rows = feedback + statuses + native + groups
        waiting = self.requests_v0(r) if self.v0(r, "respond") else None
        human, fallback = self.request_presentation(r, waiting) if waiting else (False, None)
        # Exactly one waiting row; non-transcript panels also select it by id.
        if waiting and not human:
            route = self.ext.live.get('coord-requests-' + rid) or {}
            coordinator = label(plain(str(route.get('coordinator') or 'the recorded coordinator')), 120)
            rows.append({'id': 'waiting', 'pin': 'bottom', 'style': 'warn',
                         'text': f'⚠ {name} is waiting for {coordinator}',
                         'description': 'Request routed to the coordinator; manual Control remains available'})
        if waiting and human:
            more = f" (and {len(waiting) - 1} more)" if len(waiting) > 1 else ""
            rows.append({"id": "waiting", "pin": "bottom", "style": "warn", "command": "agents.answer", "args": {"resource": rid},
                         "text": f"⚠ {name} is waiting for your answer: " + head(plain(str(waiting[0].get("title") or waiting[0]["request"])), 160) + more,
                         "description": (str(fallback) + ' · ' if fallback else '') + "Enter: answer…",
                         # Answer stays in the pane (button/Enter), never in a right-click menu.
                         "actions": [{"text": "Answer…", "command": "agents.answer", "args": {"resource": rid}}]})
        # The pane's one settings button, ⚙ (agents.pane: view filters, agent settings, bridge terminal, stop). The
        # user's icon set draws it (a bare "⚙" is ambiguous width: its highlight came out uneven).
        gear = {"text": "", "icon": {"name": "settings", "text": "⚙"}, "style": "control", "icon_style": "control", "command": "agents.pane", "args": {"resource": rid}}
        modes = self.modes(r)
        composing = bool(modes and r.get("available") and not ended(r))
        if composing:
            inventory_rev, _, _, inventory_epoch, _ = self.invocation_inventory(r)
            # admit stays available to agents and the API (agents.send mode admit), not as a chip for the human (mockup).
            options = [delivery_option('auto', {})] + [
                {**delivery_option(m, modes[m]), 'label': mode_label(m, modes[m])}
                for m in modes if m not in ("start", "admit")]
            rows.append({"type": "composer", "id": self.composer_row_id(r, inventory_epoch), "pin": "bottom", "text": "Message " + name,
                         "command": "agents.compose", "args": {"resource": rid, "caps_rev": caps(r).get("rev"),
                                                                   "inventory_rev": inventory_rev,
                                                                   "inventory_epoch": inventory_epoch},
                         "placeholder": f"Message {name}…", "rows": COMPOSER_ROWS, "max_bytes": 65536, "submit": "Enter",
                         "autofocus": True, "clear_on_submit": True, "requires": ["composer"], "send_button": False,  # Enter sends (the human, relay-11)
                         # One input-settings button (the human, relay-11): the delivery mode now, more input options later.
                         # Then the pane's ⚙ (the human, 17:00: no top bar; the settings button at the bottom).
                         "controls": [{"type": "select", "arg": "mode", "text": "Send option", "value": "auto", "options": options,
                                       "options_title": "When to send"},
                                      {"type": "button", **gear}],
                         "fallback": {"text": f"Message {name}…", "command": "agents.compose",
                                      "args": {"resource": rid, "mode": "auto", "caps_rev": caps(r).get("rev"),
                                               "inventory_rev": inventory_rev,
                                               "inventory_epoch": inventory_epoch}, "input": "Message", "multiline": True}})
        # Clients without composer buttons (or a pane with no message box) get the ⚙ as a one-chip row at the bottom.
        rows.append({"type": "chips", "id": "gear", "pin": "bottom", "text": "Pane options", "chips": [gear],
                     **({"requires_absent": ["composer_buttons"]} if composing else {})})
        return rows

    def table_page(self, args):
        """Shared view navigation only; never reads from or sends input to the native runtime."""
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        group, direction = args.get("group"), args.get("direction")
        if not isinstance(group, str) or not group or len(group) > 512 or direction not in ("prev", "next", "latest"):
            raise VqroError("table page needs a group and prev, next or latest direction", "invalid")
        with self.lock:
            if group in ('send-queue', 'send-native-queue', 'send-command-feedback'):
                target = args.get('view', view(r['id']))
                if not isinstance(target, str):
                    raise VqroError('the queue view is no longer available', 'invalid')
                if target != view(r['id']):
                    binding = self.ext.value('view/' + target) or {}
                    if binding.get('agent_binding') is not True or binding.get('resource') != r['id']:
                        raise VqroError('the queue view is no longer bound to this agent', 'conflict')
                pager = self.queue_pages.get((r['id'], target))
                if pager is None or group not in pager.state:
                    raise VqroError('the queue is no longer in this view', 'not_found')
                pager.move(group, direction)
                self.publish_panel(r)
                return {}
            conversation = self.conversations.get(r["id"])
            if conversation is None:
                raise VqroError("the conversation is no longer retained", "not_found")
            with conversation.lock:
                target = args.get('view', view(r['id']))
                category = group[len('startup:'):] if group.startswith('startup:') else None
                startup_popup = (category in self.open_startup.get(r['id'], ())
                                 and target == 'agents-startup-' + str(category) + '-' + r['id'])
                if category is not None and not startup_popup:
                    raise VqroError('the startup inventory is no longer open in this view', 'conflict')
                if target != view(r['id']) and not startup_popup:
                    binding = self.ext.value('view/' + str(target)) or {}
                    if binding.get('agent_binding') is not True or binding.get('resource') != r['id']:
                        raise VqroError('the table view is no longer bound to this agent', 'conflict')
                page_key = r['id'] if target == view(r['id']) else (r['id'], target)
                saved = self.table_pages.get(page_key)
                if saved is None or saved[0] != conversation.view.epoch:
                    raise VqroError("the table belongs to an earlier stream; reopen it", "conflict")
                if group not in saved[1].state:
                    raise VqroError("the table is no longer in this view", "not_found")
                saved[1].move(group, direction)
            self.publish_panel(r)
        return {}

    def conversation_rows(self, r, presentation=False, settings=None, target=None):
        """The agent's conversation as rows, or None when it has no item stream (today's panel stays)."""
        c = self.conversations.get(r["id"])
        if c is None:
            return None
        with c.lock:
            attribution = self.send_queue.transcript_attribution(r, c.view.entities) if self.stream_current(c, r) else {}
            names = agent_transcript.Names(self.ext.resources, r["id"], self.ext.owner(), attribution=attribution)
            notes = []
            if c.incompatible or c.rejections:
                notes.append({"type": "text", "style": "warn", "text": incompatible_note(c)})
            if c.view.dropped or c.view.window['unshown'] or any(
                    key in c.view.window['timeline'] for key in c.view.window['clipped']):
                notes.append(dict(agent_transcript.HISTORY_GAP))
            if c.view.epoch is None:
                return [dict(row, **({"essential": True} if row.get('style') in ('warn', 'error') else
                                     {"group": agent_transcript.COVERAGE_GROUP})) if presentation else row for row in notes] + [
                    {"type": "text", "style": "dim", "text": "Loading the conversation…"}]
            refresh = {'command': 'agents.refresh_history', 'args': {'resource': r['id']},
                       'actions': [{'text': 'Refresh history', 'command': 'agents.refresh_history', 'args': {'resource': r['id']}}]}
            if not self.stream_current(c, r):
                notes.append({'type': 'text', 'style': 'warn', 'text':
                              'Conversation updates are not confirmed. Refresh history to reconnect.', **refresh})
            elif not c.view.inventory_complete:
                notes.append({'type': 'text', 'style': 'warn', 'text':
                              'Some agent controls are unavailable because their details did not fit. Refresh history to try again.',
                              **refresh})
            session = agent_facts(r).get("session") if isinstance(agent_facts(r).get("session"), dict) else {}
            live = agent_transcript.notice_rows(c.notices, names.agent_name(r["id"]))
            if presentation:
                # This typed native-notice stream belongs to conversation history,
                # unlike the current state/binding notes assembled separately above/below.
                for row in live:
                    if not row.get('essential') and row.get('group') != agent_transcript.COVERAGE_GROUP:
                        row['group'] = 'agent-output'
            alias = target if target and target != view(r['id']) else None
            page_key = (r['id'], alias) if alias else r['id']
            saved = self.table_pages.get(page_key)
            if saved is None or saved[0] != c.view.epoch:
                saved = (c.view.epoch, agent_transcript.TablePager(r['id'], alias))
                self.table_pages[page_key] = saved
            if presentation:
                notes = [dict(row, **({'essential': True} if row.get('style') in ('warn', 'error') else
                                     {'group': agent_transcript.COVERAGE_GROUP})) for row in notes]
            out = notes + agent_transcript.rows(agent_work.transcript_entities(c.view.entities), names, c.view.coverage, settings or self.view_of(r["id"]),
                                                session.get("cwd") if isinstance(session.get("cwd"), str) else None, pager=saved[1],
                                                presentation=presentation,
                                                thinking_state=self.thinking_pager(r, c) if alias else saved[1], epoch=c.view.epoch) + live
            out += agent_work.work_rows(c.view.entities, r["id"])
            testing = (self.ext.entries.get('extension/test-unit') or {}).get('value')
            if isinstance(testing, dict) and testing.get('enabled', True) is True:
                out += agent_transcript.status_rows(c.view.entities, r['id'])
            gap_seen, unique = False, []
            for row in out:
                if row.get('id') == agent_transcript.HISTORY_GAP['id']:
                    if gap_seen:
                        continue
                    gap_seen = True
                unique.append(row)
            out = unique
        if c.stream is None and r.get("available") is not False and not c.incompatible:  # stopped: the note says so
            out.append({"type": "text", "style": "dim", "text": "Reconnecting to the conversation…"})
        return out or [{"type": "text", "style": "dim", "text":
                        "No conversation from this agent yet" if c.view.coverage == 'all_retained' else "No messages available."}]

    def provider_caps(self, resource):
        caps = self.ext.providers.get(resource.get("provider"), {}).get("capabilities", {})
        return caps if isinstance(caps, dict) else {}

    def v0(self, resource, op):
        """The provider declares the agent v0 op (`agent.send`, `agent.interrupt`, ...)."""
        return isinstance(self.provider_caps(resource).get("agent."+op), dict)

    def endpoint(self, resource, op):
        """This agent's own declaration of a v0 op (`data.agent.caps`), or None. The provider's declaration is only
        the upper bound (agent v0 section 2.4): an op absent here is unsupported on this agent, never sent as legacy."""
        value = caps(resource).get("agent."+op)
        return value if self.v0(resource, op) and isinstance(value, dict) else None

    def host_kill(self, r):
        """The agent's live host terminal, when its provider declares terminal.kill; else None."""
        host = host_of(self.ext.resources, r)
        if host is None or ended(host):
            return None
        declared = self.ext.providers.get(host.get("provider"), {}).get("capabilities", {})
        return host if isinstance(declared, dict) and isinstance(declared.get("terminal.kill"), dict) else None

    def can_stop(self, r):
        return not ended(r) and (self.host_kill(r) is not None or self.endpoint(r, "stop") is not None)

    def served(self, hid):
        """Every known agent the host terminal serves, as shown in the stop confirmation."""
        return sorted(a["id"] for a in self.ext.resources.values() if a.get("kind") == "agent" and a.get("host") == hid
                      and not ended(a))

    def modes(self, resource):
        """Delivery modes this agent declares in its own caps, in a fixed order; {} for legacy agents."""
        declared = (self.endpoint(resource, "send") or {}).get("modes")
        declared = declared if isinstance(declared, dict) else {}
        return {m: declared[m] for m in MODE_ORDER if isinstance(declared.get(m), dict)}

    def supported(self, resource, op):
        if op in V0_OP and self.v0(resource, V0_OP[op]):
            declared = self.endpoint(resource, V0_OP[op])
            if declared is None:
                return False
            if op in V0_MODE:
                return V0_MODE[op] in self.modes(resource) or (op == "prompt" and bool(self.modes(resource)))
            if op == "clear_queue":
                actions = declared.get("actions")
                return isinstance(actions, list) and "clear" in actions
            return True
        return isinstance(self.provider_caps(resource).get("agent."+op), dict)

    def pane_menu_flags(self, r):
        """Native applicability travels with the panel, never through per-turn workspace writes."""
        facts = agent_facts(r)
        available = r.get("available") is True and not ended(r) and facts.get("lifecycle") != "ended"
        # Legacy runtimes also publish data.agent config/commands; choose facts by the declared op,
        # not by that object's presence (the same dispatch rule as the action handler).
        if self.v0(r, "interrupt"):
            incomplete = facts.get("incomplete") if isinstance(facts.get("incomplete"), list) else []
            working = (facts.get("lifecycle") == "live" and facts.get("state") == "running"
                       and not any(field in incomplete for field in ("state", "lifecycle")))
        else:
            legacy = r.get("status") if isinstance(r.get("status"), dict) else {}
            working = legacy.get("state") in ("working", "running")
        if self.v0(r, "queue"):
            queue = facts.get("queue")
            queued = isinstance(queue, list) and any(isinstance(item, dict) and isinstance(item.get("mode"), str)
                                                    and bool(item["mode"]) for item in queue)
        else:
            queues = data(r).get("queues")
            queued = isinstance(queues, dict) and any(isinstance(queues.get(key), list)
                and any(isinstance(item, str) for item in queues[key]) for key in ("steering", "follow_up"))
        completion=facts.get("completion") or {};status=r.get("status") or {}
        return {"agent_error": available and facts.get("state")=="idle" and isinstance(completion,dict)
                               and completion.get("reason")=="error",
                "agent_app": status.get("app") if isinstance(status,dict) and isinstance(status.get("app"),str) else None,
                "agent_working": available and working and self.supported(r, "abort"),
                "agent_queued": available and queued and self.supported(r, "clear_queue"),
                # Core resources declare availability as a boolean, exactly the Forget handler's guard.
                "agent_forgettable": r.get("available") is False,
                **self.notice_flags(r)}

    def notice_flags(self, resource):
        notice = parent_notice(self.ext, resource)
        return {'notify_parent_on': bool(notice and notice['enabled']),
                'notify_parent_off': bool(notice and not notice['enabled'])}

    def current_signature(self):
        return tuple(sorted((r["id"], tuple(op for op in EFFECTS if self.supported(r, op)), tuple(self.modes(r)),
                             self.has_settings(r), self.can_stop(r))
                            for r in self.ext.resources.values() if r.get("kind") == "agent"))

    def customization_rows(self, r):
        conversation = self.conversations.get(r["id"])
        if conversation is None:
            return []
        with conversation.lock:
            startup = conversation.view.entities.get(("startup", "current"), (None, None))[1]
            if not isinstance(startup, dict):
                return []
            inventory = {k: v for k, v in startup.items() if k in (
                "skills", "skills_scope", "prompts", "commands", "plugins", "mcp", "extensions", "sources", "incomplete")}
            row = agent_transcript.startup_row(inventory, hint=False)
        rows = row.get("children", []) if row else []
        if rows and not self.invocation_inventory(r)[4]:
            rows = [{"type": "text", "style": "warn", "text": "Retained customization inventory may be stale; explicit invocations wait for valid reconstruction on this stream."}] + rows
        return rows

    def has_settings(self, r):
        return bool(agent_session.reported(r) or parent_notice(self.ext, r) or self.customization_rows(r)
                    or agent_model_settings.catalogue_unreported(r)
                    or (self.supported(r, "configure") and advertised(r, "config"))
                    or (self.supported(r, "command") and advertised(r, "commands")))

    def guarded(self, fn):
        def command(args):
            try:
                return fn(args)
            except VqroError as error:
                if (not self.ext.script_mode() and not (error.data or {}).get('queue_entry')
                        and not (error.data or {}).get('caller_refusal')):
                    self.optional_notice(label(f"Agents: {error} ({error.kind}); no automatic retry."), "warn" if error.kind in ("timeout", "indeterminate") else "error")
                raise
        return command

    def agent(self, args, op=None, inspect=False):
        context = context_fields(args)
        rid = args.get("resource") or context.get("resource")
        if rid is not None and not isinstance(rid, str):
            raise VqroError("invalid resource: expected an agent resource id", "invalid")
        target = context.get('view')
        # Only a producer's displayed-resource marker denotes an explicit selection.
        # Popup ids and origin ids can legally equal any publicly bound pane id.
        selected_row = bool(args.get('resource') and args.get('selected_resource') == args['resource'])
        if isinstance(target, str) and target and not selected_row:
            key = 'view/' + target
            cached = self.ext.value(key) or {}
            entry = self.ext.vqro.call('workspace.get', {'key': key})
            current = (entry or {}).get('value') or {}
            def bound(value):
                return (isinstance(value, dict) and value.get('owner') == 'agents'
                        and value.get('kind') == 'panel' and any(field in value for field in
                            ('resource', 'agent_binding', 'publication_paused')))
            canonical = target.startswith('agents-r') and target[len('agents-r'):].isdigit()
            if bound(cached) or bound(current) or canonical or context.get('resource_kind') == 'agent':
                if (not bound(current) or current.get('publication_paused') is True
                        or not isinstance(current.get('resource'), str) or not current['resource']):
                    raise VqroError('current agent view binding is unavailable; nothing sent', 'unavailable')
                # Persisted CURRENT presentation wins over baked menu args and captured context.
                rid = current['resource']
        if not rid:
            raise VqroError("missing resource or context.resource: choose an agent pane or pass its resource id", "invalid")
        resource = self.ext.resources.get(rid)
        if not resource or resource.get("kind") != "agent":
            raise VqroError(f"agent resource {rid!r} is no longer available; select an agent again", "conflict")
        if not inspect and rid in getattr(getattr(self, 'restarts', None), 'blocked', set()):
            raise VqroError('Agent is restarting; local input and queue controls are closed.', 'busy')
        if not inspect and (not resource.get("available", False) or resource.get("state") != "live"):
            raise VqroError("agent is unavailable; nothing sent", "unavailable")
        if op and not self.supported(resource, op):
            raise VqroError("agent provider does not declare agent."+op+"; nothing sent", "unsupported")
        return resource

    def show(self, args):
        from vqro_placement import prepare
        args = prepare(self.ext, args)  # refuse script popup placement before declaring/publishing views
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        c = self.conversations.get(r["id"])
        if c is not None and c.incompatible:  # showing the agent again retries an incompatible conversation
            with c.lock:
                self.renew(c, r["id"])
            self.wake(r["id"], reattach=True)
        self.ext.contribute(self.declarations([r]))
        self.publish_panel(r)
        from vqro_placement import forwarded
        result = self.ext.invoke("tabs.show", dict(forwarded(args), view=view(r['id']), title=label(r.get('name') or 'Agent')+' '+r['id']))
        return {"resource": r["id"], "view": view(r["id"]), "tab": result,
                **({'replaced': result['replaced']} if 'replaced' in result else {}),
                "client": dict(result.get('client') or {}, **({} if (result.get('client') or {}).get('popup') else {'close': True}))}

    def refresh_history(self, args):
        """Request a new reported snapshot, not a native history RPC, prompt, restart or resend."""
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        if not r.get('available') or r.get('state') != 'live':
            raise VqroError('Agent is unavailable; history was not refreshed.', 'unavailable')
        c = self.conversations.get(r['id'])
        if c is None:
            raise VqroError('This agent does not report a conversation stream.', 'unsupported')
        with c.lock:
            old, c.stream = c.stream, None
            c.generation += 1  # late callbacks from the closed attachment have no authority
            c.view.stream_ended()
            c.reconstruction_ready = c.reconstruction_clean = False
            c.compatible_again()
            fresh, c.clamped, c.declared = self.fresh_view(r['id'])
            for field in ('max_record_bytes', 'max_entities', 'max_entity_bytes'):
                setattr(c.view, field, getattr(fresh, field))
            # Retained display stays labelled until this attachment installs a valid replacement snapshot.
        try:
            if old is not None:
                self.ext.close_stream(old)  # never hold c.lock across a synchronous SDK call
        finally:
            self.wake(r['id'], reattach=True)
        self.publish_panel(r)
        return {'resource': r['id'], 'requested': 'reported_history', 'native_input': 'none'}

    def reload_saved_history(self, args):
        """Provider's read-only bounded file projection; never a native context reload."""
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        if not any(row.get('name') == 'reload_saved_history' for row in advertised(r, 'commands')):
            raise VqroError('This agent does not offer a read-only saved-history view reload.', 'unsupported')
        native = {**self.v0_args(r), 'name': 'reload_saved_history'}
        epoch = agent_facts(r).get('epoch')
        if isinstance(epoch, str):
            native['epoch'] = epoch
        result = self.invoke_agent({'resource': r['id'], 'op': 'agent.command', 'args': native})
        return {'resource': r['id'], 'requested': 'saved_history_view', 'outcome': result.get('outcome', 'unknown'),
                'view_only': True, 'native_context': 'unchanged', 'send_fence': 'unchanged', 'result': result}

    def write_binding(self, target, value, expected, *, preconditions=None):
        key = 'view/' + target
        fences = {'preconditions': preconditions} if preconditions is not None else {}
        result = self.ext.apply([{'op': 'set', 'key': key, 'value': value, 'expect': expected}],
                                'agents: bind presentation', **fences)
        version = next((row.get('version') for row in result.get('changes', []) if row['key'] == key),
                       self.ext.version(key))
        if version and self.ext.version(key) <= version:
            self.ext.entries[key] = {'version': version, 'value': value}
        return version

    def bind(self, args):
        """Generic same-view binding; no layout edits, spawn, input or gate changes."""
        self.ext.fresh()
        target = args.get('view')
        entry = self.ext.value('view/' + str(target))
        if not isinstance(entry, dict) or entry.get('kind') != 'panel' or entry.get('owner') != 'agents':
            raise VqroError('Bind requires an existing agents panel', 'invalid')
        expected = args.get('expect', self.ext.version('view/' + target))
        if type(expected) is not int or expected != self.ext.version('view/' + target):
            raise VqroError('Agent view binding changed', 'conflict')
        fences = {}
        if 'preconditions' in args:
            if not isinstance(args['preconditions'], list):
                raise VqroError('Agent binding preconditions must be workspace version fences', 'invalid')
            fences['preconditions'] = args['preconditions']
        if args.get('resource') is None:
            value = dict(entry, publication_paused=True)
            version = self.write_binding(target, value, expected, **fences)
            try:
                self.publish(target, None)
            except VqroError as error:
                if error.kind != 'conflict':
                    raise  # another author already owns the released panel
            self.published_aliases.pop(target, None)
            return {'view': target, 'resource': None, 'bound': False, 'version': version}
        resource = self.agent({'resource': args.get('resource')}, inspect=True)
        notices = args.get('notice_items', [])
        if not isinstance(notices, list) or len(notices) > 4 or any(not isinstance(item, dict) for item in notices) \
                or len(json.dumps(notices).encode()) > 4096:
            raise VqroError('Agent binding notices must be at most four items and 4 KiB', 'invalid')
        value = dict(entry, resource=resource['id'], agent_binding=True, publication_paused=False,
                     agent_notice=json.loads(json.dumps(notices)))
        version = self.write_binding(target, value, expected, **fences)
        self.published_aliases.pop(target, None)
        self.publish_panel(resource)
        return {'view': target, 'resource': resource['id'], 'bound': True, 'version': version}

    @staticmethod
    def stream_current(c, r):
        """A clean cut on this live attachment, matching the agent's epoch; caller holds the view lock.

        Positive message/receipt evidence does not require an exhaustive control inventory.
        Missing inventory still fences native controls through view_ready.
        """
        epoch = c.view.epoch
        reported_epoch = agent_facts(r).get("epoch")
        return bool(c.reconstruction_ready and epoch is not None and not c.view.broken
                    and not c.view.snapshot_pending and c.stream is not None
                    and r.get("available") and r.get("state") == "live"
                    and (reported_epoch is None or reported_epoch == epoch))

    @staticmethod
    def view_ready(c, r):
        """Fresh, complete native inventory for controls and child display; caller holds the view lock."""
        return c.view.inventory_complete and Agents.stream_current(c, r)

    def child_snapshot(self, r):
        c = self.conversations.get(r["id"])
        if c is None:
            return {}, False, None
        with c.lock:
            return dict(c.view.entities), self.view_ready(c, r), c.view.coverage

    def child_panel(self, r, child):
        entities, ready, coverage = self.child_snapshot(r)
        value = entities.get(("child", child), (None, {}))[1]
        value = value if isinstance(value, dict) else {}
        name = agent_work.shown(value.get("name")) or "Child " + label(child)
        rows = [{"type": "text", "style": "dim", "text": "Read-only child view; Esc returns. Requests use the parent agent's existing controls."}]
        if value:
            state = (agent_work.shown(value.get("status")) or "not reported") + agent_work.partial(value)
            rows.append({"type": "text", "style": "dim", "text": "Reported child status: " + state})
            if isinstance(value.get("usage"), dict) and value["usage"]:
                usage = agent_transcript.facts_footer({"usage": value["usage"]}, "Reported child usage")
                usage.pop("pin", None)
                rows.append(usage)
        if not ready:
            rows.append({"type": "text", "style": "warn", "text": "Retained child activity may be stale; waiting for valid reconstruction."})
        if not value and child not in agent_work.scoped_ids(entities):
            return {"title": name, "items": rows + [{"type": "text", "text": "Child no longer reported; nothing sent.", "style": "warn"}]}
        if not value:
            rows.append({"type": "text", "style": "dim", "text": "Child metadata not reported; showing explicitly tagged activity only."})
        elif value.get("items") != "scoped":
            rows.append({"type": "text", "style": "warn", "text": "Child no longer reports a scoped view; this is retained tagged activity. Open the current view from the parent."})
        resources = dict(self.ext.resources)
        resources[r["id"]] = dict(r, name=name)
        names = agent_transcript.Names(resources, r["id"], self.ext.owner())
        transcript = agent_work.transcript_entities(entities, child)
        # The parent resource supplies naming only, never this child's foreground state. A native running
        # child needs confirmed own timeline evidence; missing/stale metadata or an empty scope stays unmarked.
        child_active = (ready and value.get("items") == "scoped" and value.get("status") == "running"
                        and value.get("incomplete") is not True and any(
                            kind in ("message", "tool") and type(item.get("position")) is int
                            for (kind, _), (_, item) in transcript.items()))
        conversation = self.conversations.get(r["id"])
        details = self.thinking_pager(r, conversation) if conversation is not None else None
        activity = agent_transcript.rows(transcript, names, coverage, self.view_of(r["id"]), turn_active=child_active,
                                         thinking_state=details)
        # Scoped tools remain inline; the parent's turn-table command has no child-scope contract.
        def inline_only(items):
            for item in items:
                for key in ("actions", "menu"):
                    if isinstance(item.get(key), list):
                        item[key] = [entry for entry in item[key] if entry.get("command") not in ("agents.tools", "agents.thinking")]
                if isinstance(item.get("column_actions"), list):
                    for index, cell in enumerate(item["column_actions"]):
                        choices = cell if isinstance(cell, list) else [cell] if isinstance(cell, dict) else []
                        kept = [action for action in choices if action.get("command") not in ("agents.tools", "agents.thinking")]
                        item["column_actions"][index] = (kept if isinstance(cell, list) else kept[0]) if kept else None
                        if not kept and index < len(item.get("column_styles", [])):
                            item["column_styles"][index] = "dim"
                if isinstance(item.get("children"), list):
                    inline_only(item["children"])
                fallback = item.get("fallback")
                if isinstance(fallback, list):
                    inline_only(fallback)
                elif isinstance(fallback, dict):
                    inline_only([fallback])
        inline_only(activity)
        rows += activity
        for (kind, eid), (_, request) in entities.items():
            if kind == "request" and isinstance(request, dict) and request.get("child") == child:
                rows.append({"type": "text", "style": "warn", "text": "Request: " + label(request.get("title") or eid)})
        rows += agent_work.work_rows(entities, r["id"], scope=child)
        return selected_panel({"title": name + " · scoped child", "follow": True, "search": True, "items": rows})

    def child_view(self, args):
        """Observe native child scope; opening a view confers no parent/child control authority."""
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        child = args.get("child")
        if not isinstance(child, str) or not child or len(child.encode()) > 256:
            raise VqroError("choose a reported child", "invalid")
        entities, _, _ = self.child_snapshot(r)
        value = entities.get(("child", child), (None, {}))[1]
        value = value if isinstance(value, dict) else {}
        if value.get("items") == "endpoint":
            endpoint = self.ext.resources.get(value.get("endpoint")) if isinstance(value.get("endpoint"), str) else None
            if endpoint is None or endpoint.get("kind") != "agent" or endpoint["id"] == r["id"]:
                raise VqroError("child endpoint view is not available; nothing sent", "unavailable")
            return self.show({"resource": endpoint["id"]})
        if value.get("items") != "scoped" and not (not value and child in agent_work.scoped_ids(entities)):
            raise VqroError("this child reports no scoped or endpoint view", "unsupported")
        self.open_children[r["id"]] = child
        target = "agents-children-" + r["id"]
        self.publish(target, self.child_panel(r, child))
        return {"client": {"popup": {"view": target, "width": 120}}}

    def stop(self, args):
        # Close owns consent for auto; unlike the standalone Stop command it must never open a popup.
        if args.get("how") != "auto":
            return self.stop_confirmed(args)
        try:
            if args.get("confirm") is not True:
                raise VqroError("close must confirm stopping the agent", "invalid")
            result = self.stop_confirmed(args)
            if result.get("outcome") not in ("accepted", "observed"):
                raise VqroError("stop outcome " + str(result.get("outcome", "unknown")) +
                                "; check the agent before trying again", "unknown")
            return result
        except VqroError as error:
            uncertain = error.kind in ("unknown", "timeout") or (error.data or {}).get("outcome") == "indeterminate"
            prefix = "stop not confirmed: " if uncertain else "not stopped: "
            raise VqroError(prefix + str(error), error.kind, data=error.data, wire_error=error.wire_error) from error

    def stop_effect(self, method, params, auto):
        try:
            result = self.ext.vqro.call(method, params)
        except VqroError as error:
            if not auto:
                raise
            # Kind alone is not evidence: unavailable can mean either side of dispatch.
            data = error.data if isinstance(error.data, dict) else {}
            outcome = "rejected" if data.get("outcome") == "rejected" else "indeterminate"
            evidence = {**data, "outcome": outcome}
            if error.wire_error is not None:
                evidence["wire_error"] = error.wire_error
            raise VqroError(str(error), error.kind, data=evidence, wire_error=error.wire_error) from error
        except (OSError, EOFError) as error:
            if not auto:
                raise
            raise VqroError(str(error), "unavailable", data={"outcome": "indeterminate"}) from error
        if auto and result.get("outcome") not in ("accepted", "observed"):
            outcome = "rejected" if result.get("outcome") == "rejected" else "indeterminate"
            raise VqroError("stop outcome " + str(result.get("outcome", "unknown")), "effect", data={**result, "outcome": outcome})
        return result

    def stop_notice(self, message, style):
        # The effect has already decided the outcome; UI delivery cannot undo it or invite replay.
        try:
            self.ext.notify(message, style)
        except Exception as error:
            try:
                self.ext.log("stop notification failed:", error)
            except Exception:
                pass

    def stop_confirmed(self, args):
        """End an agent, after confirmation: gracefully when it declares agent.stop (agent v0 section 6.7), or by
        killing its host terminal when that terminal's provider declares terminal.kill.

        Each choice is confirmed on what was shown: graceful stop on the caps revision and coverage, host kill on the
        host and every agent it serves. A change re-shows the choice. Only `how: "graceful"` or `"host_kill"` act;
        anything else is refused, and a graceful stop is never escalated to a kill.
        """
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        _stop_authorize(self.ext, [r])
        rid, name = r["id"], label(r.get("name") or "Agent")
        if 'expect_identity' in args:
            expected = args['expect_identity']
            actual = resource_identity(r, self.ext.entries, getattr(self.ext, 'epoch', None))
            if not isinstance(expected, dict) or expected != actual:
                raise VqroError('selected agent/session changed since Stop was shown; nothing sent', 'stale')
        if args.get('confirm') is True and args.get('resource') != rid:
            raise VqroError('agent identity changed since Stop was shown; nothing sent', 'stale')
        how = args.get("how")
        auto = how == "auto"
        if args.get("confirm") is True and how not in ("auto", "graceful", "host_kill"):
            raise VqroError(f"unknown stop action {label(str(how), 40)}; nothing sent", "invalid")
        declared = self.endpoint(r, "stop") if r.get("available") and not ended(r) else None
        host = self.host_kill(r)
        if auto:
            # Select once from fresh facts; a graceful refusal never falls back to killing the host.
            how = "graceful" if declared is not None else "host_kill"
            if host and how == "host_kill":
                provider = self.ext.providers.get(r.get("provider")) or {}
                host_caps = caps(r).get("host")
                if (not isinstance(host_caps, dict) or host_caps.get("endpoints") != "one"
                        or provider.get("role") != "runtime" or provider.get("host") != host["id"]
                        or r.get("host") != host["id"]):
                    raise VqroError("host may serve other agents or lacks a launcher-owned binding; use Stop agent…", "unsupported")
            others = [a for a in self.served(host["id"]) if a != rid] if host and how == "host_kill" else []
            if others:
                raise VqroError("its terminal also runs " + ", ".join(
                    label(self.ext.resources[a].get("name") or a) for a in others), "conflict")
            args = dict(args, caps_rev=caps(r).get("rev"),
                        covers=(declared or {}).get("covers") if isinstance((declared or {}).get("covers"), list) else [],
                        host=host["id"] if host else None, serves=self.served(host["id"]) if host else [])
        if args.get("confirm") is not True:
            return self.stop_popup(r, declared, host, args.get('expect_identity'))
        if how == "graceful":
            if declared is None:
                raise VqroError(f"{name} {rid} declares no graceful stop or is unavailable; nothing sent", "unsupported")
            covers = declared.get("covers") if isinstance(declared.get("covers"), list) else []
            if (args.get("caps_rev"), args.get("covers")) != (caps(r).get("rev"), covers):
                if not auto:
                    self.stop_popup(r, declared, host, args.get('expect_identity'))
                raise VqroError(f"{name} {rid}: what a graceful stop covers changed since you confirmed; confirm again. "
                                "Nothing sent.", "stale")
            native = {"v": 0, "covers": covers, **({"caps_rev": args["caps_rev"]} if type(args.get("caps_rev")) is int else {})}
            _stop_authorize(self.ext, [r])
            current_stop = self.endpoint(self.ext.resources[rid], 'stop')
            if (current_stop is None or caps(self.ext.resources[rid]).get('rev') != args.get('caps_rev')
                    or current_stop.get('covers', []) != covers):
                raise VqroError('graceful stop coverage changed before dispatch; nothing sent', 'stale')
            result = self.stop_effect("resource.invoke", {"resource": rid, "op": "agent.stop", "args": native}, auto)
            outcome = result.get("outcome", "unknown")
            what = {"accepted": "stop accepted; it is ended only when the runtime reports its end",
                    "observed": "the runtime reports it ended"}.get(outcome, outcome+"; watch the agent's status")
            self.stop_notice(label(f"Stop {name} {rid}: {what}"), "ok" if outcome in ("accepted", "observed") else "warn")
            return {**result, "client": {"close": True}}
        if host is None:
            gone = host_of(self.ext.resources, r)
            if gone is not None and ended(gone):
                raise VqroError(f"{name} {rid}: its bridge terminal {gone['id']} has already ended; nothing to stop", "invalid")
            raise VqroError(f"{name} {rid}: its host terminal can't be killed from vqro now; nothing sent.", "unsupported")
        hid = host["id"]
        if args.get("host") != hid or args.get("serves") != self.served(hid):
            if not auto:
                self.stop_popup(r, declared, host, args.get('expect_identity'))
            raise VqroError(f"{name} {rid}: its host terminal or the agents it serves changed since you confirmed; "
                            "confirm again. Nothing sent.", "conflict")
        affected = [r] + [self.ext.resources[other] for other in self.served(hid) if other != rid]
        _stop_authorize(self.ext, affected)
        if (args.get('serves') != self.served(hid)
                or resource_identity(host, self.ext.entries, getattr(self.ext, 'epoch', None))
                != resource_identity(self.ext.resources.get(hid), self.ext.entries, getattr(self.ext, 'epoch', None))):
            raise VqroError('host or served agents changed before Stop; nothing sent', 'stale')
        result = self.stop_effect("resource.kill", {"resource": hid}, auto)
        outcome = result.get("outcome", "unknown")
        if owns_lifecycle(r):
            what = {"accepted": "kill accepted; the agent is removed once its terminal ends",
                    "observed": "terminal ended"}.get(outcome, outcome+"; watch the agent's status")
        else:
            what = outcome+"; the agent's own end is unknown until its runtime reports it"
        self.stop_notice(label(f"Stop {name} {rid}: terminal {hid} {what}"), "ok" if outcome in ("accepted", "observed") else "warn")
        return {**result, "client": {"close": True}}

    def stop_popup(self, r, declared, host, expect_identity=None):
        rid, name = r["id"], label(r.get("name") or "Agent")
        if host is not None:
            served_cut = self.served(host['id'])
            collateral = [self.ext.resources[other] for other in served_cut if other != rid]
            try:
                _stop_authorize(self.ext, collateral)
            except VqroError as error:
                if error.kind not in ('not_authorized', 'stale') or declared is None:
                    raise
                host = None  # only collateral denial may leave a graceful choice
        # Selected-target refusal/staleness must NEVER enter the collateral fallback.
        # This refresh can also change the served set; freeze the host choice afterwards.
        _stop_authorize(self.ext, [r])
        if host is not None and served_cut != self.served(host['id']):
            if declared is None:
                raise VqroError('host served agents changed while Stop was shown; nothing sent', 'stale')
            host = None
        selection = ({'selected_resource': rid, 'expect_identity': expect_identity}
                     if expect_identity is not None else {})
        if declared is None and host is None:
            hid = r.get("host")
            why = ("its provider ("+label(str(r.get("provider")))+") runs it outside any vqro terminal" if not hid
                   else "its bridge terminal "+label(str(hid))+" is not known to vqro, has ended or can't be killed")
            raise VqroError(f"{name} {rid} can't be stopped from vqro: {why}. Stop it where it runs; nothing sent.", "unsupported")
        items = ([{'type': 'text', 'text': 'Session: ' + label(str(expect_identity.get('session') or 'not reported'), 128)}]
                 if isinstance(expect_identity, dict) else [])
        if declared is not None:
            covers = declared.get("covers") if isinstance(declared.get("covers"), list) else []
            what = ", ".join(str(c) for c in covers) if covers else "nothing declared"
            items += [{"type": "text", "text": label(f"Graceful stop asks the runtime to end; it covers: {what}.", 300)},
                      {"text": "Stop "+rid+" gracefully", "style": "warn", "command": "agents.stop",
                       "args": {**selection, "resource": rid, "how": "graceful", "confirm": True, "caps_rev": caps(r).get("rev"),
                                "covers": covers}}]
        if host is not None:
            hid = host["id"]
            program = label(" ".join(str(a) for a in (host.get("argv") or [])[:3]) or host.get("name") or ("default shell" if isinstance(host.get("argv"), list) else "unknown command"), 200)
            served = self.served(hid)
            others = [a for a in served if a != rid]
            if owns_lifecycle(r):
                effect = (f"Killing terminal {hid} ({program}), the agent's bridge, ends the agent's runtime process inside it"
                          + (" and every agent it serves: "+", ".join(served) if others else "")
                          + "; work in progress is interrupted.")
            else:
                effect = (f"Killing terminal {hid} ({program}) ends only this agent's bridge"
                          + (" for "+", ".join(served) if others else "")
                          + ": its runtime runs elsewhere and may continue; its end stays unknown until it reports one.")
            items += [{"type": "text", "text": effect},
                      {"text": "Stop agent "+rid+" (kill terminal "+hid+")", "style": "error", "command": "agents.stop",
                       "args": {**selection, "resource": rid, "how": "host_kill", "host": hid, "serves": served, "confirm": True}}]
        items.append({"type": "text", "style": "warn", "text": "Undo can't bring it back, and nothing is resent. Esc cancels."})
        self.publish("agents-stop-"+rid, selected_panel({"title": "Stop "+name+" "+rid+"?", "items": items}))
        return {"client": {"popup": {"view": "agents-stop-"+rid, "width": 76}}}

    def forget(self, args):
        """Explicit request only: drop an unavailable agent's cached facts (core resource.forget_cached).

        Nothing is sent to the runtime. If its bridge is alive and reconnects later, the agent shows up
        again (possibly under a new id). The core rejects the call if the agent reconnected meanwhile.
        """
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        rid, name = r["id"], label(r.get("name") or "Agent")
        if r.get("available"):
            raise VqroError(f"{name} {rid} is connected; Forget is only for unavailable agents (Stop ends a running one). Nothing changed.", "invalid")
        result = self.ext.vqro.call("resource.forget_cached", {"resource": rid})
        self.ext.notify(label(f"Forgot {name} {rid}: cached facts removed; nothing was sent to its runtime"), "ok")
        return {**result, "client": {"close": True}}

    def invoke_agent(self, params):
        if params.get('op') in ('agent.send', 'agent.prompt', 'agent.steer', 'agent.follow_up'):
            self.ext.fresh()
            agent_saved_session.guard(self.ext.resources.get(params.get('resource')), params['op'])
        restarts = getattr(self, 'restarts', None)
        return restarts.dispatch(params) if restarts is not None else self.ext.vqro.call('resource.invoke', params)

    def effect(self, op, args):
        self.ext.fresh()
        r = self.agent(args, op)
        if op in V0_OP and self.v0(r, V0_OP[op]):
            return self.effect_v0(op, r, args)
        native = {}
        if op in ("prompt", "steer", "follow_up"):
            text = args.get("text")
            if not isinstance(text, str) or not text.strip():
                raise VqroError("message must not be empty", "invalid")
            native["message"] = text
        result = self.invoke_agent({"resource": r["id"], "op": "agent."+op, "args": native})
        self.outcome(op, result)
        return result

    def effect_v0(self, op, r, args):
        """Legacy pane actions on an agent v0 runtime: modes for messages, interrupt, queue clear."""
        if op in V0_MODE:
            text = args.get("text")
            if not isinstance(text, str) or not text.strip():
                raise VqroError("message must not be empty", "invalid")
            mode = V0_MODE[op]
            if op == "prompt" and (busy(r) or mode not in self.modes(r)):
                # Agent v0 section 3.1: no mode falls back to another. A busy agent gets an explicit choice.
                return self.choose_mode(r, text)
            return self.send_mode(r, mode, text)
        if op == "abort":
            result = self.invoke_agent({"resource": r["id"], "op": "agent.interrupt", "args": self.v0_args(r)})
        else:  # clear_queue
            native = {**self.v0_args(r), "action": "clear"}
            if isinstance(agent_facts(r).get("epoch"), str):
                native["epoch"] = agent_facts(r)["epoch"]
            result = self.invoke_agent({"resource": r["id"], "op": "agent.queue", "args": native})
        self.outcome(op, result)
        return result

    @staticmethod
    def v0_args(r):
        """Common agent v0 args: version and, when known, the caps revision the choice was made on."""
        rev = caps(r).get("rev")
        return {"v": 0, **({"caps_rev": rev} if type(rev) is int else {})}

    def send_mode(self, r, mode, text, _timing=None):
        """One agent.send in exactly the chosen, declared mode (agent v0 section 3.2), fenced by the caps revision
        it was chosen on."""
        with self.send_timing.trace(inherited=_timing) as timing:
            return self._send_mode(r, mode, text, timing)

    def send_origin(self):
        """Classify only bound identity: unique agent, otherwise owner, otherwise unknown.

        Agent association uses the same resource principal facts as coordination policy. Owner means the configured
        owner principal acting, through any client, never personhood. Client names and body fields prove no kind;
        missing, shared, delegated or forwarded identity stays unknown. Core binds the actual effect identity.
        """
        caller = self.ext.caller() or {}
        principal = caller.get("principal")
        if (not isinstance(principal, str) or principal in ("", "undeclared", "owner-unset")
                or caller.get("actor") != principal or caller.get("initiator") != principal):
            return {"kind": "unknown"}
        # SDK notification threads replace/remove resources and ordinary entries under this same lock.
        # Copy only immutable identity facts; release before classification or any downstream RPC.
        with self.ext.cache_lock:
            bindings = [(rid, agent_transcript.bound_principal(resource))
                        for rid, resource in self.ext.resources.items() if resource.get("kind") == "agent"]
            owner = self.ext.owner()
        associated = [rid for rid, tag in bindings if tag == principal]
        if len(associated) == 1:
            return {"kind": "agent", "agent": associated[0]}
        if associated:
            return {"kind": "unknown"}
        return {"kind": "owner" if principal == owner else "unknown"}

    def optional_notice(self, text, style):
        """UI reporting is not the effect it describes; never replace a known outcome with its failure."""
        try:
            self.ext.notify(text, style)
        except Exception as error:
            return {'outcome': 'failed', 'kind': str(getattr(error, 'kind', 'internal'))[:64]}
        return None

    def submitting_principal(self):
        principal = (self.ext.caller() or {}).get('principal')
        return principal if isinstance(principal, str) and principal not in ('', 'undeclared', 'owner-unset') else None

    def retained_delivery(self, args):
        """Caller holds self.lock. UUID knowledge is not authority to inspect another submitter's send."""
        rid = args.get('resource') or context_fields(args).get('resource')
        delivery = args.get('delivery')
        if not isinstance(rid, str) or not isinstance(delivery, str):
            raise VqroError('delivery status requires resource and delivery ids', 'invalid')
        record = self.send_queue.get(rid, delivery)
        principal = self.submitting_principal()
        if principal is None or (principal != record.get('principal') and principal != self.ext.owner()):
            # Same response as an absent/pruned id: disclose neither the other caller nor its outcome.
            raise VqroError('delivery status is unknown or no longer retained; do not resend blindly', 'not_found',
                            data={'outcome': 'indeterminate'})
        return record

    def delivery_status(self, args):
        # Exact historical resource/delivery lookup, not rebinding to the current pane. The
        # ordinary receipt observer reconciles this bounded live ledger; no new store or replay.
        with self.lock:
            return self.send_queue.status(self.retained_delivery(args))

    def send_failure(self, record, error, *, caller_refusal=False):
        data = error.data or {}
        # Core/provider outcome=rejected is explicit no-effect evidence; a kind or sent=False alone is not.
        proven = data.get('outcome') == 'rejected'
        if caller_refusal and proven:
            receipt = data.get('receipt')
            positive = ('admitted', 'accepted', 'queued', 'running', 'inserted', 'read', 'completed', 'handled', 'supplied')
            if isinstance(receipt, dict) and receipt.get('stage') in positive:
                self.send_queue.update(record, receipt['stage'])
            receipt_conflict = receipt is not None and (not isinstance(receipt, dict) or (bool(receipt) and (
                receipt.get('stage') != 'rejected' or receipt.get('native') is not None
                or receipt.get('operation') is not None or receipt.get('sent') is True)))
            conflicting = (receipt_conflict or record['stage'] in (*positive, 'dispatched', 'unknown')
                           or record.get('native_outcome') not in (None, 'rejected')
                           or any(scope.get('native') is not None or scope.get('operation') is not None
                                  or scope.get('sent') is True for scope in (data, record)))
            if conflicting:
                # A rejection label cannot erase recorded dispatch/writer/uncertainty evidence.
                # Keep the producer's claim for inspection, but never advertise another send as the next step.
                reported_kind = error.kind
                error.kind = 'indeterminate'
                data = {key: value for key, value in data.items() if key not in ('caller_refusal', 'composer_refusal')}
                data.update(kind='indeterminate', reported_kind=reported_kind, reported_outcome='rejected',
                            outcome='indeterminate', next={'text': 'inspect the original delivery; do not resend.'})
                proven = False
        if (caller_refusal and proven and not record.get('command') and record['stage'] == 'recorded'
                and record.get('native_outcome') is None
                and self.send_queue.records.get(record['delivery']) is record):
            # The caller gets this synchronous refusal. It is not a failed delivery for the recipient.
            # Never discard an admitted/uncertain attempt or a replacement that reused this row.
            del self.send_queue.records[record['delivery']]
            error.data = {**{key: value for key, value in data.items() if key not in ('delivery', 'queue_entry')},
                          'composer_refusal': True, 'caller_refusal': True}
            return
        self.send_queue.update(record, 'rejected' if proven else 'unknown', str(error),
                               error_kind=error.kind if proven else None, error_outcome=data.get('outcome'))
        error.data = {**data, 'delivery': record['delivery'], 'queue_entry': record['delivery']}

    def _send_mode(self, r, mode, text, timing):
        if mode not in self.modes(r):
            raise VqroError("this agent does not declare that delivery mode; nothing sent", "unsupported")
        with timing.held(self.lock):
            queued = self.send_queue.records.get(timing.delivery)
            notify = queued is None
            if queued is None and timing.delivery is not None:
                raise VqroError('this submission was replaced; nothing sent', 'stale',
                                data={'outcome': 'rejected', 'sent': False})
            if queued is None:
                queued = self.send_queue.admit(r, text, 'auto', principal=self.submitting_principal())
                timing.delivery = queued['delivery']
            if not self.send_queue.matches(queued, r):
                raise VqroError('not sent: the agent changed', 'stale')
            if queued['mode'] != mode:
                queued['mode'] = mode
                self.send_queue.touch(queued)
        native = {**self.v0_args(r), "mode": mode, "content": [{"type": "text", "text": text}],
                  "delivery": timing.delivery, "correlation": timing.correlation,
                  # Allow the runtime's declared user/attributed rendering. Owner classification is not a human
                  # assertion and does not request bypassing the adapter's provenance/framing rules.
                  "render": ["user", "attributed_user"]}
        if queued is not None:
            if queued.get('epoch') is not None:
                native['epoch'] = queued['epoch']
            if queued.get('session') is not None:
                native['guard'] = {'session': queued['session']}
        caller_refusal = self.ext.script_mode()
        try:
            with timing.stage("invoke"):
                # Identity is core-bound; classification is not a body claim.
                native["origin"] = self.send_origin()
                caller_refusal = caller_refusal or native['origin'].get('kind') == 'agent'
                with timing.held(self.lock):
                    if queued is not None and 'dispatched_ms' not in queued:
                        queued['dispatched_ms'] = time.time_ns() // 1_000_000
                        self.send_queue.touch(queued)
                result = self.invoke_agent({"resource": r["id"], "op": "agent.send", "args": native})
                reply_data = result.get('data') if isinstance(result.get('data'), dict) else {}
                if caller_refusal and result.get('outcome') == 'rejected':
                    failure = result.get('error') or {}
                    raise VqroError(failure.get('message', 'the agent refused the message'),
                                    failure.get('kind', 'invalid'), data={**reply_data, 'outcome': 'rejected'})
        except VqroError as error:
            with timing.held(self.lock):
                self.send_failure(queued, error, caller_refusal=caller_refusal)
            if (error.data or {}).get('outcome') == 'rejected' and error.kind == 'busy' and mode == 'start':
                # Choose only currently declared alternatives; unknown readiness is not proof of active work.
                current = self.ext.resources.get(r['id'], r)
                facts = agent_facts(current)
                incomplete = facts.get('incomplete', [])
                working = (facts.get('lifecycle') == 'live' and facts.get('state') == 'working'
                           and isinstance(incomplete, list) and not any(key in incomplete for key in ('state', 'lifecycle')))
                reason = 'the agent is busy' if working else 'the agent has not confirmed it is ready'
                if str(error) == 'native configuration change is unresolved':
                    next_text = 'wait for the agent’s settings change to finish, then send again'
                elif self.auto_mode(current) == 'settle':
                    next_text = reason + ' — send with mode "auto" for after its current work'
                elif (self.modes(current).get('boundary', {}).get('point') == 'tool_boundary'
                      and self.modes(current)['boundary'].get('busy') != 'reject'):
                    next_text = reason + ' — send with mode "boundary" for after the current step'
                else:
                    next_text = 'wait until the agent reports ready, then send with mode "auto"'
                error.data = {**error.data, 'next': error.data.get('next') or {'text': next_text}}
            raise
        outcome = result.get("outcome", "unknown")
        receipt = (result.get("data") or {}).get("receipt") if isinstance(result.get("data"), dict) else None
        stage = receipt.get("stage") if isinstance(receipt, dict) else None
        evidence = mode_evidence(mode, self.modes(r)[mode], stage)
        with timing.held(self.lock):
            self.send_queue.note_outcome(queued, outcome)
            self.send_queue.update(queued, stage or ('admitted' if outcome in ('accepted', 'observed') else
                                   'rejected' if outcome == 'rejected' else
                                   'dispatched' if outcome == 'dispatched' else 'unknown'))
        notification = None
        with timing.stage("notify"):
            if notify:
                notification = self.optional_notice(send_words(queued, r.get('name') or 'The agent')['summary'],
                                "ok" if outcome in ("accepted", "observed") else "warn")
                if notification:
                    with timing.held(self.lock):
                        queued['notification'] = notification
                        self.send_queue.touch(queued)
        return {**result, 'delivery': timing.delivery,
                **({'notification': notification} if notification else {}),
                "delivery_evidence": evidence, "client": {"close": True}}

    def choose_mode(self, r, text=None):
        """Popup of the modes this agent declares; the human picks one. Nothing is sent until then."""
        rid, modes = r["id"], self.modes(r)
        if not modes:
            raise VqroError("this agent declares no delivery modes; nothing sent", "unsupported")
        target = "agents-send-"+rid
        items = [{"type": "text", "text": "Choose when the agent should read this message:"}]
        for mode, descriptor in modes.items():
            row = {"text": mode_label(mode, descriptor), "hint": delivery_option(mode, descriptor)['hint'],
                   "command": "agents.send", "description": delivery_words(mode, descriptor)['summary'],
                   "args": {"resource": rid, "mode": mode, "caps_rev": caps(r).get("rev")}}
            if mode == "admit":
                row["description"] = "The agent decides when to read it."
            if text is None:
                row["input"] = "Message"
            else:
                row["args"]["text"] = text
            if mode == "start" and busy(r) and descriptor.get("busy") == "reject":
                row["description"] = "This needs the agent to be ready; it will not wait."
            items.append(row)
        self.publish(target, selected_panel({"title": "Send to "+label(r.get("name") or "Agent")+" "+rid, "requires": ["menu", "input"],
                                  "items": items}))
        return {"client": {"popup": {"view": target, "width": 76}}}

    def invocation_inventory(self, r):
        """Revision fence for a displayed composer: native commands plus retained startup identity."""
        commands = advertised(r, "commands")
        epoch, rev, startup, ready = None, None, {}, False
        conversation = self.conversations.get(r["id"])
        if conversation is not None:
            with conversation.lock:
                epoch = conversation.view.epoch
                ready = self.view_ready(conversation, r)
                rev, startup = conversation.view.entities.get(("startup", "current"), (None, {}))
        resource_epoch = agent_facts(r).get("epoch")
        stamp = hashlib.sha256(json.dumps([epoch, resource_epoch, ready, rev, commands], sort_keys=True).encode()).hexdigest()
        return stamp, commands, startup if isinstance(startup, dict) else {}, epoch, ready

    def compose(self, args):
        """Publish admission before invoking; the bridge, not a detached extension thread, owns native waiting."""
        if 'delivery' in args:
            return self.delivery_status(args)
        local = self.sessions.local(args)
        if local is not None:
            return local
        with self.send_timing.trace(args) as timing:
            # Capture the displayed recipient and admit its identity fences before any refresh.
            # A refresh may rebind this view to another agent with identical native pins.
            with timing.stage('inventory'):
                r = self.agent(args, 'send')
            # Local syntax/capability refusals belong at the input, before queue admission.
            self.compose_preflight(args, r, timing)
            with timing.held(self.lock):
                target = args.get('_input_panel') or context_fields(args).get('view') or view(r['id'])
                composer = self.composer_row_id(r, self.invocation_inventory(r)[3])
                replacing = None
                if 'replace_delivery' in args:
                    _, replacing = self.queued_submission(dict(args, delivery=args['replace_delivery']))
                    self.require_editable(replacing, resend=True)
                    target, composer = replacing['panel'], replacing['composer']
                record = self.send_queue.admit(r, args.get('text'), args.get('mode'), panel=target, composer=composer,
                                              principal=self.submitting_principal(), replace=replacing)
                for rid in self.send_queue.pruned_resources:
                    if rid != r['id'] and rid in self.ext.resources:
                        self.publish_panel(self.ext.resources[rid])
                self.send_queue.pruned_resources.clear()
                if args.get('_choose') is True and args.get('mode') != 'auto':
                    self.send_queue.update(record, 'choosing')
                    self.queue_mode_picker(r, record)
                    self.publish_panel(r)
                    return {'delivery': record['delivery'], 'outcome': 'recorded',
                            'client': {'popup': {'view': 'agents-send-' + r['id']}}}
                self.publish_panel(r)
            return self.compose_record(args, r, record, _timing=timing)

    def compose_record(self, args, r, record, _timing=None):
        with self.send_timing.trace(args, inherited=_timing) as timing:
            timing.delivery = record['delivery']
            choice_revision = None
            try:
                result = self._compose(args, timing)
                receipt = (result.get('data') or {}).get('receipt') or {}
                operation = (result.get('data') or {}).get('operation')
                with self.lock:
                    outcome = result.get('outcome')
                    if outcome in ('accepted', 'observed', 'dispatched', 'rejected'):
                        self.send_queue.note_outcome(record, outcome)
                    if result.get('client', {}).get('popup'):
                        self.send_queue.update(record, 'choosing')
                        # Existing chooser settles this same entry, not an untracked send.
                        self.queue_mode_picker(r, record)
                        choice_revision = record['revision']
                    elif result.get('stage') != 'choosing':
                        operation_ok = not operation or self.send_queue.set_operation(record, operation)
                        immediate = record.get('command') and not operation and result.get('outcome') == 'observed'
                        if immediate:
                            record['command_final'] = True
                        stage = receipt.get('stage') or ('handled' if immediate else
                                'rejected' if result.get('outcome') == 'rejected' else
                                'admitted' if result.get('outcome') in ('accepted', 'observed') else 'dispatched')
                        if operation_ok:
                            failure = result.get('error') or {}
                            self.send_queue.update(record, stage, failure.get('message'),
                                                   error_kind=failure.get('kind'), error_outcome=result.get('outcome'))
            except VqroError as error:
                with self.lock:
                    if ((error.data or {}).get('composer_refusal') is True
                            and (error.data or {}).get('outcome') == 'rejected'):
                        self.send_queue.records.pop(record['delivery'], None)
                        self.publish_panel(r)
                        raise
                    if (error.data or {}).get('delivery') != record['delivery']:
                        self.send_queue.update(record, 'unknown' if error.kind in
                                               ('timeout', 'indeterminate', 'io', 'disconnected', 'backend', 'extension', 'starting')
                                               else 'rejected', str(error),
                                               error_kind=error.kind if (error.data or {}).get('outcome') == 'rejected' else None,
                                               error_outcome=(error.data or {}).get('outcome'))
                if record['stage'] == 'rejected':
                    with self.lock:
                        self.publish_panel(r)
                    error.data = {**(error.data or {}), 'queue_entry': record['delivery']}
                    raise
                result = {}
            publication = None
            try:
                with self.lock:
                    self.publish_panel(r)
            except Exception as error:
                # A final UI write can expire after native admission, just like a notice.
                publication = {'outcome': 'failed', 'kind': str(getattr(error, 'kind', 'internal'))[:64]}
            # An inline action can consume/cancel/edit the choice between the first publication and
            # this reply. Bind its popup hint to exactly the revision that requested it, not merely
            # the resource's reusable chooser view. Check and construct the reply under the same lock.
            with self.lock:
                if choice_revision is not None and (self.send_queue.records.get(record['delivery']) is not record
                        or record['stage'] != 'choosing' or record['revision'] != choice_revision):
                    result.pop('client', None)
                # Per-delivery outcome lives only in the shared row, never a sticky client toast/footer.
                return {'delivery': record['delivery'], 'outcome': 'recorded',
                        **({'publication': publication} if publication else {}),
                        **({'client': result['client']} if 'client' in result else {})}

    def queue_mode_picker(self, r, record):
        revision = caps(r).get('rev')
        value = revision if type(revision) is int and 0 <= revision < 2 ** 64 else None
        if 'choice_caps_rev' not in record or record['choice_caps_rev'] != value:
            record['choice_caps_rev'] = value
            self.send_queue.touch(record)
        items = [{'text': 'Choose when the agent should read this message:'}]
        items += [{'text': mode_label(mode, descriptor), 'hint': delivery_option(mode, descriptor)['hint'],
                   'command': 'agents.send_choose',
                   'args': {'resource': r['id'], 'delivery': record['delivery'], 'mode': mode,
                            'caps_rev': record['choice_caps_rev']}}
                  for mode, descriptor in self.modes(r).items()]
        self.publish('agents-send-' + r['id'], selected_panel({'title': 'Choose delivery', 'items': items}))

    def queue_panel(self, r):
        delivery = self.send_queue_focus.get(r['id'])
        if delivery is not None:
            record = self.send_queue.records.get(delivery)
            if record is not None and record['resource'] == r['id']:
                return selected_panel(self.send_queue.message_panel(
                    r['id'], delivery, self.modes(r), label(r.get('name') or r['id'])))
            return selected_panel({'title': 'Message no longer retained', 'items': [
                {'type': 'text', 'text': 'This message is no longer in the local list.'},
                {'text': 'All messages', 'command': 'agents.send_queue', 'args': {'resource': r['id'], 'all': True}}]})
        clear = self.send_queue.dismiss_action(r['id'])
        records = {'send:' + record.get('row_id', record['delivery']): record
                   for record in self.send_queue.records.values() if record['resource'] == r['id']}
        groups = {'Needs attention': [], 'Waiting or sending': [], 'History': []}
        for row in self.send_queue.rows(r['id'], self.modes(r)):
            record = records.get(row.get('id'))
            if record is None:
                groups['History'].append(row)
                continue
            stage = record['stage']
            group = ('History' if self.send_queue.earlier_report(record) else
                     'Needs attention' if stage in ('rejected', 'unknown', 'choosing') else
                     'History' if stage in ('cancelled', 'inserted', 'read', 'completed', 'handled', 'supplied') else
                     'Waiting or sending')
            groups[group].append(row)
        items = [{'type': 'chips', 'chips': [clear]}] if clear else []
        items.extend({'text': title, 'expanded': True, 'children': rows}
                     for title, rows in groups.items() if rows)
        if not items:
            items.append({'type': 'text', 'text': 'No retained messages.'})
        return selected_panel({'title': 'Messages to ' + label(r.get('name') or r['id']), 'items': items})

    def show_send_queue(self, args):
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        with self.lock:
            if args.get('native_details') is True:
                target = 'agents-native-queue-details-' + r['id']
                self.publish(target, selected_panel(agent_native_queue.details(r, agent_facts(r))))
                return {'client': {'popup': {'view': target}}}
            delivery = args.get('delivery')
            if 'delivery' not in args and not args.get('all'):
                candidates = [record for record in self.send_queue.records.values()
                              if record['resource'] == r['id'] and not record.get('echoed')
                              and not record.get('command_cleared')]
                if len(candidates) == 1 and candidates[0]['stage'] in ('rejected', 'unknown'):
                    delivery = candidates[0]['delivery']
            reveal = None
            if delivery is not None or 'delivery' in args:
                record = self.retained_delivery(dict(args, resource=r['id'], delivery=delivery))
                self.send_queue_focus[r['id']] = record['delivery']
                reveal = 'send:' + record.get('row_id', record['delivery'])
            else:
                self.send_queue_focus.pop(r['id'], None)
            self.open_send_queues.add(r['id'])
            target = 'agents-send-queue-' + r['id']
            self.publish(target, self.queue_panel(r))
        return {'client': {'popup': {'view': target, **({'reveal': reveal} if reveal else {})}}}

    def queue_dismiss(self, args):
        """Forget selected live reporting rows, never invoke any native queue operation."""
        states = args.get('states', list(DISMISS_DEFAULT_STATES))
        if (not isinstance(states, list) or not 1 <= len(states) <= len(DISMISS_STATES)
                or any(not isinstance(state, str) or state not in DISMISS_STATES for state in states)):
            raise VqroError('Not cleared: invalid states — next: choose failed, not_sent, unconfirmed or settled command reports.', 'invalid')
        states = list(dict.fromkeys(states))
        if any(key in args for key in ('deliveries', 'expected_unconfirmed')):
            raise VqroError('Not cleared: selection has no row revisions — next: preview again and use apply_args.', 'stale')
        expected = None
        if 'selection' in args:
            selection = args['selection']
            if (not isinstance(selection, list) or len(selection) > MAX_ENTRIES
                    or any(not isinstance(row, dict) or not isinstance(row.get('delivery'), str)
                           or not 1 <= len(row['delivery']) <= 128 or not isinstance(row.get('revision'), str)
                           or not 1 <= len(row['revision']) <= 20 or not row['revision'].isascii()
                           or not row['revision'].isdecimal() for row in selection)):
                raise VqroError('Not cleared: invalid selection — next: preview again and use apply_args.', 'invalid')
            expected = {row['delivery']: row['revision'] for row in selection}
            if len(expected) != len(selection):
                raise VqroError('Not cleared: duplicate selection — next: preview again and use apply_args.', 'invalid')
        delivery = args.get('delivery')
        if 'delivery' in args:
            if not isinstance(delivery, str) or not 1 <= len(delivery) <= 128:
                raise VqroError('Not cleared: invalid delivery — next: reopen the message.', 'invalid')
            if expected is None and args.get('preview') is not True:
                raise VqroError('Not cleared: row revision is required — next: reopen the message.', 'stale')
        if type(args.get('preview', False)) is not bool:
            raise VqroError('Not cleared: invalid preview — next: use preview:true or preview:false.', 'invalid')
        principal = self.submitting_principal()
        if principal is None:
            raise VqroError('Not cleared: sender identity is unknown — next: use an identified principal.', 'forbidden')
        # An explicit resource selects its own local rows, not a newly rebound invoking pane.
        selected = dict(args, selected_resource=args.get('resource')) if args.get('resource') else args
        try:
            r = self.agent(selected, inspect=True)
        except VqroError as error:
            raise VqroError('Not cleared: agent selection is unavailable — next: select the original queue again.',
                            error.kind, data={'outcome': 'rejected'}) from error
        stages = set().union(*(DISMISS_STATES[state] for state in states if state != 'settled'))
        with self.lock:
            if args.get('value') is False:
                return {'resource': r['id'], 'removed': [], 'would_remove': [], 'outcome': 'observed',
                        'message': 'Nothing cleared — next: keep using the queue list.', 'client': {'close': True}}
            confirmed = args.get('confirm') is True or args.get('value') is True
            if confirmed and expected is None:
                raise VqroError('Not cleared: preview is required — next: preview:true, then use its apply_args.', 'stale')
            owner = self.ext.owner()
            records = [record for record in self.send_queue.records.values()
                       if record['resource'] == r['id'] and (delivery is None or record['delivery'] == delivery)
                       and self.send_queue.dismissible(record)
                       and ((record['stage'] in stages and not self.send_queue.command_ok(record))
                            or ('settled' in states and self.send_queue.command_settled(record)))
                       and (principal == owner or record.get('principal') == principal)]
            snapshot = [{'delivery': record['delivery'], 'revision': self.send_queue.revision(record)} for record in records]
            actual = {row['delivery']: row['revision'] for row in snapshot}
            if expected is not None and expected != actual:
                raise VqroError('Not cleared: the queue list changed — next: preview again and use apply_args.', 'stale')
            details = [{'delivery': record['delivery'], 'stage': record['stage'],
                        'text': label(record['text'].replace('\n', ' '), 80)} for record in records]
            risk = sum(record['stage'] == 'unknown' for record in records)
            command_risk = any(record.get('command') and not self.send_queue.command_settled(record) for record in records)
            risk_words = 'may still finish' if command_risk else 'may have arrived'
            apply = {'resource': r['id'], 'states': states, 'selection': snapshot, 'confirm': True}
            if delivery is not None:
                apply['delivery'] = delivery
            result = {'resource': r['id'], 'removed': [], 'would_remove': details, 'selection': snapshot,
                      'apply_args': apply, 'confirmation_required': bool(risk), 'outcome': 'observed'}
            if args.get('preview') is True:
                warning = f'; {risk} {risk_words}' if risk else ''
                return dict(result, message=f'Would clear {len(records)} from the queue list{warning} — next: invoke with apply_args.')
            if risk and not confirmed:
                target = 'agents-queue-dismiss-' + r['id']
                runtime = self.invocation_inventory(r)[2].get('runtime')
                name = 'Pi' if isinstance(runtime, dict) and runtime.get('name') == 'Pi' else 'The agent'
                body = f"This only clears them from vqro's list. {name}'s own queue and messages it already received are not changed."
                noun = 'message' if risk == 1 else 'messages'
                title = f'{risk} {noun} may have arrived — clear anyway?'
                if command_risk:
                    commands = sum(record.get('command') is not None and record['stage'] == 'unknown' for record in records)
                    noun = ('command' if risk == 1 else 'commands') if commands == risk else 'entries'
                    title = f'{risk} {noun} may still finish in ' + ('Pi' if name == 'Pi' else 'the agent') + ' — clear anyway?'
                    body = ("This removes reports from vqro's list; it does not stop the work. It may still finish. "
                            'A later result stays in history. Nothing is sent again automatically.')
                self.publish(target, selected_panel({'title': title, 'items': [
                    {'text': 'Cancel', 'command': 'agents.queue_dismiss', 'args': dict(apply, value=False)},
                    {'type': 'text', 'wrap': True, 'text': body},
                    {'text': 'Clear from list', 'command': 'agents.queue_dismiss', 'args': dict(apply, value=True)}]}))
                return dict(result, outcome='recorded', message=f'Not cleared: {risk} {noun} {risk_words} — next: confirm clearing from the list.',
                            client={'popup': {'view': target}})
            for record in records:
                if record.get('command'):
                    self.send_queue.dismiss_command(record)
                else:
                    del self.send_queue.records[record['delivery']]
            result.update(removed=details, would_remove=[], confirmation_required=False,
                          message=f'Cleared {len(records)} from the queue list — next: review the remaining queue.')
            try:
                self.publish_panel(r)
            except Exception as error:
                result['publication'] = {'outcome': 'failed', 'kind': str(getattr(error, 'kind', 'internal'))[:64]}
                result['message'] = f'Cleared {len(records)} from the queue list; display refresh unconfirmed — next: reopen the queue.'
            if args.get('value') is True or (delivery is not None and details):
                result['client'] = {'close': True}
            return result

    def queued_submission(self, args):
        with self.lock:
            record = self.retained_delivery(args)
        try:
            r = self.agent(args, inspect=True)
        except VqroError as error:
            if error.kind not in ('conflict', 'unavailable'):
                raise
            raise VqroError('this entry changed; nothing was sent or changed', 'stale',
                            data={'queue_entry': record['delivery']}) from error
        if not self.send_queue.matches(record, r):
            # Refusing a new action is not evidence that this older delivery never acted.
            raise VqroError('this entry changed; nothing was sent or changed', 'stale',
                            data={'queue_entry': record['delivery']})
        return r, record

    def send_choose(self, args):
        self.ext.fresh()
        r, record = self.queued_submission(args)
        with self.lock:
            if record['stage'] != 'choosing' or not self.send_queue.matches(record, r):
                raise VqroError('this entry changed; nothing was sent or changed', 'stale')
            if args.get('caps_rev') != record.get('choice_caps_rev') or args.get('caps_rev') != caps(r).get('rev'):
                self.queue_mode_picker(r, record)
                self.publish_panel(r)
                raise VqroError('delivery choices changed; choose again; nothing sent', 'stale', data={'queue_entry': record['delivery']})
            mode = args.get('mode')
            if mode not in self.modes(r):
                raise VqroError('delivery mode changed; nothing sent', 'stale')
            record['mode'], record['stage'] = mode, 'recorded'
            self.send_queue.touch(record)
            self.publish_panel(r)
        stamp, _, _, epoch, _ = self.invocation_inventory(r)
        return self.compose_record({'resource': r['id'], 'text': record['text'], 'mode': mode,
                                    'caps_rev': caps(r).get('rev'), 'inventory_rev': stamp,
                                    'inventory_epoch': epoch}, r, record)

    def send_retry(self, args):
        with self.lock:
            record = self.retained_delivery(args)
            if not self.send_queue.retryable(record):
                return self.send_queue.status(record)
            if args.get('value') is False:
                return {**self.send_queue.status(record), 'client': {'close': True}}
        self.ext.fresh()
        r, record = self.queued_submission(args)
        with self.lock:
            if not self.send_queue.retryable(record):
                return self.send_queue.status(record)
            if args.get('confirm') is not True and args.get('value') is not True:
                action = self.send_queue.retry_action(record)
                self.publish('agents-retry-' + r['id'], selected_panel({'title': action['options_title'], 'items': [
                    {'type': 'text', 'wrap': True, 'text': action['options_description']},
                    *[{'text': option['label'], 'command': action['command'],
                       'args': dict(action['args'], value=option['value'])} for option in action['options']]]}))
                return {'client': {'popup': {'view': 'agents-retry-' + r['id']}}}
            text, mode = record['text'], record['mode']
            changed = record.get('caps_rev') != caps(r).get('rev')
        stamp, _, _, epoch, _ = self.invocation_inventory(r)
        return self.compose({'resource': r['id'], 'text': text, 'mode': mode, 'caps_rev': caps(r).get('rev'),
                             'inventory_rev': stamp, 'inventory_epoch': epoch, '_choose': changed,
                             '_input_panel': record['panel'], 'replace_delivery': record['delivery']})

    def require_editable(self, record, resend=False):
        if record.get('echoed') or record['stage'] in ('inserted', 'read', 'completed'):
            raise VqroError('Not changed: this message was delivered — next: copy your edit into a new message.', 'stale')
        if not (self.send_queue.retryable(record) if resend else self.send_queue.editable(record)):
            raise VqroError('Not changed: this message is already being sent; Pi cannot replace it — next: wait for it to settle.', 'stale')

    def send_edit(self, args):
        r, record = self.queued_submission(args)
        self.require_editable(record)
        if record['composer'] != self.composer_row_id(r, self.invocation_inventory(r)[3]):
            raise VqroError('the original input target changed; retained text is copy-only', 'stale')
        target = record['panel']
        binding = (self.ext.vqro.call('workspace.get', {'key': 'view/' + target}) or {}).get('value') or {}
        if binding.get('resource') != record['resource'] or binding.get('publication_paused') is True:
            raise VqroError('the original input is no longer available; nothing sent', 'unavailable')
        stamp, _, _, epoch, _ = self.invocation_inventory(r)
        editor = 'agents-send-edit-' + r['id']
        held = record['stage'] == 'choosing'
        action = 'Save' if held else 'Retry' if record['stage'] == 'rejected' else 'Send again'
        submit = {'resource': r['id'], 'mode': record['mode'], 'caps_rev': caps(r).get('rev'),
                  'inventory_rev': stamp, 'inventory_epoch': epoch,
                  ('delivery' if held else 'replace_delivery'): record['delivery']}
        self.publish(editor, selected_panel({'title': 'Edit queued message · ' + CAPTIONS.get(record['stage'], 'Waiting'), 'requires': ['composer'], 'items': [
            {'text': 'Cancel', 'command': 'agents.send_edit_cancel', 'args': {}},
            {'type': 'text', 'style': 'dim', 'wrap': True, 'text': 'Save changes this locally held message; nothing is sent.' if held else
                'This attempt was not sent. Retry replaces this queue row with the edited message.' if record['stage'] == 'rejected' else
                'Send again replaces this queue row. The earlier attempt may still arrive.'},
            {'type': 'composer', 'id': 'edit-' + record['delivery'], 'text': 'Message', 'prefill': record['text'],
             'command': 'agents.send_edit_save' if held else 'agents.compose', 'args': submit,
             'rows': COMPOSER_ROWS, 'max_bytes': 65536, 'autofocus': True, 'send_button': False, 'send_label': action,
             'controls': [{'type': 'button', 'text': action, 'command': 'client.composer', 'args': {'action': 'send'}}]}]}))
        return {'client': {'popup': {'view': editor, 'reveal': 'edit-' + record['delivery']},
                           'composer': {'panel': editor, 'row': 'edit-' + record['delivery'], 'action': 'focus'}}}

    def send_edit_cancel(self, args):
        return {'client': {'close': True}}

    def send_edit_save(self, args):
        self.ext.fresh()
        self.agent(args, 'send')
        with self.lock:
            r, old = self.queued_submission(args)
            self.require_editable(old)
            if old['stage'] != 'choosing':
                raise VqroError('Not saved: this message is no longer held locally — next: review its current state.', 'stale')
            stamp, _, _, epoch, _ = self.invocation_inventory(r)
            if (args.get('inventory_rev') != stamp or args.get('inventory_epoch') != epoch
                    or args.get('caps_rev') != caps(r).get('rev')):
                raise VqroError('Not saved: the input changed — next: reopen Edit from the current queue row.', 'stale')
            record = self.send_queue.admit(r, args.get('text'), old['mode'], panel=old['panel'], composer=old['composer'],
                                          principal=self.submitting_principal(), replace=old)
            self.send_queue.update(record, 'choosing')
            self.queue_mode_picker(r, record)
            self.publish_panel(r)
            return {**self.send_queue.status(record), 'client': {'close': True}}

    def send_cancel(self, args):
        r, record = self.queued_submission(args)
        with self.lock:
            if record['stage'] != 'choosing':
                raise VqroError('this entry changed; nothing was sent or changed', 'stale')
            self.send_queue.update(record, 'cancelled')
            self.publish_panel(r)
        return {'client': {'close': True}}

    def _compose(self, args, timing):
        with timing.stage("snapshot"):
            self.ext.fresh()
        with timing.stage("inventory"):
            r = self.agent(args, "send")
            record = self.send_queue.records.get(timing.delivery)
            if record is not None and not self.send_queue.matches(record, r):
                raise VqroError('not sent: the agent changed', 'stale')
        try:
            native = self.compose_preflight(args, r, timing)
        except VqroError as error:
            # Revalidation can race initial admission, but no native operation has run here.
            error.data = {**(error.data or {}), 'outcome': 'rejected', 'composer_refusal': True}
            raise
        if native is not None:
            with self.lock:
                record = self.send_queue.records.get(timing.delivery)
                if record is not None:
                    record['command'] = native['name']
            try:
                with timing.stage("invoke"):
                    result = self.invoke_agent({"resource": r["id"], "op": "agent.command", "args": native})
            except VqroError as error:
                # Keep an explicit ordinary command refusal at the input, as before.
                # Startup refusals instead retain their one plain Not sent result row.
                if error.kind != 'starting' and (error.data or {}).get('outcome') == 'rejected':
                    raise VqroError('Not sent: /' + native['name'] + ' was refused — next: review the available commands.',
                                    error.kind, data={'outcome': 'rejected', 'composer_refusal': True}) from error
                # A command kind alone never proves no write; keep the same evidence rule as literal sends.
                if record is not None:
                    with self.lock:
                        self.send_failure(record, error)
                raise
            if result.get('outcome') == 'rejected':
                raise VqroError('Not sent: /' + native['name'] + ' was refused — next: review the available commands.',
                                (result.get('error') or {}).get('kind', 'unsupported'),
                                data={'outcome': 'rejected', 'composer_refusal': True})
            with timing.stage("notify"):
                if timing.delivery not in self.send_queue.records:
                    self.optional_notice(label("/" + native['name'] + ": " + str(result.get("outcome", "unknown"))), "dim")
            return {**result, "client": {"close": True}}
        return self.send(args, _timing=timing)

    def compose_preflight(self, args, r, timing):
        with timing.stage('inventory'):
            stamp, commands, startup, epoch, ready = self.invocation_inventory(r)
        if args.get('caps_rev') != caps(r).get('rev') or args.get('inventory_rev') != stamp or args.get('inventory_epoch') != epoch:
            raise VqroError('agent capabilities or customization inventory changed; review the message box again. Nothing sent.', 'stale')
        text, mode = args.get("text"), args.get("mode")
        if isinstance(text, str) and text.startswith("/"):
            incomplete = agent_facts(r).get('incomplete', [])
            startup_incomplete = startup.get('incomplete', [])
            if (not ready or not isinstance(incomplete, list) or 'commands' in incomplete
                    or not isinstance(startup_incomplete, list)
                    or any(field in startup_incomplete for field in ('commands', 'prompts'))):
                raise VqroError('Not sent: commands are still loading — next: start with a word, e.g. File: /home/…', 'unsupported')
            # vqro composer grammar, deliberately not an emulation of any runtime's parser.
            name, separator, arguments = text[1:].partition(" ")
            names = {entry["name"] for entry in commands}
            for field in ("commands", "prompts"):
                inventory = startup.get(field)
                if isinstance(inventory, list):
                    for entry in inventory:
                        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                            continue
                        names.add(entry["name"])
            # Skills are display inventory, never invocation keys; use only positively advertised commands.
            if name and name in names:
                if mode not in ("auto", "start") or busy(r) or "start" not in self.modes(r):
                    raise VqroError("explicit invocation requires idle start/auto; the selected delivery mode cannot run agent.command. Nothing sent.", "unsupported")
                if not self.supported(r, "command"):
                    raise VqroError("explicit invocation requires agent.command; nothing sent", "unsupported")
                native = {**self.v0_args(r), "epoch": args["inventory_epoch"], "name": name}
                if separator:
                    native["args"] = arguments
                with timing.stage("inventory"):
                    if self.invocation_inventory(r)[0] != stamp or args.get("caps_rev") != caps(r).get("rev"):
                        raise VqroError("customization inventory or capabilities changed; review the message box again. Nothing sent.", "stale")
                return native
            runtime = startup.get("runtime")
            if (ready and isinstance(runtime, dict) and runtime.get("name") == "Pi"
                    and isinstance(runtime.get("version"), str) and runtime["version"] in PI_TERMINAL_COMMAND_VERSIONS
                    and name in PI_TERMINAL_COMMANDS):
                raise VqroError(pi_terminal_message(name), 'unsupported')
        if self.ext.script_mode():
            if mode is None:
                self._refuse_send_mode('explicit delivery mode required')
            if args.get('_choose') is True and mode != 'auto':
                self._refuse_send_mode('pass an explicit mode without requesting a chooser')
            if mode == 'auto' and self.auto_mode(r) is None:
                self._refuse_send_mode('auto requires an explicit mode for this agent')
        return None

    def _refuse_send_mode(self, reason):
        self.ext.refuse('agents.send: ' + reason + '; nothing sent.',
                        'pass an explicit declared mode (inspect choices with vqro help agents.send)',
                        argv=['vqro', 'help', 'agents.send'])

    def send(self, args, _timing=None):
        """Literal data only; an explicit composer invocation never changes this public command's semantics."""
        if 'delivery' in args:
            return self.delivery_status(args)
        with self.send_timing.trace(args, inherited=_timing) as timing:
            return self._send(args, timing, _timing is not None)

    def _send(self, args, timing, nested):
        with timing.stage("second_snapshot" if nested else "snapshot"):
            self.ext.fresh()
        with timing.stage("inventory"):
            r = self.agent(args, "send")
            record = self.send_queue.records.get(timing.delivery)
            if record is not None and not self.send_queue.matches(record, r):
                raise VqroError('not sent: the agent changed', 'stale')
        text, mode = args.get("text"), args.get("mode")
        script = self.ext.script_mode()
        if mode is None and script:
            self._refuse_send_mode('explicit delivery mode required')
        if mode is None:
            return self.choose_mode(r, text if isinstance(text, str) and text.strip() else None)
        if not isinstance(text, str) or not text.strip():
            raise VqroError("message must not be empty", "invalid")
        if mode == "auto":
            mode = self.auto_mode(r)
            if mode is None:
                if script:
                    self._refuse_send_mode('auto requires an explicit mode for this agent')
                # No native settle declaration means an unsent local choice, not an emulated queue.
                # Auto never opens a popup and later state observations never execute this entry.
                with timing.held(self.lock):
                    record = self.send_queue.records.get(timing.delivery)
                    if record is None and timing.delivery is not None:
                        raise VqroError('this submission was replaced; nothing sent', 'stale',
                                        data={'outcome': 'rejected', 'sent': False})
                    if record is None:
                        record = self.send_queue.admit(r, text, 'auto', principal=self.submitting_principal())
                        timing.delivery = record['delivery']
                    self.send_queue.update(record, 'choosing')
                    self.queue_mode_picker(r, record)
                    status = self.send_queue.status(record)
                    self.publish_panel(r)
                return status
        if "caps_rev" in args and args["caps_rev"] != caps(r).get("rev"):
            if script:
                self._refuse_send_mode('delivery modes changed; inspect the current declaration')
            # Chosen from a popup whose declaration has changed: show the current choice, never rebind consent.
            self.choose_mode(r, text)
            raise VqroError("this agent's delivery modes changed since they were shown; choose again. Nothing sent.", "stale")
        return self.send_mode(r, mode, text, _timing=timing)

    def auto_mode(self, resource):
        """Auto starts when evidenced idle, otherwise selects declared native follow-up only."""
        modes = self.modes(resource)
        if not busy(resource) and 'start' in modes:
            return 'start'
        return 'settle' if 'settle' in modes else None

    def report_status(self, args):
        """agents.status {terminal, app, state, seq, facts?}: a tier-1 plugin's report for its own terminal.

        Published as live data `agents.terminal_status` ({data: {terminal: {app, state, seq, at_ms, status}}}), where
        `status` is OSC 7501-shaped for readers of terminal status. Lossy and advisory: an unknown state value
        becomes `unknown`, a report with seq not above the last one is ignored, and nothing is kept across a
        restart of this extension. Only the terminal's launcher-tagged principal (resource.principal) or the
        workspace owner may report (C2); others get not_authorized. Errors go to the caller only, never to a notice.
        Optional `facts` are view facts the plugin read from its runtime (`tier1_facts`); a report without `facts`
        keeps the last ones while the app is unchanged (a different app starts with none), and a report with `facts`
        replaces them. They are published as the entry's `facts`, never inferred or merged.
        """
        terminal, app, seq = args.get("terminal"), args.get("app"), args.get("seq")
        if not isinstance(terminal, str) or not terminal or len(terminal) > 64:
            raise VqroError("terminal must be a resource id", "invalid")
        if not isinstance(app, str) or not app or len(app) > 64 or not app.isprintable():
            raise VqroError("app must be 1 to 64 printable characters", "invalid")
        if type(seq) is not int or not 0 <= seq <= TIER1_SEQ_MAX:
            raise VqroError("seq must be an integer from 0 to 2^53-1 (Unix epoch ms recommended)", "invalid")
        r = self.ext.resources.get(terminal)
        if r is None:
            self.ext.fresh()
            r = self.ext.resources.get(terminal)
        if r is None or r.get("kind", "terminal") != "terminal" or ended(r):
            raise VqroError(f"{label(terminal, 64)} is not a live terminal; nothing recorded", "not_found")
        # Only the terminal's own launcher-tagged principal (resource.principal, recorded by the core at spawn) or the
        # workspace owner may report its status. Unknown (null) or undeclared tags authorise nobody but the owner.
        caller = (self.ext.caller() or {}).get("principal")
        tag, owner = r.get("principal"), self.ext.owner()
        known = isinstance(tag, str) and tag != "undeclared"
        if not (owner is not None and caller == owner) and not (known and caller == tag):
            raise VqroError(f"only {label(terminal, 64)}'s launcher-tagged principal or the workspace owner may report its "
                            "status; nothing recorded", "not_authorized")
        state = args.get("state") if args.get("state") in TIER1_STATES else "unknown"
        facts = tier1_facts(args["facts"]) if args.get("facts") is not None else None
        with self.tier1_lock:
            previous = self.tier1.get(terminal)
            stale = previous is not None and seq <= previous["seq"]
            if not stale:
                if previous is None and len(self.tier1) >= TIER1_MAX:
                    raise VqroError("too many reporting terminals; nothing recorded", "overloaded")
                entry = {"app": app, "state": state, "seq": seq, "at_ms": int(time.time() * 1000),
                         "status": {"state": TIER1_STATES[state], "app": app}}
                # Kept facts belong to the app that reported them: a different app starts with none.
                kept = facts if facts is not None else (previous or {}).get("facts") if (previous or {}).get("app") == app else None
                if kept:
                    entry["facts"] = kept
                size = len(json.dumps({terminal: entry}, ensure_ascii=False, separators=(",", ":")).encode())
                if sum(self.tier1_size.values()) - self.tier1_size.get(terminal, 0) + size > TIER1_BYTES:
                    raise VqroError("the published status table would exceed its size bound; nothing recorded", "overloaded")
                self.tier1[terminal], self.tier1_size[terminal] = entry, size
            # Publish a change; and a table left unpublished by a failed publication goes out with any report,
            # changed, unchanged or stale.
            publish = self.tier1_dirty or not stale and (previous is None or (previous["state"], previous["app"], previous.get("facts"))
                                                          != (state, app, self.tier1[terminal].get("facts")))
            current = self.tier1[terminal]["seq"]
        if publish:
            self.publish_tier1()
        return {"ok": True, "applied": False, "reason": "stale", "seq": current} if stale else {"ok": True, "applied": True}

    def publish_tier1(self):
        """Publish the current table. One publisher at a time, always from a fresh snapshot: a report arriving
        while another publishes marks the table dirty and that publisher sends it again, so an older snapshot
        never lands after a newer one and no change is skipped."""
        with self.tier1_lock:
            self.tier1_dirty = True
            if self.tier1_publishing:
                return
            self.tier1_publishing = True
        try:
            while True:
                with self.tier1_lock:
                    if not self.tier1_dirty:
                        self.tier1_publishing = False
                        return
                    self.tier1_dirty = False
                    data = {rid: dict(entry) for rid, entry in self.tier1.items()}
                self.publish("agents.terminal_status", {"data": data})
        except BaseException:
            with self.tier1_lock:
                self.tier1_publishing, self.tier1_dirty = False, True  # the next report publishes again
            raise

    def prune_tier1(self):
        with self.tier1_lock:
            gone = [rid for rid in self.tier1 if rid not in self.ext.resources or ended(self.ext.resources[rid])]
            for rid in gone:
                del self.tier1[rid]
                self.tier1_size.pop(rid, None)
        if gone:
            self.publish_tier1()

    def outcome(self, op, result):
        outcome = result.get("outcome", "unknown")
        extra = "; acceptance is not settlement: watch agent status" if outcome == "accepted" else "; no runtime acknowledgement" if outcome == "dispatched" else ""
        notification = self.optional_notice(label(EFFECTS[op]+": "+outcome+extra), "ok" if outcome in ("accepted", "observed") else "warn")
        if notification:
            result['notification'] = notification

    def requests_v0(self, r):
        """Pending requests from agent v0 facts (section 5): summaries with request id, revision and method."""
        rows = agent_facts(r).get("requests")
        return [q for q in rows if isinstance(q, dict) and isinstance(q.get("request"), str)
                and q.get("status", "pending") == "pending"] if isinstance(rows, list) else None

    def requests_panel_v0(self, r):
        rid, items, groups = r["id"], [], []
        requests = self.requests_v0(r)
        if requests is None:
            requests = []
            items.append({"type": "text", "style": "warn", "text": "Request facts incomplete/unavailable; nothing assumed answered."})
        epoch = agent_facts(r).get("epoch")
        for q in requests:
            args = {"resource": rid, "request": q["request"], "epoch": epoch, "revision": q.get("revision")}
            method, choices = q.get("method"), q.get("choices")
            if not isinstance(epoch, str) or type(q.get("revision")) is not int:
                items.append({"type": "text", "style": "warn", "text": label((q.get("title") or q["request"])
                              + ": no epoch or revision to answer against; answer it in the agent's own interface.")})
                continue
            row = {"text": "Answer: "+head(plain(q.get("title") or q["request"])), "description": label(str(method)),
                   "command": "agents.answer", "args": args}
            params = q.get("params")
            shown, complete = disclosure(request_parts(q))
            if not complete:
                row = {"type": "text", "style": "warn", "text": "The request is too long to show here whole, so it can't be "
                       "approved; answer it in the agent's own screen. Cancel stays available."}
            elif q.get("incomplete"):  # true or a non-empty list of cut fields
                row = {"type": "text", "style": "warn", "text": label((q.get("title") or q["request"])
                       + ": details incomplete, so it can't be approved here; Cancel stays available.")}
            elif not isinstance(params, dict):
                # The native details (a confirmation's message, say) are the question: no approval without them.
                row = {"type": "text", "style": "warn", "text": label((q.get("title") or q["request"])
                       + ": details not available here, so it can't be approved; Cancel stays available.")}
            elif method == "confirm":
                row["options"] = [{"label": "Yes", "value": True}, {"label": "No", "value": False}]
            elif method in ("choice", "permission") and isinstance(choices, list) and choices:
                # Each choice is disclosed whole above (request_parts); menu labels lead with number and effect.
                row["options"] = [{"label": choice_label(n, c), "value": c["id"]} for n, c in enumerate(choices_of(q), 1)]
            elif method == "text":
                row["input"] = label(params.get("placeholder") if isinstance(params.get("placeholder"), str)
                                     else q.get("title") or "Answer")
                if isinstance(params.get("prefill"), str):
                    row["prefill"] = params["prefill"]
                if params.get("multiline") is True:
                    row["multiline"] = True  # clients without multi-line prompts take one line
            else:
                row = {"type": "text", "style": "warn", "text": label((q.get("title") or q["request"])+": "+str(method)
                       + " can't be answered from this panel; Cancel stays available.")}
            groups.append((shown + [row], {"text": "Cancel "+label(q["request"]), "command": "agents.answer",
                                           "args": {**args, "cancelled": True}}))
        return selected_panel(bounded_requests(rid, items, groups))

    def answer_v0(self, r, args):
        """agent.respond with the request's epoch and revision: a stale answer is refused by the adapter."""
        required(args, "request")
        request = next((q for q in self.requests_v0(r) or [] if q["request"] == args["request"]), None)
        if request is None:
            raise VqroError("that request is no longer pending; nothing sent", "not_found")
        epoch = agent_facts(r).get("epoch")
        if not isinstance(epoch, str) or type(request.get("revision")) is not int:
            raise VqroError("this request has no epoch or revision to answer against; nothing sent", "invalid")
        required(args, "epoch", "revision")
        if (args.get("epoch"), args.get("revision")) != (epoch, request["revision"]):
            # An answer is consent to the question shown: a revised or re-issued request is shown again, never
            # answered with the old choice (agent v0 section 5).
            if r["id"] in self.open_requests:
                self.publish("agents-requests-"+r["id"], self.requests_panel(r))
            raise VqroError("the request changed since it was shown; check it again. Nothing sent.", "stale")
        method, choices = request.get("method"), request.get("choices")
        ids = [c.get("id") for c in choices if isinstance(c, dict)] if isinstance(choices, list) else []
        if args.get("cancelled") is True:
            response = {"action": "cancel"}
        elif request.get("incomplete") or not isinstance(request.get("params"), dict) or not disclosure(request_parts(request))[1]:
            raise VqroError("request details are incomplete, missing or too long to show; only Cancel is possible", "invalid")
        elif method == "confirm" and type(args.get("value")) is bool:
            response = {"value": args["value"]}
        elif method in ("choice", "permission") and args.get("value") in ids:
            response = {"choice": args["value"]}
        elif method == "text" and isinstance(args.get("text"), str):
            response = {"value": args["text"]}
        else:
            raise VqroError("choose a valid answer for this request", "invalid")
        native = {"v": 0, "request": request["request"], "response": response, "revision": args["revision"],
                  "epoch": args["epoch"]}
        registered = self.ext.vqro.call('command.list', {}).get('commands')
        if not isinstance(registered, list):
            raise VqroError('command registration could not be inspected; nothing sent', 'unavailable')
        names = {row['name'] for row in registered if isinstance(row, dict) and isinstance(row.get('name'), str)}
        if not {'coord.inbox.window', 'coord.control'} <= names:
            # D15: positively absent commands, before attempting a coord effect.
            # Never fall back after ANY registered command error/timeout.
            result = self.ext.vqro.call('resource.invoke', {'resource': r['id'], 'op': 'agent.respond', 'args': native})
            observed = result
        else:
            window = self.ext.invoke('coord.inbox.window', {})
            if not isinstance(window, dict) or not isinstance(window.get('epoch'), str):
                raise VqroError('coordination response path unavailable; nothing sent', 'unavailable')
            # A deliberate retry is a new op; the adapter's epoch/revision fence
            # (not a replay) preserves first-valid-answer-wins.
            result = self.ext.invoke('coord.control', {'op': window['epoch'] + ':agents-answer:' + uuid.uuid4().hex,
                                     'target': r['id'], 'action': 'respond', 'args': native})
            observed = result.get('native') or {'outcome': result.get('state', 'unknown')}
        self.outcome('answer', observed)
        return {**result, 'outcome': observed.get('outcome', 'unknown'), 'client': {'close': True}}

    def requests_panel(self, r):
        if self.v0(r, "respond"):
            return self.requests_panel_v0(r)
        items, groups = [], []
        requests = data(r).get("requests")
        if not isinstance(requests, list):
            requests = []
            items.append({"type": "text", "style": "warn", "text": "Request facts incomplete/unavailable; nothing assumed answered."})
        requests = [q for q in requests if isinstance(q, dict) and isinstance(q.get("id"), str)]
        for request in requests:
            detail = request.get("data") if isinstance(request.get("data"), dict) else {}
            kind = request.get("kind")
            args = {"resource": r["id"], "request": request["id"]}
            row = {"text": "Answer: "+head(plain(request.get("prompt") or request["id"])), "description": label(str(kind)),
                   "command": "agents.answer", "args": args}
            shown, complete = disclosure(legacy_parts(request))
            if not complete:
                row = {"type": "text", "style": "warn", "text": "The request is too long to show here whole, so it can't be "
                       "approved; answer it in the agent's own screen. Cancel stays available."}
            elif kind == "confirm":
                row["options"] = [{"label": "Yes", "value": True}, {"label": "No", "value": False}]
            elif kind == "select" and isinstance(detail.get("options"), list):
                row["options"] = [{"label": head(f"{n}. " + plain(str(v))), "value": v} for n, v in enumerate(detail["options"], 1)]
            elif kind in ("input", "editor"):
                row["input"] = head(plain(request.get("prompt") or "Answer"))
            else:
                row = {"type": "text", "text": label("Unsupported request kind: "+str(kind)), "style": "warn"}
            groups.append((shown + [row], {"text": "Cancel "+label(request["id"]), "command": "agents.answer",
                                           "args": {**args, "cancelled": True}}))
        return selected_panel(bounded_requests(r["id"], items, groups))

    def answer(self, args):
        """Answer a pending request. Approval needs the whole question to have been showable (disclosure)."""
        self.ext.fresh()
        r = self.agent(args, "answer")
        rid = r["id"]
        if "request" not in args:
            target = "agents-requests-"+rid
            self.open_requests.add(rid)
            self.publish(target, self.requests_panel(r))
            return {"client": {"popup": {"view": target, "width": 80}}}
        if self.v0(r, "respond"):
            return self.answer_v0(r, args)
        requests = data(r).get("requests")
        request = next((q for q in requests if isinstance(q, dict) and q.get("id") == args["request"]), None) if isinstance(requests, list) else None
        if request is None:
            raise VqroError("that request is no longer pending; nothing sent", "not_found")
        detail = request.get("data") if isinstance(request.get("data"), dict) else {}
        native = {"id": request["id"]}
        if args.get("cancelled") is True:
            native["cancelled"] = True
        elif not disclosure(legacy_parts(request))[1]:
            raise VqroError("this request is too long to show whole; only Cancel is possible", "invalid")
        elif request.get("kind") == "confirm" and type(args.get("value")) is bool:
            native["confirmed"] = args["value"]
        elif request.get("kind") == "select" and isinstance(detail.get("options"), list) and args.get("value") in detail["options"]:
            native["value"] = args["value"]
        elif request.get("kind") in ("input", "editor") and isinstance(args.get("text"), str):
            native["value"] = args["text"]
        else:
            raise VqroError("choose a valid answer for this request", "invalid")
        result = self.invoke_agent({"resource": rid, "op": "agent.answer", "args": native})
        self.outcome("answer", result)
        return {**result, "client": {"close": True}}

    @staticmethod
    def shown_value(entry):
        value = entry.get("value")
        if entry.get("type") == "boolean":
            return "on" if value is True else "off" if value is False else "unknown"
        choice = next((c for c in entry.get("choices") or [] if isinstance(c, dict) and c.get("value") == value), None)
        return label(str((choice or {}).get("label") or value if value is not None else "unknown"), 120)

    def settings_panel(self, r):
        """Generic rows from the agent's own declarations; nothing is assumed about a runtime."""
        rid, items = r["id"], []
        if agent_session.reported(r):
            items.append(agent_session.settings_row(r))
        notice = parent_notice(self.ext, r)
        if notice:
            items.extend([
                {'type': 'header', 'text': 'Parent notices', 'style': 'heading'},
                {'type': 'select', 'text': 'Notify parent when idle', 'value': notice['enabled'],
                 'options': [{'label': 'On', 'value': True}, {'label': 'Off', 'value': False}],
                 'command': 'agent-notices.toggle', 'args': {'resource': rid},
                 'description': 'Extension observation of settlement, never work completion.'},
                {'type': 'text', 'text': 'Parent notice: ' + notice['text'],
                 'style': 'dim' if notice['state'] in ('armed', 'off') else 'warn'},
            ])
        config = advertised(r, "config") if self.supported(r, "configure") else []
        commands = advertised(r, "commands") if self.supported(r, "command") else []
        if config:
            items.append({"type": "header", "text": "Settings", "style": "heading"})
        if agent_model_settings.catalogue_unreported(r):
            items.append({'type':'text','text':'Model catalogue not reported','style':'dim'})
        for entry in config:
            if agent_model_settings.is_model(entry):
                items.extend(agent_model_settings.model_rows(self.ext, r, entry))
                continue
            if entry.get('value') is not None and not any(c.get('value') == entry['value'] for c in entry.get('choices') or [] if isinstance(c, dict)) and entry.get('value_label'):
                items.append({'type': 'text', 'text': label(entry.get('label') or entry['id'], 80) + ': ' + label(entry['value_label'], 220) +
                              ' (current, not offered as a switch in this list)', 'style': 'dim', 'wrap': True})
            if entry.get("type") == "boolean":
                options = [{"label": "On", "value": True}, {"label": "Off", "value": False}]
            else:
                options = []
            groups = {"": options} if entry.get("type") == "boolean" else {}
            choices = (entry.get("choices") or []) if entry.get("type") != "boolean" else []
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                group = choice.get("group") if isinstance(choice.get("group"), str) else ""
                shown = label(str(choice.get("label") or choice.get("value")), 120)
                # This is a provider-declared hint, never inferred from a model/provider name.
                choice_status = choice.get('status', entry.get('choice_status'))
                if choice_status == "switchable_now":
                    shown += " — switchable now"
                elif choice_status == 'not_usable_with_account':
                    shown += ' — not usable with this account (new input would be refused)'
                groups.setdefault(group, []).append({"label": shown, "value": choice.get("value")})
            if not groups:
                groups[""] = []
            for group, options in groups.items():
                # `rev` and the original resource/id still guard every grouped choice.
                items.append({"type": "select", "text": label(entry.get("label") or entry["id"], 80) + (" · " + label(group, 80) if group else ""),
                              "value": entry.get("value") if not group or any(c['value'] == entry.get('value') for c in options) else None,
                              "options": options, "command": "agents.configure",
                              "args": {"resource": rid, "id": entry["id"], **({"rev": entry["rev"]} if "rev" in entry else {})},
                              "description": label(entry.get("description") or self.shown_value(entry), 300)})
            if entry.get("choice_status") == "switchable_now" and entry.get("description"):
                # Keep omission counts and account/restart guidance visible, not hidden in a select description.
                items.append({"type": "text", "text": label(entry["description"], 1000), "style": "dim", "wrap": True})
        if commands:
            items.append({"type": "header", "text": "Commands", "style": "heading"})
        for entry in commands:
            row = {"text": label("/"+entry["name"] if not entry.get("label") else entry["label"], 80), "command": "agents.command",
                   "args": {"resource": rid, "name": entry["name"]}}
            if entry.get("description"):
                row["description"] = label(entry["description"], 300)
            if isinstance(entry.get("input"), dict):
                row["input"] = label(entry["input"].get("hint") or entry["name"], 120)
            items.append(row)
        customizations = self.customization_rows(r)
        if customizations:
            items.append({"type": "header", "text": "Customizations", "style": "heading"})
            items.append({"type": "text", "text": "Read-only native inventory; absent details are not reported.", "style": "dim"})
            items.extend(customizations)
        if not items:
            items = [{"type": "text", "text": "This agent declares no settings or commands."}]
        if not r.get("available") or ended(r):
            items.insert(0, {"type": "text", "style": "warn", "text": "Agent unavailable; nothing will be sent."})
        return selected_panel({"title": "Agent settings: "+label(r.get("name") or "Agent")+" "+rid, "requires": ["menu", "input", "wrap"], "items": items})

    def settings(self, args):
        self.ext.fresh()
        r = self.agent(args, inspect=True)
        if not self.has_settings(r):
            raise VqroError("this agent declares no settings or commands", "unsupported")
        target = "agents-settings-"+r["id"]
        self.open_settings.add(r["id"])
        self.settings_inventory[r["id"]] = self.invocation_inventory(r)[0]
        self.publish(target, self.settings_panel(r))
        return {"client": {"popup": {"view": target, "width": 76}}}

    def configure(self, args):
        required(args, "id", "value")
        self.ext.fresh()
        r = self.agent(args, "configure")
        entry = next((c for c in advertised(r, "config") if c["id"] == args.get("id")), None)
        value = args.get("value")
        if entry is None:
            raise VqroError("this agent does not declare that setting; nothing sent", "unsupported")
        valid = isinstance(value, bool) if entry.get("type") == "boolean" else any(
            isinstance(c, dict) and c.get("value") == value for c in entry.get("choices") or [])
        if not valid:
            raise VqroError("choose one of the declared values; nothing sent", "invalid")
        if agent_model_settings.is_model(entry) and any(
                isinstance(choice, dict) and choice.get('value') == value and agent_model_settings.restricted(entry, choice)
                for choice in entry.get('choices') or []):
            raise VqroError('This model needs another account; nothing sent.', 'unsupported')
        native = {"v": 0, "id": entry["id"], "value": value, **({"rev": args["rev"]} if isinstance(args.get("rev"), int) else {})}
        result = self.invoke_agent({"resource": r["id"], "op": "agent.configure", "args": native})
        outcome = result.get("outcome", "unknown")
        shown = self.shown_value(dict(entry, value=value))
        self.ext.notify(label(f"{entry.get('label') or entry['id']}: {shown} ({outcome}"
                              + ("; the agent has not confirmed it yet" if outcome != "observed" else "") + ")"),
                        "ok" if outcome == "observed" else "warn")
        return result

    def command(self, args):
        self.ext.fresh()
        r = self.agent(args, "command")
        entry = next((c for c in advertised(r, "commands") if c["name"] == args.get("name")), None)
        if entry is None:
            raise VqroError("this agent does not declare that command; nothing sent", "unsupported")
        native = {"v": 0, "name": entry["name"]}
        if isinstance(entry.get("input"), dict) and isinstance(args.get("text"), str) and args["text"].strip():
            native["args"] = args["text"]  # a string (agent v0 6.3)
        result = self.invoke_agent({"resource": r["id"], "op": "agent.command", "args": native})
        outcome = result.get("outcome", "unknown")
        self.ext.notify(label(f"/{entry['name']}: {outcome}"
                              + ("; acceptance is not completion: watch agent status" if outcome == "accepted" else "")),
                        "ok" if outcome in ("accepted", "observed") else "warn")
        return {**result, "client": {"close": True}}

    def panel(self, r, target=None):
        title = label(r.get("name") or r.get("title") or "Agent")+" "+r["id"]
        declared = data(r).get("views")
        if isinstance(declared, list):
            sources = list(dict.fromkeys(v for v in declared[:8] if isinstance(v, str) and v))
        else:
            canonical = "agent-"+r["id"]
            sources = [canonical] if canonical in self.ext.live or "view/"+canonical in self.ext.entries else []
        settings, conflicts, occurrences = self.effective_view(r['id'], target)
        conversation = self.conversation_rows(r, presentation=True, settings=settings, target=target)
        bottom = self.bottom_rows(r, target)
        def command_feedback(row):
            key = str(row.get('id', ''))
            # Local waiting rows are nested in Queue; only feedback send rows
            # are top-level here. Preserve their existing presentation keys.
            return key.startswith(('send:', 'send-command-feedback-notice:')) or key == 'pager:send-command-feedback'
        feedback = [row for row in bottom if command_feedback(row)]
        bottom = [row for row in bottom if not command_feedback(row)]
        if conversation is not None:
            # Feedback is not native history or activity. Keep it unpinned before
            # the existing one working row, without altering transcript evidence.
            cut = next((i for i, row in enumerate(conversation)
                        if str(row.get('id', '')).startswith('working:')), len(conversation))
            conversation = [*conversation[:cut], *feedback, *conversation[cut:]]
            # The agent's own item stream: the conversation is drawn here (agent pane, K3 phase 2).
            content = {"title": title, "follow": True, "search": True,
                       "items": [*conversation, *bottom,
                dict(agent_transcript.facts_footer(agent_facts(r), plain(str(r.get("name") or r["id"])),
                                                  self.compaction_presentation(r)['after']), compact="omit")]}
        elif sources:
            # Keep controls/warnings here, but never copy a provider's transcript into another
            # publication. Generic client composition enforces read-only source rows.
            content = {"title": title, "requires": ["embedded_views"], "items": [
                {"text": title, "badges": [{"text": status(r), "style": "dim"}]},
                *[{"type": "view", "view": source, "readonly": True,
                   "text": "Native output unavailable or unsupported: "+label(source)} for source in sources]]}
        else:
            items = [{"text": title, "badges": [{"text": status(r), "style": "dim"}],
                      "description": label("provider: "+str(r.get("provider"))+" | available="+str(r.get("available")))}]
            details = data(r)
            if isinstance(details.get("run"), dict):
                items.append({"type": "text", "text": label("Run: "+json.dumps(details["run"]), 2048)})
            if isinstance(details.get("queues"), dict):
                items.append({"type": "text", "text": label("Queues: "+json.dumps(details["queues"]), 4096)})
            requests = details.get("requests")
            items.append({"type": "text", "text": "Pending requests: "+(str(len(requests)) if isinstance(requests, list) else "unknown")})
            items.append({"type": "text", "text": label(json.dumps(details, ensure_ascii=False), 8192)})
            content = {"title": title, "requires": ["badges", "description"], "items": items}
        content['items'].extend(agent_saved_session.rows(r))
        if conversation is None:
            # Queue and waiting are agent state, independent of native transcript support.
            content['items'].extend(feedback)
            content['items'].extend(row for row in bottom
                                    if row.get('id') in ('send-queue', 'waiting') or row.get('display_hint') == 'status')
        details = data(r)
        failure = details.get("failure")
        if isinstance(failure, dict) and isinstance(failure.get("message"), str) and failure["message"]:
            content["items"].insert(0, {"type": "text", "style": "error", "text": "Agent error: "+label(failure["message"], 4096)})
        retry = details.get("retry")
        if isinstance(retry, dict):
            active, success = retry.get("active") is True, retry.get("success")
            text = "Retrying" if active else "Retry succeeded" if success is True else "Retry failed" if success is False else "Retry"
            attempt, maximum = retry.get("attempt"), retry.get("max_attempts")
            if type(attempt) is int and attempt > 0:
                text += f" (attempt {attempt}"
                text += f"/{maximum}" if type(maximum) is int and maximum > 0 else ""
                text += ")"
            if active and type(retry.get("delay_ms")) is int and retry["delay_ms"] >= 0:
                text += f"; reported delay {retry['delay_ms']} ms"
            content["items"].insert(0, {"type": "text", "style": "warn" if active else "error" if success is False else "dim", "text": label(text)})
        if self.has_settings(r) and r.get("available") and conversation is None:
            content["items"].insert(0, {"text": "Agent settings…", "description": label(", ".join(
                f"{c.get('label') or c['id']}: {self.shown_value(c)}" for c in advertised(r, "config")[:4]), 300),
                "command": "agents.config", "args": {"resource": r["id"]}})
        host = self.ext.resources.get(r.get("host"))
        if host and host.get("kind") == "terminal" and conversation is None:
            content["items"].insert(0, {"text": "Bridge terminal", "description": label(host.get("name") or host["id"]),
                                         "command": "tabs.show", "args": {"resource": host["id"]}})
        if ended(r):
            content["items"].insert(0, {"type": "text", "style": "warn", "text": "Agent ended; no operation will be sent. Close this tab or use Close ended tabs."})
        elif not r.get("available"):
            content["items"].insert(0, {"type": "text", "style": "warn", "text": self.disconnected(r)})
        content.update(self.frame(r))
        content["menu_context"] = self.pane_menu_flags(r)
        if conversation is not None:
            setting = self.ext.value("doc/settings/collections")
            tail = setting.get("expanded_tail_lines") if isinstance(setting, dict) else None
            tail = tail if type(tail) is int and 1 <= tail <= 100 else 10
            # Density is for short bodies, not ordinary narrow-but-tall panes:
            # keep their boxed input, facts footer and full-height transcript.
            content["adaptive"] = {"below_rows": 18, "tail_rows": tail, "tail_group": "agent-output"}
            content['view_modes'] = {'values': {axis: settings[axis] for axis in agent_transcript.KINDS},
                                     'conflicts': conflicts, 'occurrences': occurrences}
            # The pane menu owns settings; no per-child gear or second composer. Input
            # choices remain the SAME native select, locally hidden by compact clients.
            content["items"] = [row for row in content["items"] if row.get("id") != "gear"]
            for row in content["items"]:
                if row.get("type") == "composer":
                    row["controls"] = [control for control in row.get("controls", []) if control.get("command") != "agents.pane"]
                if row.get('display_hint') == 'status' and row.get('type') != 'composer':
                    # Optional border chips remain ordinary collapsed items in older clients.
                    for field in ('essential', 'compact', 'group'):
                        row.pop(field, None)
                elif row.get("type") == "composer" or (row.get("style") in ("warn", "error")
                        and row.get("group") != "agent-output"):
                    # Style keeps history warnings visible; only current/unclassified
                    # warnings must remain on screen before input. Authored essential stays.
                    row["essential"] = True
                if row.get("essential"):
                    row.pop("group", None)
            # After `essential` is final: never publish an optional variant the core would refuse
            # (it rejects the whole panel, composer included). See agent_transcript.
            agent_transcript.enforce_presentation_contract(content["items"])
        bound = 32768 if conversation is None else agent_transcript.BUDGET + 32768  # the conversation bounds itself
        size = len(json.dumps(content, ensure_ascii=False).encode())
        if size > bound:  # reserve the disclosure before dropping oldest rows; keep input context intact
            disclosure = dict(agent_transcript.HISTORY_GAP)
            protected = {id(row) for row in content['items'] if row.get('type') == 'composer' or row.get('id') == 'send-queue' or row.get('essential')
                         or row.get('style') in ('warn', 'error') or row.get('group') == agent_transcript.COVERAGE_GROUP}
            size += len(json.dumps(disclosure, ensure_ascii=False).encode()) + 2
            kept = [disclosure]
            for row in content['items']:
                if row.get('id') == agent_transcript.HISTORY_GAP['id']:
                    size -= len(json.dumps(row, ensure_ascii=False).encode()) + 2
                    continue
                if size > bound and id(row) not in protected:
                    size -= len(json.dumps(row, ensure_ascii=False).encode()) + 2  # default JSON list separator
                else:
                    kept.append(row)
            content['items'] = kept
        return content

    def disconnected(self, r):
        """Honest wording for an unavailable agent: dead bridge, or waiting for a reconnect."""
        host = host_of(self.ext.resources, r)
        if host is not None and ended(host):
            return f"Agent ended: its bridge terminal {host['id']} has finished, so it can't reconnect. Removing it."
        since = unknown_since(self.ext, r)
        source = f"its bridge (terminal {host['id']}, still running)" if host is not None else "its provider"
        when = f" since {since}" if since else ""
        stop = f"Stop ends terminal {host['id']}; " if host is not None else ""
        return (f"Agent unavailable: state unknown{when}; {source} disconnected and displayed facts may be stale. "
                f"vqro keeps it until it reconnects. {stop}Forget removes only these facts (pane menu).")

    def list_agents(self, args):
        self.ext.fresh()
        self.list_open = True
        self.publish_list()
        return {"client": {"popup": {"view": "agents-list", "width": 80}}}

    def publish_list(self):
        def row_args(r):
            return {"resource": r["id"], "selected_resource": r["id"]}
        rows = [{"text": label(r.get("name") or "Agent")+" "+r["id"], "description": status(r),
                 "command": "agents.show", "args": row_args(r),
                 "badges": [{"text": "ended", "style": "dim"}] if ended(r) else
                           [] if r.get("available") else [unknown_badge(self.ext, r)],
                 "menu": [{"label": "Show", "command": "agents.show", "args": row_args(r)},
                          *([{"label": "Agent settings…", "command": "agents.config", "args": row_args(r)}]
                            if self.has_settings(r) and r.get("available") else []),
                          *([{"label": "Stop agent…", "command": "agents.stop", "args": row_args(r)}]
                            if self.can_stop(r) else []),
                          *([{"label": "Forget agent", "command": "agents.forget", "args": row_args(r)}]
                            if not r.get("available") and not ended(r) else [])]}
                for r in self.ext.resources.values() if r.get("kind") == "agent"]
        count = len(rows)
        rows = rows[:128]
        if count > 128:
            rows.append({"type": "text", "style": "warn", "text": f"Showing 128 of {count} agents; existing agent panes remain usable."})
        self.publish("agents-list", {"title": "Agents", "requires": ["menu"],
                                         "items": rows or [{"type": "text", "text": "No agents observed."}]})

    def declaration_fallback(self, key, value):
        # Live cards disappear on core restart. A persisted publication hold is
        # not evidence that this extension stopped, and must not be unpaused here.
        paused = value.get('publication_paused') is True
        items = [{'type': 'text', 'text': 'This agent pane is paused.' if paused else 'Loading this agent…'}]
        if paused:
            for menu_key, menu in self.ext.entries.items():
                action = menu.get('value')
                if (menu_key.startswith('menu/') and isinstance(action, dict)
                        and action.get('where') == 'pane' and action.get('when') == {'view': key[5:]}
                        and action.get('command') in ('agent-restore.unpause', 'agents.show')):
                    # The core requires a string `text` on every panel item: an ordinary clickable row.
                    items.append({'text': str(action.get('label') or 'Resume'), 'command': action['command'],
                                  'args': copy.deepcopy(action.get('args') or {})})
                    break  # reuse one existing action, not an unbounded menu copy
        return dict(value, items=items)

    def declarations(self, resources=None):
        entries = {key: self.declaration_fallback(key, entry['value']) for key, entry in self.ext.entries.items()
                   if key.startswith('view/') and isinstance(entry.get('value'), dict)
                   and entry['value'].get('owner') == 'agents'
                   and (entry['value'].get('agent_binding') is True or entry['value'].get('publication_paused') is True)}
        for key, row in self.ext.entries.items():
            saved = row.get('value')
            if not key.startswith('doc/agent-restore/views/') or not isinstance(saved, dict):
                continue
            rid = saved.get('resource')
            if isinstance(rid, str) and 0 < len(rid) <= 128 and rid.isprintable() and agent_session.reported({'data': {'agent': {'session': saved.get('session')}}}):
                entries['view/agents-session-' + rid] = {'kind': 'panel', 'title': 'Session ' + label(rid, 128),
                    'items': [{'type': 'text', 'text': 'Saved session details are loading.'}]}
        for r in list(self.ext.resources.values()) if resources is None else resources:
            if r.get("kind") != "agent":
                continue
            rid = r["id"]
            # `resource` names the agent this pane shows: context.resource / resource_kind for keys and menus.
            entries.setdefault("view/"+view(rid), self.declaration_fallback("view/"+view(rid),
                redeclare_view(self.ext, view(rid), {"kind": "panel", "title": "Agent "+rid, "resource": rid})))
            # Every popup this agent can open is declared with the agent, not on click. A popup reply names a view the
            # client must already know: a view written by the same click can reach a client after the reply, and the
            # popup is then dropped ("popup: no view"). Opening a popup writes no workspace state.
            for popup, title in (("stop", "Stop agent"), ("requests", "Pending requests"), ("settings", "Agent settings"), ("session", "Session"),
                                 ("send", "Send to agent"), ("retry", "Send again?"), ("send-edit", "Edit queued message"), ("send-queue", "Message queue"), ("native-queue-details", "Queue details"), ("queue-dismiss", "Clear local queue rows"), ("pane", "Agent pane"), ("tools", "Tools"), ("tool-output", "Tool output"), ("thinking", "Thinking"), ("children", "Child agent"),
                                 *(("startup-" + category, "Start-up · " + title) for category, title in
                                   {"identity": "Identity", **agent_transcript.STARTUP_CATEGORIES}.items())):
                entries[f"view/agents-{popup}-{rid}"] = {"kind": "panel", "title": f"{title} {rid}", "items": [
                    {"type": "text", "text": "Loading… (stays if the agents extension is not running)"}]}
            # Static mouse-only entries; clients join the panel's live scalars as menu.<key>.
            actions = [("abort", "Abort", "agents.abort", {"menu.agent_working": True}, self.supported(r, "abort")),
                       ("clear_queue", "Clear queue", "agents.clear_queue", {"menu.agent_queued": True}, self.supported(r, "clear_queue")),
                       ("restart", "Restart agent…", "agents.restart", {"live": True}, self.can_stop(r)),
                       ("stop", "Stop agent…", "agents.stop", {"live": True}, self.can_stop(r)),
                       ("settings", "Agent settings…", "agents.config", {"live": True}, self.has_settings(r)),
                       ("pane", "Pane options…", "agents.pane", {"live": True}, True),
                       ("startup", "Start-up details…", "agents.startup", {"live": True}, True),
                       ('notify_parent_on', 'Notify parent when idle: On', 'agent-notices.toggle', {'menu.notify_parent_on': True}, True),
                       ('notify_parent_off', 'Notify parent when idle: Off', 'agent-notices.toggle', {'menu.notify_parent_off': True}, True),
                       ("forget", "Forget agent", "agents.forget", {"menu.agent_forgettable": True}, True)]
            for i, (key, title, command, condition, supported) in enumerate(actions):
                if supported:
                    entries[f"menu/agents.{rid}.{key}"] = {"where": "pane", "label": title, "command": command,
                        "args": {"resource": rid, **({"category": "identity"} if key == "startup" else {})}, "when": {"resource": rid, "resource_kind": "agent", **condition},
                        "group": "agent", "order": 100 + i}
        return entries

    def refresh(self, prune_views=False):
        with self.lock:
            signature = self.current_signature()
            changed = signature != self.signature
            if not changed and not prune_views:
                return
            entries = self.declarations()
            def prune():
                with self.ext.cache_lock:
                    shown = {view for key, entry in self.ext.entries.items() if key.startswith("layout/")
                             for view in views_in(entry.get("value", {}))}
                    stale = []
                    for key, entry in self.ext.entries.items():
                        if not isinstance(entry.get("value"), dict) or entry["value"].get("owner") != "agents":
                            continue
                        rid = next((key[len(prefix):] for prefix in OWNED_PREFIXES if key.startswith(prefix)), "")
                        orphan = rid.startswith("r") and rid[1:].isascii() and rid[1:].isdigit() and rid not in self.ext.resources
                        if ((key.startswith("menu/agents.r") and key not in entries)
                                or (orphan and key[5:] not in shown
                                    and not (key.startswith('view/agents-session-') and key in entries))):
                            stale.append(key)
                    ops = [{"op": "delete", "key": key, "expect": self.ext.version(key)} for key in stale]
                if stale:
                    self.ext.apply(ops, "agents: stale actions/panels")
                    for key in stale:
                        if key.startswith("view/"):
                            self.publish(key[5:], None)  # release this publisher's derived cache too
            try:
                self.ext.retrying(prune)
            except VqroError as error:
                if error.kind != "invalid":
                    raise
                # A layout can reference a view after our scan; atomic validation refused the
                # delete. Leave it intact and let the subsequent entries event re-evaluate.
            if changed or prune_views:
                self.ext.contribute(entries)
            self.signature = signature

    def publication_targets(self):
        """Live values, not occurrences: repeated occurrences share one declaration."""
        agents = {rid for rid, resource in self.ext.resources.items() if resource.get('kind') == 'agent'}
        targets = set()
        for rid in agents:
            entry = self.ext.value('view/' + view(rid)) or {}
            if not entry.get('publication_paused') and (not entry.get('agent_binding') or entry.get('resource') == rid):
                targets.add(view(rid))
        targets.update(key[5:] for key, entry in self.ext.entries.items() if key.startswith('view/')
                       and isinstance(entry.get('value'), dict) and entry['value'].get('agent_binding') is True
                       and entry['value'].get('resource') in agents and not entry['value'].get('publication_paused'))
        return targets

    def publication_changed(self, target, content):
        # Keep dedupe caches on the SAME admitted source, not a second full/compact
        # transcript cache after an aggregate-budget rebalance.
        if target in self.published_aliases:
            if content is None:
                self.published_aliases.pop(target, None)
            else:
                self.published_aliases[target] = content
        for rid in tuple(self.published):
            if view(rid) == target:
                if content is None:
                    self.published.pop(rid, None)
                else:
                    self.published[rid] = content

    def publish(self, target, content, *, ordinary=False):
        return self.display.publish(target, content, ordinary=ordinary)

    @staticmethod
    def binding_content(content, entry, restarts=None):
        notices = entry.get('agent_notice') or []
        if not isinstance(notices, list) or len(notices) > 4 or any(not isinstance(item, dict) for item in notices):
            return content
        from agent_restart_text import pane_notices
        notices = pane_notices(notices)  # display-only removal of the exact pre-fix restart banner
        warnings = restarts.pane_warning(entry.get('resource')) if restarts is not None else []
        if not notices and not warnings:
            return content
        items = list(content.get('items', []))
        restored = [row for row in notices if row.get('id') == 'restart-unpause']
        other = [row for row in notices if row.get('id') != 'restart-unpause']
        boundary = next((index for index, row in enumerate(items) if row.get('type') == 'composer' or row.get('id') == 'gear'), len(items))
        return dict(content, items=[*items[:boundary], *restored, *items[boundary:], *other, *warnings])

    def publish_panel(self, resource):
        rid = resource["id"]
        # Canonical placement is only one presentation of this resource. A
        # retained old endpoint must not overwrite a view explicitly rebound to
        # another resource, but its other aliases/popups still follow its facts.
        target = self.ext.value('view/' + view(rid)) or {}
        canonical = not target.get('publication_paused') and \
                    (not target.get('agent_binding') or target.get('resource') == rid)
        # Commands (agents.show after its snapshot) and events both publish this panel. Read the
        # resource from the cache inside the lock, so the last publication always uses the newest
        # facts: an older copy can never overwrite the embedded native view with the fallback.
        with self.lock:
            resource = self.ext.resources.get(rid) or resource
            try:
                content = self.panel(resource)
                with self.log_lock:
                    self.logged.pop((rid, "pane"), None)  # a good draw: the next failure is news again
            except Exception as error:  # noqa: BLE001 - this agent's pane says so; the others keep updating
                if self.strict:
                    raise
                self.log_failure(rid, "pane", error)
                content = broken_panel(resource, error)
            canonical_content = self.binding_content(content, target, self.restarts)
            if canonical and self.published.get(rid) != canonical_content:
                self.published[rid] = self.publish(view(rid), canonical_content, ordinary=True)
            # Alias bindings are normal agent panels backed by the same bounded
            # item stream, not another runtime or conversation attachment.
            for key, entry in list(self.ext.entries.items()):
                value = entry.get('value') or {}
                if key.startswith('view/') and value.get('agent_binding') is True and value.get('resource') == rid and not value.get('publication_paused'):
                    alias = key[5:]
                    if alias == view(rid):
                        continue
                    alias_content = self.binding_content(self.panel(resource, target=alias), value, self.restarts)
                    if self.published_aliases.get(alias) != alias_content:
                        self.published_aliases[alias] = self.publish(alias, alias_content, ordinary=True)
            if rid in self.open_send_queues:
                self.publish('agents-send-queue-' + rid, self.queue_panel(resource))
            if rid in self.open_children:
                self.publish("agents-children-" + rid, self.child_panel(resource, self.open_children[rid]))
            if rid in self.open_tools:
                try:
                    table = self.tools_panel(resource, self.open_tools[rid])
                except Exception as error:  # noqa: BLE001
                    if self.strict:
                        raise
                    self.log_failure(rid, "tools table", error)
                    table = broken_panel(resource, error)
                if self.published_tools.get(rid) != table:
                    self.publish("agents-tools-" + rid, table)
                    self.published_tools[rid] = table
            if rid in self.open_tool_output:
                tool, epoch = self.open_tool_output[rid]
                output = self.tool_output_panel(resource, tool, epoch)
                if self.published_tool_output.get(rid) != output:
                    self.publish('agents-tool-output-' + rid, output)
                    self.published_tool_output[rid] = output
            if rid in self.open_thinking:
                try:
                    table = self.thinking_panel(resource, self.open_thinking[rid])
                except Exception as error:  # noqa: BLE001
                    if self.strict:
                        raise
                    self.log_failure(rid, "thinking table", error)
                    table = broken_panel(resource, error)
                if self.published_thinking.get(rid) != table:
                    self.publish("agents-thinking-" + rid, table)
                    self.published_thinking[rid] = table
            for category in self.open_startup.get(rid, ()):
                try:
                    startup = self.startup_panel(resource, category)
                except Exception as error:  # noqa: BLE001
                    if self.strict:
                        raise
                    self.log_failure(rid, "start-up table", error)
                    startup = broken_panel(resource, error)
                if self.published_startup.get((rid, category)) != startup:
                    self.publish("agents-startup-" + category + "-" + rid, startup)
                    self.published_startup[(rid, category)] = startup
            if rid in self.open_pane:
                try:
                    gear = self.gear_panel(resource)
                except Exception as error:  # noqa: BLE001
                    if self.strict:
                        raise
                    self.log_failure(rid, "pane options", error)
                    gear = broken_panel(resource, error)
                if self.published_pane.get(rid) != gear:
                    self.publish("agents-pane-" + rid, gear)
                    self.published_pane[rid] = gear

    def publish_gone(self, rid):
        self.reconcile_queue(rid)
        with self.lock:
            self.send_queue.retire_resource(rid)  # history only; retained choices remain protected
        self.table_pages.pop(rid, None)
        for key in list(self.table_pages):
            if isinstance(key, tuple) and key[0] == rid:
                self.table_pages.pop(key, None)
        self.thinking_scopes.pop(rid, None)
        self.published.pop(rid, None)
        with self.log_lock:  # the agent is gone: so are its logged errors
            for key in [k for k in self.logged if k[0] == rid]:
                del self.logged[key]
        self.open_pane.discard(rid)
        self.published_pane.pop(rid, None)
        self.open_tools.pop(rid, None)
        if rid in self.open_tool_output:
            self.publish('agents-tool-output-' + rid, {'title': 'Tool output', 'items': [
                {'type': 'text', 'style': 'dim', 'text': 'Agent gone. Nothing was run.'}]})
        self.open_tool_output.pop(rid, None)
        self.published_tool_output.pop(rid, None)
        if rid in self.open_thinking:
            self.publish("agents-thinking-" + rid, {"items": [{"type": "text", "style": "dim", "text": "Agent gone."}]})
        self.open_thinking.pop(rid, None)
        self.published_thinking.pop(rid, None)
        for category in self.open_startup.pop(rid, ()):
            self.publish("agents-startup-" + category + "-" + rid, {"items": [{"type": "text", "style": "warn",
                "text": "Agent gone; start-up details are no longer current."}]})
            self.published_startup.pop((rid, category), None)
        if rid in self.open_children:
            self.publish("agents-children-" + rid, {"items": [{"type": "text", "style": "warn", "text": "Parent agent gone; child activity is no longer current."}]})
        self.open_children.pop(rid, None)
        self.published_tools.pop(rid, None)
        entry = self.ext.entries.get("view/"+view(rid), {})
        value = entry.get('value', {})
        if value.get('publication_paused') or (value.get('agent_binding') and
                value.get('resource') != rid and value.get('resource') in self.ext.resources):
            return
        if entry.get("value", {}).get("owner") == "agents":
            restarts = getattr(self, 'restarts', None)
            pending = restarts.pending_panel(rid) if restarts is not None else None
            self.publish(view(rid), pending or {"items": [{"type": "text", "style": "warn",
                "text": "This agent is no longer connected. You can close this tab."}, *self.sessions.gone_rows(rid)]})

    def publish_panels(self, resources=None):
        if resources is None:
            self.published = {rid: content for rid, content in self.published.items() if rid in self.ext.resources}
        for key in list(self.table_pages):
            if isinstance(key, tuple) and 'view/' + key[1] not in self.ext.entries:
                self.table_pages.pop(key, None)
        for r in list(self.ext.resources.values()) if resources is None else resources:
            if r.get("kind") == "agent":
                self.isolated(r.get("id"), "publish", self.publish_panel, r)
        if resources is None:
            for key, entry in list(self.ext.entries.items()):
                if panel_key(key) and entry["value"].get("owner") == "agents" and entry['value'].get('resource', key[12:]) not in self.ext.resources:
                    self.publish_gone(key[12:])

    def event(self, kind, event):
        from agent_launch_wait import remember
        remember(self.ext, kind, event)
        self.sessions.event(kind, event)
        if kind in ("entries", "resource", "resource.removed", "provider", "missed"):
            if kind == 'entries' and any(change.get('key') == VIEW_DEFAULTS or change.get('key', '').startswith(VIEW_PANE)
                    for change in event.get('changes') or [] if isinstance(change, dict)):
                self.migrate_view_profiles()
            self.refresh(prune_views=kind in ("entries", "resource.removed", "missed"))
            if kind != "entries":
                self.sync_conversations()
            else:  # a pane's view settings or the defaults changed: redraw those panes
                keys = [c.get("key", "") for c in event.get("changes") or [] if isinstance(c, dict)]
                with self.ext.cache_lock:
                    selected_profiles = profile_keys(self.ext.entries)
                if (VIEW_DEFAULTS in keys or "doc/settings/collections" in keys or "extension/test-unit" in keys or selected_profiles.intersection(keys) or
                        any(key.startswith(('layout/', 'view/')) for key in keys)):
                    self.publish_panels([self.ext.resources[rid] for rid in self.conversations if rid in self.ext.resources])
                else:
                    for key in keys:
                        r = self.ext.resources.get(key[len(VIEW_PANE):]) if key.startswith(VIEW_PANE) else None
                        if r is not None:
                            self.publish_panel(r)
            if kind in ("resource", "resource.removed", "missed") and self.tier1:
                self.prune_tier1()
            if kind == "entries":
                if agent_model_settings.ACCOUNT_SETTINGS in keys:
                    for rid in tuple(self.open_settings):
                        resource = self.ext.resources.get(rid)
                        if resource:
                            self.publish('agents-settings-' + rid, self.settings_panel(resource))
                return
            changed = event.get("id") if kind in ("resource", "resource.removed") else None
            selected = [r for r in self.ext.resources.values() if r.get("kind") == "agent" and (r["id"] == changed or r.get("host") == changed)] if changed else None
            self.publish_panels(selected)
            if kind == "resource.removed" and changed:
                self.publish_gone(changed)
            if self.list_open and (not changed or self.ext.resources.get(changed, {}).get("kind") == "agent" or kind == "resource.removed"):
                self.publish_list()
            for rid in tuple(self.open_settings):
                if changed and rid != changed:
                    continue
                r = self.ext.resources.get(rid)
                self.publish("agents-settings-"+rid, self.settings_panel(r) if r else {"items": [{"type": "text", "text": "Agent is gone; nothing sent."}]})
                if not r:
                    self.open_settings.discard(rid)
            for rid in tuple(self.open_requests):
                if changed and rid != changed:
                    continue
                r = self.ext.resources.get(rid)
                if r:
                    self.publish("agents-requests-"+rid, self.requests_panel(r))
                else:
                    self.publish("agents-requests-"+rid, {"items": [{"type": "text", "text": "Agent is gone; nothing sent."}]})
                    self.open_requests.discard(rid)
        elif kind == 'view.content' and event.get('view') == 'agent-resume-bindings':
            self.publish_panels()
        elif kind == 'view.content' and event.get('view') == 'agent-notices':
            self.refresh()  # only availability changes declarations; status stays live
            self.publish_panels()
            for rid in tuple(self.open_settings):
                resource = self.ext.resources.get(rid)
                if resource:
                    self.publish('agents-settings-' + rid, self.settings_panel(resource))
        elif kind == 'view.content' and str(event.get('view', '')).startswith('coord-requests-'):
            r = self.ext.resources.get(event['view'][len('coord-requests-'):])
            if r and r.get('kind') == 'agent':
                self.publish_panel(r)
        elif kind == "view.content" and str(event.get("view", "")).startswith("agent-"):
            r = self.ext.resources.get(event["view"][6:])
            if r and r.get("kind") == "agent":
                self.publish_panel(r)


def main():
    ext = Extension("agents", event_types=["entries", "resource", "resource.removed", "provider", "view.content"],
                    view_content={"prefixes": ["agent-", "coord-requests-"]})
    Agents(ext)
    ext.run()


if __name__ == "__main__":
    main()
