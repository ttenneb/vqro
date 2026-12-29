"""The agent pane's conversation from an item stream (extensions/agent_transcript.py, agents.py; no core)."""
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "extensions"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from agents import Agents
import agents as agents_module
import agent_transcript
from agent_fixture import FakeCore
from vqro_ext import VqroError


def line(record):
    return (json.dumps(record, ensure_ascii=False) + "\n").encode()


def snapshot(entities, coverage="all_retained", seq=0):
    out = line({"op": "snapshot", "phase": "begin", "epoch": "e1", "coverage": coverage})
    for (kind, eid), value in entities.items():
        out += line({"op": "put", "kind": kind, "id": eid, "rev": 1, "value": value})
    return out + line({"op": "snapshot", "phase": "end", "seq": seq})


def text(t, **extra):
    return [{"type": "text", "text": t, **extra}]


CONVERSATION = {
    ("message", "m1"): {"position": 1, "role": "user", "content": text("Why is the build red?"), "final": True,
                        "at_ms": 1_763_600_000_000, "delivery": "d:1", "origin": {"kind": "human", "principal": "undeclared"}},
    ("receipt", "d:1"): {"delivery": "d:1", "stage": "inserted"},
    ("message", "m2"): {"position": 2, "role": "assistant", "content": text("Let me look.\nFirst the CI log."), "final": True},
    ("tool", "t1"): {"position": 3, "title": "read", "status": "completed", "input": {"path": "ci.yml"},
                     "started_ms": 1000, "ended_ms": 1200, "locations": [{"path": "/w/ci.yml", "line": 4}]},
    ("tool", "t2"): {"position": 4, "title": "bash", "status": "failed", "input": {"command": "npm test", "timeout": 10000},
                     "content": text("\n".join(f"line {i} of the test log" for i in range(30))),
                     "started_ms": 1200, "ended_ms": 5800},
    ("message", "m3"): {"position": 5, "role": "user", "content": text("Bump the lockfile too."), "final": True,
                        "origin": {"kind": "agent", "agent": "r7", "principal": "p:lead"}, "quoted": {"label": "alice"}},
    ("message", "m4"): {"position": 6, "role": "thought", "content": text("Config change, not code."), "final": True},
    ("message", "m5"): {"position": 7, "role": "assistant", "content": text("Fixing"), "final": False},
}


def base(rows, features=()):
    """What a client with only `features` shows (core-protocol "Fallbacks"): a row needing a missing feature becomes
    its fallback (a row or a list of rows)."""
    out = []
    for row in rows:
        if any(f not in features for f in row.get("requires", [])) and "fallback" in row:
            out += base(row["fallback"] if isinstance(row["fallback"], list) else [row["fallback"]], features)
        else:
            out.append(row)
    return out


class CloseOutsideTheLock(unittest.TestCase):
    """vqro-lead-secondary close-lock finding (stale-109): the waiting/stop path of Agents.attach called the SDK's
    synchronous stream.close while holding the conversation lock; the reader thread, delivering an old stream's
    callback, blocked on that lock and could not read close's reply. Scripted in-memory wire, real Agents.attach and
    real SDK close/RPC/reader methods (vqro-lead-secondary probe-close-lock.py)."""

    def test_the_waiting_close_never_waits_on_a_reader_blocked_by_the_conversation_lock(self):
        import base64, collections, threading
        import vqro_ext as sdk
        from agents import StreamSink
        deadline = sdk.CALL_DEADLINE
        sdk.CALL_DEADLINE = 0.3  # this private test only; a deadlock shows as an RPC timeout instead of a hang
        self.addCleanup(setattr, sdk, "CALL_DEADLINE", deadline)
        pane = AgentPane()
        pane.setUp()
        c = pane.agents.conversations["r2"]
        stream = c.stream
        c.data(snapshot(CONVERSATION, seq=4))
        c.data(line({"op": "put", "seq": 5, "kind": "message"}))  # rejected: a backoff wait, no worker pass yet
        self.assertTrue(c.view.broken and c.retry_at > 0)
        captured, release, sent = threading.Event(), threading.Event(), threading.Event()
        wire, errors, state = {}, [], {"rpc_timeout": False}

        class Gated(StreamSink):  # the reader is mid-delivery of an old-stream callback when close runs
            def data(self, body):
                captured.set()
                assert release.wait(1)
                super().data(body)

        v = sdk.Vqro.__new__(sdk.Vqro)
        v.lock, v.waiting, v.next, v.patient = threading.Lock(), {}, 100, False
        v.closed_lock, v.closed = threading.Lock(), collections.deque(maxlen=256)
        v.streams = {stream: Gated(c, c.generation)}
        def send(message):
            wire.update(message)
            sent.set()
        v._send = send
        real_call = v._call
        def observed(*args, **kw):
            try:
                return real_call(*args, **kw)
            except sdk.VqroError as error:
                state["rpc_timeout"] = error.kind == "timeout"
                raise
        v._call = observed
        pane.core.vqro = v
        pane.core.close_stream = lambda value: sdk.Extension.close_stream(pane.core, value)

        def reader():
            try:
                v._line({"method": "stream.data", "params": {"stream": stream, "data": base64.b64encode(b"{}\n").decode()}}, 100)
                assert sent.wait(1)
                v._line({"id": wire["id"], "result": {}}, 100)
            except Exception as error:
                errors.append(repr(error))
        def worker():
            try:
                pane.agents.attach("r2")  # the production waiting-close path
            except Exception as error:
                errors.append(repr(error))
        a = threading.Thread(target=reader)
        a.start()
        self.assertTrue(captured.wait(1))
        b = threading.Thread(target=worker)
        b.start()
        self.assertTrue(sent.wait(1), "close was sent")
        release.set()
        a.join(2)
        b.join(2)
        self.assertFalse(a.is_alive() or b.is_alive())
        self.assertEqual(errors, [])
        self.assertFalse(state["rpc_timeout"], "close's reply was read: no lock held across the SDK call")
        self.assertEqual(wire.get("method"), "stream.close")


def all_rows(rows):
    """All published children, including reply disclosure bodies."""
    for row in rows:
        yield row
        yield from all_rows(row.get('children', []))


class TranscriptRows(unittest.TestCase):
    def test_empty_signed_thinking_has_honest_final_indicator(self):
        block = {"type": "thought", "text": "", "thinkingSignature": "opaque-never-render"}
        value = {"role": "assistant", "content": [block], "final": True}
        expected = "thinking · content not shared by the model"
        self.assertEqual(agent_transcript.thought_text(value), expected)
        names = agent_transcript.Names({"r2": {"name": "Pi", "kind": "agent"}}, "r2")
        for mode in ("show", "hide"):
            rows = agent_transcript.rows({("message", "s"): (1, dict(value, position=1))}, names,
                                         "all_retained", agent_transcript.view_settings({"thinking": mode}))
            flat = json.dumps(rows, ensure_ascii=False)
            self.assertEqual(expected in flat, mode == "show")
            self.assertNotIn("opaque-never-render", flat)
            if mode == "show":
                self.assertIn('"style": "dim"', flat)
        self.assertEqual(agent_transcript.content_rows(value["content"]), [])
        value["final"] = False
        self.assertEqual(agent_transcript.thought_text(value), "")
        value["final"] = True
        block["text"] = "Readable summary"
        self.assertEqual(agent_transcript.thought_text(value), "Readable summary")
        block["text"] = ""
        del block["thinkingSignature"]
        self.assertEqual(agent_transcript.thought_text(value), "")

    def rows(self, entities=CONVERSATION, coverage=None):
        names = agent_transcript.Names({"r2": {"name": "Pi"}, "r7": {"name": "vqro-lead", "kind": "agent", "principal": "p:lead"}}, "r2")
        # These established Activity/card tests select summary explicitly; show is now inline.
        return base(agent_transcript.rows({k: (1, v) for k, v in entities.items()}, names, coverage,
                                          agent_transcript.view_settings({"tools": "summary"})))

    def test_senders_come_from_the_recorded_origin_in_order(self):
        headers = [r["text"] for r in self.rows() if str(r.get("id", "")).startswith('turn:') or r.get('id') in ('m:m1', 'm:m3')]
        self.assertIn(agent_transcript.when(CONVERSATION[("message", "m1")]["at_ms"]), headers[0])
        self.assertTrue(headers[0].startswith('unknown sender?'), 'unresolved attribution is explicit and conservative')
        self.assertNotIn("in the conversation", headers[0], "normal delivery adds no receipt jargon")
        self.assertEqual(headers[1:], ["Pi", "vqro-lead [r7]", "Pi"], "activity never rewrites sender labels")
        self.assertIn("┊ Config change, not code.", json.dumps(self.rows(), ensure_ascii=False))
        texts = [r.get("text") for r in self.rows()]
        self.assertIn("quoting alice?", texts)
        published = [r.get('text') for r in all_rows(self.rows())]
        self.assertIn('Let me look.\nFirst the CI log.', published, 'whole reply is one row without a repeated label')

    def test_you_only_for_the_owner_principal_unknown_actor_stays_in_details(self):
        names = agent_transcript.Names({}, "r2", owner="p:owner")
        own = {"kind": "human", "principal": "p:owner"}
        via = {"kind": "human", "principal": "undeclared", "actor": "agents"}
        self.assertEqual(names.sender({"role": "user", "origin": own})[0], "You")
        self.assertEqual(names.sender({"role": "user", "origin": via})[0], '')

    def test_senders_are_named_from_the_core_recorded_principal(self):
        """C2: the sender's principal (core-recorded) names it via the resource its launcher tagged; claims say so."""
        names = agent_transcript.Names({"r7": {"name": "vqro-lead", "kind": "agent", "principal": "p:lead"},
                                        "r8": {"name": "codex", "kind": "agent"}}, "r2", owner="me")
        sender = lambda origin: names.sender({"role": "user", "origin": origin})[0]
        self.assertEqual(sender({"kind": "human", "principal": "me"}), "You")
        self.assertEqual(sender({"kind": "agent", "principal": "p:lead"}), "Message from vqro-lead [r7]")
        self.assertEqual(sender({"kind": "agent", "principal": "undeclared", "agent": "r8"}), '')
        self.assertEqual(sender({"kind": "human", "principal": "alice"}), '')
        self.assertEqual(sender({"kind": "agent", "principal": "p:lead", "agent": "r8"}), "Message from vqro-lead [r7]",
                         "the recorded principal wins over a claimed agent id")

    def test_a_shared_launcher_tag_names_nobody_and_no_owner_means_no_you(self):
        """Ambiguous/unbound senders stay unknown; without a valid owner nobody is You."""
        names = agent_transcript.Names({"r7": {"name": "a", "kind": "agent", "principal": "p:host"},
                                        "r8": {"name": "b", "kind": "agent", "principal": "p:host"},
                                        "r9": {"name": "term", "kind": "terminal", "principal": "p:solo"},
                                        "r10": {"name": "solo", "kind": "agent", "principal": "p:solo"}}, "r2", owner=None)
        sender = lambda origin: names.sender({"role": "user", "origin": origin})[0]
        self.assertEqual(sender({"kind": "agent", "principal": "p:host"}), '')
        self.assertEqual(sender({"kind": "agent", "principal": "p:solo"}), "Message from solo [r10]", "an agent over its terminal")
        self.assertEqual(sender({"kind": "human", "principal": "owner"}), '')

    def test_unknown_coverage_does_not_invent_missing_messages(self):
        names = agent_transcript.Names({}, "r2")
        for coverage in ('state_only', 'tail', 'all_retained'):
            self.assertEqual(agent_transcript.rows({}, names, coverage), [])

    def test_unfinished_originless_user_after_reply_is_not_a_typing_row(self):
        entities = {
            ('message', 'you'): {'position': 1, 'role': 'user', 'content': text('Hello'), 'final': True,
                               'origin': {'principal': 'owner', 'actor': 'owner'}},
            ('message', 'reply'): {'position': 2, 'role': 'assistant', 'content': text('Hello!'), 'final': True},
            ('message', 'stray'): {'position': 3, 'role': 'user', 'content': [], 'final': False},
        }
        for content in ([], text('native input')):
            entities[('message', 'stray')]['content'] = content
            self.assertNotIn('User · writing…', json.dumps(self.rows(entities), ensure_ascii=False))
        # An unfinished message from another sender is never suppressed.
        entities[('message', 'stray')]['origin'] = {'kind': 'agent', 'agent': 'r7', 'principal': 'p:lead'}
        self.assertIn('vqro-lead [r7]', json.dumps(self.rows(entities)))
        # Nor is a real finalized native message without recorded origin.
        entities[('message', 'stray')].pop('origin')
        entities[('message', 'stray')]['final'] = True
        self.assertIn('native input', json.dumps(self.rows(entities)))

    def test_a_finished_empty_message_shows_no_bare_label(self):
        empty = {("message", "s1"): {"position": 1, "role": "system", "content": [], "final": True},
                 ("message", "m1"): {"position": 2, "role": "assistant", "content": [], "final": False}}
        texts = [r.get("text") for r in self.rows(empty)]
        self.assertNotIn("System", texts)
        sent = {**empty, ("message", "u1"): {"position": 3, "role": "user", "content": [], "final": True, "delivery": "d:1"},
                ("receipt", "d:1"): {"delivery": "d:1", "stage": "inserted"}}
        self.assertTrue(any(r.get("id") == "m:u1" for r in self.rows(sent)),
                        "an empty message with a delivery receipt keeps its line, without a redundant suffix")
        self.assertIn("Pi", texts, "an active turn keeps one header, not an empty reply placeholder")
        self.assertEqual(texts[-1], "Working")
        self.assertFalse(next(row for row in self.rows(empty) if row.get('id') == 'turn:partial').get('spinner'))
        self.assertTrue(next(row for row in self.rows(empty) if row.get('id') == 'working:partial')['spinner'])
        self.assertFalse(any(r.get('id') == 'm:m1' for r in self.rows(empty)))

    def test_historical_extra_has_no_tag_or_different_brightness(self):
        names = agent_transcript.Names({}, "r2")
        value = {"role": "assistant", "content": text("past answer"), "historical": True,
                 "history_label": "Claude transcript history (extra)"}
        rows = agent_transcript.message_rows("old", value, names, {})
        self.assertNotIn("Claude transcript history (extra)", rows[0]["text"])
        untagged = {key: item for key, item in value.items() if key not in ('historical', 'history_label')}
        self.assertEqual(rows, agent_transcript.message_rows('old', untagged, names, {}))
        self.assertEqual(rows[0]['style'], 'agent')
        self.assertTrue(all(row.get('style') == 'plain' for row in rows[1:]))
        for role in ('thought', 'system'):
            dim = agent_transcript.message_rows('aside', {**value, 'role': role}, names, {})
            self.assertTrue(all(row.get('style') == 'dim' for row in dim))
        live = agent_transcript.message_rows("live", {"role": "assistant", "content": text("new")}, names, {})
        self.assertNotEqual(live[0].get("style"), "dim")

    def test_main_message_text_uses_the_normal_foreground_and_thinking_stays_dim(self):
        # The human's relay-42: unstyled text rows are drawn `muted`, too grey for the conversation itself.
        names = agent_transcript.Names({"r2": {"name": "Pi"}}, "r2", owner="owner")
        for role in ("assistant", "user"):
            body = agent_transcript.message_rows("m", {"role": role, "content": text("line one\nline two")}, names, {})[1:]
            self.assertTrue(body and all(row.get("style") == "plain" for row in body), (role, body))
        md = agent_transcript.message_rows("md", {"role": "assistant", "content": [{"type": "text", "text": "**b**", "format": "markdown"}]}, names, {})[1:]
        self.assertTrue(md and all(row.get("style") == "plain" for row in md), md)
        for role in ("thought", "system"):
            body = agent_transcript.message_rows("t", {"role": role, "content": text("aside")}, names, {})[1:]
            self.assertTrue(body and all(row.get("style") == "dim" for row in body), (role, body))
        # Budgeting an oversized body keeps the main text plain; only the omission notice is dim.
        long = agent_transcript.message_rows("l", {"role": "assistant", "content": text("x" * 9000)}, names, {})[1]
        cut = agent_transcript.budget_row(long, 2048)
        kids = cut.get("children", [])
        self.assertEqual(cut.get("style"), "plain")
        self.assertTrue(kids and all(k.get("style") == ("dim" if "omitted" in k.get("text", "") else "plain") for k in kids), kids)

    def test_receipt_labels_are_plain_and_do_not_claim_uncertain_delivery(self):
        names = agent_transcript.Names({"r2": {"name": "Pi"}}, "r2", owner="owner")
        value = {"role": "user", "origin": {"principal": "owner"}, "delivery": "d", "content": text("hi")}
        for stage in ("admitted", "accepted", "inserted"):
            row = agent_transcript.message_rows("u", value, names, {"d": stage})[0]
            self.assertEqual(row["text"], "You")
        for stage, words in (("recorded", "waiting to send"), ("held", "queued"), ("queued", "queued"),
                             ("dispatched", "sent; not confirmed"), ("rejected", "not delivered"),
                             ("unknown", "delivery not confirmed"), ("indeterminate", "delivery not confirmed"),
                             ("handled", "handled by a command"), ("supplied", "provided as context"),
                             ("read", "included in a model request"), ("_future", "delivery status unknown")):
            row = agent_transcript.message_rows("u", value, names, {"d": stage})[0]
            self.assertEqual(row["text"], "You · " + words)
            if stage != "rejected":
                self.assertNotIn("not delivered", row["text"], "only a definite rejection says not delivered")

    def test_unattributed_native_user_is_quiet_and_unresolved_human_stays_plain(self):
        bare = {("message", "m"): {"position": 1, "role": "user", "content": text("hi"), "final": True}}
        self.assertEqual(self.rows(bare)[0]["text"], 'unknown sender?')
        self.assertEqual(self.rows(bare)[0]['sender']['verification'], 'unknown')
        other = {("message", "m"): {"position": 1, "role": "user", "content": text("hi"), "final": True,
                                    "origin": {"kind": "human", "principal": "alice"}}}
        self.assertEqual(self.rows(other)[0]["text"], 'unknown sender?')
        self.assertEqual(self.rows(other)[0]['sender']['verification'], 'unknown')

    def test_semantic_styles_keep_sender_and_tool_state_meanings(self):
        names = agent_transcript.Names({"r2": {"name": "Pi", "kind": "agent"},
                                        "r3": {"name": "Peer", "kind": "agent", "principal": "p:peer"}},
                                       "r2", owner="owner")
        self.assertEqual(names.sender({"role": "assistant"})[1], "agent")
        self.assertEqual(names.sender({"role": "user", "origin": {"principal": "owner"}})[1], "you")
        self.assertEqual(names.sender({"role": "user", "origin": {"principal": "p:peer"}})[1], "other_agent")
        self.assertEqual(names.sender({"role": "user", "origin": {"principal": "alice"}})[1], "plain")
        self.assertEqual(names.sender({"role": "user"})[1], "you")
        self.assertEqual(names.sender({"role": "user"})[2], "user", 'presentation does not invent a recorded principal')
        for status, style in (("completed", "ok"), ("failed", "error"), ("running", "info")):
            row = agent_transcript.tool_row("t", {"title": "read", "status": status,
                                                   "locations": [{"path": "/work/a.rs"}]})
            self.assertEqual(row["column_styles"][0], style)
            self.assertEqual(row["style"], "plain", "cell styles never tint the whole tool row")
            self.assertEqual(row["children"][0]["style"], "link")
        url = agent_transcript.tool_row("url", {"title": "fetch", "input": {"url": "https://example.com/docs"}})
        self.assertEqual(url["column_styles"][1], "link")
        command = agent_transcript.tool_row("cmd", {"title": "bash", "input": {"command": "echo https://example.com"}})
        self.assertIsNone(command["column_styles"][1], "a command containing a URL is not itself a link")
        linked = agent_transcript.content_rows([{"type": "resource_link", "uri": "https://example.com/docs"}])
        self.assertEqual(linked[0]["style"], "link")

    def test_tool_calls_are_one_line_each_under_one_collapsed_activity_line(self):
        """Tool Use collapsed, one line per tool, readable arguments, output cut."""
        group = next(r for r in self.rows() if r.get("text", "").startswith("Tool Use"))
        self.assertEqual((group["text"], group["expanded"]), ("Tool Use · 4.8s · 2 tools · 1 failed", False))
        self.assertEqual([b["text"] for b in group["badges"]], ["✓ read", "✗ bash"])
        header, read, test = group["children"]
        self.assertEqual(header["columns"], ["Step", "Tool", "Target", "Status", "Time", "Duration", "Output"])
        self.assertEqual((read["text"], read["columns"][5], read["expanded"]), ("✓ read   ci.yml", "200 ms", False))
        self.assertNotIn("badges", read)
        self.assertIn("/w/ci.yml:4", [c["text"] for c in read["children"]])
        self.assertEqual((test["text"], test["style"], test["description"]), ("✗ bash   npm test", "plain", "failed"), "stdout is not a failure reason")
        self.assertEqual(agent_transcript.tool_row("f", {"title": "read", "status": "failed"})["description"], "failed")
        texts = [c["text"] for c in test["children"]]
        self.assertEqual(texts[0], "npm test", "full main argument comes first")
        self.assertEqual(texts[1], "timeout 10000", "other arguments as name value, never JSON")
        self.assertEqual(texts[-1], "… 18 more lines", "output cut at 12 lines")
        self.assertEqual(len(test["children"][-1]["children"]), 18)

    def test_failed_shell_row_never_describes_stdout(self):
        # Pi 1.5.2 core/tools/bash.js appends status after stdout; the
        # persisted toolResult has no structuredContent (agent-loop.js).
        secret = "SECRET-LINE stdout must stay in details"
        cases = [
            (secret + "\n\nCommand exited with code 3", "Command exited with code 3"),
            (secret + "\n\nCommand timed out after 1 seconds", "Command timed out after 1 seconds"),
            (secret + "\n\nCommand aborted", "Command aborted"),
            (secret + "\n\nCommand terminated without an exit code", "Command terminated without an exit code"),
            (secret, "failed"),
            ("Command exited with code 9\n" + secret, "failed"),
            (secret + "\n\nCommand timed out after 1 seconds. The shell exited with code 3 after 0.1 seconds, but background processes it started kept writing output until the timeout.",
             "Command timed out after 1 seconds"),
        ]
        for output, reason in cases:
            with self.subTest(reason=reason, output=output):
                row = agent_transcript.tool_row("f", {"title": "bash", "status": "failed", "content": text(output)})
                self.assertEqual(row["description"], reason)
                self.assertNotIn(secret, row["description"])
                self.assertIn(secret, json.dumps(row["children"]), "expanded output remains unchanged")

    def test_failed_non_shell_row_uses_native_error_message(self):
        # Pi createErrorToolResult puts thrown tool errors in content, details {}.
        row = agent_transcript.tool_row("f", {"title": "read", "status": "failed",
            "native": {"details": {}}, "content": text("ENOENT: no such file or directory, access '/missing'\nSECRET-LATER-LINE")})
        self.assertEqual(row["description"], "ENOENT: no such file or directory, access '/missing'")
        self.assertNotIn("SECRET-LATER-LINE", row["description"])
        completed = agent_transcript.tool_row("f", {"title": "read", "status": "completed", "content": text("not an error")})
        self.assertNotIn("description", completed)
        long = agent_transcript.tool_row("f", {"title": "custom", "status": "failed", "content": text("x" * 500)})
        self.assertLessEqual(len(long["description"]), 120)
        self.assertEqual(agent_transcript.tool_row("f", {"title": "custom", "status": "failed"})["description"], "failed")

    def test_a_file_a_tool_names_opens_in_an_editor_only_from_its_menu(self):
        """Step 5 without row actions yet: the tool row's menu offers links.open for the files it names (AS10e)."""
        read = agent_transcript.tool_row("r", {"title": "read", "status": "completed", "input": {"path": "src/a.rs", "offset": 40, "limit": 10},
                                               "locations": [{"path": "/w/b.rs", "line": 4}]}, cwd="/w")
        opens = [m for m in read["menu"] if m["command"] == "links.open"]
        self.assertEqual([m["args"]["link"] for m in opens],
                         [{"kind": "path", "text": "/w/src/a.rs"}, {"kind": "path", "text": "/w/b.rs", "line": 4},
                          {"kind": "path", "text": "/w/src/a.rs", "line": 40}])
        self.assertEqual(next(item for item in read["menu"] if item.get('label') == 'Copy input'),
                         {"label": "Copy input", "command": "client.copy"})
        self.assertEqual(next(item for item in read["menu"] if item.get('label') == 'Copy command')['args'],
                         {'text': 'src/a.rs'})
        self.assertEqual(agent_transcript.tool_row("e", {"title": "edit", "input": {"path": "/w/src/b.rs"}}, cwd="/w")["text"],
                         "? edit   src/b.rs", "inside the agent's folder: relative")
        self.assertEqual(agent_transcript.tool_row("b", {"title": "bash", "input": {"command": "/w/deploy.sh --prod"}}, cwd="/w")["text"],
                         "? bash   /w/deploy.sh --prod", "a command is never rewritten")
        self.assertEqual(read["actions"], [{"text": "open", "command": "links.open", "args": opens[0]["args"]},
                                           {"text": "copy", "command": "client.copy"}], "visible [open] [copy]")
        bash = agent_transcript.tool_row("b", {"title": "bash", "input": {"command": "ls"}, "content": text("a\nb")})
        self.assertEqual(bash["actions"], [{"text": "copy", "command": "client.copy"}], "the client copies the row's copy field")
        self.assertEqual(bash["menu"], [{"label": "Copy output", "command": "client.copy"},
                                        {'label': 'Copy command', 'command': 'client.copy', 'args': {'text': 'ls'}}])
        self.assertEqual(opens[2]["label"], "Open a.rs:40 in editor")
        opened = lambda row: [m for m in row.get("menu", []) if m["command"] == "links.open"]
        self.assertEqual(opened(agent_transcript.tool_row("r", {"title": "read", "input": {"path": "src/a.rs"}})), [],
                         "a relative path with no reported folder is never guessed")
        self.assertEqual(opened(agent_transcript.tool_row("r", {"title": "write", "input": {"path": "/w/x\nevil"}}, cwd="/w")), [])
        many = agent_transcript.tool_row("r", {"title": "edit", "locations": [{"path": f"/w/{i}"} for i in range(9)]})
        self.assertEqual(len([m for m in many["menu"] if m["command"] == "links.open"]), agent_transcript.OPEN_ITEMS)

    def test_notices_and_other_kinds_show_what_they_say(self):
        """K3 bug (vqro-lead-secondary, part-a-94 O12): an entity of kind notice rendered nothing at all."""
        say = {("message", "m"): {"position": 1, "role": "assistant", "final": True, "content": text("partial answer")},
               ("notice", "n"): {"value_is": "state", "severity": "warn", "text": "assistant output omitted: too large"},
               ("notice", "hidden"): {"native": {"reason": "output omitted"}, "id": "truncated"},
               ("x.acme.step", "s"): {"position": 2, "content": text("indexing the repo")},
               ("_ui", "u"): {"position": 3, "text": "an implementation's own bookkeeping"},
               ("state", "current"): {"state": "idle", "text": "facts, shown elsewhere"}}
        rows = self.rows(say)
        texts = [r.get("text") for r in rows]
        self.assertEqual(texts, ["Pi", "partial answer", "", "· Pi x.acme.step: indexing the repo", "",
                                 "· Pi notice: assistant output omitted: too large"],
                         "in timeline order when positioned, after it when not; hidden metadata never shown")
        self.assertEqual(rows[-1]["style"], "warn", "severity styles it")

    def test_a_severity_of_any_shape_never_breaks_a_notice(self):
        """vqro-lead-secondary (shadow-notices-97-review.md): a list or object severity raised TypeError in both renderers."""
        for odd in (["warn"], {"level": "warn"}):
            row = agent_transcript.entity_rows("notice", "n", {"severity": odd, "text": "still shown"}, "Pi")[0]
            self.assertEqual((row["text"], row["style"]), ("· Pi notice: still shown", "dim"), odd)
            live = agent_transcript.notice_rows([(None, {"severity": odd, "text": "still shown"})], "Pi")[0]
            self.assertEqual((live["text"], live["style"]), ("· Pi notice: still shown", "dim"), odd)
        self.assertEqual(agent_transcript.entity_rows("notice", "n", {"severity": "warn", "text": "w"})[0]["style"], "warn")
        self.assertEqual(agent_transcript.entity_rows("notice", "n", {"severity": "warning", "text": "w"})[0]["style"], "dim",
                         "only the spec's values: an unknown severity is as if absent")

    def test_an_empty_system_message_leaves_no_bare_label(self):
        """The human's 16:44 screenshot: a stray "System" label at the top (Pi's system message, an empty text block)."""
        empty = {("message", "s"): {"position": 1, "role": "system", "final": True, "content": text("")},
                 ("message", "u"): {"position": 2, "role": "user", "final": True, "content": text("hello")}}
        self.assertNotIn("System", [r.get("text") for r in self.rows(empty)])

    def test_the_agents_work_sits_in_its_labelled_block(self):
        """Mockup Screens A and C: an Activity continues the agent's block, or the reply's label moves above it."""
        texts = [r.get("text") for r in self.rows()]
        i = texts.index("Let me look.\nFirst the CI log.")
        self.assertLess(texts.index('Tool Use · 4.8s · 2 tools · 1 failed'), i, 'one summary is at the top')
        self.assertIn('First the CI log.', json.dumps(self.rows()))
        work_first = {("tool", "t1"): dict(CONVERSATION[("tool", "t1")], position=1),
                      ("message", "a"): {"position": 2, "role": "assistant", "final": True, "content": text("Done.")}}
        streaming = self.rows({("tool", "t1"): work_first[("tool", "t1")]})
        self.assertTrue(streaming[0]["text"].startswith("Pi"), "the label exists before the reply arrives")
        self.assertEqual(streaming[1]["id"], "g:t1")
        for final, content in ((False, ""), (False, "Done"), (True, "Done.")):
            snapshot = {**work_first, ("message", "a"): {**work_first[("message", "a")],
                                                        "final": final, "content": text(content)}}
            shown = self.rows(snapshot)
            self.assertTrue(shown[0]["text"].startswith("Pi"))
            self.assertEqual(shown[1]["id"], streaming[1]["id"], "Activity never crosses the label")
        self.assertEqual([r.get("text") for r in self.rows(work_first)], ["Pi", "Tool Use · 0.2s · 1 tool", "", "Done."])
        again = {**work_first, ("tool", "t2"): dict(CONVERSATION[("tool", "t1")], position=3),
                 ("message", "b"): {"position": 4, "role": "assistant", "final": True, "content": text("Next.")}}
        self.assertEqual([r.get("text") for r in self.rows(again)],
                         ["Pi", "Tool Use · 0.2s · 2 tools", "", "Done.", "", "Next."],
                         "one turn header and summary, distinct first-line reply disclosures")

    def test_your_messages_and_other_senders_are_cards_replies_stay_plain(self):
        """Cards (the human's relay-12; spike-adjacent's `card`): yours a card without a frame, only where cards exist;
        another sender's a card with its frame; the agent's replies plain."""
        rows = agent_transcript.rows({k: (1, v) for k, v in CONVERSATION.items()},
                                     agent_transcript.Names({"r2": {"name": "Pi"}, "r7": {"name": "vqro-lead", "kind": "agent", "principal": "p:lead"}}, "r2"))
        mine = next(r for r in rows if r.get("id") == "m:m1")
        self.assertEqual((mine["type"], mine["look"], "frame" in mine, mine["requires"]), ("message", "card", False, ["message", "card", "fold"]))
        self.assertEqual(mine["body"], "Why is the build red?")
        plain_rows = base([mine], ("message", "fold"))
        self.assertEqual(([r.get("type") for r in plain_rows][:2], plain_rows[1]["text"]), (["text", "text"], "Why is the build red?"),
                         "a client with frames but no cards: today's plain rows, never the frame")
        other = next(r for r in rows if r.get("id") == "m:m3")
        self.assertEqual((other["look"], other["frame"], other["fold"], other["requires"]), ("card", True, 4, ["message", "fold"]))
        self.assertFalse(any(r.get("type") == "message" and r.get("id") == "m:m2" for r in rows), "replies stay plain")

    def test_another_senders_message_folds_after_4_lines_and_blocks_are_spaced(self):
        long = {("message", "a"): {"position": 1, "role": "user", "final": True, "origin": {"kind": "agent", "agent": "r7", "principal": "p:lead"},
                                   "content": text("\n".join(f"point {i}" for i in range(9)))},
                ("message", "b"): {"position": 2, "role": "assistant", "final": True, "content": text("ok")}}
        rows = self.rows(long)
        texts = [r.get("text") for r in rows]
        self.assertEqual(texts[:6], ["vqro-lead [r7]", "point 0", "point 1", "point 2", "point 3", "5 more lines"],
                         "clients without the frame: the same fold, on plain rows")
        names = agent_transcript.Names({"r2": {"name": "Pi"}, "r7": {"name": "vqro-lead", "kind": "agent", "principal": "p:lead"}}, "r2")
        framed = agent_transcript.rows({k: (1, v) for k, v in long.items()}, names)[0]
        self.assertEqual({k: framed[k] for k in ("type", "title", "fold", "requires")},
                         {"type": "message", "title": "vqro-lead [r7]", "fold": 4, "requires": ["message", "fold"]})
        self.assertEqual(framed["body"], "\n".join(f"point {i}" for i in range(9)))
        quoted = agent_transcript.rows({k: (1, v) for k, v in CONVERSATION.items() if k == ("message", "m3")}, names)[0]
        self.assertEqual(quoted["title"], "vqro-lead [r7] · quoting alice?")
        self.assertEqual([r["text"] for r in base([quoted])], ["vqro-lead [r7]", "quoting alice?", "Bump the lockfile too."],
                         "the quote never counts toward the 4 lines")
        self.assertEqual(texts[6:8], ['', 'Pi'], 'metadata moves to Copy details; a blank line still separates blocks')
        self.assertNotIn('Sender details', texts)

    def test_one_huge_tool_output_never_crowds_out_the_conversation(self):
        """Review P2-1: the rest of an output is bounded, so the panel budget keeps the older conversation."""
        huge = dict(CONVERSATION)
        huge[("tool", "t2")] = dict(huge[("tool", "t2")], content=text("a b\n" * 16000))
        rows = agent_transcript.rows({k: (1, v) for k, v in huge.items()},
                                     agent_transcript.Names({"r2": {"name": "Pi"}}, "r2"),
                                     view=agent_transcript.view_settings({"tools": "summary"}))
        self.assertLessEqual(len(json.dumps(rows).encode()), agent_transcript.BUDGET)
        self.assertIn("Why is the build red?", [r.get("text") for r in base(rows)], "the older conversation survives")
        group = next(r for r in rows if r.get("text", "").startswith("Tool Use"))
        rest = group["children"][2]["children"][-1]["children"]
        self.assertEqual(len(rest), agent_transcript.HIDDEN_ROWS + 1)
        self.assertTrue(rest[-1]["text"].endswith("more lines not shown here"))

    def test_one_oversized_activity_keeps_its_newest_steps_within_the_budget(self):
        """vqro-lead-secondary #74 (probe-74-transcript-controls.py): 40 legal reads in one Activity rendered 525 KB, 3x
        BUDGET, because one row can't be trimmed. The Activity keeps its newest steps and says how many it left out."""
        names = agent_transcript.Names({"r2": {"name": "Pi", "kind": "agent"}}, "r2")
        reads = {("tool", f"t{i}"): {"position": i, "title": "read", "status": "completed", "input": {"path": f"file-{i}.txt"},
                                     "content": text(("x" * 1000 + "\n") * 12)} for i in range(40)}
        rows = agent_transcript.rows({k: (1, v) for k, v in reads.items()}, names, "all_retained",
                                     agent_transcript.view_settings({"tools": "summary"}))
        self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), agent_transcript.BUDGET)
        group = next(r for r in rows if r.get("text", "").startswith("Tool Use · 40 tools"))
        self.assertRegex(group["children"][1]["text"], r"^… \d+ earlier steps not shown here \(pane limit\)$")
        self.assertEqual(group["children"][-1]["text"], "✓ read   file-39.txt", "the newest step is kept")

    def test_one_tool_with_thousands_of_arguments_stays_within_the_budget(self):
        """vqro-lead-secondary #74 (probe-74-single-step-budget.py): a 35 KB entity with 3000 arguments rendered 200 KB."""
        names = agent_transcript.Names({"r2": {"name": "Pi", "kind": "agent"}}, "r2")
        for count in (10, 3000):
            value = {"position": 1, "title": "custom_tool", "status": "completed", "input": {f"k{i}": 0 for i in range(count)}}
            rows = agent_transcript.rows({("tool", "one"): (1, value)}, names, "all_retained",
                                         agent_transcript.view_settings({"tools": "summary"}))
            self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), agent_transcript.BUDGET, count)
            step = next(row for row in rows if row.get("id") == "g:one")["children"][1]
            if count == 10:
                self.assertEqual(len(step["children"]), 10, "small: every argument shown")
            else:
                self.assertRegex(step["children"][-1]["text"], r"^… \d+ more arguments not shown here \(pane limit\)$")
        big = agent_transcript.tool_row("b", {"title": "custom", "status": "completed", "content": text("THE OUTPUT"),
                                              "input": {f"a{i}": "z" * 900 for i in range(40)}})
        self.assertIn("THE OUTPUT", [c.get("text") for c in big["children"]], "many big arguments never push the output out")

    def test_hiding_tools_never_hides_the_thinking_between_them(self):
        """vqro-lead-secondary #74: Tools=hide with Thinking=show erased an intervening thought with no disclosure."""
        names = agent_transcript.Names({"r2": {"name": "Pi", "kind": "agent"}}, "r2")
        steps = {("message", "s"): {"position": 1, "role": "assistant", "final": True, "content": [{"type": "thought", "text": "KEEP_THIS"}]},
                 ("tool", "c"): {"position": 2, "title": "read", "status": "completed", "input": {"path": "/w/x"}}}
        for thinking, tools, shown in (("show", "show", True), ("show", "hide", True), ("show", "summary", True),
                                       ("hide", "hide", False), ("hide", "show", False)):
            rows = agent_transcript.rows({k: (1, v) for k, v in steps.items()}, names, "all_retained",
                                         agent_transcript.view_settings({"thinking": thinking, "tools": tools}))
            flat = json.dumps(rows, ensure_ascii=False)
            self.assertEqual("KEEP_THIS" in flat, shown, (thinking, tools))
            if tools == "hide":
                expected = str(1 + (thinking == 'hide')) + ' hidden'
                self.assertTrue(any(b.get('text') == expected for r in rows for b in r.get('badges', [])),
                                'the hidden tool (and hidden thought, when selected) remain disclosed')

    def test_a_long_thinking_step_inside_activity_stays_readable(self):
        """Review P2-2: a thought longer than its one line is all one expand away."""
        long = "x" * 999
        step = agent_transcript.thought_step("s", long)
        self.assertEqual(len(step["text"].encode()), len(("┊ " + agent_transcript.clip(long, agent_transcript.STEP_BYTES)).encode()))
        self.assertEqual(step["children"][0]["text"], "┊ " + long)
        self.assertNotIn("children", agent_transcript.thought_step("s", "short"), "nothing more to open")
        self.assertEqual([c["text"] for c in agent_transcript.thought_step("s", "one\ntwo")["children"]], ["┊ one", "┊ two"])

    def test_every_thinking_table_row_has_the_same_expand_caret(self):
        """relay-98: the client cuts a one-line step at the column width, which the extension cannot know, so a
        short single-line step got no caret while a multi-line one did. Every thinking step row opens the same way."""
        one_line = {"__thought__": "The disk is 86% full on btrfs, so that concern is real. Landlock is available", "__step__": 4}
        multi = {"__thought__": "I need to update SPEC.md\nsecond line", "__step__": 1}
        short = {"__thought__": "ok", "__step__": 2}
        for value in (one_line, multi, short):
            row = agent_transcript.thinking_step("e%d" % value["__step__"], value)
            self.assertIs(row.get("expanded"), False, value)
            self.assertTrue(row["children"], value)
        row = agent_transcript.thinking_step("e4", one_line)
        self.assertEqual([c["text"] for c in row["children"]], ["┊ " + one_line["__thought__"]])
        self.assertTrue(row["children"][0]["wrap"], "the whole step wraps when opened")

    def test_many_locations_never_push_the_output_out(self):
        """vqro-lead-secondary (gear-81 parent readout): 24 long locations left the output under "N more not shown"."""
        step = agent_transcript.tool_row("l", {"title": "grep", "status": "completed", "content": text("THE OUTPUT"),
                                               "locations": [{"path": "/w/" + "d" * 900 + f"/{i}.rs", "line": i} for i in range(24)]})
        texts = [c.get("text") for c in step["children"]]
        self.assertIn("THE OUTPUT", texts)
        self.assertTrue(any(t and t.startswith("… ") and "more locations not shown" in t for t in texts))

    def test_native_tool_duration_shows_as_time(self):
        # A runtime-reported duration_ms (Pi's own durationMs) is the Time; without it, start/end as before, else "—".
        timed = {k: v for k, v in CONVERSATION[("tool", "t1")].items() if k not in ("started_ms", "ended_ms")}
        timed["duration_ms"] = 2500
        self.assertEqual(agent_transcript.group_row([("t1", timed)])["children"][1]["columns"][5], "2.5s")
        self.assertEqual(agent_transcript.tools_table([("t1", timed)], "Tools")["items"][0]["columns"][6], "2.5s")
        bare = {k: v for k, v in timed.items() if k != "duration_ms"}
        self.assertEqual(agent_transcript.group_row([("t1", bare)])["children"][1]["columns"][5], "—")
        for bad in (-1, 1.5, "2500", True):
            self.assertEqual(agent_transcript.group_row([("t1", dict(bare, duration_ms=bad))])["children"][1]["columns"][5], "—")

    def test_activity_headers_offer_native_numeric_column_sort_without_reordering(self):
        tools = [('t1', {'title': 'bash', 'status': 'completed', 'input': {'command': 'second'},
                         'duration_ms': 9, 'content': [{'type': 'text', 'text': 'é'}]}),
                 ('t2', {'title': 'read', 'status': 'failed', 'input': {'path': 'first'},
                         'duration_ms': 2000, 'content': [{'type': 'text', 'text': 'abc'}]}),
                 ('t3', {'title': 'bash', 'status': 'pending', 'input': {'command': 'unknown'}})]
        group = agent_transcript.group_row(tools)
        self.assertTrue(group['children'][0]['table_header'])
        self.assertTrue(all(c.get('sortable') is True for c in group['child_table']['columns']))
        rows = group['children'][1:]
        self.assertEqual([r['id'] for r in rows], ['t:t1', 't:t2', 't:t3'], 'producer preserves given order')
        self.assertEqual(rows[0]['column_sort'], [1, 'bash', rows[0]['columns'][2], 'completed', None, 9, 2])
        self.assertEqual(rows[1]['column_sort'][5:7], [2000, 3])
        self.assertEqual(rows[2]['column_sort'][5:7], [None, None], 'unknown values are not zero')
        self.assertNotIn('column_sort', group['children'][0], 'header never participates as a data row')
        for bad in (True, -1, 1.5, '9'):
            tool = dict(tools[0][1], duration_ms=bad)
            row = agent_transcript.group_row([('t1', tool)])['children'][1]
            self.assertIsNone(row['column_sort'][5])
        timed = dict(tools[0][1], duration_ms=None, started_ms=100, ended_ms=125)
        self.assertEqual(agent_transcript.group_row([('t1', timed)])['children'][1]['column_sort'][5], 25)

    def test_tool_lines_carry_aligned_cells_and_the_activity_opens_a_turn_table(self):
        """Tool lines line up; Tool Use → [Table] of this turn only."""
        group = next(r for r in self.rows() if r.get("text", "").startswith("Tool Use"))
        header, read, test = group["children"]
        self.assertEqual((read["columns"][1:3], test["columns"][1:3]), (["read", "ci.yml"], ["bash", "npm test"]))
        self.assertEqual([read["columns"][3], read["columns"][5]], ["✓ completed", "200 ms"])
        self.assertEqual(read["column_styles"], ["dim", None, "link", "ok", "dim", "dim", "dim"])
        self.assertEqual(test["column_styles"], ["dim", None, None, "error", "dim", "dim", "dim"])
        self.assertTrue(test["columns"][6].endswith(" B"))
        self.assertEqual(group["child_table"], {"columns": agent_transcript.ACTIVITY_COLUMNS, "max_width": 128})
        unicode_group = agent_transcript.group_row([("unicode", {"title": "read", "content": text("界🙂")})])
        self.assertEqual(unicode_group["children"][1]["columns"][6], "7 B", "size is UTF-8 bytes, not characters")
        self.assertEqual(header["detail"].rstrip(), "Actions")
        self.assertTrue(all(c.get("align") == "right" for c in group["child_table"]["columns"][5:7]))
        self.assertEqual(group["id"], "g:t1", "the run is named by its first tool")
        self.assertEqual(group["suffix_position"], "after_text", "summary chips stay beside their Activity label")
        self.assertEqual(group["actions"], [{"text": "Table", "command": "agents.tools", "args": {"run": "t1", "resource": "r2", "selected_resource": "r2"}}])
        self.assertEqual(group["menu"][0]["command"], "agents.tools")
        runs = agent_transcript.tool_runs({k: (1, v) for k, v in CONVERSATION.items()})
        self.assertEqual({k: [e for e, _ in v] for k, v in runs.items()}, {"t1": ["t1", "t2"]})
        split = {("tool", "a"): dict(CONVERSATION[("tool", "t1")], position=1),
                 ("notice", "n"): {"position": 2, "native": {"type": "notify"}, "text": ""},
                 ("tool", "b"): dict(CONVERSATION[("tool", "t2")], position=3)}
        groups = [r for r in agent_transcript.rows({k: (1, v) for k, v in split.items()}, agent_transcript.Names({}, "r2"))
                  if str(r.get("id", "")).startswith("g:")]
        self.assertEqual([g["id"] for g in groups], ["g:a"], "an entity with nothing to show doesn't split the Activity")
        self.assertEqual(list(agent_transcript.tool_runs({k: (1, v) for k, v in split.items()})), ["a"], "nor the table's run")
        table = agent_transcript.tools_table(runs["t1"], "Tools · Pi r2 · this turn")
        self.assertEqual([c["label"] for c in table["columns"]], ["Step", "", "Tool", "What", "Output", "Time", "Duration"])
        self.assertEqual([r["columns"] for r in table["items"]],
                         [["1", "✓", "read", "ci.yml", "—", agent_transcript.when(CONVERSATION['tool', 't1']['started_ms']), "200 ms"],
                          ["2", "✗", "bash", "npm test", "30 lines", agent_transcript.when(CONVERSATION['tool', 't2']['started_ms']), "4.6s"]])
        self.assertEqual([(r["facets"], r["sort"]["output"]) for r in table["items"]],
                         [({"status": "completed", "tool": "read"}, 0), ({"status": "failed", "tool": "bash"}, 30)])
        self.assertEqual((table["title_right"], table["search"]), ("2 tools · 1 failed · 4.8s", True))
        self.assertFalse({"badges", "children", "actions"} & set(table["items"][0]), "one line of cells; open/copy in its menu")
        self.assertEqual(table["items"][1]["description"], "failed", "stdout is not a failure reason")

    def test_short_output_is_packed_and_placeholders_never_appear(self):
        listing = agent_transcript.output_rows("/w\n" + "\n".join(f"file{i}.md" for i in range(20)))
        self.assertEqual(listing[0]["text"], "/w")
        self.assertTrue(len(listing) <= 3 and "file19.md" in listing[-1]["text"], "a file listing packs several per row")
        pi = {("message", "m"): {"position": 1, "role": "assistant", "final": True, "content": [
            {"type": "thought", "text": "first\nsecond\nthird"}, {"type": "toolCall", "name": "bash", "arguments": {}},
            {"type": "text", "text": "done"}]}}
        texts = [r.get("text") for r in self.rows(pi)]
        self.assertFalse(any("content]" in (t or "") for t in texts), "no [thought content] / [toolCall content]")
        thinking = next(r for r in self.rows(pi) if r.get('id') == 'th:m')
        self.assertEqual(thinking['text'], 'Step 1 · ┊ first')
        self.assertEqual([c['text'] for c in thinking['children']], ['┊ first', '┊ second', '┊ third'])
        self.assertIn('done', [r.get('text') for r in all_rows(self.rows(pi))])

    def test_only_known_budget_loss_is_disclosed_and_newest_is_kept(self):
        self.assertEqual(self.rows(coverage='tail'), self.rows(coverage='all_retained'))
        later = {k: dict(v, position=v.get("position", 0) + 5) if k[0] != "receipt" else v for k, v in CONVERSATION.items()}
        self.assertEqual(self.rows(later, coverage='tail'), self.rows(later, coverage='all_retained'),
                         'positions and unknown completeness are not evidence of a cut')

        count = agent_transcript.BUDGET // 2000 + 100  # overflow the current pane budget, not a historical constant
        many = {("message", f"m{i}"): {"position": i, "role": "assistant", "content": text(f"{i} " + "x" * 2000), "final": True}
                for i in range(count)}
        rows = self.rows(many)
        self.assertLessEqual(len(json.dumps(rows, ensure_ascii=False).encode()), agent_transcript.BUDGET + 200)
        self.assertIn("omitted (pane limit)", json.dumps(rows), 'single-turn omission stays explicit')
        self.assertTrue(rows[-1]["text"].startswith(f"{count - 1} "), "the newest message is kept")
        turn = {("message", "go"): {"position": 0, "role": "user", "final": True, "content": text("go")}}
        for r in range(10):  # one agent turn: ten replies, each followed by five tools with 3 KB of output
            turn[("message", f"r{r}")] = {"position": 10 * r + 1, "role": "assistant", "final": True, "content": text(f"round {r}")}
            for i in range(5):
                turn[("tool", f"t{r}.{i}")] = {"position": 10 * r + 2 + i, "title": "bash", "status": "completed",
                                               "input": {"command": "x"}, "content": text("y" * 3000)}
        texts = [r.get("text") for r in self.rows(turn)]
        self.assertLessEqual(len(json.dumps(self.rows(turn), ensure_ascii=False).encode()), agent_transcript.BUDGET + 200)
        self.assertIn("round 9", texts, "the turn that is larger than the room left keeps its newest rows, not nothing")
        self.assertLess(texts.index('go'), texts.index('round 9'), 'one bounded whole-turn Activity leaves room for the prompt')

    def test_text_is_control_safe_and_content_blocks_are_typed(self):
        odd = {("message", "m"): {"position": 1, "role": "assistant", "final": True,
                                  "content": [{"type": "text", "text": "a\x1b[31mb"}, {"type": "image", "mime": "image/png"}]}}
        texts = [r["text"] for r in self.rows(odd)]
        self.assertIn("a\\x1b[31mb", texts)
        self.assertIn("[image: image/png]", [r.get('text') for r in all_rows(self.rows(odd))])


class ViewSettings(unittest.TestCase):
    """AS10: nothing hidden by default; each kind shown, summarised (expandable) or hidden with a count left."""

    def rows(self, **view):
        names = agent_transcript.Names({"r2": {"name": "Pi"}, "r7": {"name": "vqro-lead", "kind": "agent", "principal": "p:lead"}}, "r2")
        entities = dict(CONVERSATION)
        entities[("message", "m4")] = dict(entities[("message", "m4")], at_ms=1_763_600_060_000,
                                           usage={"tokens": {"output": 1200}})
        return base(agent_transcript.rows({k: (1, v) for k, v in entities.items()}, names, None,
                                          agent_transcript.view_settings(view)))

    def find(self, rows, prefix):
        return next(r for r in rows if r.get("text", "").startswith(prefix))

    def test_defaults_show_everything(self):
        self.assertEqual(agent_transcript.view_settings(), agent_transcript.DEFAULT_VIEW)
        self.assertIn("┊ Config change, not code.", json.dumps(self.rows(), ensure_ascii=False), "thinking shown by default")

    def test_summary_replaces_a_kind_with_a_configurable_expandable_line(self):
        rows = self.rows(thinking="summary", tools="summary")
        thinking = self.find(rows, "Thinking ·")
        self.assertEqual(thinking["text"], "Thinking · " + agent_transcript.when(1_763_600_060_000) + " · 1.2k tokens")
        self.assertFalse(thinking["expanded"])
        self.assertIn("┊ Config change, not code.", [c.get("text") for c in thinking["children"]], "one expand away")
        tools = self.find(rows, "Tool Use ·")
        self.assertEqual((tools["text"], tools["expanded"]), ("Tool Use · 4.8s · 2 tools · 1 failed", False))
        lines = self.rows(thinking="summary", summary=["lines", "words"])
        self.assertEqual(self.find(lines, "Thinking ·")["text"], "Thinking · 1 lines · Config change, not code.…")

    def test_hide_leaves_a_count_and_senders_can_be_folded(self):
        rows = self.rows(thinking="hide", tools="hide")
        texts = [r.get("text") for r in rows]
        hidden = [b['text'] for r in rows for b in r.get('badges', []) if b.get('text', '').endswith(' hidden')]
        self.assertEqual(sum(int(text.split()[0]) for text in hidden), 3,
                         'all three hidden items remain disclosed across their own turn headers')
        self.assertFalse(any(t and t.startswith("Tool Use") for t in texts))
        folded = self.find(self.rows(hidden_senders=["principal:p:lead"]), "Message from vqro-lead")
        self.assertFalse(folded["expanded"])

    def test_old_compact_setting_keeps_long_folding_but_never_drops_reported_times(self):
        names = agent_transcript.Names({}, "r2")
        long = {("message", f"m{i}"): {"position": i, "role": "user", "at_ms": 1_763_600_000_000, "final": True,
                                       "origin": {"kind": "human"}, "content": text("\n".join(f"line {n}" for n in range(60)))}
                for i in range(2)}
        rows = base(agent_transcript.rows({k: (1, v) for k, v in long.items()}, names, None, agent_transcript.view_settings({"density": "compact"})))
        headers = [r["text"] for r in rows if str(r.get("id", "")).startswith("m:")]
        self.assertEqual(headers, ['unknown sender? · ' + agent_transcript.when(1_763_600_000_000)] * 2,
                         "density is ignored and every message keeps its reported time")
        fold = next(r for r in rows if r.get("text") == "20 more lines")
        self.assertEqual((fold["expanded"], len(fold["children"])), (False, 20))

    def test_invalid_settings_fall_back(self):
        view = agent_transcript.view_settings({"thinking": "explode", "summary": ["time", "bogus"], "density": 3})
        self.assertEqual((view["thinking"], view["summary"]), ("show", ["time"]))
        self.assertNotIn("density", view)


class FormattingAndFacts(unittest.TestCase):
    def test_only_blocks_marked_markdown_are_formatted_and_they_stay_whole(self):
        names = agent_transcript.Names({}, "r2")
        entities = {("message", "m"): (1, {"position": 1, "role": "assistant", "final": True, "content": [
            {"type": "text", "text": "# Plan\n- one\n- two", "format": "markdown"}, {"type": "text", "text": "# not\nmarkdown"}]})}
        rows = agent_transcript.rows(entities, names)
        reply = next(row for row in rows if row.get('id') == 'm:m')
        self.assertEqual(reply['text'], '# Plan')
        self.assertNotIn('format', reply, 'generic preview is separate from the unchanged rich body')
        self.assertEqual(reply['children'][0]['text'], '# Plan\n- one\n- two')
        self.assertEqual([r['text'] for r in reply['children'][1:]], ['# not', 'markdown'], 'unknown runtime text remains literal')
        self.assertNotIn('format', reply['children'][1])
        big = agent_transcript.markdown_rows("\n\n".join("x" * 1000 for _ in range(200)))
        self.assertTrue(len(big) > 1 and all(len(r["text"].encode()) <= agent_transcript.MARKDOWN_ROW_BYTES for r in big))

    def test_the_footer_shows_only_reported_facts(self):
        footer = agent_transcript.facts_footer({
            "session": {"cwd": "~/Projects/site", "model": {"id": "claude-opus-5-5", "effort": "medium"}},
            "usage": {"context": {"used": 73_000, "window": 1_000_000}, "tokens": {"input": 234, "output": 37_000},
                      "cost": {"amount": 5.217, "currency": "USD", "basis": "reported", "plan": "sub"}}}, "Pi r32")
        self.assertEqual(footer["text"], "~/Projects/site · Pi r32 · claude-opus-5-5 (medium) · ctx 7% 73k/1.0M · ↑234 ↓37k · $5.22 (sub)")
        self.assertEqual(footer["pin"], "bottom")
        bare = agent_transcript.facts_footer({"usage": {"context": {"window": 200_000},
                                                        "cost": {"amount": 1, "currency": "EUR", "basis": "estimated"}}}, "Codex")
        self.assertEqual(bare["text"], "Codex · ctx ?/200k · ~1.00 EUR", "unknown occupancy is never derived")


class AgentPane(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore()
        self.core.providers["items"] = {"name": "items", "capabilities": {"items.stream": {"entities": 64, "entity_bytes": 65536}}}
        self.core.resources["r2"] = {"id": "r2", "kind": "agent", "provider": "items", "name": "Pi", "state": "live",
                                     "available": True, "data": {}}
        self.core.resources["r7"] = {"id": "r7", "kind": "agent", "provider": "other", "name": "vqro-lead", "state": "live", "principal": "p:lead",
                                     "available": True, "data": {}}
        self.agents = Agents(self.core)
        self.timers = []  # delayed reattaches, fired by elapse() instead of real timers
        self.agents.later = lambda delay, rid: self.timers.append((delay, rid))
        self.agents.flush_conversations()

    def test_empty_unknown_history_does_not_invent_a_gap_and_refresh_stays_read_only(self):
        self.feed(snapshot({('notice', 'history'): {'text': 'Showing reported history'}}, coverage='tail'))
        rows = self.agents.conversation_rows(self.core.resources['r2'])
        recovery = next((row for row in rows if 'No conversation messages' in row.get('text', '')), None)
        self.assertIsNone(recovery, rows)
        action = {'command': 'agents.refresh_history', 'args': {'resource': 'r2'}}
        c = self.agents.conversations['r2']
        old_stream, old_generation = c.stream, c.generation
        old_sink = self.core.sinks[old_stream]
        retained = dict(c.view.entities)
        close_stream = self.core.close_stream
        def unlocked_close(stream):
            self.assertTrue(c.lock.acquire(blocking=False), 'refresh never closes under the callback lock')
            c.lock.release()
            close_stream(stream)
        self.core.close_stream = unlocked_close
        self.core.calls.clear()
        self.core.handlers[action['command']](action['args'])
        old_sink.data(snapshot({('message', 'late-old'): {'position': 99, 'role': 'assistant',
                              'final': True, 'content': text('late callback must not replace history')}}))
        self.assertEqual(c.view.entities, retained, 'refresh keeps labelled retained content until a valid replacement cut')
        self.assertFalse(c.reconstruction_ready)
        self.assertGreater(c.generation, old_generation)
        self.assertIn(('stream.close', {'stream': old_stream}), self.core.calls)
        self.agents.flush_conversations()
        attaches = [args for name, args in self.core.calls if name == 'resource.attach']
        self.assertEqual(attaches, [{'resource': 'r2', 'items': {}}], 'read-only full reported snapshot, not native input')
        self.assertFalse(any(name == 'resource.invoke' for name, _ in self.core.calls))
        self.feed(line({'op': 'snapshot', 'phase': 'begin', 'epoch': 'e1', 'coverage': 'tail'}) +
                  line({'op': 'put', 'kind': 'message', 'id': 'partial', 'rev': 1,
                        'value': {'position': 100, 'role': 'assistant', 'content': text('not yet committed')}}))
        self.assertEqual(c.view.entities, retained, 'partial replacement cannot blank the installed display')
        self.feed(snapshot(CONVERSATION))
        self.assertNotIn('No conversation messages', json.dumps(self.agents.conversation_rows(self.core.resources['r2'])))

    def test_relay100_inventory_loss_is_not_described_as_waiting_for_a_snapshot(self):
        values = dict(CONVERSATION)
        values.update({('task', 'task-' + str(i)): {'title': 'private control', 'status': 'completed'} for i in range(40)})
        self.feed(snapshot(values))
        c = self.agents.conversations['r2']
        self.assertTrue(c.reconstruction_ready)
        self.assertFalse(c.view.inventory_complete)
        rows = self.agents.conversation_rows(self.core.resources['r2'])
        shown = json.dumps(rows)
        self.assertNotIn('waiting for matching valid reconstruction', shown)
        self.assertNotIn('reserve space for live output', shown)
        recovery = next(row for row in rows if 'Some agent controls are unavailable' in row.get('text', ''))
        self.assertTrue(any(action['command'] == 'agents.refresh_history' for action in recovery['actions']))
        self.assertIn('Why is the build red?', shown)

    def test_published_activity_is_bottom_only_before_pinned_controls(self):
        r = self.core.resources['r2']
        r['data']['agent'] = {'v': 0, 'lifecycle': 'live', 'state': 'running', 'epoch': 'e1'}
        values = dict(CONVERSATION)
        values['task', 'tests'] = {'title': 'Run tests', 'status': 'running', 'owner': None}
        self.feed(snapshot(values))
        panel = self.agents.panel(r)
        self.assertTrue(panel['follow'])
        conversation = [row for row in panel['items'] if row.get('pin') != 'bottom']
        self.assertEqual([row['id'] for row in all_rows(panel['items']) if row.get('spinner')], ['working:m3'])
        working = next(row for row in conversation if row.get('id') == 'working:m3')
        self.assertFalse(working.get('essential'))
        first_input = next(i for i, row in enumerate(panel['items']) if row.get('pin') == 'bottom')
        self.assertLess(panel['items'].index(working), first_input)
        for state, request in [('idle', False), ('running', True)]:
            r['data']['agent']['state'] = state
            if request:
                values['request', 'wait'] = {'status': 'pending', 'title': 'Approval needed'}
            self.feed(snapshot(values))
            self.assertFalse(any(row.get('spinner') for row in all_rows(self.agents.panel(r)['items'])))

    def test_gear_make_defaults_keeps_displayed_agent_when_popup_matches_bound_origin(self):
        self.feed(snapshot(CONVERSATION))
        self.core.handlers['agents.view']({'resource': 'r2', 'set': 'tools', 'value': 'summary'})
        target = 'agents-pane-r2'
        self.core.handlers['agents.bind']({'view': target, 'resource': 'r7'})
        origin = {'view': target, 'resource': 'r7', 'resource_kind': 'agent'}
        opened = self.core.handlers['agents.pane']({'resource': 'r2', 'selected_resource': 'r2', 'context': origin})
        self.assertEqual(opened['client']['popup']['view'], target)
        row = next(row for row in self.core.live[target]['items'] if row.get('args', {}).get('set') == 'defaults')
        self.core.handlers[row['command']](dict(row['args'], context=dict(origin, panel_view=target)))
        self.assertEqual(self.core.value(agents_module.VIEW_DEFAULTS)['view']['tools'], 'summary')

    def test_scoped_working_uses_only_that_childs_confirmed_activity(self):
        r = self.core.resources['r2']
        for parent, child_status, empty, expected in [
            ('running', 'completed', False, False), ('idle', 'running', False, True),
            ('running', 'running', True, False), ('running', 'unknown', False, False),
            ('running', None, False, False), ('running', 'waiting', False, False)]:
            with self.subTest(parent=parent, child=child_status, empty=empty):
                r['data']['agent'] = {'v': 0, 'lifecycle': 'live', 'state': parent, 'epoch': 'e1'}
                values = {('child', 'review'): {'parent': None, 'name': 'Reviewer', 'status': child_status, 'items': 'scoped'}}
                if not empty:
                    values['message', 'kid'] = {'child': 'review', 'position': 1, 'role': 'assistant', 'final': False,
                                                'content': text('Child reply')}
                self.feed(snapshot(values))
                panel = self.agents.child_panel(r, 'review')
                active = [row for row in all_rows(panel['items']) if row.get('spinner')]
                self.assertEqual(bool(active), expected)
                if expected:
                    self.assertEqual(active[0]['id'], 'working:partial')
                    self.assertEqual(active[0]['text'], 'Writing')
                    self.assertEqual(active[0]['style'], 'dim')
                    self.assertFalse(active[0].get('essential'))
                    self.assertNotIn('pin', active[0])
                if empty:
                    self.assertFalse(any(row.get('id', '').startswith('turn:') for row in panel['items']))

    def test_scoped_working_waits_only_for_that_childs_requests(self):
        r = self.core.resources['r2']
        r['data']['agent'] = {'v': 0, 'lifecycle': 'live', 'state': 'requires_action', 'epoch': 'e1',
                              'availability': {'state': 'blocked', 'reason': 'auth'}}
        values = {('child', 'review'): {'parent': None, 'status': 'running', 'items': 'scoped'},
                  ('message', 'kid'): {'child': 'review', 'position': 1, 'role': 'assistant', 'content': text('Child reply')},
                  ('request', 'dialog'): {'status': 'pending', 'operation': 'login', 'title': 'Sign in'}}
        self.feed(snapshot(values))
        self.assertTrue(any(row.get('spinner') for row in self.agents.child_panel(r, 'review')['items']))
        values['request', 'dialog']['child'] = 'review'
        self.feed(snapshot(values))
        self.assertFalse(any(row.get('spinner') for row in self.agents.child_panel(r, 'review')['items']))

    def test_native_work_and_scoped_child_popup_follow_item_only_updates(self):
        values = {
            ('child', 'review'): {'parent': None, 'name': 'Reviewer', 'status': 'running', 'items': 'scoped'},
            ('child', 'thread'): {'parent': 'review', 'name': 'Thread', 'status': 'waiting', 'items': 'endpoint', 'endpoint': 'r7'},
            ('task', 'tests'): {'title': 'Run tests', 'owner': 'review', 'status': 'running'},
            ('plan', 'current'): {'owner': None, 'source': 'native', 'update': 'whole',
                                  'items': [{'text': 'Verify change', 'status': 'in_progress'}]},
            ('message', 'root'): {'position': 1, 'role': 'assistant', 'content': text('ROOT ONLY')},
            ('message', 'kid'): {'position': 2, 'child': 'review', 'role': 'assistant', 'content': text('CHILD ONLY')},
        }
        self.feed(snapshot(values))
        parent = json.dumps(self.core.live['agents-r2'])
        self.assertIn('Run tests', parent)
        self.assertIn('Verify change', parent)
        self.assertNotIn('CHILD ONLY', parent)
        self.assertIn('ROOT ONLY', parent)
        popup = self.agents.child_view({'resource': 'r2', 'child': 'review'})
        self.assertEqual(popup['client']['popup']['view'], 'agents-children-r2')
        child = json.dumps(self.core.live['agents-children-r2'])
        self.assertIn('CHILD ONLY', child)
        self.assertNotIn('ROOT ONLY', child)
        self.assertNotIn('composer', child)
        self.feed(line({'op': 'put', 'kind': 'task', 'id': 'tests', 'rev': 2, 'seq': 1,
                        'value': {'title': 'Run tests', 'owner': 'review', 'status': 'completed'}}))
        self.assertIn('completed', json.dumps(self.core.live['agents-children-r2']))
        self.feed(line({'op': 'remove', 'kind': 'child', 'id': 'review', 'rev': 2, 'seq': 2}))
        # Tagged activity remains readable even if the metadata disappears.
        self.assertIn('metadata not reported', json.dumps(self.core.live['agents-children-r2']))
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))

    def test_child_endpoint_navigation_uses_existing_agent_view_without_parent_authority(self):
        self.feed(snapshot({('child', 'thread'): {'parent': None, 'items': 'endpoint', 'endpoint': 'r7'}}))
        result = self.agents.child_view({'resource': 'r2', 'child': 'thread'})
        self.assertEqual(result['resource'], 'r7')
        self.assertEqual(result['view'], 'agents-r7')
        self.assertFalse(any(method == 'resource.invoke' for method, _ in self.core.calls))
        self.feed(snapshot({('child', 'display'): {'parent': None, 'items': 'none', 'name': 'Display only'}}))
        with self.assertRaises(VqroError):
            self.agents.child_view({'resource': 'r2', 'child': 'display'})

    def test_child_popup_marks_resource_epoch_ahead_of_items_and_recovers(self):
        values = {('child', 'review'): {'parent': None, 'items': 'scoped', 'status': 'running'},
                  ('message', 'kid'): {'child': 'review', 'position': 1, 'role': 'assistant', 'content': text('OLD EPOCH')}}
        self.core.resources['r2']['data']['agent'] = {'epoch': 'e1'}
        self.feed(snapshot(values))
        self.agents.child_view({'resource': 'r2', 'child': 'review'})
        self.assertNotIn('may be stale', json.dumps(self.core.live['agents-children-r2']))
        self.core.resources['r2']['data']['agent']['epoch'] = 'e2'
        self.agents.publish_panel(self.core.resources['r2'])
        self.assertIn('may be stale', json.dumps(self.core.live['agents-children-r2']))
        values[('message', 'kid')]['content'] = text('NEW EPOCH')
        self.feed(snapshot(values).replace(b'"epoch": "e1"', b'"epoch": "e2"'))
        current = json.dumps(self.core.live['agents-children-r2'])
        self.assertNotIn('may be stale', current)
        self.assertIn('NEW EPOCH', current)
        self.assertNotIn('OLD EPOCH', current)

    def test_hidden_unfinished_user_keeps_activity_actions_and_tool_tables_coherent(self):
        self.core.handlers['agents.view']({'resource': 'r2', 'set': 'tools', 'value': 'summary'})
        values = {
            ('tool', 'a'): {'position': 1, 'title': 'read', 'status': 'completed', 'input': {'path': 'A'}},
            ('message', 'hidden'): {'position': 2, 'role': 'user', 'content': [], 'final': False},
            ('tool', 'b'): {'position': 3, 'title': 'read', 'status': 'completed', 'input': {'path': 'B'}},
        }
        self.feed(snapshot(values))
        rows = self.agents.conversation_rows(self.core.resources['r2'])
        self.assertNotIn('User · writing…', json.dumps(rows, ensure_ascii=False))
        groups = [row for row in rows if row.get('id', '').startswith('g:')]
        runs = agent_transcript.tool_runs({key: (1, value) for key, value in values.items()})
        for group in groups:
            action = next(action for action in group['actions'] if action['command'] == 'agents.tools')
            run_id = action['args']['run']
            inline = [row['id'] for row in group['children'] if row.get('id', '').startswith('t:')]
            self.assertEqual(inline, ['t:' + eid for eid, _ in runs[run_id]],
                             'the Table action must name exactly the tools drawn in its Activity')
            popup = self.agents.tools_panel(self.core.resources['r2'], run_id)
            self.assertEqual(inline, [row['id'] for row in popup['items'] if row.get('id', '').startswith('t:')])
        self.assertEqual([group['id'] for group in groups], ['g:a', 'g:b'],
                         'a suppressed user entry still delimits native tool runs')

    def test_parent_tool_table_and_scoped_inline_tools_do_not_cross_scopes(self):
        self.core.handlers['agents.view']({'resource': 'r2', 'set': 'thinking', 'value': 'show'})
        self.feed(snapshot({
            ('child', 'review'): {'parent': None, 'items': 'scoped'},
            ('tool', 'root-tool'): {'position': 1, 'title': 'read', 'status': 'completed', 'input': {'path': 'ROOT FILE'}},
            ('message', 'child-thought'): {'position': 2, 'child': 'review', 'role': 'thought', 'content': text('CHILD THINKING')},
            ('tool', 'child-tool'): {'position': 3, 'child': 'review', 'title': 'read', 'status': 'completed', 'input': {'path': 'CHILD FILE'}},
        }))
        parent_table = json.dumps(self.agents.tools_panel(self.core.resources['r2'], 'root-tool'))
        self.assertIn('ROOT FILE', parent_table)
        self.assertNotIn('CHILD FILE', parent_table)
        self.agents.child_view({'resource': 'r2', 'child': 'review'})
        child = json.dumps(self.core.live['agents-children-r2'])
        self.assertIn('CHILD FILE', child)
        self.assertNotIn('ROOT FILE', child)
        self.assertNotIn('agents.tools', child)
        self.assertNotIn('agents.thinking', child)
        self.assertIn('CHILD THINKING', child)
        self.core.resources['r2']['available'] = False
        self.agents.publish_panel(self.core.resources['r2'])
        self.assertIn('may be stale', json.dumps(self.core.live['agents-children-r2']))

    def compose_submit(self, text, mode='auto', **extra):
        r = self.core.resources['r2']
        row = next(row for row in self.agents.bottom_rows(r) if row.get('type') == 'composer')
        self.assertEqual(row['command'], 'agents.compose')
        return self.agents.compose(dict(row['args'], text=text, mode=mode, **extra))

    def test_composer_invokes_only_exact_advertised_names(self):
        r = self.core.resources['r2']
        self.core.providers['items']['capabilities'].update({'agent.send': {}, 'agent.command': {}})
        r['data']['agent'] = {'v': 0, 'state': 'idle', 'lifecycle': 'live', 'caps': {'rev': 1,
            'agent.send': {'modes': {'start': {}}}, 'agent.command': {}}}
        self.feed(snapshot({('startup', 'current'): {'prompts': [{'name': 'review'}]}}))
        self.core.calls.clear()
        self.compose_submit('/review this diff')
        calls = [p for m, p in self.core.calls if m == 'resource.invoke']
        self.assertEqual(calls[-1]['op'], 'agent.command')
        self.assertEqual(calls[-1]['args'], {'v': 0, 'caps_rev': 1, 'epoch': 'e1', 'name': 'review', 'args': 'this diff'})
        self.compose_submit('/reviewer this diff')
        self.assertEqual([p for m, p in self.core.calls if m == 'resource.invoke'][-1]['op'], 'agent.send')
        r['data']['agent']['commands'] = [{'name': 'skill:review'}]
        self.feed(snapshot({('startup', 'current'): {'skills': [{'name': 'review'}]}}))
        self.compose_submit('/skill:review plan')
        sent = [p for m, p in self.core.calls if m == 'resource.invoke'][-1]
        self.assertEqual((sent['op'], sent['args']['name']), ('agent.command', 'skill:review'))
        self.compose_submit('/review plan')
        self.assertEqual([p for m, p in self.core.calls if m == 'resource.invoke'][-1]['op'], 'agent.send')

    def test_public_send_keeps_slash_data_literal_and_open_inventory_tracks_items(self):
        r = self.core.resources['r2']
        self.core.providers['items']['capabilities'].update({'agent.send': {}, 'agent.command': {}})
        r['data']['agent'] = {'v': 0, 'state': 'idle', 'lifecycle': 'live',
            'commands': [{'name': 'review'}],
            'caps': {'rev': 1, 'agent.send': {'modes': {'start': {}}}, 'agent.command': {}}}
        self.feed(snapshot({('startup', 'current'): {'prompts': [{'name': 'review'}]}}))
        self.agents.send({'resource': 'r2', 'mode': 'start', 'text': '/review go'})
        sent = [p for m, p in self.core.calls if m == 'resource.invoke'][-1]
        self.assertEqual(sent['op'], 'agent.send')
        self.agents.settings({'resource': 'r2'})
        self.feed(line({'op': 'put', 'seq': 1, 'kind': 'startup', 'id': 'current', 'rev': 2,
                        'value': {'prompts': [{'name': 'new-review'}]}}))
        self.assertIn('new-review', json.dumps(self.core.live['agents-settings-r2']))
        self.assertNotIn('"text": "review"', json.dumps(self.core.live['agents-settings-r2']))
        self.feed(line({'op': 'remove', 'seq': 2, 'kind': 'startup', 'id': 'current', 'rev': 3}))
        self.assertNotIn('new-review', json.dumps(self.core.live['agents-settings-r2']))
        self.feed(snapshot({('startup', 'current'): {'prompts': [{'name': 'epoch-review'}]}}).replace(b'"epoch": "e1"', b'"epoch": "e2"'))
        self.assertIn('epoch-review', json.dumps(self.core.live['agents-settings-r2']))

    def test_open_customizations_follow_startup_revisions_without_resource_events(self):
        self.feed(snapshot({('startup', 'current'): {'prompts': [{'name': 'before'}]}}))
        self.agents.settings({'resource': 'r2'})
        self.feed(line({'op': 'put', 'seq': 1, 'kind': 'startup', 'id': 'current', 'rev': 2,
                        'value': {'prompts': [{'name': 'after'}]}}))
        self.assertIn('after', json.dumps(self.core.live['agents-settings-r2']))
        self.assertNotIn('before', json.dumps(self.core.live['agents-settings-r2']))

    def test_slash_dispatch_preserves_exact_names_and_literal_whitespace(self):
        r = self.core.resources['r2']
        self.core.providers['items']['capabilities'].update({'agent.send': {}, 'agent.command': {}})
        r['data']['agent'] = {'v': 0, 'state': 'idle', 'lifecycle': 'live',
            'commands': [{'name': 'review'}, {'name': 'skill:review'}],
            'caps': {'rev': 1, 'agent.send': {'modes': {'start': {}}}, 'agent.command': {}}}
        self.feed(snapshot({('startup', 'current'): {'commands': [{'name': 'review'}],
                                                    'skills': [{'name': 'review'}]}}))
        self.compose_submit('/review diff')
        sent = [p for m, p in self.core.calls if m == 'resource.invoke'][-1]
        self.assertEqual(sent['args']['name'], 'review')
        for literal in ('/ review diff', '/\treview diff', '/\nreview diff'):
            self.compose_submit(literal)
            sent = [p for m, p in self.core.calls if m == 'resource.invoke'][-1]
            self.assertEqual(sent['op'], 'agent.send')
            self.assertEqual(sent['args']['content'][0]['text'], literal)

    def test_explicit_composer_fences_modes_caps_inventory_and_exact_argument_bytes(self):
        r = self.core.resources['r2']
        self.core.providers['items']['capabilities'].update({'agent.send': {}, 'agent.command': {}})
        r['data']['agent'] = {'v': 0, 'state': 'idle', 'lifecycle': 'live',
            'commands': [{'name': 'review'}, {'name': 'skill:review'}],
            'caps': {'rev': 1, 'agent.send': {'modes': {'start': {}, 'settle': {}}}, 'agent.command': {}}}
        self.feed(snapshot({('startup', 'current'): {'prompts': [{'name': 'template'}]}}))
        row = next(row for row in self.agents.bottom_rows(r) if row.get('type') == 'composer')
        draft = dict(row['args'], mode='auto', text='/review go')
        for mode in ('settle', 'boundary', 'admit', 'preempt', None):
            with self.assertRaises(VqroError):
                self.agents.compose(dict(draft, mode=mode))
        with self.assertRaises(VqroError):
            self.agents.compose(dict(draft, caps_rev=0))
        with self.assertRaises(VqroError):
            self.agents.compose(dict(draft, inventory_rev='old'))
        r['data']['agent']['state'] = 'running'
        with self.assertRaises(VqroError):
            self.agents.compose(draft)
        r['data']['agent']['state'] = 'idle'
        self.feed(line({'op': 'put', 'seq': 1, 'kind': 'startup', 'id': 'current', 'rev': 2,
                        'value': {'prompts': [{'name': 'template'}]}}))
        with self.assertRaises(VqroError):
            self.agents.compose(draft)
        self.assertFalse([p for m, p in self.core.calls if m == 'resource.invoke'])
        for name in ('review', 'skill:review', 'template'):
            for suffix in ('  repeated  spaces\tend\n', '\targ', '\u0085arg', '\ufeffarg'):
                # First ASCII space only: every remaining argument byte is preserved for every kind.
                self.compose_submit('/' + name + ' ' + suffix)
                sent = [p for m, p in self.core.calls if m == 'resource.invoke'][-1]
                self.assertEqual(sent['args'], {'v': 0, 'caps_rev': 1, 'epoch': 'e1', 'name': name, 'args': suffix})
                self.compose_submit('/' + name + suffix.lstrip(' '))
                sent = [p for m, p in self.core.calls if m == 'resource.invoke'][-1]
                self.assertEqual(sent['op'], 'agent.send')

    def invocation_fixture(self):
        r = self.core.resources['r2']
        self.core.providers['items']['capabilities'].update({'agent.send': {}, 'agent.command': {}})
        r['data']['agent'] = {'v': 0, 'state': 'idle', 'lifecycle': 'live', 'epoch': 'e1',
            'commands': [{'name': 'review'}], 'caps': {'rev': 1,
            'agent.send': {'modes': {'start': {}}}, 'agent.command': {}}}
        self.feed(snapshot({('startup', 'current'): {'skills': [{'name': 'display-only'}]}}))
        row = next(row for row in self.agents.bottom_rows(r) if row.get('type') == 'composer')
        self.core.calls.clear()
        return r, dict(row['args'], mode='auto', text='/review notes')

    def test_invocation_fences_resource_epoch_and_sends_displayed_epoch_downstream(self):
        r, draft = self.invocation_fixture()
        self.agents.compose(draft)
        sent = [p for m, p in self.core.calls if m == 'resource.invoke'][-1]
        self.assertEqual(sent['args'].get('epoch'), 'e1')
        self.core.calls.clear()
        r['data']['agent']['epoch'] = 'e2'
        with self.assertRaises(VqroError):
            self.agents.compose(draft)
        self.feed(line({'op': 'snapshot', 'phase': 'begin', 'epoch': 'e2', 'coverage': 'all_retained'}))
        with self.assertRaises(VqroError):
            self.compose_submit('/review notes')
        self.assertFalse([p for m, p in self.core.calls if m == 'resource.invoke'])

    def test_partial_broken_or_uninstalled_inventory_cannot_authorize_invocation(self):
        self.invocation_fixture()
        c = self.agents.conversations['r2']
        self.feed(line({'op': 'snapshot', 'phase': 'begin', 'epoch': 'e1', 'coverage': 'all_retained'}))
        with self.assertRaises(VqroError):
            self.compose_submit('/review notes')
        self.feed(line({'op': 'snapshot', 'phase': 'end', 'seq': 0}))
        c.view.broken = True
        with self.assertRaises(VqroError):
            self.compose_submit('/review notes')
        c.view.broken = False
        c.view.epoch = None
        with self.assertRaises(VqroError):
            self.compose_submit('/review notes')
        self.assertFalse([p for m, p in self.core.calls if m == 'resource.invoke'])

    def test_reattach_reply_without_snapshot_never_authorizes_retained_inventory(self):
        _, draft = self.invocation_fixture()
        c = self.agents.conversations['r2']
        c.ended('reset', 'private reset')
        self.agents.flush_conversations()
        self.assertIsNotNone(c.stream)
        with self.assertRaises(VqroError):
            self.compose_submit('/review notes')
        self.assertIn('may be stale', json.dumps(self.agents.settings_panel(self.core.resources['r2'])))
        self.feed(snapshot({('startup', 'current'): {'commands': [{'name': 'review'}]}}))
        self.compose_submit('/review notes')
        self.assertEqual([p for m, p in self.core.calls if m == 'resource.invoke'][-1]['op'], 'agent.command')

    def test_malformed_or_abandoned_snapshot_never_authorizes_partial_inventory(self):
        _, _ = self.invocation_fixture()
        c = self.agents.conversations['r2']
        bad_cases = [b'\xff\n', b'{bad json\n',
            line({'op': 'snapshot', 'phase': 'abandon'}),
            line({'op': 'put', 'kind': 'startup', 'id': 'current', 'rev': 1, 'seq': 3, 'value': {}})]
        for bad in bad_cases:
            with self.subTest(bad=bad):
                begin = line({'op': 'snapshot', 'phase': 'begin', 'epoch': 'e1', 'coverage': 'all_retained'})
                end = line({'op': 'snapshot', 'phase': 'end', 'seq': 0})
                c.data(begin + bad + end)
                with self.assertRaises(VqroError):
                    self.compose_submit('/review notes')
                # A subsequent complete clean reset snapshot is positive reconstruction evidence.
                c.data(snapshot({('startup', 'current'): {'commands': [{'name': 'review'}]}}))
                self.compose_submit('/review notes')
        self.assertEqual(len([p for m, p in self.core.calls if m == 'resource.invoke']), len(bad_cases))

    def test_clean_replacement_snapshot_recovers_from_corrupt_pending_snapshot(self):
        self.invocation_fixture()
        c = self.agents.conversations['r2']
        begin = line({'op': 'snapshot', 'phase': 'begin', 'epoch': 'e1', 'coverage': 'all_retained'})
        c.data(begin + b'{bad json\n')
        with self.assertRaises(VqroError):
            self.compose_submit('/review notes')
        # No end for the corrupt snapshot: a fresh begin replaces the still-pending reconstruction.
        c.data(snapshot({('startup', 'current'): {'commands': [{'name': 'review'}]}}))
        self.compose_submit('/review notes')
        self.assertEqual([p for m, p in self.core.calls if m == 'resource.invoke'][-1]['op'], 'agent.command')

    def test_display_only_skill_never_becomes_an_invocation_key(self):
        self.invocation_fixture()
        self.compose_submit('/display-only notes')
        sent = [p for m, p in self.core.calls if m == 'resource.invoke'][-1]
        self.assertEqual(sent['op'], 'agent.send')

    def test_settings_failure_is_isolated_and_keeps_failed_dirty_work(self):
        self.invocation_fixture()
        self.agents.strict = False
        self.agents.open_settings.add('r2')
        self.agents.conv_dirty = {'r2', 'r7'}
        seen = []
        self.agents.publish_panel = lambda r: seen.append(r['id'])
        original = self.core.publish
        def failing(view, content):
            if view == 'agents-settings-r2':
                raise RuntimeError('private publication failure')
            return original(view, content)
        self.core.publish = failing
        import contextlib, io
        with contextlib.redirect_stderr(io.StringIO()):
            self.agents.flush_conversations()
        self.assertEqual(set(seen), {'r2', 'r7'})
        self.assertIn('r2', self.agents.conv_dirty)
        self.assertNotIn('r2', self.agents.settings_inventory)
        self.core.publish = original
        self.agents.flush_conversations()
        self.assertNotIn('r2', self.agents.conv_dirty)
        self.assertIn('r2', self.agents.settings_inventory)

    def test_startup_shows_declared_testing_plugin_description_not_inferred_hooks(self):
        description = "vqro testing checks: adds vqro's setup-policy notes to Pi's instructions"
        self.feed(snapshot({('startup', 'current'): {'extensions': [
            {'name': 'vqro-testing', 'state': 'loaded', 'description': description},
            {'name': 'another-extension', 'state': 'loaded'}]}}))
        shown = json.dumps(self.agents.settings_panel(self.core.resources['r2']))
        self.assertEqual(shown.count(description), 1)
        self.assertIn('another-extension', shown)
        self.assertNotIn('changes unknown', shown)
        self.assertNotIn('may change input', shown)

    def test_pi_loaded_extensions_do_not_claim_transform_hooks(self):
        self.feed(snapshot({('startup', 'current'): {'extensions': [
            {'name': 'commands-only', 'state': 'loaded', 'kind': 'extension'}],
            'incomplete': ['extensions'], 'sources': {'extensions': 'rpc:get_commands'}}}))
        resource = self.core.resources['r2']
        resource['data']['agent'] = {'input_transform': {'state': 'may', 'names_complete': False}}
        shown = json.dumps(self.agents.settings_panel(resource))
        self.assertIn('commands-only', shown)
        self.assertIn('loaded', shown)
        for unsupported in ('may change input', 'may change tool calls', 'may change system prompt'):
            self.assertNotIn(unsupported, shown)
        self.assertNotIn('rewrite your messages', self.agents.frame(resource)['title'])

    def test_customizations_are_read_only_and_show_native_extension_limits(self):
        self.feed(snapshot({('startup', 'current'): {'extensions': [
            {'name': 'rewrite', 'state': 'active', 'transforms': ['input']}],
            'incomplete': ['extensions'], 'sources': {'extensions': 'rpc:get_commands'}}}))
        resource = self.core.resources['r2']
        self.assertTrue(self.agents.has_settings(resource))
        panel = self.agents.settings_panel(resource)
        shown = json.dumps(panel)
        for expected in ('Customizations', 'rewrite', 'active', 'input', 'partial', 'rpc:get_commands'):
            self.assertIn(expected, shown)
        self.assertFalse(any('command' in row for row in panel['items']))

    def test_frame_discloses_only_named_native_transform_evidence(self):
        resource = self.core.resources['r2']
        resource['data']['agent'] = {'input_transform': {'state': 'may', 'names': ['rewrite']}}
        self.assertIn('Extensions can rewrite your messages before the model sees them: rewrite and others', self.agents.frame(resource)['title'])
        resource['data']['agent']['input_transform']['names_complete'] = True
        self.assertIn('Extensions can rewrite your messages before the model sees them: rewrite', self.agents.frame(resource)['title'])
        resource['data']['agent']['input_transform'] = {'state': 'may'}
        self.assertNotIn('rewrite your messages', self.agents.frame(resource)['title'])
        resource['data']['agent']['input_transform'] = {'state': 'none'}
        self.assertNotIn('rewrite your messages', self.agents.frame(resource)['title'])

    def test_receipt_transform_and_invocation_labels_survive_card_fallback(self):
        entities = dict(CONVERSATION)
        entities[('receipt', 'd:1')] = {'stage': 'inserted', 'may_transform': 'unknown'}
        entities[('message', 'm1')] = dict(entities[('message', 'm1')], invoked={'kind': 'template', 'name': 'review'})
        names = agent_transcript.Names(self.core.resources, 'r2')
        rows = agent_transcript.rows({k: (1, v) for k, v in entities.items()}, names)
        for shown in (json.dumps(rows), json.dumps(base(rows))):
            self.assertNotIn('may have been changed', shown)
            self.assertIn('ran template review', shown)
        notes = [r for r in rows if r.get('id') == 'transform:m1']
        self.assertEqual(notes, [])
        entities[('receipt', 'd:1')]['may_transform'] = ['rewrite']
        named = json.dumps(agent_transcript.rows({k: (1, v) for k, v in entities.items()}, names))
        self.assertNotIn('may have been changed', named)
        self.assertIn('ran template review', named)

    def elapse(self):
        """The backoff waits pass: fire every pending delayed reattach."""
        timers, self.timers = self.timers, []
        for _, rid in timers:
            self.agents.conversations[rid].retry_at = 0.0
            self.agents.wake(rid, reattach=True)
        self.agents.flush_conversations()
        return [delay for delay, _ in timers]

    def attaches(self):
        return [p for m, p in self.core.calls if m == "resource.attach"]

    def feed(self, data):
        stream = self.agents.conversations["r2"].stream
        self.core.sinks[stream].data(data)
        self.agents.flush_conversations()

    def texts(self):
        return [r.get("text") for r in base(self.core.live["agents-r2"]["items"])]

    def test_an_agent_with_an_item_stream_shows_its_conversation_others_keep_todays_panel(self):
        self.assertEqual(self.attaches(), [{"resource": "r2", "items": {}}], "only the agent whose runtime streams items")
        self.assertIn("Loading the conversation…", self.texts())
        self.feed(snapshot(CONVERSATION))
        content = self.core.live["agents-r2"]
        self.assertTrue(content["follow"], "the pane follows new output")
        self.assertIn("vqro-lead [r7]", self.texts())
        self.assertNotIn("follow", self.core.live["agents-r7"])

    def test_relay63_positioned_history_notice_is_above_restored_conversation(self):
        self.feed(snapshot({
            ("message", "old"): {"position": 1, "role": "user", "content": text("restored message"),
                                   "final": True, "historical": True},
            ("notice", "history"): {"position": 0, "text": "Earlier messages not shown",
                                      "display_hint": "conversation_gap", "severity": "info",
                                      "native": {"reason": "Earlier messages not shown (history limit)"}},
        }, coverage="tail"))
        shown = self.texts()
        notice = next(i for i, value in enumerate(shown) if value and "Earlier messages not shown" in value)
        message = next(i for i, value in enumerate(shown) if value and "restored message" in value)
        self.assertLess(notice, message)
        self.assertEqual(shown.count('Earlier messages not shown'), 1)
        self.assertFalse(any('history limit' in value for value in shown))

    def test_streamed_text_updates_the_pane_and_lost_records_reattach_from_the_cursor(self):
        self.feed(snapshot(CONVERSATION, seq=4))
        self.feed(line({"op": "append", "seq": 5, "kind": "message", "id": "m5", "base": 1, "rev": 2,
                        "field": "/content/0/text", "text": " both now"}))
        self.assertIn("Fixing both now", self.texts())
        old = self.agents.conversations["r2"].stream
        self.feed(line({"op": "append", "seq": 9, "kind": "message", "id": "m5", "base": 2, "rev": 3,
                        "field": "/content/0/text", "text": "!"}))  # seq 6–8 never arrived
        self.assertIn(("stream.close", {"stream": old}), self.core.calls)
        self.assertEqual(self.attaches()[-1], {"resource": "r2", "items": {}}, "after a loss: a fresh snapshot")
        self.feed(snapshot({("message", "m5"): {"position": 7, "role": "assistant", "content": text("Fixed."), "final": True}}, seq=9))
        self.assertIn("Fixed.", self.texts())
        self.assertNotIn("Fixing both now!", self.texts())

    def test_an_empty_state_only_pane_says_so_instead_of_no_messages(self):
        self.feed(snapshot({}, coverage="state_only"))
        self.assertIn("No messages available.", self.texts())
        self.assertNotIn("No conversation from this agent yet", self.texts())

    def test_197_genuinely_empty_agent_says_no_conversation_yet(self):
        self.feed(snapshot({}, coverage="all_retained"))
        self.assertIn("No conversation from this agent yet", self.texts())

    def test_new_agent_shows_its_start_up_block_in_an_ordinary_pane(self):
        self.feed(snapshot({("startup", "current"): {"runtime": {"name": "Pi"}, "skills": [], "commands": [],
                                                    "extensions": []}}, coverage="all_retained"))
        rows = [row for row in self.agents.panel(self.core.resources["r2"])["items"]
                if str(row.get("id", "")).startswith("startup:")]
        self.assertTrue(any(row["id"] == "startup:identity" for row in rows))
        self.assertFalse(any("adaptive_panel@1" in (row.get("requires_absent") or []) for row in rows))

    def test_incomplete_start_up_detail_is_informational_not_required_context(self):
        # A warn row is safety context in small Stack children and pauses typing (relay-109).
        import agent_transcript as transcript
        value = {"runtime": {"name": "Pi"}, "skills": [], "commands": [], "extensions": [],
                 "incomplete": ["skills"]}
        names = transcript.Names(self.core.resources, "r2")
        rows = transcript.rows({("startup", "current"): (1, value)}, names, presentation=True)
        def walk(items):
            for item in items:
                yield item
                yield from walk(item.get("children", []) if isinstance(item, dict) else [])
        self.assertTrue(any(a.get('args', {}).get('category') == 'skills' for row in rows for a in row.get('menu', [])))
        details = transcript.startup_table(value, 'skills')
        self.assertIn('partial', str(details).lower(), 'the incomplete inventory remains explicit in Details')
        self.assertTrue(all(row.get('style') not in ('warn', 'error') and not row.get('essential') for row in rows))

    def test_197_start_up_block_alone_needs_no_empty_notice(self):
        # The human (relay-109 #4): agents have starting messages; show them, no notice.
        self.feed(snapshot({("startup", "current"): {"runtime": {"name": "Pi"}, "skills": [], "commands": [],
                                                    "extensions": []}}, coverage="all_retained"))
        texts = self.texts()
        self.assertNotIn("No conversation from this agent yet", texts)
        self.assertNotIn("No messages available.", texts)

    def test_a_closed_stream_reattaches_and_an_unavailable_agent_keeps_its_last_state(self):
        self.feed(snapshot(CONVERSATION, seq=4))
        stream = self.agents.conversations["r2"].stream
        self.core.sinks.pop(stream).ended("closed", {"reason": "provider_disconnected"})
        self.agents.flush_conversations()
        self.assertEqual(self.attaches()[-1]["items"], {}, "each attachment requests its own complete inventory snapshot")
        self.core.resources["r2"]["available"] = False
        self.agents.event("resource", {"id": "r2"})
        self.agents.flush_conversations()
        self.assertIsNone(self.agents.conversations["r2"].stream)
        self.assertIn("vqro-lead [r7]", self.texts(), "last known conversation still shown")
        del self.core.resources["r2"]
        self.agents.event("resource.removed", {"id": "r2"})
        self.assertNotIn("r2", self.agents.conversations)

    def gear(self):
        """Open the ordinary pane-menu popup (no per-child gear in adaptive panes)."""
        menu = self.core.entries['menu/agents.r2.pane']['value']
        reply = self.core.handlers[menu["command"]](dict(menu["args"]))
        return self.core.live[reply["client"]["popup"]["view"]]["items"]

    def test_opening_gear_uses_event_caches_not_a_workspace_snapshot(self):
        self.feed(snapshot(CONVERSATION))
        def no_snapshot():
            self.fail("opening derived UI must not fetch all live transcripts")
        self.core.fresh = no_snapshot
        self.gear()
        self.core.resources["r2"]["name"] = "Renamed by resource event"
        self.agents.event("resource", {"id": "r2"})
        self.gear()
        self.assertTrue(self.core.live["agents-pane-r2"]["title"].startswith("Renamed by resource event"))
        del self.core.resources["r2"]
        self.agents.event("resource.removed", {"id": "r2"})
        refreshed = []
        self.core.fresh = lambda: refreshed.append(True)
        with self.assertRaises(VqroError):
            self.core.handlers["agents.pane"]({"resource": "r2"})
        self.assertEqual(refreshed, [True], "a cache miss checks the authoritative snapshot once")

    def test_gear_cache_miss_refreshes_and_bridge_action_still_refreshes(self):
        resource = self.core.resources.pop("r2")
        refreshed = []
        def fresh():
            refreshed.append(True)
            self.core.resources["r2"] = resource
        self.core.fresh = fresh
        reply = self.core.handlers["agents.pane"]({"resource": "r2"})
        self.assertEqual(reply["client"]["popup"]["view"], "agents-pane-r2")
        self.assertEqual(refreshed, [True])
        with self.assertRaises(VqroError):
            self.core.handlers["agents.pane"]({"resource": "r2", "value": "bridge"})
        self.assertEqual(refreshed, [True, True], "bridge action always revalidates even with a cache hit")

    def test_view_filters_in_the_gear_write_this_panes_settings_and_make_default_copies_them(self):
        self.feed(snapshot(CONVERSATION))
        toolbar = self.gear()
        thinking = next(c for c in toolbar if c.get("text") == "Thinking: Hide")
        self.core.handlers["agents.view"](dict(thinking["args"], value="hide"))
        self.assertEqual(self.core.value("doc/agents/view/r2"), {"thinking": "hide",
                         "values": {"tools": "summary", "thinking": "hide"}})
        senders = next(c for c in toolbar if c.get("text") == "Senders: All")
        self.assertIn("principal:p:lead", [o["value"] for o in senders["options"]])
        self.core.handlers["agents.view"](dict(senders["args"], value="principal:p:lead"))
        self.assertEqual(self.core.value("doc/agents/view/r2")["hidden_senders"], ["principal:p:lead"])
        self.agents.event("entries", {"changes": [{"key": "doc/agents/view/r2"}]})
        self.assertFalse(any(row.get('id') == 'th:m4' for row in self.core.live['agents-r2']['items']))
        self.assertIn(('message', 'm4'), self.agents.conversations['r2'].view.entities, 'Hide is not native retention loss')
        self.assertIn("Thinking: Hide", [r.get("text") for r in self.core.live["agents-pane-r2"]["items"]], "the open ⚙ follows")
        self.core.handlers["agents.view"]({"resource": "r2", "set": "defaults"})
        self.assertEqual(self.core.value("doc/settings/agents")["view"]["thinking"], "hide")
        self.assertNotIn("hidden_senders", self.core.value("doc/settings/agents")["view"], "senders are per pane")
        with self.assertRaises(Exception):
            self.core.handlers["agents.view"]({"resource": "r2", "set": "thinking", "value": "explode"})

    def make_v0(self, state="idle", **facts):
        self.core.providers["items"]["capabilities"].update({"agent.send": {"modes": {"start": {}, "settle": {}, "boundary": {}}},
                                                             "agent.respond": {}, "agent.queue": {}})
        self.core.resources["r2"]["data"] = {"agent": {"v": 0, "state": state, "lifecycle": "live", "epoch": "e1", "caps": {
            "rev": 2, "agent.send": {"modes": {"start": {}, "settle": {}, "boundary": {}}}, "agent.respond": {},
            "agent.queue": {"actions": ["list", "clear"]}}, **facts}}
        self.agents.event("resource", {"id": "r2"})
        self.feed(snapshot(CONVERSATION))
        return self.core.live["agents-r2"]["items"]

    def test_frame_shows_only_declared_blocked_availability(self):
        resource = self.core.resources["r2"]
        facts = {"v": 0, "lifecycle": "live", "state": "idle"}
        resource["data"] = {"agent": facts}
        normal = self.agents.frame(resource)
        for availability in (None, {}, "blocked", {"state": "available"}, {"state": "future", "reason": "quota"}):
            facts["availability"] = availability
            self.assertEqual(self.agents.frame(resource), normal, availability)
        for reason, label in (("rate_limited", "rate limited"), ("quota", "quota"),
                              ("auth", "login"), ("_retrying", "retrying"),
                              ("_future", None), ("error text: quota", None), ([], None), (None, None)):
            facts["availability"] = {"state": "blocked", "reason": reason,
                                     "native": {"errorMessage": "do not infer a quota or login reason"}}
            frame = self.agents.frame(resource)
            self.assertEqual(frame["title_right"], "● blocked" + (" · " + label if label else ""))
            self.assertEqual(frame["title_right_style"], "warn")
            self.assertEqual(frame["title"], normal["title"])
        facts["availability"] = {"state": "available"}
        self.assertEqual(self.agents.frame(resource), normal, "only the reported available fact restores the normal frame")

    def test_frame_retry_delay_is_a_static_reported_estimate(self):
        resource = self.core.resources["r2"]
        facts = {"v": 0, "lifecycle": "live", "state": "idle"}
        resource["data"] = {"agent": facts}
        for delay, seconds in ((0, 0), (1, 1), (999, 1), (1000, 1), (12001, 13)):
            facts["availability"] = {"state": "blocked", "reason": "_retrying", "retry_after_ms": delay}
            frame = self.agents.frame(resource)
            self.assertEqual(frame["title_right"], f"● blocked · retrying · retry in {seconds}s")
            self.assertEqual(frame, self.agents.frame(resource), "re-rendering never ticks or clears the native block")
            self.assertEqual(facts["availability"]["state"], "blocked")
        for invalid in (-1, True, 1000.5, "12000", None):
            facts["availability"] = {"state": "blocked", "retry_after_ms": invalid}
            self.assertEqual(self.agents.frame(resource)["title_right"], "● blocked")

    def test_no_header_line_or_per_child_gear_and_the_state_in_the_frame(self):
        """The adaptive ordinary pane shares a title slot and keeps options in its pane menu."""
        self.core.resources["r9"] = {"id": "r9", "kind": "terminal", "name": "pi-bridge-1", "state": "live", "provider": "herdr"}
        self.core.providers["herdr"] = {"name": "herdr", "capabilities": {"terminal.kill": {}}}
        self.core.resources["r2"]["host"] = "r9"
        self.core.resources["r2"]["data"] = {"agent": {"v": 0, "state": "idle", "lifecycle": "live", "session": {"cwd": "~/Projects/site"}}}
        self.agents.event("resource", {"id": "r2"})
        self.feed(snapshot(CONVERSATION))
        pane = self.core.live["agents-r2"]
        items = pane["items"]
        self.assertEqual((pane["title"], pane["title_right"], pane["title_right_style"]), ("Pi r2 · ~/Projects/site", "● idle", "ok"))
        self.assertNotIn("toolbar", pane, "no top bar at all (the human, 17:00)")
        self.assertEqual(self.core.entries["menu/agents.r2.pane"]["value"]["command"], "agents.pane", "⚙ also in the pane menu (D15)")
        self.assertFalse(any(row.get('id') == 'gear' for row in items), 'one shared menu, no per-child settings row')
        self.assertFalse(any(r.get("text") in ("Bridge terminal", "Agent settings…") for r in items), "no old panel rows")
        gear = self.gear()
        self.assertEqual([r.get("text") for r in gear], ["View", "Thinking: Hide", "Tools: " + agent_transcript.DEFAULT_VIEW['tools'].capitalize(), "System: Show", "Senders: All",
                                                         "Summary…",
                                                         "Make these the default for agent panes", "Agent", agents_module.COMPOSER_COMMAND_HELP,
                                                         "Message queue…", "Delivery details",
                                                         "Bridge terminal (pi-bridge-1)", "Restart agent…", "Stop agent…"])
        self.core.calls.clear()
        bridge, restart, stop = gear[-3:]
        self.assertEqual(restart['command'], 'agents.restart')
        self.assertEqual(self.core.handlers[bridge["command"]](dict(bridge["args"]))["client"], {"close": True})
        self.assertEqual(self.core.calls[-1], ("tabs.show", {"resource": "r9"}))
        reply = self.core.handlers[stop["command"]](dict(stop["args"]))
        self.assertTrue(reply["client"]["popup"]["view"].startswith("agents-stop-"), "Stop still asks first")

    def test_the_composer_offers_auto_and_the_declared_modes_and_sends(self):
        items = self.make_v0()
        composer = next(r for r in items if r.get("type") == "composer")
        self.assertEqual((composer["pin"], composer["autofocus"], composer["submit"], composer["args"]),
                         ("bottom", True, "Enter", {"resource": "r2", "caps_rev": 2,
                                               "inventory_rev": self.agents.invocation_inventory(self.core.resources['r2'])[0],
                                               "inventory_epoch": 'e1'}))
        self.assertEqual((composer["controls"][0]["type"], composer["controls"][0]["value"]), ("select", "auto"), "one input-settings button")
        self.assertEqual(len(composer['controls']), 1, 'native input choice is retained; shared view settings stay in the menu')
        self.assertFalse(any(row.get('id') == 'gear' for row in items))
        self.assertIs(composer["send_button"], False, "no Send button: Enter sends")
        self.assertEqual([c["value"] for c in composer["controls"][0]["options"]], ["auto", "boundary", "settle"], "steer before follow-up")
        self.core.handlers["agents.send"](dict(composer["args"], mode="settle", text="later"))  # declared modes still send
        self.assertEqual(composer["fallback"]["multiline"], True)
        self.assertEqual(items[-1]["pin"], "bottom", "the facts line comes last")
        self.core.handlers["agents.send"](dict(composer["args"], mode="auto", text="go"))
        sent = [p for m, p in self.core.calls if m == "resource.invoke"][-1]["args"]
        self.assertEqual((sent["mode"], sent["content"]), ("start", [{"type": "text", "text": "go"}]))
        self.assertEqual(sent["render"], ["user", "attributed_user"], "plain user words when the owner is proven")

    def test_an_admit_only_agent_is_still_reachable_from_the_composer(self):
        """Auto on an admit-only agent holds locally and exposes its declared Admit inline, without a popup."""
        self.core.providers["items"]["capabilities"].update({"agent.send": {"modes": {"admit": {}}}})
        self.core.resources["r2"]["data"] = {"agent": {"v": 0, "state": "idle", "lifecycle": "live", "epoch": "e1",
                                                       "caps": {"rev": 1, "agent.send": {"modes": {"admit": {}}}}}}
        self.agents.event("resource", {"id": "r2"})
        self.feed(snapshot(CONVERSATION))
        composer = next(r for r in self.core.live["agents-r2"]["items"] if r.get("type") == "composer")
        self.assertEqual([c["value"] for c in composer["controls"][0]["options"]], ["auto"])
        self.assertEqual(composer["rows"], 8, "grows up to about a third of the pane")
        reply = self.core.handlers["agents.send"](dict(composer["args"], mode="auto", text="hi"))
        self.assertNotIn('popup', reply.get('client', {}))
        rows = self.agents.send_queue.rows('r2', self.agents.modes(self.core.resources['r2']))
        choices = [action for action in rows[0]['menu'] if action['command'] == 'agents.send_choose']
        self.assertEqual([action['args']['mode'] for action in choices], ['admit'])
        self.core.handlers['agents.send_choose'](choices[0]['args'])
        self.assertEqual([p for m, p in self.core.calls if m == "resource.invoke"][-1]["args"]["mode"], "admit")

    def test_auto_on_a_busy_agent_uses_declared_native_settle_without_a_popup(self):
        items = self.make_v0(state="running")
        composer = next(r for r in items if r.get("type") == "composer")
        before = len([1 for m, _ in self.core.calls if m == "resource.invoke"])
        reply = self.core.handlers["agents.send"](dict(composer["args"], mode="auto", text="go"))
        self.assertNotIn('popup', reply.get('client', {}))
        native = [args for method, args in self.core.calls if method == 'resource.invoke']
        self.assertEqual(len(native), before + 1)
        self.assertEqual(native[-1]['args']['mode'], 'settle')

    def test_live_notices_are_shown_newest_last_and_bounded(self):
        """agent-v0 section 4 notice records (live, no seq) were dropped by the pane."""
        self.feed(snapshot(CONVERSATION))
        for i in range(5):
            self.feed(line({"op": "notice", "value": {"text": f"rate limited {i}", "severity": "warn"}}))
        shown = [t for t in self.texts() if t and "rate limited" in t]
        self.assertEqual(len(shown), 3, "the newest three")
        self.assertTrue(shown[-1].startswith("· Pi notice · ") and shown[-1].endswith(": rate limited 4"), shown[-1])
        self.feed(snapshot(CONVERSATION).replace(b'"epoch": "e1"', b'"epoch": "e2"'))
        self.assertFalse(any(t and "rate limited" in t for t in self.texts()), "a new epoch clears earlier live notices")

    def test_live_notices_follow_record_order_not_byte_chunks(self):
        """#97 fix-forward (vqro-lead-secondary, notices-97-epoch-finding.md): an old notice, a complete new-epoch
        snapshot and a new notice kept the old notice when they arrived in one chunk, but not when split."""
        from agents import Conversation

        def epoch_snapshot(epoch):
            return line({"op": "snapshot", "phase": "begin", "epoch": epoch, "coverage": "all_retained"}) + \
                line({"op": "snapshot", "phase": "end", "seq": 0})
        old, new = (line({"op": "notice", "value": {"text": t}}) for t in ("old-session-only", "new-session-only"))

        def observe(parts):
            c = Conversation("r2", lambda *a, **k: None, {})
            c.data(epoch_snapshot("e1"))
            for part in parts:
                c.data(part)
            return c.view.epoch, [v["text"] for _, v in c.notices]
        stream = old + epoch_snapshot("e2") + new
        split = observe([old, epoch_snapshot("e2"), new])
        self.assertEqual(split, ("e2", ["new-session-only"]))
        self.assertEqual(observe([stream]), split, "the same records in one chunk")
        self.assertEqual(observe([stream[:7], stream[7:40], stream[40:]]), split, "or cut anywhere")
        self.assertEqual(observe([old + epoch_snapshot("e2")]), ("e2", []), "an old notice never outlives the new cut")
        self.assertEqual(observe([old, new]), ("e1", ["old-session-only", "new-session-only"]), "same epoch: all kept")

    def test_one_agents_render_failure_never_stalls_the_others(self):
        """prim-opus-review: the publish loops had no per-agent guard, so one agent's render bug stopped every pane."""
        import contextlib, io
        self.core.resources["r5"] = dict(self.core.resources["r2"], id="r5", name="Other")
        self.agents.event("resource", {"id": "r5"})
        self.agents.flush_conversations()
        self.agents.strict = False  # production behaviour (the fixture is strict so other tests catch masked bugs)
        real = self.agents.panel
        self.agents.panel = lambda r: (_ for _ in ()).throw(KeyError("boom")) if r["id"] == "r2" else real(r)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.agents.publish_panels()
            self.agents.wake("r2"), self.agents.wake("r5")
            self.agents.flush_conversations()
        broken = self.core.live["agents-r2"]["items"][0]
        self.assertEqual(broken["style"], "error")
        self.assertIn("couldn't be drawn (KeyError: 'boom')", broken["text"])
        self.assertNotIn("couldn't be drawn", json.dumps(self.core.live["agents-r5"]), "the other agent's pane is drawn")
        self.assertEqual(err.getvalue().count("pane failed for r2"), 1, "logged once per distinct error, not per redraw")
        self.agents.panel = real
        self.agents.wake("r2")
        self.agents.flush_conversations()
        self.assertNotIn("couldn't be drawn", json.dumps(self.core.live["agents-r2"]), "it redraws on the next update")
        self.assertNotIn(("r2", "pane"), self.agents.logged, "a good draw forgets the logged error")

    def test_logged_failures_are_pruned_with_the_agent_and_capped(self):
        import contextlib, io
        with contextlib.redirect_stderr(io.StringIO()) as err:
            for i in range(agents_module.LOGGED_MAX + 10):
                self.agents.log_failure(f"r{i}", "pane", KeyError("boom"))
            self.assertEqual(len(self.agents.logged), agents_module.LOGGED_MAX, "capped, oldest dropped")
            self.assertNotIn(("r0", "pane"), self.agents.logged)
            self.agents.log_failure("r300", "pane", KeyError("boom"))
            self.agents.log_failure("r300", "attach", KeyError("boom"))
            self.agents.publish_gone("r300")
        self.assertFalse([k for k in self.agents.logged if k[0] == "r300"], "an agent's entries go with it")
        self.assertEqual(err.getvalue().count("failed for r300"), 2)

    def test_the_turn_table_opens_from_the_pane_and_follows_the_conversation(self):
        self.feed(snapshot(CONVERSATION))
        pane = self.core.live["agents-r2"]
        self.assertNotIn("child_table", pane.get("requires", []), "optional tables must not block other clients")
        self.assertNotIn("columns", pane, "local table columns never affect conversation rows")
        reply = self.core.handlers["agents.tools"]({"resource": "r2", "run": "t1"})
        self.assertEqual(reply["client"]["popup"]["view"], "agents-tools-r2")
        self.assertEqual(len(self.core.live["agents-tools-r2"]["items"]), 2)
        self.assertIn("view/agents-tools-r2", self.core.entries, "declared with the agent, like its other popups")
        more = dict(CONVERSATION)
        more[("tool", "t3")] = {"position": 5, "title": "read", "status": "running", "input": {"path": "b.rs"}}
        more = {k: (dict(v, position=v["position"] + 1) if k in (("message", "m3"), ("message", "m4"), ("message", "m5")) else v)
                for k, v in more.items()}
        self.feed(snapshot(more))
        self.assertEqual([r["columns"][1] for r in self.core.live["agents-tools-r2"]["items"]], ["✓", "✗", "…"],
                         "an open table follows its turn")
        with self.assertRaises(Exception):
            self.core.handlers["agents.tools"]({"resource": "r2"})

    def test_waiting_is_pinned_but_native_queue_diagnostics_live_in_delivery_details(self):
        items = self.make_v0(requests=[{"request": "q1", "revision": 1, "method": "confirm", "title": "Run git push?", "params": {}}],
                             queue=[{"mode": "settle", "preview": "bump the lockfile"}])
        waiting = next(r for r in items if r.get("id") == "waiting")
        self.assertEqual((waiting["command"], waiting["pin"]), ("agents.answer", "bottom"))
        self.assertIn("Run git push?", waiting["text"])
        self.assertEqual([a["text"] for a in waiting["actions"]], ["Answer…"], "a visible [Answer…] (mockup Screen D)")
        self.assertEqual(self.core.live["agents-r2"]["title_right_style"], "warn", "waiting for you: the frame's state warns")
        summary = next(r for r in items if r.get('id') == 'send-queue')
        self.assertEqual(summary['text'], 'Queue 1')
        self.assertEqual(summary['pin'], 'bottom')
        self.assertEqual(summary['menu'][0]['command'], 'agents.clear_queue')
        self.assertTrue(summary['expanded'])
        self.assertIn('after turn', str(summary))
        self.assertNotIn('trigger=', str(summary))
        self.assertIn('bump the lockfile', str(summary))
        native = next(row for row in summary['children'] if row.get('id', '').startswith('native-item:'))
        self.assertFalse(native['expanded'])
        self.assertTrue(any(a.get('args', {}).get('native_details') is True for a in native.get('menu', [])))
        self.core.handlers['agents.pane']({'resource': 'r2'})
        details = self.core.live['agents-pane-r2']['items']
        delivery = next(r for r in details if r.get('id') == 'delivery-details')
        self.assertFalse(delivery['expanded'])
        queue = next(r for r in delivery['children'] if r.get('id') == 'queue')
        self.assertEqual(queue["text"], "1 message waiting in Pi")
        self.assertNotIn('pin', queue)
        self.assertEqual(queue["menu"][0]["command"], "agents.clear_queue")
        self.assertIn('Queue (timing unknown)', queue['children'][0]['text'])
        self.assertNotIn('trigger=', queue['children'][0]['text'])

    def test_native_queue_summary_separates_known_empty_from_unavailable(self):
        for queue in (None, [], [{'mode': 'settle'}, {'mode': 'boundary'}]):
            with self.subTest(queue=queue):
                items = self.make_v0(queue=queue)
                summaries = [row for row in items if row.get('id') in ('send-queue', 'send-native-queue')]
                if queue:
                    self.assertEqual(len(summaries), 1)
                    self.assertEqual(summaries[0]['text'], 'Queue 2')
                    self.assertIn('after turn', str(summaries[0]))
                    self.assertIn('after tool', str(summaries[0]))
                elif queue is None:
                    self.assertEqual(len(summaries), 1)
                    self.assertEqual(summaries[0]['text'], 'Queue unknown')
                    self.assertEqual(summaries[0]['hint'], 'Queue not reported. See History.')
                    self.assertIsNone(self.core.resources['r2']['data']['agent']['queue'], 'not a claim of an empty queue')
                else:
                    self.assertEqual(summaries, [])

    def test_provider_bounds_are_clamped_and_overflow_keeps_a_live_window(self):
        self.core.providers["items"]["capabilities"]["items.stream"] = {"entities": 10 ** 9, "entity_bytes": 10 ** 10}
        self.core.resources["r3"] = dict(self.core.resources["r2"], id="r3")
        self.agents.event("resource", {"id": "r3"})
        c = self.agents.conversations["r3"]
        self.assertEqual((c.view.max_entities, c.view.max_entity_bytes, c.clamped), (4096, 4 * 1024 * 1024, True))
        many = {("message", f"m{i}"): {"position": i, "role": "assistant", "content": text("x"), "final": True} for i in range(65)}
        self.agents.flush_conversations()
        attaches = len(self.attaches())
        self.feed(snapshot(many))
        note = 'Earlier messages not shown'
        self.assertEqual(self.texts().count(note), 1)
        c = self.agents.conversations['r2']
        stream = c.stream
        self.assertEqual((len(c.view.entities), c.view.dropped), (64, 1))
        self.feed(line({'op': 'put', 'seq': 1, 'kind': 'message', 'id': 'new', 'rev': 1,
                        'value': {'position': 66, 'role': 'assistant', 'content': text('Still live'), 'final': True}}))
        self.assertIn('Still live', self.texts())
        self.assertEqual((len(self.attaches()), self.timers, c.stream, c.rejections), (attaches, [], stream, 0))
        self.assertNotIn('stopped updating', ' '.join(self.texts()))

    def test_review_state_loss_is_disclosed_and_follows_through_same_epoch_reconstruction(self):
        c = self.agents.conversations['r2']
        c.view.max_entities, c.view.max_entity_bytes = 2, 1024
        self.feed(snapshot({('_inventory', 'one'): {'commands': []}, ('_inventory', 'two'): {'commands': []},
                            ('message', 'old'): {'position': 1, 'role': 'assistant', 'content': text('before cut'), 'final': True}}, seq=10))
        stream = c.stream
        self.assertEqual(c.view.state_dropped, 1)
        self.assertFalse(self.agents.view_ready(c, self.core.resources['r2']))
        for i in range(1, 6):
            self.feed(line({'op': 'put', 'seq': 10 + i, 'kind': 'message', 'id': f'live{i}', 'rev': 1,
                            'value': {'position': 1 + i, 'role': 'assistant', 'content': text(f'LIVE {i}'), 'final': True}}))
            self.assertIn(f'LIVE {i}', self.texts())
        self.assertEqual(self.texts().count('Earlier messages not shown'), 1)
        self.assertTrue(any('controls are unavailable' in value for value in self.texts()))
        self.assertEqual(c.stream, stream)
        self.assertFalse(c.view.broken)
        self.feed(snapshot({('_inventory', 'new'): {'commands': []}, ('message', 'cut'): {
            'position': 10, 'role': 'assistant', 'content': text('clean same epoch'), 'final': True}}, seq=20))
        self.assertTrue(self.agents.view_ready(c, self.core.resources['r2']))
        self.assertEqual(c.view.state_dropped, 0)
        self.feed(line({'op': 'put', 'seq': 21, 'kind': 'message', 'id': 'after', 'rev': 1,
                        'value': {'position': 11, 'role': 'assistant', 'content': text('LIVE after cut'), 'final': True}}))
        self.assertIn('LIVE after cut', self.texts())
        self.assertEqual(c.stream, stream)

    def bad_record_storm(self, record, rounds=50):
        """The producer repeats the rejected record on every attach (agent-v0 section 4). Returns the attach cursors."""
        self.feed(snapshot(CONVERSATION, seq=4))
        for _ in range(rounds):
            if self.agents.conversations["r2"].stream is not None:
                self.feed(line(record))
            self.agents.flush_conversations()
            self.elapse()
        return [a["items"].get("after") for a in self.attaches()]

    def test_a_repeated_bad_record_backs_off_then_stops_instead_of_a_reopen_storm(self):
        """Part A O14 (regrade54: 64 Pi / 66 Codex reopens in 10 s): a record this view can't read, repeated on every
        continue, gets two delayed retries from the last good cursor and then stops with a visible report."""
        cursors = self.bad_record_storm({"op": "put", "seq": 5, "kind": "message"})  # no id: unreadable
        self.assertEqual(len(cursors), 3, "the first attach plus two backed-off retries, not a storm")
        self.assertEqual(cursors[1:], [None] * 2, "each attachment requests full reconstruction, never skips a bad record")
        retained = self.agents.conversations['r2'].view
        self.assertEqual((retained.epoch, retained.seq), ('e1', 4), "retained display cursor is not advanced to manufacture readiness")
        note = " ".join(self.texts())
        self.assertIn("Incompatible stream", note)
        self.assertIn("can't read (bad_record", note)
        self.assertIn("at seq 5", note)
        self.assertIn("stopped updating after 3 identical attempts", note)
        self.assertIn("Fixing", note, "the last good conversation is kept, nothing partial installed")
        self.assertNotIn("Reconnecting", note, "a stopped conversation does not claim to be reconnecting")
        self.core.handlers["agents.show"]({"resource": "r2"})  # an explicit retry
        self.agents.flush_conversations()
        self.assertEqual(len(self.attaches()), 4)

    def test_an_unknown_newer_op_is_reported_the_same_way(self):
        cursors = self.bad_record_storm({"op": "x.future", "seq": 5, "kind": "message", "id": "m9", "rev": 1})
        self.assertEqual(len(cursors), 3)
        note = " ".join(self.texts())
        self.assertIn('unknown operation "x.future" at seq 5, perhaps from a newer agent', note)
        self.assertIn("stopped updating", note)

    def test_backoff_is_visible_while_waiting(self):
        self.feed(snapshot(CONVERSATION, seq=4))
        self.feed(line({"op": "put", "seq": 5, "kind": "message"}))
        self.assertIsNone(self.agents.conversations["r2"].stream)
        self.assertEqual([(round(d, 1), rid) for d, rid in self.timers], [(2.0, "r2")])
        self.assertIn("Retrying after a pause (attempt 1 of 3)", " ".join(self.texts()))
        self.agents.flush_conversations()  # any number of wakes before the wait passes: no attach
        self.agents.wake("r2", reattach=True)
        self.agents.flush_conversations()
        self.assertEqual(len(self.attaches()), 1)

    def test_progress_starts_a_new_count_and_ordinary_loss_still_reattaches_at_once(self):
        self.feed(snapshot(CONVERSATION, seq=4))
        self.feed(line({"op": "put", "seq": 5, "kind": "message"}))
        self.elapse()
        self.feed(line({"op": "append", "seq": 5, "kind": "message", "id": "m5", "base": 1, "rev": 2,
                        "field": "/content/0/text", "text": "!"}))  # the producer moved on: progress
        self.feed(line({"op": "put", "seq": 6, "kind": "message"}))  # a new rejection at a new position
        self.assertEqual(self.agents.conversations["r2"].rejections, 1, "unchanged rejection is not progress; this is new")
        self.elapse()
        attaches = len(self.attaches())
        self.feed(line({"op": "append", "seq": 9, "kind": "message", "id": "m5", "base": 2, "rev": 3,
                        "field": "/content/0/text", "text": "?"}))  # ordinary loss (seq 7-8 missing): not incompatible
        self.assertEqual(len(self.attaches()), attaches + 1, "a data loss reattaches at once from a fresh snapshot")

    def test_one_over_bound_body_is_disclosed_without_stopping(self):
        self.core.providers["items"]["capabilities"]["items.stream"] = {"entities": 64, "entity_bytes": 3000}
        self.core.resources["r4"] = dict(self.core.resources["r2"], id="r4")
        self.agents.event("resource", {"id": "r4"})
        self.agents.flush_conversations()
        c = self.agents.conversations["r4"]
        c.data(snapshot({("message", "huge"): {"position": 1, "role": "assistant", "content": text("x" * 9000), "final": True}}))
        self.agents.flush_conversations()
        self.assertIn('too long to show in full', json.dumps(self.core.live['agents-r4']))
        self.assertLessEqual(c.view.entity_bytes, 3000)
        self.assertEqual((c.view.snapshots, c.rejections, c.incompatible), (1, 0, None))

    def test_a_change_in_the_declared_bounds_retries_a_stopped_conversation_with_the_new_limits(self):
        """An unreadable stream still stops; changing its declaration allows a fresh reconstruction."""
        self.core.providers["items"]["capabilities"]["items.stream"] = {"entities": 64, "entity_bytes": 3000}
        self.core.resources["r4"] = dict(self.core.resources["r2"], id="r4")
        self.agents.event("resource", {"id": "r4"})
        self.agents.flush_conversations()
        big = snapshot({("message", "huge"): {"position": 1, "role": "assistant", "content": text("x" * 9000), "final": True}})
        for _ in range(3):
            c = self.agents.conversations["r4"]
            self.core.sinks[c.stream].data(line({'op': 'put', 'seq': 1, 'kind': 'message'}))
            self.agents.flush_conversations()
            self.elapse()
        self.assertTrue(self.agents.conversations["r4"].incompatible)
        attaches = len(self.attaches())
        self.core.providers["items"]["capabilities"]["items.stream"] = {"entities": 128, "entity_bytes": 65536}
        self.agents.event("resource", {"id": "r4"})
        self.agents.flush_conversations()
        c = self.agents.conversations["r4"]
        self.assertEqual(len(self.attaches()), attaches + 1, "a compatibility change retries")
        self.assertEqual((c.view.max_entities, c.view.max_entity_bytes), (128, 65536), "with the new declaration")
        self.core.sinks[c.stream].data(big)
        self.agents.flush_conversations()
        self.assertEqual((c.view.snapshots, c.incompatible, c.rejections), (1, None, 0), "the snapshot now installs")

    def test_show_again_uses_the_current_declaration(self):
        self.bad_record_storm({"op": "put", "seq": 5, "kind": "message"}, rounds=6)
        self.core.providers["items"]["capabilities"]["items.stream"] = {"entities": 99, "entity_bytes": 77777}
        self.core.handlers["agents.show"]({"resource": "r2"})
        c = self.agents.conversations["r2"]
        self.assertEqual((c.view.max_entities, c.view.max_entity_bytes, c.incompatible), (99, 77777, None))

    def test_the_warning_clears_once_the_stream_moves_past_the_rejection(self):
        """spike-panel-1 P2-1: one rejection, then real progress: no stale 'Incompatible stream' over a healthy pane."""
        self.feed(snapshot(CONVERSATION, seq=4))
        self.feed(line({"op": "put", "seq": 5, "kind": "message"}))
        self.assertIn("Incompatible stream", " ".join(self.texts()))
        self.elapse()
        self.feed(line({"op": "append", "seq": 5, "kind": "message", "id": "m5", "base": 1, "rev": 2,
                        "field": "/content/0/text", "text": " on"}))  # the producer moved on
        self.assertNotIn("Incompatible stream", " ".join(self.texts()))
        self.assertEqual(self.agents.conversations["r2"].rejections, 0)

    def test_a_reset_snapshot_at_the_same_cut_is_not_progress(self):
        self.feed(snapshot(CONVERSATION, seq=4))
        self.feed(line({"op": "put", "seq": 5, "kind": "message"}))
        self.elapse()
        self.feed(snapshot(CONVERSATION, seq=4))  # back at the same cut, not past it
        self.assertEqual(self.agents.conversations["r2"].rejections, 1, "still counting")
        self.feed(line({"op": "put", "seq": 5, "kind": "message"}))
        self.assertEqual(self.agents.conversations["r2"].rejections, 2)

    def test_a_timer_firing_slightly_early_still_leads_to_a_retry(self):
        """spike-panel-1 P3 (probe_rv_timer): the timer callback clears the pending flag, so a timer that fires a hair
        before retry_at reschedules instead of stalling with neither a stream nor a timer."""
        self.feed(snapshot(CONVERSATION, seq=4))
        self.feed(line({"op": "put", "seq": 5, "kind": "message"}))
        self.assertEqual(len(self.timers), 1)
        self.timers.clear()
        c = self.agents.conversations["r2"]
        c.retry_at = agents_module.time.monotonic() + 0.5  # the wait has not quite passed when the timer fires
        self.agents.retry_due("r2")
        self.agents.flush_conversations()
        self.assertIsNone(c.stream)
        self.assertEqual(len(self.timers), 1, "a new timer, never a stall")

    def test_one_oversized_record_is_one_attempt_however_it_is_chunked(self):
        """vqro-lead-secondary #104 finding: 1,539 bytes at a 512-byte record bound counted once in one callback but
        three times (sticky stop, no reattach) in three 513-byte callbacks. One rejected stream is one attempt."""
        from agents import Conversation
        def row(value): return (json.dumps(value) + "\n").encode()
        begin = row({"op": "snapshot", "phase": "begin", "epoch": "e1", "coverage": "all_retained"}) + row({"op": "snapshot", "phase": "end", "seq": 0})
        chunk = b"x" * 513
        def observe(parts):
            c = Conversation("r2", lambda *a, **k: None, {"max_record_bytes": 512})
            c.data(begin)
            for part in parts:
                c.data(part)
            return (c.rejections, c.incompatible, c.view.after())
        one, three = observe([chunk * 3]), observe([chunk] * 3)
        self.assertEqual(one, three)
        self.assertEqual(three[:2], (1, None), "one attempt, not a sticky stop without any reattach")
        self.assertEqual(three[2], {"epoch": "e1", "seq": 0}, "the cursor never moves")

    def test_one_oversized_record_at_the_default_limit_is_one_attempt(self):
        """The same at the default 65,536-byte record bound (vqro-lead-secondary backoff-104/default-oversize.py):
        196,611 bytes in one callback or in three 65,537-byte callbacks is one attempt, with no sticky stop."""
        from agents import Conversation
        def row(value): return (json.dumps(value) + "\n").encode()
        begin = row({"op": "snapshot", "phase": "begin", "epoch": "e1", "coverage": "all_retained"}) + row({"op": "snapshot", "phase": "end", "seq": 0})
        part = b"x" * 65537
        def observe(parts):
            c = Conversation("r2", lambda *a, **k: None, {})
            self.assertEqual(c.view.max_record_bytes, 65536)
            c.data(begin)
            for chunk in parts:
                c.data(chunk)
            return (c.rejections, c.incompatible, c.generation, c.view.after())
        one, three = observe([part * 3]), observe([part] * 3)
        self.assertEqual(one, three)
        self.assertEqual(three, (1, None, 0, {"epoch": "e1", "seq": 0}))

    def test_the_reattach_budget_still_stops_on_the_third_stream(self):
        """Counting once per stream keeps the genuine budget: three reattached streams each oversized, then stop."""
        self.agents.conversations["r2"].view.max_record_bytes = 512
        for attempt in range(3):
            c = self.agents.conversations["r2"]
            for _ in range(3):  # each stream delivers its oversized record in pieces
                if c.stream is not None:
                    self.core.sinks[c.stream].data(b"x" * 513)
            self.agents.flush_conversations()
            if attempt < 2:
                self.elapse()
        self.assertIsNotNone(self.agents.conversations["r2"].incompatible)
        self.assertEqual(len(self.attaches()), 3, "the first attach plus two backed-off retries")

    def test_bytes_and_ends_of_a_closed_stream_never_reach_the_current_one(self):
        """spike-panel-1 #104 review P3: the SDK may still deliver a note of a stream the viewer already closed. Each
        stream's sink forwards only while that stream is current."""
        self.feed(snapshot(CONVERSATION, seq=4))
        old_sink = self.core.sinks[self.agents.conversations["r2"].stream]
        self.feed(line({"op": "put", "seq": 5, "kind": "message"}))  # rejected: closed, then reattached after the wait
        self.elapse()
        c = self.agents.conversations["r2"]
        current = c.stream
        self.assertIsNotNone(current)
        rejections, seq = c.rejections, c.view.seq
        old_sink.data(line({"op": "put", "seq": 5, "kind": "message"}))  # the same rejected record, late
        old_sink.data(b"x" * 70000)  # and late oversized bytes
        self.agents.flush_conversations()
        self.assertEqual((c.rejections, c.view.seq, c.view.broken), (rejections, seq, False), "nothing counted or applied")
        old_sink.ended("closed", {"reason": "late"})
        self.agents.flush_conversations()
        self.assertEqual(c.stream, current, "an old stream's end never ends the current one")
        self.core.sinks[current].data(line({"op": "append", "seq": 5, "kind": "message", "id": "m5", "base": 1, "rev": 2,
                                            "field": "/content/0/text", "text": " on"}))
        self.agents.flush_conversations()
        self.assertEqual(c.view.seq, 5, "the current stream still applies")

    def test_a_late_attach_reply_is_closed_not_left_open(self):
        """spike-panel-1 close-lock review P3: if the conversation moved on (its generation changed) while an attach
        was in flight, the reply's stream is closed, outside the conversation lock, instead of being left open."""
        c = self.agents.conversations["r2"]
        original = self.core.attach_items
        def attach_then_move_on(resource, sink, after=None):
            reply = original(resource, sink, after)
            with c.lock:
                c.generation += 1  # e.g. the stream ended or the agent went away meanwhile
            return reply
        self.core.attach_items = attach_then_move_on
        original_close, lock_free = self.core.close_stream, []
        def close_checking_the_lock(stream):
            free = c.lock.acquire(blocking=False)  # never called while the conversation lock is held
            if free:
                c.lock.release()
            lock_free.append(free)
            return original_close(stream)
        self.core.close_stream = close_checking_the_lock
        closes_before = [p for m, p in self.core.calls if m == "stream.close"]
        c.stream = None
        self.agents.wake("r2", reattach=True)
        self.agents.flush_conversations()
        late = self.core.next_stream
        self.assertIsNone(c.stream, "not recorded")
        self.assertIn(("stream.close", {"stream": late}), self.core.calls, "closed, so the core frees it")
        self.assertEqual(len([p for m, p in self.core.calls if m == "stream.close"]), len(closes_before) + 1)
        self.assertEqual(lock_free, [True], "closed outside the conversation lock")

    def test_one_pending_backoff_timer_however_many_wakes(self):
        """spike-panel-1 P3: wakes during a backoff never pile up timers."""
        self.feed(snapshot(CONVERSATION, seq=4))
        self.feed(line({"op": "put", "seq": 5, "kind": "message"}))
        for _ in range(20):
            self.agents.wake("r2", reattach=True)
            self.agents.flush_conversations()
        self.assertEqual(len(self.timers), 1)

    def test_pane_keys_copy_fields_and_search(self):
        """S3/S4: keys without the prefix (scoped to agent panes), copy fields, search over collapsed rows."""
        self.core.handlers['agents.view']({'resource': 'r2', 'set': 'tools', 'value': 'summary'})
        keys = {k: self.core.value(k) for k in self.core.entries if k.startswith("binding/agents.") and k != "binding/agents.list"}
        scoped = {v["key"]: (v.get("scope"), v["command"], v.get("args")) for v in keys.values() if v.get("scope")}
        self.assertEqual(scoped["y"], ("pane", "client.copy", None))
        self.assertEqual(scoped["i"], ("pane", "client.composer", {"action": "focus"}))
        self.assertEqual(scoped["t"], ("pane", "agents.view", {"set": "thinking", "value": "cycle"}))
        self.assertEqual(scoped["M-s"], ("composer", "client.composer", {"action": "send", "set": {"mode": "boundary"}}))
        self.assertTrue(all(v["when"] == {"resource_kind": "agent"} for v in keys.values() if v.get("scope")))
        self.feed(snapshot(CONVERSATION))
        content = self.core.live["agents-r2"]
        self.assertTrue(content["search"])
        sender = next(r for r in content["items"] if r.get("id") == "m:m2")
        self.assertEqual((sender["focusable"], sender["copy"]), (True, "Let me look.\nFirst the CI log."))
        tool = next(row for row in all_rows(content['items']) if row.get('id') == 't:t2')
        self.assertEqual(tool['copy'].splitlines()[0], "line 0 of the test log", "a tool row copies its output")
        read = next(row for row in all_rows(content['items']) if row.get('id') == 't:t1')
        self.assertEqual(json.loads(read['copy']), {"path": "ci.yml"}, "or its input when there is no output")
        colours = agent_transcript.tool_row("t9", {"status": "completed", "content": text("\x1b[31mred\x1b[0m \x1b]0;title\x07ok")})
        self.assertEqual(colours["copy"], "red ok", "copied without terminal colour codes")
        for expected in ("show", "summary", "hide"):
            self.core.handlers["agents.view"]({"context": {"view": "agents-r2"}, "set": "thinking", "value": "cycle"})
            self.assertEqual(self.agents.view_of("r2")["thinking"], expected)

    def test_a_failed_attach_is_retried_later_not_in_a_loop(self):
        self.core.fail_attach = True
        self.core.resources["r3"] = dict(self.core.resources["r2"], id="r3")
        self.agents.event("resource", {"id": "r3"})
        before = len(self.attaches())
        self.agents.flush_conversations()
        self.assertEqual(len(self.attaches()), before + 1)
        self.agents.flush_conversations()
        self.assertEqual(len(self.attaches()), before + 1, "the retry waits for its timer")


if __name__ == "__main__":
    unittest.main()
