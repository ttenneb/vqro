"""Fake public extension/core surface; never starts a program or connects a socket."""
import copy
import threading
from vqro_ext import Extension, Vqro, VqroError

OPS = ("prompt", "steer", "follow_up", "abort", "clear_queue", "answer")


class FakeCore:
    def __init__(self, name="agents"):
        self.name = name
        self.strict_render = True  # agents.Agents: a render bug raises in tests instead of becoming an error row
        self.cache_lock = threading.RLock()
        self._command_context=threading.local()
        self.entries, self.resources, self.handlers, self.live = {}, {}, {}, {}
        self.operational_stores = {}  # same protected CAS fixture used by coordination tests
        self.inputs, self.titles = {}, {}
        self.providers = {"other": {"name": "other", "capabilities": {"agent."+op: {} for op in OPS}}}
        self.calls, self.notices, self.transactions = [], [], []
        self.logs = []  # Extension.log lines (diagnostics only), kept so background workers can log in tests
        self.notice_changed = threading.Condition()
        self.launch_count = 0
        self.vqro = self
        self.fail_agents, self.fail_tabs, self.fail_effect, self.make_agent = False, False, None, True
        self.shells = []  # ids for plain shell spawns (resource.spawn without argv), consumed in order
        self.contributed = False
        self.sinks, self.fail_attach = {}, False
        self.entries["doc/principals/owner"] = {"value": "owner", "version": 1}  # the core's owner row
        # The core's record of the current command's caller (D24); tests set another to act as someone else.
        self.caller_record = {"author": "client:1", "actor": "owner", "principal": "owner", "initiator": "owner"}

    budget=Vqro.budget
    _budget_deadline=Vqro._budget_deadline
    _budget_remaining=Vqro._budget_remaining

    def guarded_call(self,method,params,guard):
        # The fake call is its physical dispatch cut; real SDK transport has its own tests.
        with guard():return self.call(method,params)

    def fresh(self):
        pass

    def caller(self):
        return self.caller_record

    def log(self, *a):
        # Same signature as Extension.log; recorded instead of printed so a background worker's
        # diagnostic never crashes the thread (it did: AttributeError in agents-restarts).
        self.logs.append(' '.join(str(part) for part in a))

    # The real cache readers: they use only value().
    layout_settings = Extension.layout_settings
    owner = Extension.owner
    layout_folder = Extension.layout_folder
    invocation_layout = Extension.invocation_layout
    context_layout = Extension.context_layout

    def version(self, key):
        return self.entries.get(key, {}).get("version", 0)

    def value(self, key, default=None):
        return copy.deepcopy(self.entries.get(key, {}).get("value", default))

    def apply(self, ops, note, *, durability=None, preconditions=None):
        with self.cache_lock:
            for fence in preconditions or []:
                if fence['expect'] != self.version(fence['key']):
                    raise VqroError('changed', 'conflict')
            for op in ops:
                if "expect" in op and op["expect"] != self.version(op["key"]):
                    raise VqroError("changed", "conflict")
            self.transactions.append(copy.deepcopy(ops))
            for op in ops:
                if op["op"] == "delete":
                    self.entries.pop(op["key"], None)
                else:
                    self.entries[op["key"]] = {"value": copy.deepcopy(op["value"]), "version": self.version(op["key"])+1}
        return {}

    def contribute(self, entries, exclusive=None):
        wanted = {k: dict(v, owner=self.name) for k, v in entries.items()}
        ops = [{"op": "set", "key": k, "value": v} for k, v in wanted.items() if self.value(k) != v]
        if exclusive is True or (exclusive is None and not self.contributed):
            ops += [{"op": "delete", "key": k} for k, e in self.entries.items()
                    if k.startswith(("menu/", "binding/", "view/")) and e["value"].get("owner") == self.name and k not in wanted]
        self.contributed = True
        if ops:
            self.apply(ops, "contribute")

    def retrying(self, fn):
        return fn()

    command = Extension.command
    script_mode = Extension.script_mode
    refuse = Extension.refuse

    on_snapshot = Extension.on_snapshot

    def on_event(self, fn):
        self.listener = fn

    def notify(self, text, style=None):
        with self.notice_changed:
            self.notices.append((text, style))
            self.notice_changed.notify_all()

    def publish(self, view, content):
        self.live[view] = copy.deepcopy(content)
        return {}

    def attach_items(self, resource, sink, after=None):
        """An item stream: the test feeds `self.sinks[stream]` directly, as the SDK reader thread would."""
        self.calls.append(("resource.attach", {"resource": resource, "items": {"after": after} if after else {}}))
        if self.fail_attach:
            raise VqroError("provider busy", "overloaded")
        stream = self.next_stream = getattr(self, "next_stream", 0) + 1
        self.sinks[stream] = sink
        return {"stream": stream, "initial": "reset", "epoch": "e1"}

    def close_stream(self, stream):
        self.calls.append(("stream.close", {"stream": stream}))
        self.sinks.pop(stream, None)

    def invoke(self, name, args=None):
        self.calls.append((name, copy.deepcopy(args)))
        # Models coord's public callback for UI/launcher components only; policy
        # authorization and native fencing have separate engine/public tests.
        if name == 'coord.inbox.window':
            return {'epoch': 'fixture-window'}
        if name == 'coord.control':
            result = self.call('resource.invoke', {'resource': args['target'], 'op': 'agent.respond', 'args': args['args']})
            return {'state': result['outcome'], 'native': result}
        if name == 'coord.request_route':
            key = 'doc/agents/request-routes/' + args['agent']
            if args.get('action') == 'initialize':
                with self.cache_lock:
                    self.entries[key] = {'version': 1, 'value': {'route': 'human'}}
                return {'state': 'accepted'}
            return {'configured': self.value(key, {}).get('route'), 'route': 'human', 'human': True, 'fallback_reason': None}
        if name == "agents.show" and self.fail_agents or name == "tabs.show" and self.fail_tabs:
            raise VqroError("extension stopped", "unavailable")
        return {"ok": True}

    def add_agent(self):
        self.resources["r2"] = {"id": "r2", "provider": "other", "name": "Other agent", "kind": "agent",
                                "state": "live", "available": True, "host": "r1", "data": {"requests": []},
                                "status": {"state": "idle"}}

    def call(self, method, params):
        self._budget_remaining()  # model absolute deadline at this fake's physical write
        self.calls.append((method, copy.deepcopy(params)))
        if method == 'operational.register':
            from coordination_store import MemoryStore
            domain = params['name']
            budget = params.get('bytes', 2 * 1024 * 1024)
            # src/operational.rs scales 1024 records per 2 MiB, not a fixed
            # 1024-record allowance for every requested domain size.
            records = budget * 1024 // (2 * 1024 * 1024)
            self.operational_stores.setdefault(domain, MemoryStore(domain=domain, byte_limit=budget, record_limit=records))
            return {}
        if method == 'operational.list':
            domain = params['domain']
            prefix = 'operational/' + domain + '/'
            store = self.operational_stores.get(domain)
            return {'entries':[{'key':prefix+key,'entry':row}
                               for key,row in (store.snapshot() if store else {}).items()], 'next':None}
        if method in ('operational.snapshot', 'operational.apply'):
            domain = params['domain']
            store = self.operational_stores[domain]
            prefix = 'operational/' + domain + '/'
            if method == 'operational.snapshot':
                return {'entries': {prefix + key: row for key, row in store.snapshot().items()},
                        'limits': {'bytes': store.byte_limit, 'records': store.record_limit}}
            ops = [dict(op, key=op['key'][len(prefix):]) for op in params['ops']]
            assert all(op['key'].startswith(prefix) for op in params['ops'])
            result = store.apply(ops, control=params.get('control', False), note=params.get('note', ''))
            return dict(result, changes=[dict(change, key=prefix + change['key']) for change in result['changes']])
        if method == 'command.list':
            return {'commands': [{'name': 'coord.inbox.window'}, {'name': 'coord.control'}]}
        if method == 'workspace.history':
            return {'txns': copy.deepcopy(getattr(self, 'history', []))[:params.get('limit', 100)]}
        if method == "workspace.get":
            return copy.deepcopy(self.entries.get(params["key"]))
        if method == "resource.list":
            return {"resources":[copy.deepcopy(r) for r in self.resources.values()
                if all(params.get(key) is None or r.get(field)==params[key]
                       for key,field in (("id","id"),("host","host"),("provider","provider"),("backend_ref","backend_ref")))]}
        if method == "resource.spawn" and self.shells:
            rid = self.shells.pop(0)
            self.resources[rid] = {"id": rid, "kind": "terminal", "state": "live", "available": True, "argv": ["/bin/sh"]}
            return {"outcome": "observed", "resource": copy.deepcopy(self.resources[rid])}
        if method == "resource.kill":
            return {"outcome": "accepted", "effect": "e2", "backend": None}
        if method == "resource.forget_cached":
            return {"outcome": "observed", "effect": "e3", "data": {"scope": "cached_facts", "backend_effect": "none"}}
        if method == "resource.spawn":
            # Shared bridge launch records use immutable host identities. The
            # separate tier-1 fixture retains its deliberately reset r1/r2 lane.
            if params.get('bridge'):
                self.launch_count += 1
                host, agent = 'r' + str(self.launch_count * 2 - 1), 'r' + str(self.launch_count * 2)
            else:
                host, agent = 'r1', 'r2'
            self.resources.setdefault(host, {'id': host, 'kind': 'terminal', 'state': 'live', 'available': True})
            if self.make_agent:
                previous = self.resources.get('r2')
                self.add_agent()
                if agent != 'r2':
                    self.resources[agent] = dict(self.resources['r2'], id=agent, host=host)
                    if previous is None:
                        self.resources.pop('r2', None)
                    else:
                        self.resources['r2'] = previous
            return {"outcome": "observed", "resource": {"id": host}}
        if self.fail_effect:
            raise VqroError("native outcome unknown", self.fail_effect)
        return {"outcome": "dispatched" if params["op"] == "agent.answer" else "accepted", "effect": "e1"}
