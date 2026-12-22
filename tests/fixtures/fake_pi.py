"""Deterministic Pi JSONL fixture, never a provider or model client.

Normal Pi-shaped commands exercise native effects. test_* commands are fixture
controls (barriers, not sleeps) and are not a proposed production protocol.
"""
import hashlib
import json
import os
import sys
import time
import threading

active = False
history_seeded = False
# Pi-shaped configuration (get_state / set_* commands); fake models, never a model call.
MODELS = [{"id": "fake-small", "name": "Fake Small", "provider": "fixture", "reasoning": False},
          {"id": "fake-large", "name": "Fake Large", "provider": "fixture", "reasoning": True}]
config = {"model": MODELS[0], "thinkingLevel": "off", "steeringMode": "one-at-a-time",
          "followUpMode": "one-at-a-time", "autoCompactionEnabled": True}
session = 1
# Managed launch explicitly loads this native integration. Model the binding
# ACTUALLY returned by get_state, including specialized saved-file fixtures.
# An unmanaged fixture must not fabricate this feature.
managed_saved_status = any(sys.argv[i] in ('-e', '--extension') and
                           sys.argv[i + 1].replace('\\', '/').endswith('/pi_accounts/index.mjs')
                           for i in range(len(sys.argv) - 1))
reported_saved_session = None
# Opt in to distinct native identities across fixture processes; retain old defaults.
session_prefix = sys.argv[sys.argv.index('--session-id-prefix') + 1] if '--session-id-prefix' in sys.argv else 'fixture'
# --metadata FILE: answer Pi's metadata requests with responses recorded from a real Pi
# (tests/fixtures/pi_metadata_1.5.2.json): real sizes and shapes, e.g. a model list over 256 KiB.
recorded = None
if "--metadata" in sys.argv:
    with open(sys.argv[sys.argv.index("--metadata") + 1]) as source:
        recorded = json.load(source)
    MODELS = recorded["get_available_models"]["models"]
    state = recorded["get_state"]
    config = {k: state[k] for k in ("model", "thinkingLevel", "steeringMode", "followUpMode", "autoCompactionEnabled") if k in state}
steering = []
follow = []
# --user-messages: emit Pi's user message_start/message_end for a started prompt (its run's starting message) and
# for test_drain, as Pi 1.5.2 does (agent-session.js _prepareRun; queue_update before a queued message's start).
user_messages = "--user-messages" in sys.argv
rewrite_hint = None  # test_rewrite: Pi appends text to the prompt (like its image-resize hints)
held = []
# Pi0.87 start-preflight race (P4): a prompt whose before-agent-start preflight is still running
# reports not streaming; a second prompt meanwhile starts, and the first then ACKs success but is
# lost, with a spurious agent_settled. "preflight:" prompts hold until test_release_preflight.
preflight = None
lost = []
accepted = []
trace_path = sys.argv[sys.argv.index("--trace-file") + 1] if "--trace-file" in sys.argv else None
timing_path = sys.argv[sys.argv.index("--timing-file") + 1] if "--timing-file" in sys.argv else None


def timing(kind, record):
    if timing_path:
        with open(timing_path, "a") as output:
            output.write(json.dumps({"event": kind, "ns": time.monotonic_ns(), "id": record.get("id"),
                                     "command": record.get("command", record.get("type"))}) + "\n")


def trace(record):
    if trace_path:
        fd = os.open(trace_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, json.dumps(record).encode() + b"\n")
        finally:
            os.close(fd)


if "--env-file" in sys.argv:
    import importlib.util
    settings=importlib.util.find_spec("settings")
    with open(sys.argv[sys.argv.index("--env-file")+1],"w") as output:
        json.dump({"env":dict(os.environ),"settings":settings.origin if settings else None},output)

trace({"pid": os.getpid(), "bootstrap_in_child": "VQRO_BRIDGE_TOKEN" in os.environ,
       "herdr_in_child": any(key.startswith("HERDR_") for key in os.environ)})


emit_lock = threading.Lock()


def emit(record):
    with emit_lock:
        timing("emit", record)
        os.write(1, json.dumps(record, ensure_ascii=False).encode() + b"\n")


if '--history-events-pipe' in sys.argv:
    # A private fixture-only barrier: benign history can settle on an old
    # installed publisher before the upgraded publisher sees lazy thoughts.
    def delayed_history():
        with open(sys.argv[sys.argv.index('--history-events-pipe') + 1]) as gate:
            token = gate.read()
        if token != 'publish\n':
            return
        with open(sys.argv[sys.argv.index('--history-events-file') + 1]) as source:
            events = json.load(source)
        for event in events:
            emit(event)
        trace({'fixture_history_events': len(events)})
    threading.Thread(target=delayed_history, daemon=True).start()


if "--no-read" in sys.argv:
    import threading
    emit({"type": "test_ready"})
    threading.Event().wait()


def saved_status(data):
    global reported_saved_session
    if not managed_saved_status:
        return
    key = (data.get('sessionId'), data.get('sessionFile'))
    if reported_saved_session == key:
        return
    reported_saved_session = key
    value = {'v':1,'session':key[0],'file':key[1],'state':'current',
             'reason':'not_saved','saved_sample':None}
    if key[1] is not None:
        # Cache this synthetic native snapshot ONCE per actual binding. Later
        # file changes do not invent a new current native observation.
        try:
            with open(key[1], 'rb') as source:
                before = os.fstat(source.fileno()); size = before.st_size
                header = source.read(4096)
                meta = json.loads(header.split(b'\n',1)[0])
                if not isinstance(meta,dict) or meta.get('type') != 'session' or meta.get('version') != 3 or meta.get('id') != key[0]:
                    raise ValueError('saved header does not match actual native binding')
                source.seek(max(0,size-512*1024)); tail = source.read(512*1024)
                after = os.fstat(source.fileno()); current = os.stat(key[1])
                if (before.st_size,before.st_mtime_ns,before.st_ino) != (after.st_size,after.st_mtime_ns,after.st_ino) or (before.st_size,before.st_mtime_ns,before.st_ino) != (current.st_size,current.st_mtime_ns,current.st_ino):
                    raise ValueError('saved file changed during fixture snapshot')
            value.update(reason='baseline_only',saved_sample={'bytes':size,
                'digest':hashlib.sha256(str(size).encode()+b'\n'+header+tail).hexdigest()})
        except FileNotFoundError:
            value.update(reason='not_persisted',saved_sample={'missing':True})
        except (OSError,ValueError):
            value.update(state='unconfirmed',reason='saved_observation_unavailable')
    def publish(fact):
        trace({'saved_status':fact,'saved_status_time':time.monotonic()})
        emit({'type':'extension_ui_request','method':'setStatus','statusKey':'vqro.saved-session.v1',
              'statusText':json.dumps(fact)})
    if '--saved-status-gate' in sys.argv and value['state']=='current':
        gate = sys.argv[sys.argv.index('--saved-status-gate')+1]
        publish(dict(value,state='pending',reason='fixture_gate',saved_sample=None))
        def release():
            while reported_saved_session == key:
                try:
                    with open(gate) as source:
                        if source.read() == 'ready\n':
                            publish(value); return
                except FileNotFoundError:
                    pass
                threading.Event().wait(.005)
        threading.Thread(target=release,daemon=True).start()
    else:
        publish(value)


def reply(command, data=None, success=True):
    record = {"type": "response", "id": command.get("id"),
              "command": command["type"], "success": success}
    if data is not None:
        record["data"] = data
    if success and command['type']=='get_state' and isinstance(data,dict):
        saved_status(data)
    emit(record)


def queues():
    emit({"type": "queue_update", "steering": steering, "followUp": follow})


def user_message(text, images=()):
    message = {"role": "user", "content": [{"type": "text", "text": text}, *images], "timestamp": int(time.time() * 1000)}
    emit({"type": "message_start", "message": message})
    emit({"type": "message_end", "message": message})


def settle(aborted=False):
    global active
    active = False
    emit({"type": "agent_settled", "aborted": aborted})


def error_turn(message, retries=0, recovered=False):
    for attempt in range(retries+1):
        if attempt:
            emit({"type": "auto_retry_start", "attempt": attempt, "maxAttempts": retries,
                  "delayMs": 0, "errorMessage": message})
        emit({"type": "message_end", "message": {"role": "assistant", "content": [],
              "stopReason": "error", "errorMessage": message}})
    if recovered:
        emit({"type": "message_end", "message": {"role": "assistant", "content": "Recovered reply", "stopReason": "stop"}})
    if retries:
        emit({"type": "auto_retry_end", "attempt": retries, "success": recovered,
              **({} if recovered else {"finalError": message})})
    emit({"type": "agent_end", "messages": [], "willRetry": False})
    settle()


# Opt-in test-harness barrier: interpreter/fixture startup is not a Pi RPC
# response latency. Do not make short request deadlines cover Python imports.
if "--ready-event" in sys.argv:
    emit({"type": "test_ready"})

for line in sys.stdin.buffer:
    command = json.loads(line)
    timing("receive", command)
    trace(command)
    kind = command["type"]
    if kind == "get_state":
        reply(command, {"isStreaming": active, "isCompacting": False, **config, "sessionId": f"{session_prefix}-{session}",
                        "messageCount": len(accepted), "pendingMessageCount": len(steering) + len(follow)})
        # New Pi sessions do not fetch unbounded get_messages. Publish synthetic retained
        # history once through the same native event path as the real runtime.
        if "--history-file" in sys.argv and not history_seeded:
            history_seeded = True
            with open(sys.argv[sys.argv.index("--history-file") + 1]) as source:
                history_rows = json.load(source)
            for message in history_rows:
                emit({"type": "message_start", "message": message})
                emit({"type": "message_end", "message": message})
            trace({"fixture_history_messages": len(history_rows)})
            # Upgrade regression fixture: explicit recorded native events after
            # retained text, without a model, prompt or test-only provider API.
            if '--history-events-file' in sys.argv and '--history-events-pipe' not in sys.argv:
                with open(sys.argv[sys.argv.index('--history-events-file') + 1]) as source:
                    history_events = json.load(source)
                for event in history_events:
                    emit(event)
                trace({'fixture_history_events': len(history_events)})
    elif kind == "get_available_models":
        reply(command, {"models": MODELS})
    elif kind == "set_model":
        model = next((m for m in MODELS if m["provider"] == command.get("provider") and m["id"] == command.get("modelId")), None)
        if model is None:
            reply(command, None, False)
        else:
            config["model"] = model
            if not model["reasoning"]:
                config["thinkingLevel"] = "off"
            reply(command, model)
    elif kind == "cycle_model":
        config["model"] = MODELS[(MODELS.index(config["model"]) + 1) % len(MODELS)]
        reply(command, {"model": config["model"], "thinkingLevel": config["thinkingLevel"], "isScoped": False})
    elif kind == "get_available_thinking_levels":
        if recorded is not None:
            reply(command, recorded["get_available_thinking_levels"])
            continue
        reply(command, {"levels": ["off", "low", "high"] if config["model"]["reasoning"] else ["off"]})
    elif kind == "set_thinking_level":
        config["thinkingLevel"] = command["level"]
        reply(command)
    elif kind in ("set_steering_mode", "set_follow_up_mode"):
        config["steeringMode" if kind == "set_steering_mode" else "followUpMode"] = command["mode"]
        reply(command)
    elif kind == "set_auto_compaction":
        config["autoCompactionEnabled"] = command["enabled"]
        reply(command)
    elif kind == "new_session":
        session += 1
        reply(command, {"cancelled": False})
    elif kind == "compact":
        reply(command, {"summary": "fixture summary", "tokensBefore": 10, "estimatedTokensAfter": 2})
    elif kind == "get_commands" and recorded is not None:
        reply(command, recorded["get_commands"])
    elif kind == "get_commands":
        # Pi runs these as prompt text "/name args" (templates, skills, extension commands).
        reply(command, {"commands": [{"name": "fixture-template", "description": "Fixture prompt template", "source": "prompt"},
                                     {"name": "skill:fixture", "description": "Fixture skill", "source": "skill"}]})
    elif kind == "get_messages":
        # Upgrade gates retain a long, synthetic conversation across the real bridge/core restart.
        messages = []
        if "--history-file" in sys.argv:
            with open(sys.argv[sys.argv.index("--history-file") + 1]) as source:
                messages = json.load(source)
        reply(command, {"messages": messages, "commands": []})
    elif kind == "get_session_stats":
        # Pi1.5.2 shape: context occupancy may be unknown; aggregate cost has no currency/basis.
        reply(command, {"sessionId": f"{session_prefix}-{session}", "tokens": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0},
                        "contextUsage": {"tokens": None, "contextWindow": 4096, "percent": None}, "cost": 0})
    elif kind == "prompt":
        message = command.get("message")
        if "--error-queue-unknown" in sys.argv and isinstance(message, str) and message.endswith("fixture-usage-limit"):
            accepted.append(message)
            active = True
            # Deterministically establish native start before ACK. Otherwise an
            # admission-fence get_state may race the instant fake turn and make
            # its queue known again, masking the intended unknown-queue shape.
            emit({"type": "agent_start"})
            user_message(message, command.get("images", []))
            reply(command, {"disposition": "started"})
            trace({"fixture_error_queue_unknown": True})
            # Like real agent_end, no pending-count or queue_update follows.
            error_turn("You have hit your ChatGPT usage limit.")
            continue
        if message == "crash":
            os._exit(23)
        if message == "linger":
            # A descendant inherits stdout/stderr and outlives us; its pid goes to
            # $HOME/linger.pid so the test can clean up exactly that process.
            import subprocess
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                     stdin=subprocess.DEVNULL, close_fds=False)
            with open(os.path.join(os.environ["HOME"], "linger.pid"), "w") as f:
                f.write(str(child.pid))
            os._exit(0)
        if message == "hang":
            accepted.append(message)
            held.append(command)
            continue
        if isinstance(message, str) and message.startswith("preflight:"):
            preflight = {"command": command, "lost": False}
            continue
        if preflight is not None and not preflight["lost"]:
            preflight["lost"] = True  # the race: this prompt wins, the held one will be lost
        if message == "reject" or (active and "streamingBehavior" not in command):
            reply(command, {"reason": "rejected before acceptance"}, False)
            continue
        accepted.append(message)
        if message == "handled":
            reply(command, {"disposition": "handled"})
        elif active:
            (steering if command["streamingBehavior"] == "steer" else follow).append(message)
            queues()
            reply(command, {"disposition": "queued"})
        else:
            reply(command, {"disposition": "started"})
            active = True
            emit({"type": "agent_start"})
            emit({"type": "turn_start"})
            if user_messages:
                user_message(message + (rewrite_hint or ""), command.get("images", []))
            if message in ("fixture-model-error", "fixture-retry-success"):
                emit({"type": "message_end", "message": {"role": "user", "content": message}})
                error_turn("ResourceNotFoundException: Model use case details have not been submitted", 4,
                           recovered=message == "fixture-retry-success")
                continue
            emit({"type": "tool_execution_start", "toolCallId": "tool-1", "toolName": "fixture", "args": {}})
            if "--bridge-e2e" in sys.argv and message == "fixture-dialog":
                emit({"type": "extension_ui_request", "id": "fixture-confirm", "method": "confirm",
                      "title": "Fixture confirmation", "message": "Continue without a model call?"})
    elif kind in {"steer", "follow_up"}:
        (steering if kind == "steer" else follow).append(command["message"])
        queues()
        reply(command, {"disposition": "queued"})
    elif kind == "clear_queue":
        removed = {"steering": steering[:], "followUp": follow[:]}
        steering.clear()
        follow.clear()
        queues()
        reply(command, removed)
    elif kind == "abort":
        if active:
            emit({"type": "agent_end", "messages": [], "willRetry": False})
        # Pi abort preserves queued work: model only its native continuation
        # and idle-before-response semantics, not a fictitious clear-on-abort.
        while steering or follow:
            value = (steering if steering else follow).pop(0)
            queues()
            emit({"type": "message_end", "message": {"role": "user", "content": value}})
        settle(True)
        reply(command)
    elif kind == "extension_ui_response":
        emit({"type": "test_answer_observed", "answer": command})
        if "--bridge-e2e" in sys.argv and command.get("id") == "fixture-confirm":
            emit({"type": "message_end", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "FIXTURE FINAL transcript tail"}]}})
            settle()
    elif kind == "test_retry_start":
        emit({"type": "auto_retry_start", "attempt": 2, "maxAttempts": 4, "delayMs": 2000, "errorMessage": "Fixture overloaded"})
        reply(command)
    elif kind == "test_error_turn":
        error_turn(command.get("message", "Fixture model failed"), command.get("retries", 0), command.get("recovered", False))
        reply(command)
    elif kind == "test_end":
        emit({"type": "tool_execution_end", "toolCallId": "tool-1", "toolName": "fixture", "result": {}, "isError": False})
        emit({"type": "turn_end", "message": {}, "toolResults": []})
        emit({"type": "agent_end", "messages": [], "willRetry": False})
        reply(command)
    elif kind == "test_settle":
        settle()
        reply(command)
    elif kind == "test_drain":
        # Pi delivers the oldest entry of a queue: queue_update first, then the user message.
        queue = steering if command.get("queue", "steering" if steering else "followUp") == "steering" else follow
        if queue:
            value = queue.pop(0)
            queues()
            user_message(value)
        reply(command)
    elif kind == "test_inject":
        # A Pi extension queueing its own user message (pi.sendUserMessage with deliverAs steer/followUp).
        (steering if command["queue"] == "steering" else follow).append(command["text"])
        queues()
        reply(command)
    elif kind == "test_user":
        user_message(command["text"])  # a user message the bridge did not send
        reply(command)
    elif kind == "test_rewrite":
        rewrite_hint = command.get("hint")
        reply(command)
    elif kind == "test_boundary":
        if steering:
            value = steering.pop(0)
            queues()
            emit({"type": "message_end", "message": {"role": "user", "content": value}})
        reply(command)
    elif kind == "test_dialog":
        emit({"type": "extension_ui_request", "id": command["dialog_id"],
              "method": command["method"], "title": command.get("title", "Fixture question"),
              "message": command.get("message", ""), "options": command.get("options", ["one", "two"]),
              "timeout": command.get("timeout", 0)})
        reply(command)
    elif kind == "test_release_preflight":
        if preflight is not None:
            held_prompt, preflight = preflight, None
            if held_prompt["lost"]:
                lost.append(held_prompt["command"]["message"])
                reply(held_prompt["command"], {"disposition": "started"})  # success, yet never inserted
                emit({"type": "agent_settled", "aborted": False})          # spurious, while the winner runs
            else:
                accepted.append(held_prompt["command"]["message"])
                active = True
                reply(held_prompt["command"], {"disposition": "started"})
                emit({"type": "agent_start"})
        reply(command)
    elif kind == "test_release":
        for old in reversed(held):
            reply(old, {"disposition": "started", "echo": old.get("message")})
        held.clear()
        reply(command)
    elif kind == "test_hold":
        held.append(command)
    elif kind == "test_transcript":
        emit({"type": "message_start", "message": {"role": "assistant", "content": []}})
        for _ in range(command.get("count", 1)):
            emit({"type": "message_update", "assistantMessageEvent": {
                "type": "text_delta", "contentIndex": 0, "delta": command.get("text", "fixture text")}})
        if "final" in command:
            emit({"type": "message_end", "message": {"role": "assistant", "content": [
                {"type": "text", "text": command["final"]}]}})
        reply(command)
    elif kind == "test_accepted":
        reply(command, {"accepted": accepted, "lost": lost, "preflight_held": preflight is not None})
    elif kind == "test_unicode":
        wire = json.dumps({"type": "fixture_text", "text": "before\u2028middle\u2029after"}, ensure_ascii=False).encode() + b"\n"
        split = wire.index(b"\xe2") + 1
        os.write(1, wire[:split])
        os.write(1, wire[split:])
        reply(command)
    elif kind == "test_flood":
        os.write(2, b"diagnostic" * command.get("count", 100))
        for i in range(command.get("count", 100)):
            emit({"type": "message_update", "index": i, "text": "x" * 128})
        reply(command)
    elif kind == "test_oversize":
        os.write(1, b"x" * 1048576)
        sys.exit(0)  # EOF is the deterministic fence for an unterminated frame.
    elif kind == "test_truncated":
        os.write(1, b'{"type":"response"')
        sys.exit(0)
    elif kind == "test_bad_response":
        emit({"type": "response", "id": command["id"], "command": "different", "success": True})
    else:
        reply(command, {"unknown": kind}, False)
