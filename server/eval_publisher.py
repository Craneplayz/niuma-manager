"""Replay the real account-local publication and visible review links in memory."""
import sqlite3

from server import event_store

ENGINE = 'event_store'


class Publisher:
    def __init__(self):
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
        target = event_store.publish(self.db, 'offline', self.tasks, dict(action, id=key), action)
        if target['id'] != key:
            return target['id'], set()
        registry = event_store.Registry(self.db, 'offline', self.tasks)
        return None, {item['task_id'] for item in registry.matches(key, registry.facts[key])}
