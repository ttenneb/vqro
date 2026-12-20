"""Bound the agents publisher's encoded display values, never native retention or input.

Ordinary panels share the space left by complete control/inspection popups. Shrink
existing panels before admitting growth, so even the transition obeys the budget.
"""
import threading

import agent_transcript
from vqro_ext import VqroError
from vqro_items import encoded_size

LIVE_BYTES = 8 * 1024 * 1024  # core live cap, src/limits.rs; no cross-extension reservation exists
DISPLAY_BYTES = 6 * 1024 * 1024  # leave at least 2 MiB for other publishers
RACE_HEADROOM = 512 * 1024
PANEL_RESERVE = 4096
VALUE_BYTES = 1024 * 1024
GAP = {'id': 'display-window-gap', 'type': 'text', 'style': 'dim', 'group': agent_transcript.COVERAGE_GROUP,
       'text': 'Some retained output is not published (display budget); retained history is unchanged.'}


def charge(view, content):
    """Exactly the core's encoded (view, content) charge, including the wrapper."""
    return 0 if content is None else encoded_size([view, content])


def necessary(row):
    """Retain in publication; this is not the client's pre-submit visibility set."""
    return (row.get('essential') is True or row.get('style') in ('warn', 'error')
            or row.get('group') == agent_transcript.COVERAGE_GROUP
            or row.get('type') == 'composer' or row.get('pin') == 'bottom'
            or any(necessary(child) for child in row.get('children', [])))


def skeleton(content):
    return dict(content, items=[GAP] + [row for row in content.get('items', [])
                                      if row.get('id') != GAP['id'] and necessary(row)])


def without_copy(row):
    """Drop an optional copy payload whole, never truncate command arguments."""
    out = {key: value for key, value in row.items() if key != 'copy'}
    for key in ('actions', 'menu'):
        if key in out:
            out[key] = [item for item in out[key] if item.get('command') != 'client.copy']
    return out


def fit(view, content, budget):
    if charge(view, content) <= budget:
        return content
    out = skeleton(content)
    room = budget - charge(view, out)
    if room < 0:
        raise VqroError('agent display budget cannot hold complete warnings and input context; nothing truncated', 'overloaded')
    kept = {}
    for index in range(len(content.get('items', [])) - 1, -1, -1):
        row = content['items'][index]
        if row.get('id') == GAP['id']:
            continue
        if necessary(row):
            kept[index] = row
            continue
        cost = encoded_size(row) + 1
        if cost > room:
            row = without_copy(row)
            cost = encoded_size(row) + 1
        if cost > room and room >= 256:
            # Existing recursive row allocation bounds one huge body too. It does
            # not change action arguments, identity fences or retained entities.
            row = agent_transcript.budget_row(row, room - 1)
            cost = encoded_size(row) + 1
        if cost <= room:
            kept[index] = row
            room -= cost
    out['items'] = [GAP] + [row for _, row in sorted(kept.items())]
    assert charge(view, out) <= budget
    return out


class Publisher:
    def __init__(self, ext, targets, changed):
        self.ext, self.targets, self.changed = ext, targets, changed
        self.values, self.flexible = {}, set()
        self.sizes, self.minimums = {}, {}
        self.lock = threading.RLock()
        self.uncertain = set()

    def publish(self, view, content, *, ordinary=False):
        with self.lock:
            if self.uncertain:
                # A publication timeout is not evidence of rejection. Read once,
                # rather than replaying an uncertain write or undercharging it.
                self.ext.fresh()
                with self.ext.cache_lock:
                    live = dict(self.ext.live)
                self.values = {key: live[key] for key in self.values.keys() | self.uncertain if key in live}
                self.sizes = {key: charge(key, value) for key, value in self.values.items()}
                self.minimums = {key: max(PANEL_RESERVE, charge(key, skeleton(value)))
                                 for key, value in self.values.items() if key in self.flexible}
                self.uncertain.clear()
            if content is None:
                self._send(view, None)
                self.flexible.discard(view)
                return None
            incoming = charge(view, content)
            accepted = self.sizes.get(view)
            if accepted is not None and incoming <= accepted:
                # Match core admission: an existing value's non-growing refresh
                # needs no new reservation, even when competitors fill the cap.
                return self._refresh(view, content, ordinary)
            with self.ext.cache_lock:
                live = dict(self.ext.live)
                targets = set(self.targets())
            values = dict(self.values)
            values[view] = content
            flexible = self.flexible | ({view} if ordinary else set())
            if not ordinary:
                flexible.discard(view)
            slots = (targets | flexible) - (values.keys() - flexible)
            # Other publishers may already use more than our nominal headroom.
            # Their concurrent growth is still subject to core admission, not a
            # reservation invented here.
            other = sum(charge(key, value) for key, value in live.items() if key not in values)
            capacity = min(DISPLAY_BYTES, max(0, LIVE_BYTES - RACE_HEADROOM - other))
            fixed = sum(incoming if key == view else self.sizes[key] for key in values if key not in flexible)
            floors = {key: self.minimums.get(key, PANEL_RESERVE) for key in slots}
            if view in flexible:
                floors[view] = max(PANEL_RESERVE, charge(view, skeleton(content)))
            if fixed + sum(floors.values()) > capacity:
                if ordinary and accepted is not None:
                    return self._refresh(view, fit(view, content, accepted), ordinary)
                raise VqroError('agent display budget is full; complete controls/questions cannot be truncated', 'overloaded')
            extra = (capacity - fixed - sum(floors.values())) // max(1, len(slots))
            desired = {}
            sizes = {}
            for key, value in values.items():
                size = incoming if key == view else self.sizes[key]
                budget = min(VALUE_BYTES, floors[key] + extra) if key in flexible else VALUE_BYTES
                desired[key] = fit(key, value, budget) if key in flexible and size > budget else value
                sizes[key] = charge(key, desired[key]) if desired[key] is not value else size
            if any(size > VALUE_BYTES for size in sizes.values()):
                raise VqroError('agent display value exceeds the core publication bound; nothing truncated', 'too_large')
            # All shrink publications precede every growth publication. No temporary
            # 8 MiB overflow when an agent/alias or a complete question is added.
            order = sorted(desired, key=lambda key: (sizes[key] - self.sizes.get(key, 0), key))
            self.flexible = flexible
            for key in order:
                if self.values.get(key) is not desired[key] and self.values.get(key) != desired[key]:
                    try:
                        self._send(key, desired[key])
                    except VqroError as error:
                        if key == view and ordinary and accepted is not None and error.kind == 'too_large':
                            # Filtered live caches cannot reserve competitors' space.
                            # A known admission refusal made no write; publish the
                            # latest source within this view's accepted charge instead.
                            return self._refresh(view, fit(view, content, accepted), ordinary)
                        raise
            return self.values[view]

    def _refresh(self, view, content, ordinary):
        if ordinary:
            self.flexible.add(view)
        else:
            self.flexible.discard(view)
        if self.values.get(view) != content:
            self._send(view, content)
        return self.values[view]

    def _send(self, view, content):
        try:
            self.ext.publish(view, content)
        except Exception as error:
            # too_large is a known pre-admission refusal. Other failures may have
            # lost an applied reply and require a fresh read, never blind replay.
            if not isinstance(error, VqroError) or error.kind != 'too_large':
                self.uncertain.add(view)
            raise
        if content is None:
            self.values.pop(view, None)
            self.sizes.pop(view, None)
            self.minimums.pop(view, None)
        else:
            self.values[view] = content
            self.sizes[view] = charge(view, content)
            if view in self.flexible:
                self.minimums[view] = max(PANEL_RESERVE, charge(view, skeleton(content)))
            else:
                self.minimums.pop(view, None)
        self.changed(view, content)
