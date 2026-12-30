"""The agent pane's conversation: panel rows from an agent's item-stream entities (agent-v0 section 4).

Runtime-neutral rendering and bounded derived view cursors: the same rows for every agent, built only from what the stream carries. Senders come
from the recorded `origin`, never from text; anything the agent doesn't report (times, durations) is left out, never
guessed. Rows use base panel features (`wrap` text, `children`/`expanded`), so every client can show them.
"""
import json
import hashlib
from collections import Counter
import os
import re
import time

from vqro_display import plain, sender_text
from agent_wording import status_icon
import agent_thinking
from agent_view_settings import KINDS, MODES

ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")  # CSI, OSC, 2-byte escapes
ROLE_LABEL = {"thought": "Thinking", "coordination": "Coordination", "system": "System"}
TOOL_ICON = {"pending": "…", "running": "…", "completed": "✓", "failed": "✗", "cancelled": "⊘"}
# Normal acknowledgement/insertion needs no label. Other stages retain evidence and uncertainty in plain words.
RECEIPT = {"recorded": "waiting to send", "held": "queued", "admitted": None, "accepted": None,
           "inserted": None, "queued": "queued", "dispatched": "sent; not confirmed",
           "handled": "handled by a command", "supplied": "provided as context", "read": "included in a model request",
           "rejected": "not delivered", "unknown": "delivery not confirmed", "indeterminate": "delivery not confirmed"}
MARKDOWN_ROW_BYTES = 60 * 1024  # under the 64 KiB per formatted row (core-protocol "Formatted text")
LINE_BYTES = 4096  # one row; longer lines are cut with a mark (display only, never a request's question)
TOOL_LINES = 12  # lines of a tool's output shown before "… N more lines" (redesign mockup)
HIDDEN_ROWS, HIDDEN_BYTES = 200, 8 * 1024
ARGS_BYTES = 8 * 1024
LOCATION_BYTES = 4 * 1024  # and the locations: the output keeps at least the remaining 12 KiB  # of those, the extra arguments: the output keeps the rest
STEP_CHILD_BYTES = 24 * 1024  # one tool line's details; with its copy (TOOL_COPY_BYTES) a step stays well under 40 KiB
ACTIVITY_BYTES = 64 * 1024  # one Activity row's steps (newest kept), well inside the panel's BUDGET
# A tool's output lines and copy, kept small: a turn can have dozens of calls, and the panel's BUDGET is shared.
OUTPUT_LINE_BYTES, TOOL_COPY_BYTES = 1024, 8 * 1024  # the rest of an output or a thought, one expand away
STEP_BYTES = 300  # a thinking step inside an Activity shows this much of its first line
FRAME_BYTES = 8 * 1024  # a framed message's body; longer ones stay plain rows (the panel budget counts both forms)
OTHER_FOLD = 4  # another agent's (or person's) message folds after this many lines (reply-13)
THOUGHT_LINES = 2  # thinking shows its first lines, then "▸ more" (the human's choice, reply-13)
THOUGHT_BLOCKS = ("thought", "thinking")
TOOL_CALL_BLOCKS = ("toolCall", "tool_call", "tool_use")
PACK_WIDTH = 120  # short one-word output lines (a file listing) are packed several to a row up to this width
# Preserve coverage when publishing without making it mandatory pre-submit context.
# A normal group keeps these notices outside the locally fitted output tail.
COVERAGE_GROUP = "agent-coverage"
HISTORY_GAP = {"id": "conversation-gap", "type": "text", "style": "dim",
               "group": COVERAGE_GROUP, "text": "Earlier messages not shown"}
BUDGET = 960 * 1024  # encoded conversation bytes; +32 KiB panel wrapper stays below the core's 1 MiB live cap
ACTIVITY_NAME_BYTES = 128  # display-only native tool name, never arguments; the tail still reserves its exact bytes
FOLD_LINES = 40  # long messages always fold after this many lines

# View settings (AS10: nothing hidden by default; per pane, with workspace defaults). Each kind is shown, replaced by a
# one-line summary (expandable), or hidden with a count left in its place.
SUMMARY_FIELDS = ("time", "tokens", "tools", "lines", "words", "files")
DEFAULT_VIEW = {"thinking": "show", "tools": "summary", "system": "show", "summary": ["time", "tokens", "tools"],
                "hidden_senders": []}


def view_settings(*layers):
    """Workspace defaults, then pane overrides; ignore legacy density without rewriting saved data."""
    out = dict(DEFAULT_VIEW)
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        for kind in KINDS:
            if layer.get(kind) in MODES:
                out[kind] = layer[kind]
        if isinstance(layer.get("summary"), list):
            out["summary"] = [f for f in SUMMARY_FIELDS if f in layer["summary"]]
        if isinstance(layer.get("hidden_senders"), list):
            out["hidden_senders"] = [k for k in layer["hidden_senders"] if isinstance(k, str)][:64]
    return out


def clip(text, size=LINE_BYTES):
    wire = text.encode()
    return text if len(wire) <= size else wire[:size - 3].decode("utf-8", errors="ignore") + "…"


COPY_BYTES = 16 * 1024  # a row's copy payload; larger ones are left out (y then copies the selected line)


def copyable(text, limit=COPY_BYTES):
    """The copy payload for a row, or None when it would cost more of the pane's budget than it is worth."""
    return text if text and len(text.encode()) <= limit else None


def when(ms):
    return time.strftime("%H:%M", time.localtime(ms / 1000)) if type(ms) is int and ms > 0 else None


def duration(start, end):
    if type(start) is not int or type(end) is not int or end < start:
        return None
    seconds = (end - start) / 1000
    return f"{seconds:.1f}s" if seconds < 10 else f"{seconds:.0f}s" if seconds < 120 else f"{seconds / 60:.0f}m"


def tool_elapsed_ms(value):
    """Native elapsed milliseconds for display/sorting; missing is unknown, never an observed timer."""
    elapsed = value.get("duration_ms")
    if type(elapsed) is int and elapsed >= 0:
        return elapsed
    start, end = value.get("started_ms"), value.get("ended_ms")
    return end - start if type(start) is int and type(end) is int and end >= start else None


def tool_time(value):
    """A tool's Duration: exact native milliseconds below one second; missing remains unknown."""
    elapsed = tool_elapsed_ms(value)
    return f"{elapsed} ms" if elapsed is not None and elapsed < 1000 else duration(0, elapsed) if elapsed is not None else None


def tool_clock(value):
    """A labelled clock, never an inferred execution time. Return (display, numeric sort key)."""
    start = value.get("started_ms")
    if when(start):
        return when(start), start
    end = value.get("ended_ms")
    if when(end):
        return when(end) + " finished", end
    native = value.get("native")
    at = value.get("at_ms")
    if isinstance(native, dict) and isinstance(native.get("toolCallId"), str) and type(native.get("timestamp")) is int \
            and native["timestamp"] == at and when(at):
        return when(at) + " finished", at
    if value.get("historical") is not True and when(value.get("seen_ms")):
        seen = value["seen_ms"]
        return when(seen) + " seen", seen
    return "", None


_ALL_LINK_TARGETS = object()  # private worst-case sizing pass, never a published action set


def link_actions(row, value, resource, kind, available=None):
    """The same fenced Step jumps live under Actions and the keyboard menu, never a duplicate Link cell."""
    if not resource or not value.get("__links__"):
        return
    actions = []
    for link in value["__links__"]:
        if available is not _ALL_LINK_TARGETS and link["id"] not in (available or {}).get((link["kind"], link["run"]), set()):
            continue
        if link["kind"] == kind:
            command, args = "client.panel", {"action": "reveal", "row": link["id"]}
        else:
            command = "agents." + link["kind"]
            args = {"resource": resource, "selected_resource": resource, "run": link["run"], "row": link["id"]}
        actions.append({"text": "Step " + str(link["number"]), "command": command, "args": args})
    if not actions:
        return
    row["actions"] = row.get("actions", []) + actions
    row["menu"] = row.get("menu", []) + [{"label": action["text"], **action} for action in actions]


def plural(n):
    return "line" if n == 1 else "lines"


def lines(text, style=None, limit=None):
    """Wrapped text rows, one per line (control-safe); `limit` keeps the first lines and says how many more."""
    out = str(text).split("\n")
    more = len(out) - limit if limit and len(out) > limit else 0
    # focusable: the reader can move through the conversation, and `follow` keeps the newest row in view.
    rows = [{"type": "text", "wrap": True, "focusable": True, "text": clip(plain(line)), **({"style": style} if style else {})}
            for line in (out[:limit] if more else out)]
    if more:
        rows.append({"type": "text", "style": "dim", "text": f"… {more} more {plural(more)}"})
    return rows


def markdown_rows(text, style=None):
    """Independent markdown rows: split only between paragraphs, never inside fenced code or tables.

    An oversized paragraph stays one bounded row with an omission marker; source-copy is on the message header.
    """
    text = plain(text)
    if len(text.encode()) <= MARKDOWN_ROW_BYTES:
        return [{"type": "text", "wrap": True, "focusable": True, "format": "markdown", "text": text,
                 **({"style": style} if style else {})}]
    paragraphs, paragraph, fence = [], [], None
    for line in text.split("\n"):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if marker:
            run, tail = marker.groups()
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and not tail.strip():
                fence = None
        if not line.strip() and fence is None:
            if paragraph:
                paragraphs.append("\n".join(paragraph))
                paragraph = []
        else:
            paragraph.append(line)
    if paragraph:
        paragraphs.append("\n".join(paragraph))
    chunks, chunk = [], ""
    for paragraph in paragraphs:
        candidate = chunk + "\n\n" + paragraph if chunk else paragraph
        if chunk and len(candidate.encode()) > MARKDOWN_ROW_BYTES:
            chunks.append(chunk)
            chunk = paragraph
        else:
            chunk = candidate
    if chunk or not chunks:
        chunks.append(chunk)
    rows = []
    for chunk in chunks:
        if len(chunk.encode()) > MARKDOWN_ROW_BYTES:
            marker = "\n… omitted (row limit)"
            chunk = clip(chunk, MARKDOWN_ROW_BYTES - len(marker.encode())) + marker
        rows.append({"type": "text", "wrap": True, "focusable": True, "format": "markdown", "text": chunk,
                     **({"style": style} if style else {})})
    return rows


def content_rows(content, style=None, limit=None):
    """A message's or tool's `content`: always an array of typed blocks (agent-v0 section 3.2)."""
    rows = []
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind in THOUGHT_BLOCKS or kind in TOOL_CALL_BLOCKS:
            continue  # thinking is its own block (thought_rows); a tool call is its tool line, never a placeholder
        if kind == "text" and isinstance(block.get("text"), str) and not block["text"].strip():
            continue  # an empty text block shows nothing (Pi's empty system message left a bare "System" label)
        if kind == "text" and isinstance(block.get("text"), str):
            # Plain is the default; only an explicit markdown block is rendered as markdown (agent-v0 section 3.2).
            markdown = block.get("format") == "markdown" and not limit
            body = preview_body(block)
            rows += markdown_rows(body, style) if markdown else lines(body, style, limit)
        elif kind in ("image", "audio"):
            rows.append({"type": "text", "style": "dim", "text": f"[{kind}: {plain(str(block.get('mime') or '?'))}]"})
        elif kind in ("resource_link", "resource"):
            rows.append({"type": "text", "style": "link" if kind == "resource_link" else "dim", "text": "[" + clip(plain(str(block.get("name") or block.get("uri") or kind)), 512) + "]"})
        else:
            rows.append({"type": "text", "style": "dim", "text": f"[{plain(str(kind))} content]"})
    return rows


def preview_parts(block):
    """Render-time split only: canonical text (including the fallback note) is never edited."""
    text = block.get("text", "")
    if not isinstance(text, str):
        return "", None
    if block.get("_display_note") is True:
        return "", text.strip() or None
    shown, wire = block.get("_preview_shown"), text.encode()
    if type(shown) is not int or not 0 <= shown <= len(wire):
        return text, None
    try:
        body, suffix = wire[:shown].decode(), wire[shown:].decode()
    except UnicodeDecodeError:
        return text, None
    return (body, suffix.strip()) if suffix.startswith("\n\n") and suffix.strip() else (text, None)


def preview_body(block):
    return preview_parts(block)[0]


def native_turn_failed(value):
    native = value.get('native') if isinstance(value.get('native'), dict) else {}
    return value.get('final') is True and native.get('stopReason') == 'error'


def failed_turn_words(value):
    native = value.get('native') if isinstance(value.get('native'), dict) else {}
    raw = native.get('errorMessage')
    if not isinstance(raw, str) or not raw.strip():
        return 'reason not reported'
    words = plain(raw).split()[:6]
    # Keep identifiers/URLs/key-shaped diagnostics behind the explicit Copy details action.
    if any(len(word) > 24 or not word.strip(".,;!?()'").replace("'", '').isalpha() for word in words):
        return 'reason in Details'
    return ' '.join(words) + ('…' if len(plain(raw).split()) > 6 else '')


def record_reply_notes(value):
    """A native-record cut belongs to its assistant body, including an empty prefix."""
    native = value.get('native') if isinstance(value.get('native'), dict) else {}
    size = native.get('native_record_bytes')
    if value.get('role') != 'assistant' or type(size) is not int or size <= 0:
        return []
    content = value.get('content') if isinstance(value.get('content'), list) else []
    if not any(isinstance(part, dict) and part.get('_display_note') is True for part in content):
        return []
    return [{'type': 'text', 'style': 'dim', 'wrap': True, 'text': 'Reply continues in Pi'}]


def preview_notices(value):
    """Generic cuts stay outside folds; native tool/reply cuts are row/message-local."""
    native = value.get('native') if isinstance(value.get('native'), dict) else {}
    size = native.get('native_record_bytes')
    if tool_record_output(value) or (type(size) is int and size > 0):
        return []
    rows = []
    blocks = value.get("content", []) if isinstance(value.get("content"), list) else []
    for block in [value] + blocks:
        if not isinstance(block, dict) or block.get("type") in THOUGHT_BLOCKS or value.get("role") == "thought":
            continue
        _, note = preview_parts(block)
        if note:
            rows.append({"type": "text", "wrap": True, "style": "dim", "text": clip(plain(note), 512)})
    return rows


def thinking_preview_notices(value):
    """Only witnessed byte loss merits a Thinking detail notice, including legacy fitted blocks."""
    rows = []
    blocks = value.get("content", []) if isinstance(value.get("content"), list) else []
    for block in blocks:
        if not isinstance(block, dict) or not (block.get("type") in THOUGHT_BLOCKS or value.get("role") == "thought"):
            continue
        _, note = preview_parts(block)  # validates the UTF-8 offset and the separated suffix
        original, shown = block.get("_preview_bytes"), block.get("_preview_shown")
        if note and type(original) is int and type(shown) is int and 0 <= shown < original:
            rows.append({"type": "text", "wrap": True, "style": "dim",
                         "text": f"This thinking is no longer retained here: {shown} of {original} bytes kept"})
    return rows


def thought_source(value):
    """Resolve only an explicit owner's verified fragments; no missing/stale bytes become copy payload."""
    entities, owner = value.get("__thought_entities__"), value.get("__thought_owner__")
    content = value.get("content") if isinstance(value.get("content"), list) else []
    texts, complete, seen = [], True, set()
    for part in content:
        if not isinstance(part, dict) or not (value.get("role") == "thought" or part.get("type") in THOUGHT_BLOCKS):
            continue
        if "text_ref" in part:
            ref = part["text_ref"]
            marker = ref.get("part") if isinstance(ref, dict) else None
            if type(marker) is not int or marker in seen or not isinstance(entities, dict) or not isinstance(owner, tuple):
                return "", False, False
            seen.add(marker)
            resolved = agent_thinking.resolve(entities, owner, part, value.get("child"))
            if resolved is None:
                return "", False, False
            text, whole = resolved
            texts.append(text)
            complete = complete and whole
        elif isinstance(part.get("text"), str):
            body, note = preview_parts(part)
            texts.append(body)
            original, shown = part.get("_preview_bytes"), part.get("_preview_shown")
            complete = complete and not (note and type(original) is int and type(shown) is int and shown < original)
        elif isinstance(part.get("thinking"), str):
            texts.append(part["thinking"])
    return "\n".join(texts), complete and bool(texts), bool(texts)


def thought_text(value):
    """The reasoning a message carries: its thought blocks (an assistant message), or its text (a thought message)."""
    if "__thought_entities__" in value:
        return thought_source(value)[0]
    content = value.get("content") if isinstance(value.get("content"), list) else []
    if value.get("role") == "thought":
        return "\n".join(preview_body(b) for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    blocks = [b for b in content if isinstance(b, dict) and b.get("type") in THOUGHT_BLOCKS]
    text = "\n".join(preview_body(b) if isinstance(b.get("text"), str) else str(b.get("thinking") or "") for b in blocks).strip()
    if not text and value.get("final") is True and any(b.get("thinkingSignature") for b in blocks):
        return "thinking · content not shared by the model"
    return text


# Nested containers inspected by the publication contract guard (src/panel_contract.rs).
NESTED_ROW_KEYS = ("children", "chips", "items", "toolbar", "pages")


def contract_safety(row):
    """src/panel_contract.rs `safety`."""
    return row.get("essential") is True or row.get("style") in ("warn", "error") or row.get("type") == "composer"


def contract_interactive(row):
    """src/panel_contract.rs `interactive`, exactly (keys, toggle/select, nested rows, detail panel, fallback)."""
    if not isinstance(row, dict):
        return False
    if contract_safety(row) or row.get("type") in ("toggle", "select"):
        return True
    if any(key in row for key in ("command", "input", "options", "pick", "actions", "menu", "column_actions",
                                  "on_toggle", "title_actions")):
        return True
    if any(isinstance(row.get(key), list) and any(contract_interactive(child) for child in row[key])
           for key in NESTED_ROW_KEYS):
        return True
    if "detail_panel" in row and contract_interactive(row["detail_panel"]):
        return True
    fallback = row.get("fallback")
    if isinstance(fallback, list):
        return any(contract_interactive(child) for child in fallback)
    return "fallback" in row and contract_interactive(fallback)


def contract_variant(value, row):
    """src/panel_contract.rs `variant`: "omit" only for non-interactive rows; text variants never for safety rows."""
    if value == "omit":
        return not contract_interactive(row)
    if contract_safety(row) or not isinstance(value, dict) or not set(value) <= {"text", "description", "fold"}:
        return False
    def short(text):
        return isinstance(text, str) and len(text.encode()) <= 8192
    fold = value.get("fold", 1)
    return (short(value.get("text")) and ("description" not in value or short(value["description"]))
            and type(fold) is int and 1 <= fold <= 65535)


def enforce_presentation_contract(rows):
    """Last-step guard before publication: drop any optional compact/presentation variant the core
    would refuse, so one row can never make the core reject the WHOLE panel (composer included).
    The row itself stays, always shown: dropping an optional hint never hides content or actions."""
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        if "compact" in row and not contract_variant(row["compact"], row):
            row.pop("compact")
        presentation = row.get("presentation")
        if isinstance(presentation, dict) and "otherwise" in presentation \
                and not contract_variant(presentation["otherwise"], row):
            row["presentation"] = {key: value for key, value in presentation.items() if key != "otherwise"}
        enforce_presentation_contract(row.get("children"))
        enforce_panel_contract(row.get("detail_panel"))
    return rows


def enforce_panel_contract(panel):
    """Apply the row guard everywhere panel_contract.rs `validate` walks: items, toolbar, pages, object fallback."""
    if not isinstance(panel, dict):
        return panel
    for key in ("items", "toolbar"):
        enforce_presentation_contract(panel.get(key))
    for page in panel.get("pages") if isinstance(panel.get("pages"), list) else []:
        enforce_panel_contract(page)
    if isinstance(panel.get("fallback"), dict):
        enforce_panel_contract(panel["fallback"])
    return panel


def hidden_rows(texts, style, line_bytes=LINE_BYTES):
    """The rows one expand away (the rest of a tool's output or of a thought), bounded so that one huge output can't
    crowd the conversation out of the panel's budget: HIDDEN_ROWS rows or HIDDEN_BYTES, then a count of the rest."""
    rows, size = [], 0
    for i, line in enumerate(texts):
        text = clip(plain(line), line_bytes)
        size += len(text.encode())
        if i >= HIDDEN_ROWS or size > HIDDEN_BYTES:
            rows.append({"type": "text", "style": "dim", "text": f"… {len(texts) - i} more {plural(len(texts) - i)} not shown here"})
            break
        rows.append({"type": "text", "wrap": True, "focusable": True, "style": style, "text": text})
    return rows


def thought_rows(eid, text, limit=THOUGHT_LINES):
    """Thinking as a dim block with a left rule: the first lines, then "▸ more" with the rest one expand away."""
    out = [line.replace("**", "") for line in text.split("\n") if line.strip()]  # thinking is plain text: no bold marks
    rows = [{"type": "text", "wrap": True, "focusable": True, "style": "dim", "text": "┊ " + clip(plain(line))}
            for line in out[:limit]]
    if len(out) > limit:
        rows.append({"id": "th:" + eid, "text": "more", "style": "dim", "expanded": False,  # clients draw the ▸
                     "children": hidden_rows(["┊ " + line for line in out[limit:]], "dim")})
    return rows


def bound_principal(resource):
    """Launcher identity, or the runtime's evidenced logical tool identity (not a hello/name claim)."""
    data = resource.get('data') if isinstance(resource.get('data'), dict) else {}
    facts = data.get('agent') if isinstance(data.get('agent'), dict) else {}
    tag = resource.get('principal') or facts.get('principal')
    if tag:
        return tag if isinstance(tag, str) else None
    capabilities = facts.get('caps') if isinstance(facts.get('caps'), dict) else {}
    agent = capabilities.get('agent') if isinstance(capabilities.get('agent'), dict) else {}
    tag = facts.get('tool_principal') if agent.get('tool_principal') == 'env' else None
    return tag if isinstance(tag, str) else None


def sender_label(resource, rid):
    if resource.get('available') is False or resource.get('stale') is True:
        return None
    name = resource.get('name')
    if (not isinstance(name, str) or not name.strip() or len(name.encode()) > 256
            or not isinstance(rid, str) or not rid or len(rid.encode()) > 128 or sender_text(rid) != rid):
        return None
    return f'{sender_text(name)} [{rid}]'


def complete_user_text(value):
    """One complete literal native text block; previews/media/unfinished input do not prove equality."""
    content = value.get('content')
    if value.get('role') != 'user' or value.get('final') is not True or not isinstance(content, list) or len(content) != 1:
        return None
    block = content[0]
    if not isinstance(block, dict) or block.get('type') != 'text' or not isinstance(block.get('text'), str) or block.get('_display_note'):
        return None
    if '_preview_bytes' in block or '_preview_shown' in block:
        original, shown = block.get('_preview_bytes'), block.get('_preview_shown')
        if type(original) is not int or type(shown) is not int or original != shown or shown > len(block['text'].encode()):
            return None
    return block['text']


def display_user_message(value, receipts, names):
    """Move only an exact receipt-proved sender_header preface into source/Details."""
    resource = names.resources.get(names.agent) or {}
    data = resource.get('data')
    agent = data.get('agent') if isinstance(data, dict) else {}
    caps = agent.get('caps') if isinstance(agent, dict) else {}
    send = caps.get('agent.send') if isinstance(caps, dict) else {}
    origins = send.get('origin') if isinstance(send, dict) else None
    if not isinstance(origins, list) or not any(isinstance(row, dict) and row.get('as') == 'attributed_user'
                                               and row.get('role') == 'user' and row.get('frame') == 'sender_header'
                                               for row in origins):
        return value  # unknown/custom native framing is never inferred from body text
    delivery = value.get('delivery')
    receipt = receipts.get(delivery) if isinstance(delivery, str) else None
    text = complete_user_text(value)
    if not isinstance(receipt, dict) or text is None or receipt.get('rendering') != 'attributed_user':
        return value
    origin = receipt.get('origin')
    if (receipt.get('delivery', delivery) != delivery or not isinstance(origin, dict)
            or origin != value.get('origin') or not isinstance(origin.get('kind'), str)
            or origin['kind'] in ('owner', 'human')):
        return value  # owner/human attributed_user may be literal text: contract.rs owner_human
    prefix = 'Message from unknown sender (unverified)'
    if receipt.get('quoted') is not None:
        prefix += '\nForwarded attribution is unverified.'
    prefix += '\n\n'
    if not text.startswith(prefix):
        return value
    return dict(value, content=[dict(value['content'][0], text=text[len(prefix):])],
                _source_text=text, _native_preface=prefix)


class Names:
    """Recorded origin first; uniquely matched local sends can add display-only attribution."""

    def __init__(self, resources, agent, owner=None, attribution=None):
        self.resources, self.agent, self.owner = resources, agent, owner
        self.attribution = attribution or {}
        self._principals = None

    def by_principal(self, principal):
        """The unique launcher-bound agent (top-level principal takes precedence over agent facts)."""
        if self._principals is None:
            holders = {}
            for rid, r in self.resources.items():
                if not isinstance(r, dict) or r.get("kind") != "agent":
                    continue
                tag = bound_principal(r)
                if isinstance(tag, str) and tag not in ("", "undeclared", "owner-unset"):
                    holders.setdefault(tag, []).append((rid, r))
            self._principals = {tag: found[0] for tag, found in holders.items() if len(found) == 1}
        return self._principals.get(principal)

    def agent_name(self, rid):
        r = self.resources.get(rid) or {}
        return plain(str(r.get("name") or rid))

    def sender(self, value, eid=None):
        """(label, style, key): the key names the sender for filtering (you, agent, agent:rN, human:p, user)."""
        role = value.get("role")
        if role == "assistant":
            return self.agent_name(self.agent), "agent", "agent"
        if role in ROLE_LABEL:
            return ROLE_LABEL[role], "dim" if role in ("thought", "system") else None, role
        origin = value.get("origin") if isinstance(value.get("origin"), dict) else {}
        principal = origin.get("principal")
        known = isinstance(principal, str) and principal not in ("", "undeclared", "owner-unset")
        if known and self.owner is not None and principal == self.owner:
            return "You", "you", "you"  # the workspace owner's principal, as the core recorded it
        holder = self.by_principal(principal) if known and origin.get("sender") is None else None
        if holder is not None:
            label = sender_label(holder[1], holder[0])
            if label:
                return "Message from " + label, "other_agent", "principal:" + principal
        matched = self.attribution.get(eid)
        if matched and (not known or matched.get('principal') == principal):
            sender = matched.get('principal')
            if isinstance(sender, str) and sender not in ('', 'undeclared', 'owner-unset'):
                if sender == self.owner:
                    return 'You', 'you', 'you'
                holder = self.by_principal(sender)
                label = sender_label(holder[1], holder[0]) if holder else None
                return ('Message from ' + label, 'other_agent', 'principal:' + sender) if label else (
                    'From ' + sender_text(sender), 'plain', 'human:' + sender)
        key = 'human:' + principal if known else 'human:undeclared' if origin else 'user'
        return '', 'plain' if known else 'you', key  # native role is known; never guess a sender caption

    def match_basis(self, value, eid):
        """Disclose inferred attribution, not an already authoritative recorded origin."""
        matched = self.attribution.get(eid)
        if not matched or self.sender(value)[0] or not self.sender(value, eid)[0]:
            return None
        principal = matched['principal']
        holder = self.by_principal(principal)
        subject = ('your send' if principal == self.owner else
                   sender_text(self.agent_name(holder[0]) if holder else principal) + "'s send")
        at = when(matched.get('dispatched_ms'))
        identity = ('its delivery id.' if value.get('delivery') else 'its submission id.' if value.get('submission_id')
                    else 'its exact text (no delivery id recorded).')
        return 'Matched to ' + subject + (' at ' + at if at else '') + ' by ' + identity

    def sender_name(self, key):
        """A short name for a sender key, for the senders filter."""
        if key == "agent":
            return self.agent_name(self.agent)
        if key.startswith("agent:"):
            return self.agent_name(key[6:])
        if key.startswith("principal:"):
            holder = self.by_principal(key[10:])
            return (sender_label(holder[1], holder[0]) if holder else None) or 'Unnamed sender'
        if key.startswith('human:') and any(record.get('principal') == key[6:] for record in self.attribution.values()):
            return 'From ' + sender_text(key[6:])
        return {'you': 'You', 'user': 'User input'}.get(key, 'Unnamed sender')


def transform_names(names):
    """Only complete native names; missing/invalid evidence stays unknown."""
    if isinstance(names, list) and names and all(isinstance(n, str) and n for n in names):
        return clip(", ".join(plain(n) for n in names[:256]), 512)
    return "extensions (unknown which)"


def sender_presentation(value, names, eid=None):
    """Existing qualified name lookup, with display-only uncertainty; never identity authority."""
    label, style, key = names.sender(value, eid)
    if value.get('role') != 'user':
        return label, style, 'matched'
    if key == 'you' and label == 'You':
        return label, style, 'matched'
    if label.startswith('Message from ') and style == 'other_agent':
        return label[len('Message from '):], style, 'matched'
    origin = value.get('origin') if isinstance(value.get('origin'), dict) else {}
    claim = origin.get('sender') if isinstance(origin.get('sender'), str) else None
    quoted = value.get('quoted') if isinstance(value.get('quoted'), dict) else {}
    claim = claim or quoted.get('label')
    if isinstance(claim, str) and claim.strip():
        return clip(plain(claim), 256) + '?', 'plain', 'claimed'
    return 'unknown sender?', 'plain', 'unknown'


def message_rows(eid, value, names, receipts, show_time=True, fold=None, thinking="show", fields=("time",)):
    sender, style, verification = sender_presentation(value, names, eid)
    head = [sender] if sender else []
    matched = names.attribution.get(eid) or {}
    at = value.get('at_ms') or matched.get('dispatched_ms') or matched.get('created_ms')
    if show_time and when(at):
        head.append(when(at))
    delivery = value.get("delivery")
    if isinstance(delivery, str) and delivery in receipts:
        receipt = receipts[delivery]
        stage = RECEIPT.get(receipt.get("stage") if isinstance(receipt, dict) else receipt, "delivery status unknown")
        if stage:
            head.append(stage)
        # may_transform is a standing possibility, not evidence this message changed.
        # The pane title discloses it once; receipts still retain the original facts.
    invoked = value.get("invoked")
    if isinstance(invoked, dict) and invoked.get("kind") in ("skill", "template", "command") and isinstance(invoked.get("name"), str):
        head.append("ran " + invoked["kind"] + " " + clip(plain(invoked["name"]), 128))
    # The sender line is selectable and copies the whole message (client.copy, bound to y in the pane).
    whole = copyable(value.get('_source_text', text_of(value)))
    caption = ' · '.join(head)
    rows = [{"type": "text", "focusable": True, "id": "m:" + eid, "text": caption, "style": style or "bold",
             **({'sender': {'verification': verification}} if value.get('role') == 'user' else {}),
             **({"copy": whole} if whole else {})}]
    if value.get('role') == 'user':
        metadata = {field: value[field] for field in ('origin', 'quoted', 'delivery', 'submission_id') if field in value}
        basis = names.match_basis(value, eid)
        if basis:
            metadata['display_match_basis'] = basis
        if value.get('_native_preface'):
            metadata['original_preface'] = value['_native_preface']
        if not metadata:
            metadata['sender_status'] = 'Sender not recorded'
        if metadata:
            detail = copyable(json.dumps(metadata, ensure_ascii=True, sort_keys=True))
            if detail is not None:
                rows[0].setdefault('menu', []).append({'label': 'Copy details', 'command': 'client.copy', 'args': {'text': detail}})
    quoted = value.get("quoted")
    if isinstance(quoted, dict) and quoted.get("label") and verification == 'matched':
        rows.append({"type": "text", "style": "dim", "text": "quoting " + clip(plain(str(quoted["label"])), 256) + "?"})
    # The main message text is the conversation itself: the palette's normal foreground ("plain"), not the `muted`
    # that unstyled text rows get (the human's relay-42). Thinking and system text stay dim.
    body_style = "dim" if value.get("role") in ("thought", "system") else "plain"
    reasoning = thought_text(value) if value.get("role") != "thought" else ""
    if reasoning and thinking == "show":
        body = thought_rows(eid, reasoning)
    elif reasoning and thinking == "summary":
        body = [{"id": "s:" + eid, "style": "dim", "expanded": False,
                 "children": hidden_rows(["┊ " + line for line in reasoning.split("\n") if line.strip()], "dim"),
                 "text": summary_text("Thinking", [value], fields)}]
    else:
        body = []  # hidden, or no reasoning
    content = value.get("content")
    resource = names.resources.get(names.agent, {})
    status = resource.get("status") if isinstance(resource, dict) else None
    app = status.get("app") if isinstance(status, dict) else None
    data = resource.get("data") if isinstance(resource, dict) else None
    agent = data.get("agent") if isinstance(data, dict) else None
    # Headless Claude declares its native runtime facts rather than status.app (state.rs facts).
    claude = isinstance(agent, dict) and isinstance(agent.get("_claude"), dict)
    if value.get("role") == "assistant" and (app in ("pi", "claude", "claude-code", "codex") or claude) and isinstance(content, list):
        # Presentation convention only: native bridge blocks and source-copy stay unchanged.
        content = [{**block, "format": "markdown"} if isinstance(block, dict) and block.get("type") == "text"
                   else block for block in content]
    body += content_rows(content, body_style)
    if fold:  # share the message's source-line budget across plain and markdown blocks
        def row_lines(row):
            return row.get("text", "").count("\n") + 1 if row.get("format") == "markdown" else 1
        visible, hidden, used = [], [], 0
        for index, row in enumerate(body):
            if used >= fold:
                hidden.append(row)
                continue
            count = row_lines(row)
            if count > fold - used:
                # Preserve markup whole; existing generic text folding handles this row.
                row = dict(row, id=f"fm:{eid}:{index}", fold=fold - used, expanded=False)
            visible.append(row)
            used += count
        if hidden:
            count = sum(row_lines(row) for row in hidden)
            folded = {"id": "f:" + eid, "text": f"{count} more {plural(count)}", "style": "dim",
                      "children": hidden, "expanded": False}
            visible.append(folded)
        body = visible
    return rows + body


def reply_block(eid, value, names, receipts, view):
    """One whole-text inline fold; preserve heterogeneous/native non-text rendering as a disclosure."""
    rendered = message_rows(eid, value, names, receipts, True, None, "hide", view["summary"])
    head, body = rendered[0], rendered[1:]
    cut_notes = record_reply_notes(value)
    if cut_notes:
        body = [row for row in body if row.get('text') or row.get('children')] + cut_notes
    content = value.get("content") if isinstance(value.get("content"), list) else []
    source = next((preview_body(block) for block in content if isinstance(block, dict)
                   and block.get("type") == "text" and isinstance(block.get("text"), str) and preview_body(block).strip()), "")
    text_only = all(isinstance(block, dict) and
                    (block.get("type") in THOUGHT_BLOCKS or block.get("type") in TOOL_CALL_BLOCKS or
                     block.get("type") == "text" and isinstance(block.get("text"), str)) for block in content)
    formats = {row.get("format") for row in body}
    if source and text_only and not value.get("quoted") and len(formats) == 1 and not cut_notes:
        whole = plain("\n".join(preview_body(block) for block in content if block.get("type") == "text"))
        text_row = {"id": "m:" + eid, "type": "text", "focusable": True, "text": whole, "wrap": True, "style": "plain",
                    **({"format": "markdown"} if formats == {"markdown"} else {}),
                    **({"copy": head["copy"], "menu": [{"label": "Copy source", "command": "client.copy"}]} if "copy" in head else {})}
        # Optional fields: clients without folding show this same full text; unknown styles use standard folding.
        return dict(text_row, fold=1, fold_style="inline", expanded=True)
    first = next((line for line in source.split("\n") if line.strip()), "Assistant message")
    label = clip(plain(first), 512)
    return {"id": "m:" + eid, "type": "item", "focusable": True, "text": label, "style": "plain",
            "children": body or [{"type": "text", "text": ""}], "expanded": True,
            **({"copy": head["copy"], "menu": [{"label": "Copy source", "command": "client.copy"}]} if "copy" in head else {})}


def native_retry(value):
    """Pi's reported system note, not a lookalike sentence from an agent/user."""
    native = value.get("native")
    return value.get("role") == "system" and isinstance(native, dict) and native.get("type") == "auto_retry_start"


def retry_row(notes, names, receipts):
    """One stable display row; originals stay in the canonical stream and its details.

    Latest reported facts only, no countdown/attempt inference. Pi's canonical native
    object has attempt/delayMs but no HTTP status; 429 is explicit only at the start
    of its rendered errorMessage (runtime_notice in vqro-bridge-pi/state.rs).
    """
    _, latest = notes[-1]
    native = latest["native"]
    parts = ["Retrying"]
    reported = text_of(latest)
    if re.match(r"^Native retry scheduled(?: \(attempt [0-9]+\))?(?: after [0-9]+ms)?(?:; (?:success|failed))?: 429(?=\s|:|$)", reported):
        parts[0] += " after rate limit (429)"
    attempt, delay = native.get("attempt"), native.get("delayMs")
    if type(attempt) is int and attempt >= 0:
        parts.append(f"attempt {attempt}")
    if type(delay) is int and delay >= 0:
        whole, fraction = divmod(delay, 1000)
        seconds = str(whole) + ("." + f"{fraction:03}".rstrip("0") if fraction else "")
        parts.append(f"next in {seconds} s")
    children = []
    for note_id, value in notes:
        children.extend(message_rows(note_id, value, names, receipts))
        raw = json.dumps(value, ensure_ascii=False, indent=2)
        # Large JSON remains copyable in chunks before relay-41's ordinary pane
        # allocation (explicit middle omissions, canonical entities untouched).
        chunks = [{"type": "text", "wrap": True, "focusable": True, "style": "dim",
                   "text": plain(raw[index:index + COPY_BYTES // 4]), "copy": raw[index:index + COPY_BYTES // 4]}
                  for index in range(0, len(raw), COPY_BYTES // 4)]
        payload = copyable(raw)
        children.append({"id": "retry-json:" + note_id, "text": "Raw JSON", "style": "dim", "expanded": False,
                         "children": chunks, **({"copy": payload} if payload else {})})
    return {"id": "retry:" + notes[0][0], "text": " · ".join(parts), "style": "dim",
            "focusable": True, "expanded": False, "children": children}


def framed(eid, value, plain_rows, own=False, fold=OTHER_FOLD):
    """A message as a block on the card background (the human's relay-12 cards; feature `card`):
    - another sender's: framed too (`frame: true`), folding after OTHER_FOLD lines; clients without `card` draw today's
      framed block, and clients without `message`/`fold` the plain rows;
    - your own (`own`): a card without a frame, only on clients with `card` (`requires`), else the plain rows, so your
      messages never get the other senders' frame.
    Text-only messages up to FRAME_BYTES; anything else stays plain rows."""
    content = value.get("content") if isinstance(value.get("content"), list) else []
    if not content or any(not isinstance(b, dict) or b.get("type") != "text" or not isinstance(b.get("text"), str) for b in content):
        return plain_rows
    body = "\n\n".join(ANSI.sub("", b["text"]) for b in content).strip("\n")
    if not body or len(body.encode()) > FRAME_BYTES:
        return plain_rows
    head = plain_rows[0]
    title = head["text"] + "".join(" · " + r["text"] for r in plain_rows[1:2] if str(r.get("text", "")).startswith("quoting "))
    markdown = any(b.get("format") == "markdown" for b in content)
    return [{"type": "message", "id": head["id"], "text": title, "title": title, "body": body, "look": "card",
             **({"format": "markdown"} if markdown else {}), **({"fold": fold} if fold else {}), "focusable": True,
             **({} if own else {"frame": True}),
             **({"copy": head["copy"]} if head.get("copy") else {}),
             **({'sender': head['sender']} if isinstance(head.get('sender'), dict) else {}),
             **({'menu': [dict(action) for action in head['menu']]} if head.get('menu') else {}),
             **({"style": head["style"]} if head.get("style") not in (None, "bold") else {}),
             "requires": ["message", "card"] + (["fold"] if fold else []) if own else ["message", "fold"],
             "fallback": plain_rows}]


PRIMARY = {"bash": "command", "shell": "command", "read": "path", "edit": "path", "write": "path", "grep": "pattern",
           "find": "pattern", "ls": "path"}


def full_main_argument(name, args):
    """The reported main input, not the Target column's first-line/relative preview."""
    if not isinstance(args, dict):
        return str(args) if args not in (None, "") else None
    key = PRIMARY.get(str(name).lower())
    if key not in args or not isinstance(args[key], str):
        key = next((k for k, value in args.items() if isinstance(value, str) and value), None)
    return args[key] if key is not None else None


def bounded_tool_text(text, limit):
    raw = text.encode()
    kept = raw[:limit].decode('utf-8', errors='ignore')
    return kept, len(raw) - len(kept.encode())


def primary_argument(name, args):
    """The argument that says what a tool call did, as text: bash's command, read's path (with its range), else the first
    short string argument. Returns (text, the keys it used)."""
    if not isinstance(args, dict):
        return (clip(plain(str(args)), 200), set()) if args not in (None, "") else ("", set())
    key = PRIMARY.get(str(name).lower())
    if key not in args or not isinstance(args[key], str):
        key = next((k for k, v in args.items() if isinstance(v, str) and v), None)
    if key is None:
        return "", set()
    text, used = args[key], {key}
    if str(name).lower() == "read" and type(args.get("offset")) is int:
        end = args["offset"] + args["limit"] - 1 if type(args.get("limit")) is int else None
        text += f" · lines {args['offset']}–{end}" if end else f" · from line {args['offset']}"
        used |= {"offset", "limit"}
    return clip(plain(text.split("\n")[0]), 200), used


FILE_ARGS = ("path", "file_path", "file", "filename")
OPEN_ITEMS = 4  # "Open … in editor" entries per tool call


def files_of(name, args, locations, cwd):
    """The files a tool call names, as (absolute path, line or None): its locations, then a path argument. Relative
    paths resolve against the agent's reported folder (`session.cwd`); without one they are left out."""
    found = []
    for loc in locations if isinstance(locations, list) else []:
        if isinstance(loc, dict) and isinstance(loc.get("path"), str):
            found.append((loc["path"], loc.get("line") if type(loc.get("line")) is int and loc["line"] > 0 else None))
    if isinstance(args, dict):
        key = next((k for k in FILE_ARGS if isinstance(args.get(k), str) and args[k].strip()), None)
        if key:
            first = args.get("offset") if str(name).lower() == "read" and type(args.get("offset")) is int and args["offset"] > 0 else None
            found.append((args[key].strip(), first))
    out = []
    for path, line in found:
        if "\n" in path or "\0" in path or len(path) > 4096:
            continue
        if not path.startswith(("/", "~")) and not (len(path) > 2 and path[1] == ":" and path[2] in "\\/"):  # relative
            if not isinstance(cwd, str) or not cwd:
                continue
            path = cwd.rstrip("/\\") + "/" + path
        if all(path != p for p, _ in out):
            out.append((path, line))
    return out[:OPEN_ITEMS]


def output_rows(text, limit=TOOL_LINES):
    """A tool's output as wrapped rows: short one-word lines packed several to a row; the first `limit` rows, then
    "… N more lines" with the rest one expand away."""
    out = ANSI.sub("", text).split("\n")
    while out and not out[-1].strip():
        out.pop()
    if len(out) > 3 and all(len(line) <= 40 and " " not in line.strip() for line in out[1:]):
        packed, row = [out[0]], ""
        for word in out[1:]:
            if row and len(row) + 2 + len(word) > PACK_WIDTH:
                packed.append(row)
                row = ""
            row = word if not row else row + "  " + word
        out = packed + ([row] if row else [])
    rows = [{"type": "text", "wrap": True, "focusable": True, "style": "muted", "text": clip(plain(line), OUTPUT_LINE_BYTES)}
            for line in out[:limit]]
    if len(out) > limit:
        rows.append({"text": f"… {len(out) - limit} more {plural(len(out) - limit)}", "style": "dim", "expanded": False,
                     "children": hidden_rows(out[limit:], "muted", OUTPUT_LINE_BYTES)})
    return rows


def bounded_children(children, limit=None, what="lines"):
    """One tool line's details (arguments, locations, output, other content) within STEP_CHILD_BYTES, in order, then a
    count of what was left out: a small entity with thousands of arguments must not outgrow the panel (#74)."""
    kept, size = [], 0
    for i, child in enumerate(children):
        size += len(json.dumps(child, ensure_ascii=False).encode()) + 2
        if size > (limit or STEP_CHILD_BYTES):
            left = len(children) - i
            noun = what[:-1] if left == 1 else what
            kept.append({"type": "text", "style": "dim", "text": f"… {left} more {noun} not shown here (pane limit)"})
            break
        kept.append(child)
    return kept


def output_lines(output):
    """How many lines a tool's output has (a trailing newline ends the last line; it doesn't start another)."""
    return len(ANSI.sub("", output).rstrip("\n").split("\n")) if output else 0


def tool_record_size(value):
    """Only witnessed native record size, not a guessed complete output size."""
    native = value.get('native') if isinstance(value.get('native'), dict) else {}
    size = native.get('record_bytes')
    if type(size) is not int or not 0 < size < 1 << 64:
        return None
    return f'{size / (1024 * 1024):.1f} MB' if size >= 1024 * 1024 else f'{(size + 1023) // 1024} KB'


def tool_record_output(value):
    amount = tool_record_size(value)
    if amount is None:
        return None
    destination = 'full details in Pi' if value.get('status') == 'running' and not value.get('content') else 'full output in Pi'
    return amount + ' · ' + destination


def tool_failure_reason(name, value, output):
    """Shell output is not an error message. Pi 1.5.2 appends its own final
    status (core/tools/bash.js); thrown non-shell errors are content text
    (pi-agent-core agent-loop.js). Never promote a shell's stdout to the row.
    """
    lines = ANSI.sub("", output).strip().split("\n")
    if name.lower() in ("bash", "shell", "powershell"):
        native = value.get("native")
        structured = native.get("structuredContent") if isinstance(native, dict) else None
        code = structured.get("exit_code") if isinstance(structured, dict) else None
        if type(code) is int and code != 0:
            return f"Command exited with code {code}"
        # Persisted Pi toolResult messages omit structuredContent. Match only
        # the terminal native status grammar, not arbitrary output or prefixes.
        last = lines[-1].strip()
        if re.fullmatch(r"Command (?:exited with code -?\d+|aborted|terminated without an exit code)", last):
            return last
        timeout = re.fullmatch(
            r"(Command timed out after \d+(?:\.\d+)? seconds)"
            r"(?:\. The shell exited with code -?\d+ after \d+(?:\.\d+)? seconds, "
            r"but background processes it started kept writing output until the timeout\.)?", last)
        return timeout[1] if timeout else "failed"
    # A failed/isError non-shell result is the tool's own error message;
    # custom/MCP tools control that text. Later lines stay in details only.
    return clip(next((line.strip() for line in lines if line.strip()), "failed"), 120)


def tool_payload(value):
    """One bounded passive terminal row; all transcript data stays outside executable root fields."""
    name = plain(str(value.get('title') or 'tool'))
    caption_source = ANSI.sub('', str(value.get('title') or 'tool'))
    caption_name = ' '.join(''.join(char if char.isprintable() else ' ' for char in caption_source).split()) or 'tool'
    main = full_main_argument(name, value.get('input'))
    command, command_cut = bounded_tool_text(main or '', ARGS_BYTES)
    output, cut = bounded_tool_text(text_of(value), TOOL_COPY_BYTES)
    shell = bool(main) and name.lower() in ('bash', 'shell', 'powershell')
    terminal = {'output': output}
    if main:
        terminal['command'] = command
    if shell:
        terminal['shell'] = True
    if cut:
        terminal['cut_bytes'] = cut
    if command_cut:
        terminal['command_cut_bytes'] = command_cut
    title = [clip(caption_name, 80)]
    native = value.get('native')
    structured = native.get('structuredContent') if isinstance(native, dict) else None
    code = structured.get('exit_code') if isinstance(structured, dict) else None
    if type(code) is int:
        terminal['exit'] = code
        title.append(f'exit {code}')
    elapsed = tool_elapsed_ms(value)
    if elapsed is not None:
        terminal['duration_ms'] = elapsed
        title.append(f'{elapsed / 1000:.1f} s')
    if (note := tool_record_output(value)):
        # Preserve the existing witnessed native-record disclosure. Its total size
        # is NOT a guessed complete-output size and never feeds cut_bytes.
        title.append(note)
    # A root row command means activation, even on clients that do not know
    # type=terminal. Unknown clients must see only this short passive caption.
    return {'title': ' · '.join(title), 'items': [{'id': 'captured-output', 'type': 'terminal',
            'text': clip(caption_name + ' transcript', 80), 'transcript': terminal}]}


def tool_row(eid, value, cwd=None, inline_output=True, record_details=True, resource=None, epoch=None):
    """One line per tool call: icon, name, short Target; size and time on the right. Opening it shows
    the bounded full main argument first, other "name value" arguments, then wrapped output."""
    status = value.get("status") if isinstance(value.get("status"), str) else "unknown"
    name = plain(str(value.get("title") or "tool"))
    args = value.get("input")
    main, used = primary_argument(name, args)
    target_style = "link" if used & set(FILE_ARGS) or main.startswith(("http://", "https://")) else None
    state_style = "error" if status == "failed" else "ok" if status == "completed" else "info" if status == "running" else None
    if used & set(FILE_ARGS) and isinstance(cwd, str) and len(cwd) > 1 and main.startswith(cwd.rstrip("/") + "/"):
        main = main[len(cwd.rstrip("/")) + 1:]  # a path argument inside the agent's folder reads relative to it
    output = text_of(value)
    took = tool_time(value)
    count = output_lines(output)
    children = []
    if isinstance(args, dict):
        for key, arg in args.items():
            if key in used or arg is None:
                continue
            shown = arg if isinstance(arg, str) else json.dumps(arg, ensure_ascii=False)
            children.append({"type": "text", "wrap": True, "style": "dim", "text": clip(plain(f"{key} {shown}"), 1024)})
    # The extra arguments get at most ARGS_BYTES, so the output always has room (prim-opus-review P3).
    children = bounded_children(children, ARGS_BYTES, "arguments")
    full_main = full_main_argument(name, args)
    if full_main:
        shown_main, main_cut = bounded_tool_text(plain(full_main), ARGS_BYTES)
        if main_cut:
            shown_main += f'\n… {main_cut} more command bytes not shown'
        children.insert(0, {'type': 'text', 'wrap': True, 'style': 'dim', 'text': shown_main})
    places = []
    for loc in value.get("locations") if isinstance(value.get("locations"), list) else []:
        if isinstance(loc, dict) and isinstance(loc.get("path"), str):
            line = f":{loc['line']}" if type(loc.get("line")) is int else ""
            places.append({"type": "text", "style": "link", "text": clip(plain(loc["path"] + line), 1024)})
    # Locations too get a bounded share before the output (24 long ones used to push it out: vqro-lead-secondary).
    children += bounded_children(places, LOCATION_BYTES, "locations")
    if record_details and (note := tool_record_output(value)):
        children.append({'type': 'text', 'text': note, 'style': 'dim', 'wrap': True})
    if output and inline_output:
        children += output_rows(output)
    children += [r for r in content_rows([b for b in value.get("content") or [] if isinstance(b, dict) and b.get("type") != "text"])]
    children = bounded_children(children)
    raw_input = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False, indent=1) if "input" in value else None
    copy = copyable(ANSI.sub("", output) or raw_input, TOOL_COPY_BYTES) if (output or raw_input) else None
    badges = [b for b in (f"{count} lines" if count > 1 else None, took) if b]
    # Open a file it names in an editor beside the pane: links.open (links extension), only on the human's click (AS10e).
    menu = [{"label": "Open " + clip(plain(path.rsplit("/", 1)[-1]), 80) + (f":{line}" if line else "") + " in editor",
             "command": "links.open", "args": {"link": {"kind": "path", "text": path, **({"line": line} if line else {})}}}
            for path, line in files_of(name, args, value.get("locations"), cwd)]
    # Inline buttons (feature `actions`): [open] the first file, [copy] the output; the menu has the same for others.
    actions = ([{"text": "open", "command": "links.open", "args": menu[0]["args"]}] if menu else []) + \
              ([{"text": "copy", "command": "client.copy"}] if copy else [])
    if copy:
        menu.append({"label": "Copy " + ("output" if output else "input"), "command": "client.copy"})
    if full_main and (command_copy := copyable(full_main, TOOL_COPY_BYTES)):
        menu.append({'label': 'Copy command', 'command': 'client.copy', 'args': {'text': command_copy}})
    if name.lower() == "read":
        actions = [action for action in actions if action["text"] != "open"]
        paths = files_of(name, args, None, cwd)  # only native input, never paths guessed from result text
        if paths:
            system = {"link": {"kind": "path", "text": paths[0][0]}, "with": "system"}
            actions.insert(0, {"text": "open", "command": "links.open", "args": system})
            menu.insert(0, {"label": "Open in default app", "command": "links.open", "args": system})
    if resource and isinstance(epoch, str):
        view_args = {'resource': resource, 'selected_resource': resource, 'tool': eid, 'epoch': epoch}
        actions.append({'text': 'View', 'command': 'agents.tool_output', 'args': view_args})
        menu.append({'label': 'View', 'command': 'agents.tool_output', 'args': view_args})
    return {"id": "t:" + eid, **({"menu": menu} if menu else {}), **({"actions": actions} if actions else {}), "text": f"{TOOL_ICON.get(status, '?')} {clip(name, 40)}" + (f"   {main}" if main else ""),
            # Aligned cells (feature columns, the panel's TOOL_COLUMNS); `text` is what other clients show.
            "columns": [f"{TOOL_ICON.get(status, '?')} {clip(name, 40)}", main],
            "column_styles": [state_style, target_style],
            "style": "plain",
            **({"copy": copy} if copy else {}),
            **({"badges": [{"text": b, "style": "dim"} for b in badges]} if badges else {}),
            # Keep stdout in expanded details; the failed row says only why.
            **({"description": clip(plain(tool_failure_reason(name, value, output)), 200)}
               if status == "failed" else {}),
            **({"children": children} if children else {}), "expanded": False}


def thought_step(eid, text):
    """One literal thinking step: its first line, with bounded details one expand away."""
    out = text.split("\n")
    first = clip(plain(next((line.strip() for line in out if line.strip()), "")), STEP_BYTES)
    row = {"id": "th:" + eid, "style": "dim", "text": "┊ " + first,
           **({"copy": copyable(text)} if copyable(text) else {})}
    if len(out) > 1 or first != plain(out[0]):
        row.update(expanded=False, children=hidden_rows(["┊ " + line for line in out], "dim"))
    return row


class TablePager:
    """Bounded shared view cursors, anchored by retained IDs rather than shifting page numbers."""
    def __init__(self, resource, target=None):
        self.resource, self.state, self.seen = resource, {}, set()
        self.target = target
        self.groups, self.scopes_seen = {}, set()
        self.thinking_details = {}  # bounded metadata only; text remains in the canonical item reducer

    def thinking_value(self, eid, value, popup=False):
        state = self.thinking_details.get(eid)
        if state is None:
            return value
        if state["stamp"] != thinking_stamp(value):
            self.thinking_details.pop(eid, None)
            return value
        return {**value, "__thinking_open__": bool(state["clients"]), "__thinking_page__": state["page"],
                "__thinking_popup__": popup and state.get("popup", False)}

    def thinking_toggle(self, eid, stamp, client, opened, page, popup=False):
        state = self.thinking_details.get(eid)
        if state is None or state["stamp"] != stamp:
            state = {"stamp": stamp, "clients": set(), "page": 0, "popup": False}
        if opened:
            if len(state["clients"]) >= 8 and client not in state["clients"]:
                return False
            state["clients"].add(client)
            state["page"], state["popup"] = page, popup or state["popup"]
            self.thinking_details.pop(eid, None)
            self.thinking_details[eid] = state
        else:
            state["clients"].discard(client)
            if not state["clients"]:
                self.thinking_details.pop(eid, None)
        def cost():
            return sum(len(key.encode()) + len(item["stamp"]) + sum(len(c) for c in item["clients"]) + 128
                       for key, item in self.thinking_details.items())
        while len(self.thinking_details) > 32 or cost() > 32 * 1024:
            self.thinking_details.pop(next(iter(self.thinking_details)))
        return True

    def group(self, scope, initial, items):
        """Turn identity and visible group ID survive pruning of the popup's first-item run key."""
        self.scopes_seen.add(scope)
        if scope not in self.groups:
            ids = {item.get("id") for item in items}
            family = scope.split(":", 1)[0]
            previous = next((key for old_scope, key in self.groups.items()
                             if old_scope.split(":", 1)[0] == family and key not in self.seen
                             and any(self.state.get(key, {}).get(field) in ids for field in ("anchor", "first", "last"))), None)
            self.groups[scope] = previous or initial
        return self.groups[scope]

    def move(self, key, direction):
        state = self.state.get(key)
        if state is None or direction not in ("prev", "next", "latest"):
            return False
        if direction == "prev":
            if state["prev"] is None:
                return False
            state["anchor"] = state["prev"]
        elif direction == "next":
            if not state["has_next"]:
                return False
            state["anchor"] = state["next"]
        else:
            if state["anchor"] is None:
                return False
            state["anchor"] = None
        return True

    def footer(self, key, start, end, total, label, prev, next_):
        def action(direction, text):
            return {"text": text, "command": "agents.table_page", "args": {
                "resource": self.resource, "group": key, "direction": direction,
                **({'view': self.target} if self.target else {})}}
        count = f"{start + 1}–{end + 1} of {total} {label}"
        before, after = action("prev", "‹ Prev"), action("next", "Next ›")
        return {"id": "pager:" + key, "type": "chips", "text": count,
                "chips": [dict(before if prev else {"text": "‹ Prev", "style": "dim"}, short="‹"),
                          {"text": "· " + count + " ·", "short": f"{start + 1}–{end + 1}/{total}", "style": "dim"},
                          dict(after if next_ else {"text": "Next ›", "style": "dim"}, short="›")],
                "menu": ([{"label": "Previous page", **before}] if prev else []) +
                        ([{"label": "Next page", **after}, {"label": "Latest page", **action("latest", "Latest")}] if next_ else [])}

    def window(self, key, items, limit, label, max_items=None):
        self.seen.add(key)
        state = self.state.setdefault(key, {"anchor": None})
        ids = [item.get("id") for item in items]
        anchor = state["anchor"]
        lost = anchor is not None and anchor not in ids
        if lost:
            state["anchor"] = None
        notice = [{"type": "text", "style": "dim", "text": "Earlier page anchor is no longer identifiable; showing latest."}] if lost else []
        cost = lambda item: len(json.dumps(item, ensure_ascii=False).encode()) + 2
        if (max_items is None or len(items) <= max_items) and sum(map(cost, items + notice)) + 2 <= limit:
            state.update(anchor=None, prev=None, next=None, has_next=False,
                         first=ids[0] if ids else None, last=ids[-1] if ids else None)
            return items + notice
        # Reserve controls before data, including the longer counts and both enabled directions.
        reserve = cost(self.footer(key, 0, max(0, len(items)-1), len(items), label, True, True)) + sum(map(cost, notice)) + 32
        if reserve + 128 > limit:
            state.update(anchor=None, prev=None, next=None, has_next=False)
            return [{"type": "text", "style": "dim", "text": "Table controls do not fit the pane budget; open Table."}]
        room = limit - reserve
        end = ids.index(anchor) if anchor is not None and not lost else len(items)-1
        start, used = end, 0
        # Count-limited pages have fixed boundaries; do not backfill the final short page.
        floor = end // max_items * max_items if max_items is not None else 0
        while start >= floor:
            size = cost(items[start])
            if used and (used + size > room or max_items is not None and end - start >= max_items):
                break
            used += size
            start -= 1
        start += 1
        selected = [budget_row(item, room - 2) if cost(item) > room else item for item in items[start:end+1]]
        # The next window begins after this anchor, so row sizes cannot create gaps or overlaps.
        next_end, used = end, 0
        while next_end + 1 < len(items):
            size = cost(items[next_end+1])
            if used and (used + size > room or max_items is not None and next_end - end >= max_items):
                break
            used += size
            next_end += 1
        state.update(prev=ids[start-1] if start else None, has_next=end+1 < len(items),
                     next=ids[next_end] if next_end+1 < len(items) else None, first=ids[start], last=ids[end])
        footer = self.footer(key, start, end, len(items), label, start > 0, state["has_next"])
        return selected + notice + [footer]

    def begin(self):
        self.seen.clear()
        self.scopes_seen.clear()

    def finish(self):
        self.state = {key: value for key, value in self.state.items() if key in self.seen}
        self.groups = {scope: key for scope, key in self.groups.items() if scope in self.scopes_seen}


def inline_table(command, args):
    """One optional Table action shape for summary rows; clients without placement support keep their fallback."""
    return {"suffix_position": "after_text", "actions": [{"text": "Table", "command": command, "args": args}]}


def group_row(steps, cwd=None, resource=None, available=None, pager=None, scope=None, epoch=None):
    """A run of tool calls only, collapsed: count, time, failures and shared turn step numbers."""
    tools = steps
    children = []
    for index, (eid, value) in enumerate(tools, 1):
        row = tool_row(eid, value, cwd, resource=resource, epoch=epoch)
        output = text_of(value)
        state_style, target_style = row["column_styles"]
        record_size = tool_record_size(value)
        row["column_styles"] = [None, target_style, state_style, "dim", "warn" if record_size else "dim"]
        row["columns"] = [clip(plain(str(value.get("title") or "tool")), 40), row["columns"][1],
                          TOOL_ICON.get(value.get("status"), "?") + " " + str(value.get("status") or "unknown"),
                          tool_time(value) or "—",
                          record_size or (f"{len(output.encode('utf-8'))} B" if output else "—")]
        row["column_sort"] = [row["columns"][0], row["columns"][1],
                              value.get("status") if isinstance(value.get("status"), str) else None,
                              tool_elapsed_ms(value), len(output.encode('utf-8')) if output else None]
        number = value.get("__step__", index)
        row["columns"].insert(0, str(number))
        row["column_styles"].insert(0, "dim")
        row["column_sort"].insert(0, number)
        clock, stamp = tool_clock(value)
        row["columns"].insert(4, clock)
        row["column_styles"].insert(4, "dim")
        row["column_sort"].insert(4, stamp)
        link_actions(row, value, resource, "tools", available)
        row.pop("badges", None)  # status/time/size are cells, not distant right-aligned chips
        children.append(row)
    # One Activity is one row, which the panel budget can't split: keep its newest steps within ACTIVITY_BYTES and say
    # how many earlier ones are left out (the counts and badges above still cover all of them).
    kept, size = [], 0
    for child in reversed(children):
        size += len(json.dumps(child, ensure_ascii=False).encode()) + 2
        if kept and size > ACTIVITY_BYTES:
            break
        kept.insert(0, child)
    group_id = "g:" + tools[0][0]
    if pager is not None:
        group_id = pager.group(scope or "activity:" + tools[0][0], group_id, children)
        kept = pager.window(group_id, children, ACTIVITY_BYTES, "tools")
    elif len(kept) < len(children):
        left = len(children) - len(kept)
        kept.insert(0, {"type": "text", "style": "dim",
                        "text": f"… {left} earlier {'step' if left == 1 else 'steps'} not shown here (pane limit)"})
    children = [{"id": "gh:" + tools[0][0], "text": "Step · Tool · Target · Status · Time · Duration · Output · Actions",
                 "columns": ["Step", "Tool", "Target", "Status", "Time", "Duration", "Output"],
                 "detail": "Actions" + " " * len("[copy]"),  # align with the start of [open] [copy], not its end
                 "style": "heading", "focusable": False, "table_header": True}] + kept
    starts = [v.get("started_ms") for _, v in tools if type(v.get("started_ms")) is int]
    ends = [v.get("ended_ms") for _, v in tools if type(v.get("ended_ms")) is int]
    took = duration(min(starts), max(ends)) if starts and ends else None
    failed = sum(1 for _, v in tools if v.get("status") == "failed")
    summary = [f"{len(tools)} tool" + ("s" if len(tools) != 1 else "")] + ([took] if took else []) + ([f"{failed} failed"] if failed else [])
    tally = {}
    for _, value in tools:
        key = (TOOL_ICON.get(value.get("status"), "?"), plain(str(value.get("title") or "tool"))[:20])
        tally[key] = tally.get(key, 0) + 1
    badges = [{"text": f"{icon} {name}" + (f" ×{n}" if n > 1 else ""), "style": "error" if icon == "✗" else "ok" if icon == "✓" else "info" if icon == "…" else "dim"}
              for (icon, name), n in list(tally.items())[:6]]
    run = tools[0][0]
    table = inline_table("agents.tools", {"run": run,
                         **({"resource": resource, "selected_resource": resource} if resource else {})})
    return {"id": group_id, "text": "Tool Use · " + " · ".join(summary), "badges": badges, **table,
            "menu": [{"label": "Tools of this turn as a table…", **{k: table["actions"][0][k] for k in ("command", "args")}}],
            "child_table": {"columns": ACTIVITY_COLUMNS, "max_width": 128},
            "children": children, "expanded": False}


ACTIVITY_COLUMNS = [{"width": 7, "align": "right", "sortable": True}, {"width": 12, "sortable": True},
                    {"width": "fill", "min_width": 16, "sortable": True}, {"width": 12, "priority": 3, "sortable": True},
                    {"min_width": 5, "sortable": True}, {"width": 8, "align": "right", "priority": 1, "sortable": True},
                    {"min_width": 6, "align": "right", "priority": 4, "sortable": True}]

# The conversation panel's column layout: only rows carrying `columns` (tool lines) use it; no header (no labels).
TOOL_COLUMNS = [{"width": 12}, {"width": "fill"}]
TABLE_BYTES = 512 * 1024  # one tools table popup, well under the core's 1 MiB live item


def is_step(kind, value):
    """An assistant message with no text of its own (thinking, tool calls): a step of the work, not a reply."""
    return kind == "message" and value.get("role") == "assistant" and value.get("final") is not False \
        and not content_rows(value.get("content"))


def thinking_turns(entities):
    """Thinking steps and shared tool/thinking numbers, reset by each observed user message.

    Streams have no universal native turn id. Retained history before the first user is one partial turn;
    assistant commentary, finalized messages and system notices do not invent a new turn boundary.
    Values are presentation copies, never edits to native entities.
    """
    timeline = sorted(((v.get("position"), kind, eid, v) for (kind, eid), (_, v) in entities.items()
                       if isinstance(v, dict) and type(v.get("position")) is int), key=lambda item: item[:3])
    turns, numbers, thoughts, number = {}, {}, [], 0
    leader, run = None, None
    for _, kind, eid, value in timeline:
        if kind == "message" and value.get("role") == "user":
            if thoughts:
                turns[thoughts[0][0]] = thoughts
            thoughts, number, leader, run = [], 0, None, None
        thought_message = kind == "message" and value.get("role") in ("assistant", "thought")
        text = thought_text(value) if thought_message else ""
        lost = bool(thinking_preview_notices(value)) if thought_message else False
        blocks = value.get("content") if isinstance(value.get("content"), list) else []
        referenced = thought_message and any(isinstance(p, dict) and "text_ref" in p for p in blocks)
        if kind == "tool" or text or lost or referenced:
            number += 1
            numbers[kind, eid] = number
        if text or lost or referenced:
            leader = {**value, "__thought__": text, "__step__": number, "__links__": [],
                      "__thought_entities__": entities, "__thought_owner__": (kind, eid)}
            thoughts.append((eid, leader))
        if kind == "tool":
            run = run or eid
            if leader is not None:
                leader["__links__"].append({"id": "t:" + eid, "number": number, "run": run, "kind": "tools"})
    if thoughts:
        turns[thoughts[0][0]] = thoughts
    return turns, numbers


THINKING_COLUMNS = [{"width": 7, "align": "right", "sortable": True},
                    {"width": 7, "sortable": True}, {"width": "fill", "sortable": True}]


def thinking_stamp(value):
    blocks = value.get("content") if isinstance(value.get("content"), list) else []
    refs = [p["text_ref"] for p in blocks if isinstance(p, dict) and isinstance(p.get("text_ref"), dict)]
    identity = [{key: ref.get(key) for key in ("id", "generation", "epoch", "part")} for ref in refs]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def chunked_thinking_step(eid, value, resource=None, available=None):
    first = clip(plain(next((line.strip() for line in value["__thought__"].split("\n") if line.strip()), "Thinking")), STEP_BYTES)
    number, at = value["__step__"], value.get("at_ms")
    args = {"resource": resource, "message": eid, "stamp": thinking_stamp(value)}
    row = {"id": "th:" + eid, "text": "┊ " + first, "style": "dim", "has_children": True,
           "on_toggle": {"command": "agents.thinking_detail", "args": args},
           "columns": [str(number), when(at) or "", first], "column_styles": ["dim", "dim", "dim"],
           "column_sort": [number, at if type(at) is int else None, first],
           "sort": {"step": number, **({"time": at} if type(at) is int else {})},
           "menu": [{"label": "Open thinking", "command": "agents.thinking_detail", "args": {**args, "open": True, "popup": True}}]}
    if value.get("__thinking_open__"):
        text, complete, verified = thought_source(value)
        children = []
        if not verified:
            children.append({"type": "text", "style": "dim", "wrap": True, "text": "This thinking is not available here."})
        else:
            for part in value.get("content", []):
                ref = part.get("text_ref") if isinstance(part, dict) else None
                if isinstance(ref, dict) and ref.get("complete") is False:
                    kept, total = ref.get("kept"), ref.get("bytes")
                    message = (f"This thinking is no longer retained here: {kept} of {total} bytes kept"
                               if type(kept) is int and type(total) is int and kept < total
                               else "This thinking is not fully available here.")
                    children.append({"type": "text", "style": "dim", "wrap": True, "text": message})
            pages = agent_thinking.pages(text)
            requested = value.get("__thinking_page__", 0)
            page = min(max(0, requested if type(requested) is int else 0), max(0, len(pages) - 1))
            if pages:
                children.append({**pages[page], "id": "th-body:" + eid})
            if len(pages) > 1:
                def action(label, index):
                    return {"text": label, "command": "agents.thinking_detail", "args": {**args, "open": True, "page": index}}
                children.append({"type": "chips", "text": f"Page {page + 1} of {len(pages)}",
                                 "chips": ([action("‹ Prev", page - 1)] if page else []) +
                                          [{"text": f"Page {page + 1} of {len(pages)}", "style": "dim"}] +
                                          ([action("Next ›", page + 1)] if page + 1 < len(pages) else [])})
            if complete and text:
                row["copy"] = text  # the whole verified source, never the page or a silently clipped prefix
                row["actions"] = [{"text": "copy", "command": "client.copy"}]
                row["menu"].append({"label": "Copy thinking", "command": "client.copy"})
        row["children"] = children
        if value.get("__thinking_popup__"):
            row["expanded"] = True  # explicit menu fallback for clients without lazy children
    link_actions(row, value, resource, "thinking", available)
    return row


def thinking_step(eid, value, resource=None, available=None):
    blocks = value.get("content") if isinstance(value.get("content"), list) else []
    if any(isinstance(p, dict) and "text_ref" in p for p in blocks):
        return chunked_thinking_step(eid, value, resource, available)
    row = thought_step(eid, value["__thought__"])
    if "children" not in row:
        # The client cuts a one-line step at the column width, which only it knows (relay-98): open every step the
        # same way, so no row that is cut on screen lacks the caret.
        row.update(expanded=False, children=hidden_rows(["┊ " + value["__thought__"].strip()], "dim"))
    notices = thinking_preview_notices(value)
    if notices:
        row["children"] = notices + row.get("children", [])
    first = clip(plain(next((line.strip() for line in value["__thought__"].split("\n") if line.strip()), "")), STEP_BYTES)
    if not first and notices:
        first = "Thinking"
        row["text"] = "┊ Thinking"
    number, at = value["__step__"], value.get("at_ms")
    row.update(columns=[str(number), when(at) or "", first], column_styles=["dim", "dim", "dim"],
               column_sort=[number, at if type(at) is int else None, first],
               sort={"step": number, **({"time": at} if type(at) is int else {})})
    if row.get("copy"):
        row["actions"] = [{"text": "copy", "command": "client.copy"}]
        row["menu"] = [{"label": "Copy retained thinking" if notices else "Copy thinking", "command": "client.copy"}]
    link_actions(row, value, resource, "thinking", available)
    return row


def thinking_table(steps, title, resource=None, available=None):
    """The existing table popup, with one literal expandable/copyable row per thinking step."""
    chunked = any(any(isinstance(p, dict) and "text_ref" in p for p in value.get("content", [])) for _, value in steps)
    limit = BUDGET - 16 * 1024 if chunked else TABLE_BYTES
    items, size = [], 0
    for index, (eid, value) in enumerate(steps):
        row = thinking_step(eid, value, resource, available)
        size += len(json.dumps(row, ensure_ascii=False).encode())
        if size > limit:
            items.append({"type": "text", "style": "dim",
                          "text": f"… {len(steps) - index} more thinking steps not shown here (pane limit)"})
            break
        items.append(row)
    return {"title": title, "search": True, "requires": ["menu"],
            "columns": [{"label": "Step", "width": 7, "align": "right"}, {"label": "Time", "width": 7},
                        {"label": "Thinking", "width": "fill"}],
            "sorts": [{"key": "step", "label": "step"}, {"key": "time", "label": "time"}],
            "items": items or [{"type": "text", "style": "dim", "text": "This turn's thinking is no longer in the conversation."}]}


def thinking_group(steps, resource, view, available=None, pager=None, scope=None):
    first = steps[0][0]
    table = inline_table("agents.thinking", {"run": first, "resource": resource, "selected_resource": resource})
    action = table["actions"][0]
    data = [thinking_step(eid, value, resource, available) for eid, value in steps]
    group_id = "thinking:" + first
    if pager is not None:
        group_id = pager.group(scope or "thinking:" + first, group_id, data)
        chunked = any(any(isinstance(p, dict) and "text_ref" in p for p in value.get("content", [])) for _, value in steps)
        data = pager.window(group_id, data, BUDGET - 16 * 1024 if chunked else ACTIVITY_BYTES, "thinking steps")
    children = [{"text": "Step · Time · Thinking", "columns": ["Step", "Time", "Thinking"], "style": "heading",
                 "focusable": False, "table_header": True}] + data
    return {"id": group_id, "text": summary_text("Thinking", [value for _, value in steps], view["summary"]),
            "style": "dim", **table,
            "menu": [{"label": "Thinking of this turn as a table…", "command": action["command"], "args": action["args"]}],
            "child_table": {"columns": THINKING_COLUMNS}, "children": children,
            "expanded": view["thinking"] == "show"}


def tool_runs(entities):
    """One user-to-user turn's tools per Activity/table, keyed by its first retained tool id.
    Assistant text, thinking and system notes never split a turn; an initial history tail is one partial turn."""
    timeline = sorted(((v.get("position"), kind, eid, v) for (kind, eid), (_, v) in entities.items()
                       if isinstance(v, dict) and type(v.get("position")) is int
                       and (kind in ("message", "tool", "plan", "compaction") or generic_kind(kind))),
                      key=lambda t: (t[0], t[1], t[2]))
    thoughts, numbers = thinking_turns(entities)
    links = {link["id"][2:]: [{"id": "th:" + eid, "number": value["__step__"], "run": first, "kind": "thinking"}]
             for first, steps in thoughts.items() for eid, value in steps for link in value["__links__"]}
    runs, run = {}, []
    for _, kind, eid, value in timeline:
        if kind == "tool":
            run.append((eid, {**value, "__step__": numbers[(kind, eid)], "__links__": links.get(eid, [])}))
            continue
        if kind == "message" and value.get("role") == "user":
            if run:
                runs[run[0][0]] = run
            run = []
    if run:
        runs[run[0][0]] = run
    return runs


def tools_table(run, title, cwd=None, resource=None, available=None, epoch=None):
    """A turn's tools as a table popup (mockup Screen C): labelled columns, Show/Tool facets, sorts, search; each row is
    the tool line (opens in place, [open]/[copy]). Bounded to TABLE_BYTES, in order, then a count of the rest."""
    items, size = [], 0
    for i, (eid, value) in enumerate(run):
        row = tool_row(eid, value, cwd, resource=resource, epoch=epoch)
        status = value.get("status") if isinstance(value.get("status"), str) else "unknown"
        name = clip(plain(str(value.get("title") or "tool")), 40)
        output = text_of(value)
        lines_ = output_lines(output)
        took = tool_time(value) or ""
        # A table row is one line: its cells, plus its menu (open/copy) and y to copy. Details stay in the conversation
        # (nested rows would also be counted by the facets), and inline buttons would cover the right-hand cells.
        for key in ("badges", "children", "actions", "expanded"):
            row.pop(key, None)
        state_style, target_style = row["column_styles"]
        record_size = tool_record_size(value)
        row["column_styles"] = [state_style, None, target_style, "warn" if record_size else "dim", "dim"]
        row.update(columns=[str(value.get("__step__", i + 1)), TOOL_ICON.get(status, "?"), name, row["columns"][1], record_size or (f"{lines_} {plural(lines_)}" if lines_ else "—"), took],
                   facets={"status": status, "tool": name},
                   sort={"name": name.lower(), "output": lines_,
                         **({"time": value["duration_ms"]} if type(value.get("duration_ms")) is int and value["duration_ms"] >= 0
                            else {"time": value["ended_ms"] - value["started_ms"]} if type(value.get("started_ms")) is int
                            and type(value.get("ended_ms")) is int else {})})
        row["column_styles"].insert(0, "dim")
        row["sort"]["step"] = value.get("__step__", i + 1)
        clock, stamp = tool_clock(value)
        row["columns"].insert(5, clock)
        row["column_styles"].insert(5, "dim")
        if stamp is not None:
            row["sort"]["started"] = stamp
        link_actions(row, value, resource, "tools", available)
        size += len(json.dumps(row, ensure_ascii=False).encode())
        if size > TABLE_BYTES:
            items.append({"type": "text", "style": "dim", "text": f"… {len(run) - i} more tools not shown here (pane limit)"})
            break
        items.append(row)
    failed = sum(1 for _, v in run if v.get("status") == "failed")
    starts = [v.get("started_ms") for _, v in run if type(v.get("started_ms")) is int]
    ends = [v.get("ended_ms") for _, v in run if type(v.get("ended_ms")) is int]
    took = duration(min(starts), max(ends)) if starts and ends else None
    right = " · ".join([f"{len(run)} tool" + ("s" if len(run) != 1 else "")] + ([f"{failed} failed"] if failed else []) + ([took] if took else []))
    return {"title": title, "title_right": right, "search": True, "requires": ["menu"],
            "columns": [{"label": "Step", "width": 7, "align": "right"}, {"label": "", "width": 1}, {"label": "Tool", "width": 10}, {"label": "What", "width": "fill"},
                        {"label": "Output", "align": "right", "priority": 4, "min_width": 6},
                        {"label": "Time", "width": 15},
                        {"label": "Duration", "width": 8, "align": "right", "priority": 1, "min_width": 4}],
            # Every status agent-v0 defines, so none counts only under All (review P3); labels as the tool lines show them.
            "facets": [{"key": "status", "label": "Show", "values": [{"value": "completed", "label": "✓ done"},
                                                                     {"value": "failed", "label": "✗ failed"},
                                                                     {"value": "running", "label": "… running"},
                                                                     {"value": "pending", "label": "pending"},
                                                                     {"value": "cancelled", "label": "cancelled"}]},
                       {"key": "tool", "label": "Tool"}],
            "sorts": [{"key": "step", "label": "step"}, {"key": "started", "label": "time"},
                      {"key": "time", "label": "duration", "desc": True}, {"key": "output", "label": "output", "desc": True},
                      {"key": "name", "label": "name"}],
            "items": items or [{"type": "text", "style": "dim", "text": "This turn's tools are no longer in the conversation."}]}


def table_context(entities, resource, cwd=None):
    """Destination presence under the real popup budget, sized with the maximum possible action payload.

    Filtering actions can only shrink rows, so every allowed target still fits in the published popup. Newly
    fitting rows may remain plain links; never grow budgets or iterate mutually dependent action sets that can
    oscillate at a boundary. Without this evidence, standalone renderers emit relationship text only.
    """
    thinking, _ = thinking_turns(entities)
    runs = tool_runs(entities)
    available = {}
    for run, steps in runs.items():
        panel = tools_table(steps, "", cwd, resource, _ALL_LINK_TARGETS)
        available["tools", run] = {row["id"] for row in panel["items"] if "id" in row}
    for run, steps in thinking.items():
        panel = thinking_table(steps, "", resource, _ALL_LINK_TARGETS)
        available["thinking", run] = {row["id"] for row in panel["items"] if "id" in row}
    return thinking, runs, available


def amount(n):
    return f"{n / 1_000_000:.1f}M" if n >= 1_000_000 else f"{n / 1000:.0f}k" if n >= 10_000 else f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def senders(entities, names):
    """Every sender seen in the conversation (for the filter), in first-seen order."""
    seen = {}
    for (kind, eid), (_, value) in sorted(entities.items(), key=lambda kv: (kv[1][1].get("position", 0) if isinstance(kv[1][1], dict) else 0)):
        if kind == "message" and isinstance(value, dict) and value.get("role") not in ("thought", "system"):
            key = names.sender(value, eid)[2]
            seen.setdefault(key, names.sender_name(key))
    return seen


# The standard entity kinds (agent-v0 section 4): each has its own view, or is facts shown elsewhere (state, request,
# session, terminal, run, association). Other kinds are "shown generically" (entity_rows), except `_` kinds, which are
# an implementation's own bookkeeping.
KNOWN_KINDS = ("message", "tool", "plan", "compaction", "receipt", "state", "run", "terminal", "request", "session",
               "association", "startup")


def generic_kind(kind):
    return isinstance(kind, str) and kind not in KNOWN_KINDS and not kind.startswith("_")
SEVERITY_STYLE = {"warn": "warn", "error": "error"}  # agent-v0: any other severity is as if absent
ENTITY_LINES = 12  # an entity of another kind shows at most this many lines of what it says


def severity_style(value):
    """The style for a reported `severity`: only a known string chooses one; anything else (absent, unknown, a list or
    an object) is no severity, never an error (vqro-lead-secondary, #97)."""
    severity = value.get("severity") if isinstance(value, dict) else None
    return SEVERITY_STYLE.get(severity, "dim") if isinstance(severity, str) else "dim"


def oversized_status_item(value, agent):
    """One stable producer status item; old clients keep its dim Details collapsed inline."""
    native = value.get('native') if isinstance(value.get('native'), dict) else {}
    count = native.get('count') if type(native.get('count')) is int and native['count'] > 0 else 1
    noun = 'record' if count == 1 else 'records'
    short = (f'{count} large {noun}' if count < 100 else
             f'{count} large recs' if count <= 999 else 'Many large recs')
    detail = f"Native record: {native.get('bytes', '?')} bytes; limit {native.get('limit', '?')} bytes. "
    detail += 'Type: ' + plain(str(native.get('record_type') or 'unknown'))[:64] + '. '
    detail += 'This record was not fully retained here; later metadata may be unknown. No input was replayed.'
    return {'id': f'agents:{agent}:oversized-record', 'text': f'{count} large {noun} · Details',
            'short': short, 'style': 'warn', 'display_hint': 'status',
            'children': [{'type': 'text', 'text': detail, 'style': 'dim', 'wrap': True}], 'expanded': False}


TESTING_STATES = {'out_of_date': ('Tests out of date', 'Tests outdated', 'warn'),
                  'unavailable': ('Tests unavailable', '⚠ Tests unavail.', 'warn'),
                  'failed': ('Tests failed', '⚠ Tests failed', 'error'), 'ok': None}


def testing_state(value):
    """Only the bridge's structured observation qualifies; never infer a state from prose."""
    status = value.get('vqro_status') if isinstance(value, dict) else None
    if (isinstance(status, dict) and set(status) == {'id', 'state'} and status['id'] == 'testing'
            and isinstance(status['state'], str) and status['state'] in TESTING_STATES):
        return status['state']
    return None


def status_rows(entities, resource):
    observations = [(value.get('position', -1), index, value) for index, ((kind, _), (_, value)) in enumerate(entities.items())
                    if kind in ('message', 'notice') and testing_state(value) is not None]
    if not observations:
        return []
    value = max(observations, key=lambda item: (item[0] if type(item[0]) is int else -1, item[1]))[2]
    display = TESTING_STATES[testing_state(value)]
    if display is None:
        return []
    headline, short, style = display
    if testing_state(value) == 'unavailable':
        reason = plain(preview_body(value) or text_of(value)).replace('\n', ' ').strip()
        headline += ': ' + (clip(reason, 120) if reason else 'no current test result was reported')
    action = {'text': 'Open testing', 'label': 'Open testing', 'style': 'control', 'command': 'test.unit.show', 'args': {}}
    return [{'id': f'agents:{resource}:testing', 'type': 'text', 'focusable': True, 'text': headline, 'short': short,
             'style': style, 'display_hint': 'status', 'command': action['command'], 'args': {}, 'actions': [action],
             'expanded': False, 'children': (lines(preview_body(value), 'dim', ENTITY_LINES) if value.get('text') else
                                             content_rows(value.get('content'), 'dim', ENTITY_LINES)) +
             [{'type': 'chips', 'chips': [dict(action)]}]}]


def entity_rows(kind, eid, value, who="Agent"):
    """An entity of a kind the pane has no special view for (a `notice`, a kind added later): its `text` and typed
    `content`, styled by `severity`, with the kind named unless it is a notice. Hidden metadata (`native`, ids) is
    never shown and never stands in for text: an entity with nothing to say shows nothing."""
    if kind == 'notice' and testing_state(value) is not None:
        return []  # The latest structured condition is presented once outside the reply flow.
    if kind == 'notice' and value.get('display_hint') == 'conversation_gap' and isinstance(value.get('text'), str) and value['text'].strip():
        return [dict(HISTORY_GAP)]
    style = severity_style(value)
    body = lines(preview_body(value), style, ENTITY_LINES) if isinstance(value.get("text"), str) and value["text"].strip() else []
    if isinstance(value.get("content"), list):
        body += content_rows(value["content"], style, ENTITY_LINES)
    if not body:
        return []
    # Named for the agent that sent it, so it can't pass for one of the pane's own lines (review P3).
    label = "· " + clip(plain(str(who)), 60) + " " + ("notice" if kind == "notice" else clip(plain(str(kind)), 40)) + ": "
    first = dict(body[0], id=f"e:{clip(plain(str(kind)), 40)}:{eid}", text=label + str(body[0].get("text", "")))
    if kind == 'notice' and value.get('display_hint') == 'status' and len(body) > 1:
        return [dict(first, expanded=False, children=[{'text': 'Details', 'expanded': False, 'children': body[1:]}])] + preview_notices(value)
    return [first] + body[1:] + preview_notices(value)


def notice_rows(notices, who="Agent"):
    """Live `notice` records (agent-v0 section 4: not entities, no seq), newest last, as the pane received them."""
    out = []
    for at, value in notices:
        text = value.get("text") if isinstance(value, dict) else value if isinstance(value, str) else None
        if isinstance(text, str) and text.strip():
            if isinstance(value, dict) and value.get('display_hint') == 'conversation_gap':
                out.append(dict(HISTORY_GAP))
                continue
            style = severity_style(value)
            out.append({"type": "text", "wrap": True, "style": style,
                        "text": "· " + clip(plain(str(who)), 60) + " notice" + (" · " + when(at) if when(at) else "") + ": "
                                + clip(plain(text.strip()), NOTICE_BYTES)})
    return out


NOTICE_BYTES = 512


def home_short(path):
    """A folder as people write it: the home folder as ~ (of this extension's host, where the agent's folder is)."""
    home = os.path.expanduser("~")
    if home not in ("", "/", "~") and (path == home or path.startswith(home.rstrip("/") + "/")):
        return "~" + path[len(home.rstrip("/")):]
    return path


def facts_footer(facts, name, compaction_estimate=None):
    """One line of the agent's own facts (agent-v0 "Optional view facts"): folder, name, model, context, tokens, cost.
    Only what the agent reports; an absent fact is left out, never guessed or derived."""
    session = facts.get("session") if isinstance(facts.get("session"), dict) else {}
    usage = facts.get("usage") if isinstance(facts.get("usage"), dict) else {}
    parts = []
    if isinstance(session.get("cwd"), str):
        parts.append(home_short(session["cwd"]))
    parts.append(name)
    model = session.get("model") if isinstance(session.get("model"), dict) else {}
    if isinstance(model.get("label") or model.get("id"), str):
        parts.append(str(model.get("label") or model["id"]) + (f" ({model['effort']})" if isinstance(model.get("effort"), str) else ""))
    context = usage.get("context") if isinstance(usage.get("context"), dict) else {}
    used, window = context.get("used"), context.get("window")
    if type(used) is int and type(window) is int and window > 0:
        parts.append(f"ctx {100 * used // window}% {amount(used)}/{amount(window)}")
    elif type(used) is int and used >= 0:
        parts.append(f'ctx {amount(used)}')
    elif type(compaction_estimate) is int and 0 <= compaction_estimate < 2 ** 53:
        parts.append(f'ctx ~{amount(compaction_estimate)}')  # Pi's reported estimate, never derived from the summary
    elif type(window) is int:
        parts.append(f"ctx ?/{amount(window)}")  # occupancy unknown, never derived
    tokens = usage.get("tokens") if isinstance(usage.get("tokens"), dict) else {}
    if type(tokens.get("input")) is int and type(tokens.get("output")) is int:
        parts.append(f"↑{amount(tokens['input'])} ↓{amount(tokens['output'])}")
    cost = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
    if isinstance(cost.get("amount"), (int, float)) and isinstance(cost.get("currency"), str):
        money = f"{cost['amount']:.2f} {cost['currency']}" if cost["currency"] != "USD" else f"${cost['amount']:.2f}"
        parts.append(("~" if cost.get("basis") == "estimated" else "") + money
                     + (f" ({plain(str(cost['plan']))})" if isinstance(cost.get("plan"), str) else ""))
    return {"type": "text", "pin": "bottom", "style": "dim", "text": clip(plain(" · ".join(parts)), 1024)}


def usage_note(facts):
    """Plain sample age, with exact provenance behind a disclosure; never activity evidence."""
    from agent_wording import usage_words
    wording = usage_words(facts.get('usage'), now_ms=int(time.time() * 1000))
    if wording is None:
        return None
    return {'id': 'usage-sample', 'type': 'text', 'style': 'dim', 'wrap': True,
            'text': wording['summary'], 'expanded': False,
            'children': [{'text': 'Technical details', 'expanded': False, 'children': wording['technical']}]}


def tokens_of(value):
    tokens = (value.get("usage") or {}).get("tokens") if isinstance(value.get("usage"), dict) else None
    total = sum(n for n in (tokens or {}).values() if type(n) is int) if isinstance(tokens, dict) else 0
    return total or None


def text_of(value):
    content = value.get("content") if isinstance(value.get("content"), list) else []
    return "\n".join(b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str)
                     and b.get('_display_note') is not True)


def summary_text(title, values, fields, tools=None):
    """The one-line stand-in for a hidden block: its title and the chosen fields, each only if known."""
    parts = [title]
    if "time" in fields:
        starts = [v.get("started_ms") for v in values if type(v.get("started_ms")) is int]
        ends = [v.get("ended_ms") for v in values if type(v.get("ended_ms")) is int]
        took = duration(min(starts), max(ends)) if starts and ends else None
        at = when(values[0].get("at_ms"))
        parts += [x for x in (took or at,) if x]
    if "tokens" in fields:
        total = sum(t for t in (tokens_of(v) for v in values) if t)
        parts += [f"{amount(total)} tokens"] if total else []
    if "tools" in fields and tools:
        parts.append(f"{tools} tool" + ("s" if tools != 1 else ""))
    if "lines" in fields:
        n = sum(text_of(v).count("\n") + 1 for v in values if text_of(v))
        parts += [f"{n} lines"] if n else []
    if "files" in fields:
        files = {loc["path"] for v in values for loc in (v.get("locations") or []) if isinstance(loc, dict) and isinstance(loc.get("path"), str)}
        parts += [f"{len(files)} files"] if files else []
    if "words" in fields:
        first = " ".join(text_of(values[0]).split()[:8])
        parts += [clip(plain(first), 160) + "…"] if first else []
    return " · ".join(parts)  # a row with children: clients draw its ▸/▾


STARTUP_BYTES = 24 * 1024  # leave the conversation room, even for a large native inventory


STARTUP_FIELDS = ("instructions", "skills", "prompts", "commands", "plugins", "mcp", "extensions")
STARTUP_CATEGORIES = {"skills": "Skills", "commands": "Extension commands", "extensions": "Extensions",
                      "instructions": "Instruction sources", "prompts": "Prompt templates",
                      "plugins": "Plugins", "mcp": "MCP servers"}
DEFAULT_STARTUP_EXPANDED = False
STARTUP_INLINE_BYTES = 64 * 1024  # all category headings/actions remain, leaving conversation room


def startup_shown(item, bound=128):
    return clip(plain(item), bound) if isinstance(item, str) else ""


def startup_facts(value):
    """One validation/projection for the retained detail view and compact tables; no native scans."""
    if not isinstance(value, dict):
        return None
    shown = startup_shown
    sources = value.get("sources") if isinstance(value.get("sources"), dict) else {}
    incomplete = [shown(f, 64) for f in value.get("incomplete", [])[:32] if isinstance(f, str)] \
        if isinstance(value.get("incomplete"), list) else []
    runtime = value.get("runtime") if isinstance(value.get("runtime"), dict) else {}
    if isinstance(runtime.get("name"), str) and len(runtime["name"].encode()) > 128:
        runtime = {}
        if "runtime" not in incomplete:
            incomplete.append("runtime")
    identity = " ".join(filter(None, (shown(runtime.get("name")), shown(runtime.get("version")))))
    model, cwd = shown(value.get("model")), shown(value.get("cwd"), 4096)
    if isinstance(value.get("cwd"), str) and len(value["cwd"].encode()) > 4096:
        cwd = ""
        if "cwd" not in incomplete:
            incomplete.append("cwd")
    scope = value.get("skills_scope")
    fields = STARTUP_FIELDS
    inventories = {}
    for field in fields:
        entries = value.get(field)
        if isinstance(entries, list):
            inventories[field] = []
            for entry in entries[:256]:
                if not isinstance(entry, dict) or not shown(entry.get("path" if field == "instructions" else "name")):
                    if field not in incomplete:
                        incomplete.append(field)
                    continue
                if field != "instructions" and len(entry["name"].encode()) > 128:
                    if field not in incomplete:
                        incomplete.append(field)
                    continue
                limits = {"path": 4096}
                if field in ("skills", "prompts", "commands", "extensions"):
                    limits["description"] = 1024
                if field == "commands":
                    limits["kind"] = 64
                if field == "mcp":
                    limits["status"] = 64
                over = {key for key, limit in limits.items()
                        if isinstance(entry.get(key), str) and len(entry[key].encode()) > limit}
                if over:
                    if field not in incomplete:
                        incomplete.append(field)
                    if field == "instructions":
                        continue
                    entry = {key: item for key, item in entry.items() if key not in over}
                inventories[field].append(entry)
            if len(entries) > 256 and field not in incomplete:
                incomplete.append(field)
    if not (identity or model or cwd or inventories or incomplete):
        return None
    return {"runtime": runtime, "identity": identity, "model": model, "cwd": cwd, "scope": scope,
            "sources": sources, "incomplete": incomplete, "inventories": inventories}


def startup_row(value, hint=True):
    """The full retained detail projection (also used by native customization settings).
    Native paths are copy-only: startup declares no safe host route."""
    facts = startup_facts(value)
    if facts is None:
        return None
    shown = startup_shown
    runtime, identity, model, cwd = (facts[key] for key in ("runtime", "identity", "model", "cwd"))
    sources, incomplete, inventories = (facts[key] for key in ("sources", "incomplete", "inventories"))
    fields = STARTUP_FIELDS
    scope = facts["scope"]
    skills_title = "Loaded skills" if scope == "loaded" else "Available skills" if scope == "available" else "Skills"
    children, cost, cut, has_path = [], 0, False, False

    def add(row):
        nonlocal cost, cut
        size = len(json.dumps(row, ensure_ascii=False).encode()) + 2
        if cost + size > STARTUP_BYTES - 2048:
            cut = True
            return
        children.append(row)
        cost += size

    def text(body, style="plain"):
        add({"type": "text", "text": body, "style": style, "wrap": True})

    def source(field, explicit=None):
        native = shown(explicit if explicit is not None else sources.get(field), 128)
        if native:
            label = {"vqro:launch": "vqro launch record", "cli:--version": "runtime --version"}.get(native, native)
            text("Source: " + label, "dim")

    def path(raw, label="Path"):
        nonlocal has_path
        if not isinstance(raw, str) or not raw:
            return
        has_path = True
        add({"id": "startup:path:" + str(len(children)), "text": label + ": " + shown(raw, 512),
             "style": "link", "copy": raw, "actions": [{"text": "copy", "command": "client.copy"}]})

    summary = ["Start-up"] + [part for part in (identity, model) if part]
    if identity:
        text("Runtime: " + identity, "agent")
        source("runtime", runtime.get("version_source") or sources.get("runtime"))
    if model:
        text("Model at start: " + model, "agent")
        source("model")
    if cwd:
        label = "Launch folder" if sources.get("cwd") == "vqro:launch" else "Working folder"
        if not sources.get("cwd"):
            label = "Folder (source not reported)"
        path(value["cwd"], label)
        source("cwd")
    commands = inventories.get("commands", [])
    command_title = "Extension commands" if commands and all(e.get("kind") == "extension" for e in commands) else "Commands"
    plugin_title = "Installed plugins" if sources.get("plugins") == "rpc:plugin/installed" else "Plugins (inventory)"
    titles = {"instructions": "Loaded instruction sources", "skills": skills_title, "prompts": "Prompt templates",
              "commands": command_title, "plugins": plugin_title, "mcp": "MCP server status", "extensions": "Extensions"}
    for field in fields:
        entries = inventories.get(field, [])
        if not entries:
            continue
        title = titles[field] + f" · {len(entries)}" + (" (partial)" if field in incomplete else "")
        add({"type": "header", "text": title, "style": "heading"})
        source(field)
        if field in ("instructions", "skills", "commands"):
            label = {"instructions": "instruction paths", "skills": skills_title.lower(), "commands": command_title.lower()}[field]
            if len(entries) == 1 and label.endswith("s"):
                label = label[:-1]
            summary.append(f"{len(entries)} {label}" + (" (partial)" if field in incomplete else ""))
        for entry in entries:
            if field == "instructions":
                path(entry.get("path"), "Instruction")
                continue
            line = shown(entry.get("name"))
            if field == "plugins":
                version = shown(entry.get("version"))
                if version:
                    line += " · version " + version
                if type(entry.get("enabled")) is bool:
                    line += " · " + ("enabled" if entry["enabled"] else "disabled")
            if field == "extensions":
                for fact in ("kind", "scope", "state"):
                    if shown(entry.get(fact), 64):
                        line += " · " + shown(entry[fact], 64)
                transforms = entry.get("transforms")
                if isinstance(transforms, list):
                    line += " · " + (", ".join("may change " + t.replace("_", " ") for t in transforms if t in ("input", "tool_calls", "system_prompt")) or ("changes none" if not transforms else "changes unknown"))
            if field == "mcp" and shown(entry.get("status"), 64):
                line += " · " + shown(entry["status"], 64)  # runtime's own word, no status inference
            text(line)
            path(entry.get("path"))
            description = shown(entry.get("description"), 1024) if field in ("skills", "prompts", "commands", "extensions") else ""
            if description:
                text(description, "dim")
    if incomplete:
        text("Incomplete start-up details: " + ", ".join(incomplete), "dim")  # informational, never required context
    if cut:
        children.append({"type": "text", "style": "dim", "text": "… more start-up entries not shown here (pane limit)"})
    if has_path:
        children.append({"type": "text", "style": "dim", "text": "Paths are copy-only here; a host-safe open route is not reported."})
    if hint:
        children.append({"type": "text", "style": "control", "text": "Enter expand/collapse · select a path and y copy · Ctrl-g vqro menu"})
    return {"id": "startup:current", "text": clip(" · ".join(summary), 512), "style": "heading",
            "children": children, "expanded": True}


STARTUP_COLUMNS = [{"label": "Name", "width": "fill", "sortable": True},
                   {"label": "From", "width": 28, "min_width": 12, "priority": 1, "sortable": True},
                   {"label": "Notes", "width": "fill", "min_width": 12, "priority": 2, "sortable": True}]


def startup_path_short(path):
    """Display only. Native paths, including package/builtin identifiers, remain literal copy targets."""
    portable = path.replace("\\", "/")
    if "/node_modules/" in portable:
        package = portable.rsplit("/node_modules/", 1)[1].split("/")
        return "/".join(package[:2] if package[0].startswith("@") else package[:1])
    return home_short(path)


def startup_category(facts, category):
    entries = facts["inventories"].get(category)
    partial = category in facts["incomplete"]
    count = str(len(entries)) if entries is not None and (entries or not partial) else "unknown"
    title = STARTUP_CATEGORIES[category]
    if category == "commands" and entries and not all(entry.get("kind") == "extension" for entry in entries):
        title = "Commands"  # don't turn a generic native inventory into extension-only evidence
    return title, count + (" (partial)" if partial else "")


def startup_details(value, facts, category, entry=None):
    """Use the existing full projection, plus exact source-copy values. Never expose native extras."""
    keys = ("runtime", "model", "cwd", *STARTUP_FIELDS) if category == "identity" else (category,)
    subset = {key: value[key] for key in keys if key in value}
    if entry is not None:
        subset[category] = [entry]
    subset.update(sources=facts["sources"], skills_scope=facts["scope"],
                  incomplete=facts["incomplete"] if category == "identity" else
                  [category] if category in facts["incomplete"] else [])
    # The plain line's detail is also the full old disclosure projection. A table
    # can hit its own row budget; this recovery path keeps EVERY formerly visible
    # fact reachable without restoring the verbose block to the conversation.
    detail = startup_row(value if category == "identity" else subset, hint=False)
    items = [dict(row, focusable=True) if row.get("type") == "text" else row
             for row in detail["children"]] if detail else []
    if category == "identity":
        for key, label in (("identity", "Runtime"), ("model", "Model at start"), ("cwd", "Folder")):
            if not facts[key]:
                items.append({"type": "text", "style": "dim", "text": label + " not reported", "focusable": True})
    for key in keys:
        source = facts["runtime"].get("version_source") if key == "runtime" else None
        source = source or facts["sources"].get(key)
        if isinstance(source, str) and source:
            items.append({"type": "text", "text": "Reported source: " + startup_shown(source),
                          "style": "dim", "copy": source, "focusable": True,
                          "actions": [{"text": "copy", "command": "client.copy"}]})
    return items


def startup_table(value, category, title="Start-up", bounded=True, pager=None):
    """The same ordinary columns/detail/menu popup as Activity; all native paths stay copy-only."""
    if category not in (*STARTUP_CATEGORIES, "identity"):
        raise ValueError("unknown start-up category")
    facts = startup_facts(value)
    if facts is None:
        return {"title": title, "items": [{"type": "text", "style": "dim", "text": "Start-up details were not reported."}]}
    if category == "identity":
        items = startup_details(value, facts, category)
        bounded = budget_row({"children": items}, BUDGET - 1024)
        return {"title": title + " · full details and sources", "requires": ["menu"],
                "items": bounded.get("children", [bounded])}
    category_title, count = startup_category(facts, category)
    items = []
    for index, entry in enumerate(facts["inventories"].get(category, [])):
        path = entry.get("path") if isinstance(entry.get("path"), str) else ""
        raw_name = entry.get("name") or path
        name = startup_path_short(raw_name)
        if category == "instructions":
            name = path.replace("\\", "/").rsplit("/", 1)[-1]
        elif category == "extensions" and raw_name == path:
            portable = path.replace("\\", "/")
            if "/node_modules/" in portable or portable.startswith("node_modules/"):
                name = startup_path_short("/" + portable if portable.startswith("node_modules/") else path)
            else:
                parts = portable.split("/")
                name = parts[-1]
                if len(parts) > 1 and re.fullmatch(r"(?:index|main)\.[^/]+", name) and parts[-2] not in ("", ".", ".."):
                    name = parts[-2]
        details = startup_details(value, facts, category, entry)
        notes = " · ".join(row["text"] for row in details if row.get("type") == "text"
                           and not row["text"].startswith(("Source:", "Reported source:", "Paths are copy-only")))
        source = startup_shown(facts["sources"].get(category)) or "source not reported"
        origin = startup_path_short(path) if path else source
        cells = [clip(plain(name), 128), clip(plain(origin), 256), clip(plain(notes), 160)]
        # Full facts remain beside the table; older clients can copy the same complete
        # detail from its menu even without list_detail. Neither copy uses a clipped label.
        full = "\n".join(row.get("text", "") + ("\n" + row["copy"] if row.get("copy") else "") for row in details)
        items.append({"id": f"startup:{category}:{index}", "text": " · ".join(part for part in cells if part),
                      "columns": cells, "column_sort": cells, "column_styles": [None, "dim", "dim"],
                      "copy": path or raw_name, "sort": {"name": name.lower()},
                      "detail_panel": {"title": name, "requires": ["wrap"], "items": details},
                      "menu": [{"label": "Copy full path" if path else "Copy name", "command": "client.copy"},
                               {"label": "Copy details", "command": "client.copy", "args": {"text": full}}]})
    if not items:
        message = ("The runtime reported no entries." if count == "0" else "This inventory was not reported completely; its count is unknown.")
        items.append({"type": "text", "style": "dim", "text": message})
    if category in facts["incomplete"]:
        items.append({"type": "text", "style": "dim", "text": "Incomplete start-up details: " + category + " (partial)"})
    toolbar = []
    if pager is not None:
        # Reuse the former inline catalog's source-derived anchors in the one popup.
        # Ordinals or names alone would silently retarget after pruning/reordering.
        entries = facts['inventories'].get(category, [])
        fingerprints = [hashlib.sha256(json.dumps([category, facts['sources'].get(category), entry],
                        sort_keys=True, ensure_ascii=False).encode()).hexdigest() for entry in entries]
        counts, occurrences = Counter(fingerprints), Counter()
        for item, fingerprint in zip(items, fingerprints):
            item['id'] = f'startup:{category}:{fingerprint}:{counts[fingerprint]}:{occurrences[fingerprint]}'
            occurrences[fingerprint] += 1
        data = [item for item in items if item.get('columns')]
        notices = [item for item in items if not item.get('columns')]
        page = pager.window('startup:' + category, data, BUDGET - 4096, 'entries')
        projected_items = []
        for item in page:
            if item.get('type') == 'chips':
                toolbar.extend(action for action in item.get('chips', []) if action.get('command'))
                projected_items.append({'type': 'text', 'style': 'dim', 'text': item['text']})
            else:
                projected_items.append(item)
        projected = {'children': projected_items + notices}
    else:
        projected = budget_row({'children': items}, BUDGET - 2048) if bounded else {'children': items}
    return {"title": title + " · " + category_title, "title_right": count, "search": True, "requires": ["menu"],
            "columns": STARTUP_COLUMNS, "list_detail": {"requires": ["list_detail"]},
            **({'toolbar': toolbar} if toolbar else {}),
            "sorts": [{"key": "name", "label": "name"}], "items": projected.get("children", [projected])}


def startup_rows(value, resource=None, pager=None):
    """One identity line; every native inventory remains reachable through its existing table command."""
    facts = startup_facts(value)
    if facts is None:
        return []

    def action(category):
        return {'command': 'agents.startup', 'args': {'category': category,
                **({'resource': resource, 'selected_resource': resource} if resource else {})}}

    identity = ' · '.join(part for part in (facts['identity'], facts['model'], startup_path_short(facts['cwd'])) if part) or 'Start-up'
    menu = [{'label': 'Details', **action('identity')}]
    counts = []
    for category in STARTUP_CATEGORIES:
        if category not in ('skills', 'commands', 'extensions') and category not in facts['inventories'] and category not in facts['incomplete']:
            continue
        title, count = startup_category(facts, category)
        menu.append({'label': title + ' · ' + count, **action(category)})
        if category in ('skills', 'commands') and category in facts['inventories']:
            counts.append(count + (' skills' if category == 'skills' else ' cmds'))
    return [{'id': 'startup:identity', 'type': 'item', 'text': clip(identity, 512), 'style': 'plain',
             'focusable': True, **action('identity'), 'menu': menu,
             'actions': [{'text': ' · '.join(counts) if counts else 'Details', **action('identity')}]}]


def budget_row(row, allocation):
    """One encoded row allocation, recursively: fitting content is untouched; oversized
    parents/text keep oldest and newest content with explicit middle omissions. No action
    arguments are edited: a row whose metadata alone cannot fit is omitted as a whole."""
    def cost(value):
        return len(json.dumps(value, ensure_ascii=False).encode())

    if cost(row) <= allocation:
        return row
    children = row.get("children", [])
    if children:
        base = dict(row, children=[])
        notice = {"type": "text", "style": "dim", "text": f"… {len(children)} omitted (pane limit)"}
        available = allocation - cost(base) - cost(notice) - 4
        if len(children) == 1 and available >= 128:
            result = dict(base, children=[budget_row(children[0], available)])
            if cost(result) <= allocation:
                return result
        if available >= 256:
            def take(indices, quota):
                kept = []
                for index in indices:
                    child = children[index]
                    needed = cost(child) + 2
                    if needed > quota:
                        if not kept and quota >= 130:
                            child = budget_row(child, quota - 2)
                            kept.append(child)
                        break
                    kept.append(child)
                    quota -= needed
                return kept

            left = take(range(len(children)), available // 2)
            right = take(range(len(children) - 1, len(left) - 1, -1), available - available // 2)
            omitted = len(children) - len(left) - len(right)
            notice["text"] = f"… {omitted} omitted (pane limit)"
            result = dict(base, children=left + ([notice] if omitted else []) + list(reversed(right)))
            if cost(result) <= allocation:
                return result
    # An individually oversized formatted line/chunk also keeps both ends, without
    # reparsing markup. Measure actual JSON bytes (escaping and Unicode included).
    base = dict(row)
    base.pop("children", None)
    key = "body" if isinstance(base.get("body"), str) else "text"
    text = base.get(key, "")
    low, high = 0, len(text)
    best = {"type": "text", "style": "dim", "text": f"… {len(children) or 1} omitted (pane limit)"}
    while low <= high:
        kept = (low + high) // 2
        first, last = (kept + 1) // 2, kept // 2
        marker = {"type": "text", "style": "dim", "text": f"… {len(text) - kept} omitted (pane limit)"}
        suffix = {"type": "text", "text": text[-last:] if last else "",
                  **{name: base[name] for name in ("format", "style", "wrap", "focusable") if name in base}}
        candidate = dict(base, **{key: text[:first], "children": [marker, suffix],
                                  "expanded": base.get("expanded", True)})
        if cost(candidate) <= allocation:
            best = candidate
            low = kept + 1
        else:
            high = kept - 1
    return best


def activity_label(items, entities):
    """Name observed native activity; callers must first confirm this latest turn is active.

    Items are in native timeline order. A running tool wins over reply/thought snapshots;
    a final latest message never revives an older nonfinal one. No heading or view mode
    participates, and no label is inferred from displayed text or command arguments.
    """
    running = next((value for _, kind, _, value in reversed(items)
                    if kind == 'tool' and value.get('status') == 'running'), None)
    if running is not None:
        title = running.get('title')
        name = clip(' '.join(plain(title).split()), ACTIVITY_NAME_BYTES) if isinstance(title, str) else ''
        return 'Tool Use' + (' · ' + name if name else '')
    latest = next((value for _, kind, _, value in reversed(items)
                   if kind == 'message' and value.get('role') in ('assistant', 'thought')), None)
    if latest is not None and latest.get('final') is False:
        if latest.get('role') == 'thought':
            return 'Thinking'
        content = latest.get('content')
        for part in reversed(content if isinstance(content, list) else []):
            if not isinstance(part, dict):
                continue
            if part.get('type') in THOUGHT_BLOCKS:
                return 'Thinking'
            if part.get('type') == 'text' and part.get('text'):
                return 'Writing'
    # The adapter replaces its current typed compaction notice on native start/end;
    # completed/history text alone is not evidence of an active compaction.
    for (kind, _), (_, value) in entities.items():
        if kind != 'notice' or not isinstance(value, dict) or value.get('historical') is True or value.get('display_hint') != 'status':
            continue
        native = value.get('native')
        if isinstance(native, dict) and native.get('kind') == 'compaction' and native.get('type') in ('compaction_start', 'auto_compaction_start'):
            return 'Compacting'
    return 'Working'


def rows(entities, names, coverage=None, view=None, cwd=None, pager=None, turn_active=None, presentation=False, thinking_state=None, epoch=None):
    """Panel rows for an agent's conversation, oldest first, bounded to BUDGET encoded bytes (newest kept).
    `entities` maps (kind, id) to (rev, value) as in vqro_items.ItemView; `view` is view_settings(); `cwd` is the
    agent's reported folder (relative file paths in tool calls resolve against it). `turn_active` explicitly
    supplies this transcript's activity for scoped callers; None derives the root resource's facts."""
    view = view or view_settings()
    size_notices = [value for (kind, _), (_, value) in entities.items() if kind == 'notice'
                    and isinstance(value, dict) and value.get('display_hint') == 'status'
                    and isinstance(value.get('native'), dict) and value['native'].get('kind') == 'oversized_record']
    content_notices = [value for value in size_notices if value['native'].get('record_type') != 'agent_end']
    status_items = [oversized_status_item(content_notices[-1], names.agent)] if content_notices else []
    if size_notices:
        entities = {key: row for key, row in entities.items() if not (key[0] == 'notice'
                    and isinstance(row[1], dict) and row[1].get('display_hint') == 'status'
                    and isinstance(row[1].get('native'), dict) and row[1]['native'].get('kind') == 'oversized_record')}
    # View modes are resolved once by the producer from placement. Presentation
    # hints below concern size only, never reinterpret Summary as per-step Show.
    if pager is not None:
        pager.begin()
    startup = startup_rows(entities.get(("startup", "current"), (None, None))[1], names.agent, pager)
    if presentation:
        # The start-up block is the agent's first content and must show in ordinary panes
        # (relay-109). In small adaptive occurrences it is the oldest output, so it joins the
        # fitted tail group and gives way first; it is never required pre-submit context.
        # (Previously `requires_absent: adaptive_panel@1` hid it in every adaptive client.)
        for row in startup:
            if not row.get("essential"):
                row["group"] = "agent-output"
    # Reserve room for coverage/earlier-conversation notices and separators.
    # The labelled activity tail is reserved by its exact encoded size once the latest turn is known.
    budget = BUDGET - 1024 - len(json.dumps(status_items, ensure_ascii=False).encode()) - (len(json.dumps(startup, ensure_ascii=False).encode()) + 2 if startup else 0)
    receipts = {eid: v for (kind, eid), (_, v) in entities.items()
                if kind == "receipt" and isinstance(v, dict) and isinstance(v.get("stage"), str)}
    timeline = sorted(((v.get("position"), kind, eid, v) for (kind, eid), (_, v) in entities.items()
                       if isinstance(v, dict) and type(v.get("position")) is int
                       and not (kind in ('message', 'notice') and testing_state(v) is not None)
                       and (kind in ("message", "tool", "plan", "compaction") or generic_kind(kind))),
                      key=lambda t: (t[0], t[1], t[2]))
    # Entities of other kinds without a position (a notice, say) are state, not timeline: shown after it, in id order.
    unplaced = sorted((kind, eid, v) for (kind, eid), (_, v) in entities.items()
                      if isinstance(v, dict) and type(v.get("position")) is not int and generic_kind(kind)
                      and not (kind == 'notice' and testing_state(v) is not None))
    thinking, runs, available = table_context(entities, names.agent, cwd)
    details = thinking_state if thinking_state is not None else pager
    if details is not None:
        thinking = {run: [(eid, details.thinking_value(eid, value)) for eid, value in steps]
                    for run, steps in thinking.items()}
    # A permission/dialog wait (including operation-scoped requests without a run) is not work.
    waiting = any(kind == "request" and isinstance(value, dict) and value.get("status") == "pending"
                  for (kind, _), (_, value) in entities.items())
    blocks = []
    working = None

    def ordinary_message(eid, value):
        value = display_user_message(value, receipts, names)
        if testing_state(value) is not None:
            return []  # Structured custom observations are shown once as status, not reply content.
        if value.get("role") == "user" and value.get("final") is False and names.sender(value, eid)[2] == "user":
            return []  # still a turn boundary, never an invented typing indicator
        if value.get("final") is not False and not content_rows(value.get("content")) and not thought_text(value) \
                and not (isinstance(value.get("delivery"), str) and value["delivery"] in receipts):
            return []
        label_, _, key = names.sender(value, eid)
        other = value.get("role") not in ("thought", "system") and key not in ("agent", "you", "user", "human:undeclared")
        body = message_rows(eid, value, names, receipts, True, OTHER_FOLD if other else FOLD_LINES,
                            "hide", view["summary"])
        if key in view["hidden_senders"]:
            return [{"id": "h:" + eid, "text": label_ + " (sender hidden)", "style": "dim", "children": body, "expanded": False}]
        if value.get("role") == "user":
            return framed(eid, value, body, own=not other, fold=OTHER_FOLD if other else FOLD_LINES)
        return framed(eid, value, body) if other else body

    def inline_tool(eid, value, shown, run):
        row = tool_row(eid, value, cwd, inline_output=not presentation, record_details=False,
                       resource=names.agent, epoch=epoch)
        row["text"] = f"Step {shown['__step__']} · " + row["text"]
        link_actions(row, shown, names.agent, "tools", available)
        if presentation:
            # Existing ordinary-item actions render View inline; text rows remain passive.
            # Keep the one-line summary closed. Show's wrapped main/arguments, non-text
            # content and bounded recent output remain only in its explicitly opened body.
            detail = row.pop('children', [])
            output = plain(ANSI.sub('', text_of(value)))
            if output:
                detail.append(budget_row({'type': 'text', 'text': output, 'wrap': True}, STEP_CHILD_BYTES))
            row.update(type='item', focusable=True, wrap=False, text=' '.join(row['text'].split()),
                       children=detail, expanded=False)
            for key in ("columns", "column_styles", "column_sort"):
                row.pop(key, None)
            row.setdefault("menu", []).append({"label": "Tools of this turn as a table…", "command": "agents.tools",
                                              "args": {"resource": names.agent, "selected_resource": names.agent, "run": run}})
        if note := tool_record_output(value):
            # Show has no Output cell. Keep this display-only hint inside the
            # same tool block, independently dim, never in its copy/output data.
            row.setdefault('children', []).append({'type': 'text', 'text': note, 'style': 'dim', 'wrap': True})
            row['expanded'] = False
        return row

    def turn(items, boundary, latest=False):
        nonlocal working
        # A message's final flag ends that message, not the turn: tools/thinking may follow.
        # Native foreground state is authoritative; only older runtimes without it use status/final.
        resource = names.resources.get(names.agent, {})
        data = resource.get("data") if isinstance(resource.get("data"), dict) else {}
        facts = data.get("agent") if isinstance(data.get("agent"), dict) else {}
        status = resource.get("status") if isinstance(resource.get("status"), dict) else {}
        incomplete = facts.get("incomplete") if isinstance(facts.get("incomplete"), list) else []
        if turn_active is not None:
            active = turn_active is True
        elif isinstance(facts.get("state"), str):
            active = facts.get("lifecycle") == "live" and facts["state"] == "running"
            availability = facts.get("availability") if isinstance(facts.get("availability"), dict) else {}
            active = active and availability.get("state") != "blocked"
            active = active and not any(field in incomplete for field in ("state", "lifecycle"))
        elif isinstance(status.get("state"), str):
            active = status["state"] in ("working", "running")
        else:
            active = any(kind == "message" and value.get("role") == "assistant" and value.get("final") is False
                         for _, kind, _, value in items)
        active = latest and active and not waiting and resource.get("available") is not False and facts.get("lifecycle", "live") == "live"
        # Missing/incomplete state or unavailable transport is not a runtime wait.
        # Scoped callers never inherit the parent's foreground facts.
        reported_wait = latest and (waiting or (turn_active is None and (
            (facts.get("state") == "requires_action" and facts.get("lifecycle") == "live"
             and not any(field in incomplete for field in ("state", "lifecycle")))
            or (not facts and status.get("state") in ("blocked", "waiting")))))
        if not items and not active and not reported_wait:
            return
        result, hidden, retries = [], {}, []
        hidden_total, hidden_badge = 0, None
        thoughts = next((thinking[eid] for _, kind, eid, _ in items if kind == "message" and eid in thinking), [])
        tools = next((runs[eid] for _, kind, eid, _ in items if kind == "tool" and eid in runs), [])
        thought_by_id, tool_by_id = dict(thoughts), dict(tools)
        replies = [value for _, kind, _, value in items if kind == "message" and value.get("role") == "assistant"
                   and content_rows(value.get("content"))]
        first_reply = replies[0] if replies else {}
        started = False

        def flush_hidden():
            nonlocal hidden_total, hidden_badge
            if hidden:
                pending = sum(hidden.values())
                hidden.clear()  # begin() may flush other hidden groups while creating the header.
                begin()
                hidden_total += pending
                header = next(row for row in result if row.get('id') == 'turn:' + boundary)
                if hidden_badge is None:
                    hidden_badge = {'text': '', 'style': 'muted'}
                    header.setdefault('badges', []).append(hidden_badge)
                hidden_badge['text'] = f'{hidden_total} hidden'
                hidden.clear()

        def begin():
            nonlocal started
            if started:
                return
            started = True
            header_value = {"role": "assistant", "at_ms": first_reply.get("at_ms")}
            header = message_rows("turn:" + boundary, header_value, names, {}, thinking="hide")[0]
            header["id"] = "turn:" + boundary
            if presentation:
                header["compact"] = "omit"
            if result:
                result.append({"type": "text", "text": ""})
            result.append(header)
            if thoughts and view["thinking"] == "summary":
                result.append(thinking_group(thoughts, names.agent, view, available, pager, "thinking:" + boundary))
            if tools and view["tools"] == "summary":
                group = group_row(tools, cwd, names.agent, available, pager, "activity:" + boundary, epoch=epoch)
                values = [value for _, value in tools]
                group["text"], group["style"] = summary_text("Tool Use", values, view["summary"], len(values)), "dim"
                failed = sum(value.get("status") == "failed" for value in values)
                if failed:
                    group["text"] += f" · {failed} failed"
                result.append(group)
            if thoughts and view["thinking"] == "hide":
                hidden["thinking"] = len(thoughts)
            if tools and view["tools"] == "hide":
                hidden["tools"] = len(tools)
            flush_hidden()

        def add_system(rows_, values, eid):
            if view["system"] == "hide":
                hidden["system"] = hidden.get("system", 0) + len(values)
                return
            flush_hidden()
            if view["system"] == "summary":
                rows_ = [{"id": "s:" + eid, "text": summary_text("System", values, view["summary"]),
                          "style": "dim", "children": rows_, "expanded": False}]
            if result and result[-1].get("text"):
                result.append({"type": "text", "text": ""})
            result.extend(rows_)

        def end_retries():
            if retries:
                if view["system"] == "hide":
                    hidden["system"] = hidden.get("system", 0) + len(retries)
                else:
                    flush_hidden()
                    if result and result[-1].get("text"):
                        result.append({"type": "text", "text": ""})
                    result.append(retry_row(retries, names, receipts))
                retries.clear()

        for _, kind, eid, value in items:
            if kind == "message" and native_retry(value):
                retries.append((eid, value))
                continue
            end_retries()
            if kind == "tool":
                begin()
                # Body omissions must be visible even with Activity/details folded.
                result.extend(preview_notices(value))
                if view["tools"] == "show":
                    result.append(inline_tool(eid, value, tool_by_id[eid], tools[0][0]))
                continue
            if kind == "message" and value.get("role") in ("assistant", "thought"):
                if eid in thought_by_id:
                    begin()
                    if view["thinking"] == "show":
                        row = thinking_step(eid, thought_by_id[eid], names.agent, available)
                        row["text"] = f"Step {thought_by_id[eid]['__step__']} · " + row["text"]
                        result.append(row)
                if value.get("role") == "thought" or is_step(kind, value):
                    result.extend(preview_notices(value))
                    continue
                if not content_rows(value.get("content")) and not record_reply_notes(value):
                    if active:
                        begin()
                    result.extend(preview_notices(value))
                    continue  # no empty reply/typing placeholder, including summary mode
                begin()
                block = reply_block(eid, value, names, receipts, view)
                if "agent" in view["hidden_senders"]:
                    block = {"id": "h:" + eid, "text": names.agent_name(names.agent) + " (sender hidden)",
                             "style": "dim", "children": [block], "expanded": False}
                if result and not result[-1].get("id", "").startswith("turn:"):
                    result.append({"type": "text", "text": ""})
                result.append(block)
                result.extend(preview_notices(value))
            elif kind == "message":
                rows_ = ordinary_message(eid, value) + preview_notices(value)
                if value.get("role") == "system":
                    add_system(rows_, [value], eid)
                else:
                    flush_hidden()
                    if rows_ and result and result[-1].get("text"):
                        result.append({"type": "text", "text": ""})
                    result.extend(rows_)
            elif kind == "compaction":
                add_system([{"type": "text", "style": "dim", "text": "· System · context compacted"}], [value], eid)
            elif kind == "plan":
                flush_hidden()
                if result and result[-1].get("text"):
                    result.append({"type": "text", "text": ""})
                result.extend([{"type": "header", "text": "Plan", "style": "heading"}] + lines(json.dumps(value.get("entries", value), ensure_ascii=False, indent=1), "muted", 40))
            else:
                rows_ = entity_rows(kind, eid, value, names.agent_name(names.agent))
                if rows_:
                    flush_hidden()
                    if result and result[-1].get("text"):
                        result.append({"type": "text", "text": ""})
                    result.extend(rows_)
        if active or reported_wait:
            begin()  # native turn started/waited before its first output arrived
        end_retries()
        flush_hidden()
        header = next((row for row in result if row.get("id") == "turn:" + boundary), None)
        if reported_wait and header is not None:
            header["text"] += " · Waiting"
        assistants = [value for _, kind, _, value in items if kind == 'message' and value.get('role') == 'assistant']
        failed = assistants[-1] if assistants and native_turn_failed(assistants[-1]) else None
        if failed is not None and not active and not reported_wait:
            begin()
            header = next(row for row in result if row.get('id') == 'turn:' + boundary)
            header.update(text='turn failed · ' + failed_turn_words(failed), icon=status_icon('error'), icon_style='error',
                          style='error', expanded=False)
            raw = failed.get('native', {}).get('errorMessage')
            if isinstance(raw, str) and raw:
                header.setdefault('menu', []).append({'label': 'Copy details', 'command': 'client.copy',
                                                     'args': {'text': copyable(raw)}})
        # Phase labels keep one palette style in active and finished publications.
        # Activity belongs only to the separate bottom tail, never these phase labels.
        for row in result:
            if row.get("id", "").startswith(("th:", "t:")):
                row["style"] = "dim"
                if "column_styles" in row:
                    row["column_styles"] = ["dim"] * len(row["column_styles"])
        if active:
            # One unpinned tail row: End/follow sees it; scrolling away hides it.
            # Never required pre-submit context, and never moved onto a turn heading.
            working = {"id": "working:" + boundary, "text": activity_label(items, entities), "style": "dim", "spinner": True,
                       **({"compact": "omit", "group": "agent-output"} if presentation else {})}
        if result:
            blocks.append(result)

    pending, boundary = [], "partial"
    for item in timeline:
        _, kind, eid, value = item
        if kind == "message" and value.get("role") == "user":
            turn(pending, boundary)
            pending, boundary = [], eid
            user_rows = ordinary_message(eid, value)
            if user_rows:
                blocks.append(user_rows)
        else:
            pending.append(item)
    turn(pending, boundary, latest=True)
    for kind, eid, value in unplaced:
        rows_ = entity_rows(kind, eid, value, names.agent_name(names.agent))
        if rows_:
            blocks.append(rows_)
    tail = [working] if working else []
    budget -= len(json.dumps(tail, ensure_ascii=False).encode()) + 2 if tail else 0
    out, size, dropped = [], 0, 0
    for block in reversed(blocks):
        # A synthetic parent gives a whole block the same oldest/newest recursive
        # allocation as every visible wrapper; no rendering mode needs its own cap.
        unbounded = {"children": block}
        bounded = budget_row(unbounded, budget)
        if bounded is not unbounded:
            dropped = dropped or 1
        block = bounded.get("children", [bounded])
        cost = len(json.dumps(block, ensure_ascii=False).encode())
        if out and size + cost > budget:
            # The block that doesn't fit (a whole agent turn can be large) keeps its newest rows that do.
            part = []
            for row in reversed(block):
                row_cost = len(json.dumps(row, ensure_ascii=False).encode()) + 2
                if size + row_cost > budget:
                    break
                part.insert(0, row)
                size += row_cost
            if part:
                out.append(part)
            dropped = len(blocks) - len(out) + (1 if part else 0)
            break
        out.append(block)
        size += cost
    # A blank line between blocks: senders and activity read as separate blocks (mockup), not one stream of rows.
    shown = [row for i, block in enumerate(reversed(out)) for row in ([{"type": "text", "text": ""}] if i else []) + block]
    while len(shown) > 1 and len(json.dumps(shown, ensure_ascii=False).encode()) > budget:
        del shown[:max(1, len(shown) // 8)]  # one block larger than the budget: keep its newest rows
        dropped = dropped or 1
    # `tail` includes unknown completeness; it alone is not evidence of missing
    # messages. Disclose an actual local omission once, never tag restored rows.
    if dropped:
        shown.insert(0, dict(HISTORY_GAP))
    if pager is not None:
        pager.finish()
    result = status_items + startup + shown + tail
    if presentation:
        for row in shown + tail:
            # Authored coverage/budget notices stay outside the fitted tail. Clients
            # never have to infer a disclosure's importance from its words.
            if not row.get("essential") and row.get("group") != COVERAGE_GROUP:
                row["group"] = "agent-output"
            if not row.get("text") and not row.get("children") and not contract_interactive(row):
                # Blank spacer lines only; a warn/error (safety) line is never omittable.
                row["compact"] = "omit"
    return result
