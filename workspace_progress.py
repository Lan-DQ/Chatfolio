from collections import Counter


class AnalysisProgress:
    """Count durable batch identities across the recent and historical passes."""

    def __init__(self, scope):
        self.scope = scope
        self.states = {}
        self.origins = {}
        self.history_pending = False
        self.history_added = 0
        self.history_messages = 0
        self.wait = None
        self.operations = {key: set() for key in ('created', 'updated', 'pending')}

    def discover(self, batches, *, syncing=False):
        for batch in batches:
            identifier = batch['id']
            origin = batch.get('origin') or ('recent' if batch.get('preview') else None)
            self.origins[identifier] = origin
            if identifier in self.states:
                continue
            self.states[identifier] = 'queued'
            if syncing and origin == 'historical':
                self.history_added += 1
                self.history_messages += batch.get('count') or 0

    def set(self, identifier, state):
        if self.states.get(identifier) != 'done':
            self.states[identifier] = state

    def complete(self, identifier, operations):
        if self.states.get(identifier) == 'done':
            return
        self.set(identifier, 'done')
        for operation in operations:
            action, status = operation.get('action'), operation.get('status')
            event_id = operation.get('id')
            if not event_id:
                continue
            if status == 'pending':
                self.operations['pending'].add(event_id)
            elif action == 'create' and status == 'active':
                self.operations['created'].add(event_id)
            elif (action, status) in {('modify', 'active'), ('cancel', 'cancelled')}:
                self.operations['updated'].add(event_id)

    def resume(self, available):
        self.states = {identifier: ('queued' if state in {'paused', 'dependent'} else state)
                       for identifier, state in self.states.items()
                       if identifier in available or state == 'done'}
        self.origins = {identifier: origin for identifier, origin in self.origins.items()
                        if identifier in self.states}

    def pause(self):
        for identifier, state in self.states.items():
            if state in {'queued', 'processing'}:
                self.set(identifier, 'paused')

    def snapshot(self):
        counts = Counter(self.states.values())
        totals = Counter(self.origins.get(identifier) for identifier in self.states)
        done = Counter(self.origins.get(identifier) for identifier, state in self.states.items() if state == 'done')
        return {**{origin: {'done': done[origin], 'total': totals[origin]}
                   for origin in ('recent', 'historical', 'incremental', 'recheck')},
                **{name: counts[name] for name in ('done', 'processing', 'queued', 'waiting', 'paused', 'failed', 'held', 'dependent')},
                'total': len(self.states), 'history_pending': self.history_pending,
                'history_added': self.history_added,
                'history_messages': self.history_messages,
                'operations': {key: len(items) for key, items in self.operations.items()}}

    def checkpoint(self):
        _, chosen = self.scope
        return {'selected': sorted(chosen) if chosen is not None else None,
                'states': list(self.states.items()), 'origins': list(self.origins.items()),
                'history_added': self.history_added,
                'history_messages': self.history_messages, 'wait': self.wait,
                'operations': {key: sorted(items) for key, items in self.operations.items()}}

    @classmethod
    def restore(cls, account, data):
        if not data:
            return None
        selected = data.get('selected')
        value = cls((account, frozenset(selected) if selected is not None else None))
        value.states = {identifier: state if state != 'processing' else 'queued'
                        for identifier, state in data['states']}
        value.origins = dict(data.get('origins', []))
        value.history_added = data.get('history_added', 0)
        value.history_messages = data.get('history_messages', 0)
        wait = data.get('wait')
        if isinstance(wait, dict) and isinstance(wait.get('until'), (int, float)) and isinstance(wait.get('reason'), str):
            value.wait = wait
        for key, items in data.get('operations', {}).items():
            if key in value.operations:
                value.operations[key].update(items)
        return value
