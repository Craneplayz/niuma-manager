"""Replay the real account-local publication and visible review links in memory."""
from pathlib import Path
import sqlite3
import sys

from server import event_store


def mail_selector():
    """Use the application selector, including its account-local evidence checks."""
    # The service normally imports its mail modules from the server directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from mail_tasks import select_matches
    finally:
        sys.path.pop(0)

    def select(registry, tid, fact):
        thread = {key for key, facts in registry.facts.items() if fact.get('thread_id') and any(
            f.get('source') == fact.get('source') and f.get('thread_id') == fact['thread_id'] for f in facts)}
        return select_matches(registry, tid, fact, False, thread, (),
                              history=lambda task: registry.facts[task['id']], minimum=0.6)

    return select


class Publisher:
    def __init__(self, select=None):
        self.select = select
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        event_store.initialize(self.db)
        self.tasks = []

    def close(self):
        self.db.close()

    def seed(self, key, action):
        task = dict(action, id=key)
        self.tasks.append(task)
        event_store.remember(self.db, 'offline', task, action)

    def offer(self, key, action):
        target = event_store.publish(self.db, 'offline', self.tasks, dict(action, id=key), action,
                                     select=self.select)
        if target['id'] != key:
            return target['id'], set()
        registry = event_store.Registry(self.db, 'offline', self.tasks)
        return None, {item['task_id'] for item in registry.matches(key, registry.facts[key])}
