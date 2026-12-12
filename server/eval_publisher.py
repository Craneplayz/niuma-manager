"""Replay mail selection on structured actions. Review denotes rule candidates only."""
from pathlib import Path
import sys

# The application loads mail_tasks and its legacy imports from the server directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import mail_tasks
finally:
    sys.path.pop(0)
from server import same_event

ENGINE = 'mail_tasks'


class Publisher:
    def __init__(self):
        self.tasks = []
        self.facts = {}

    def close(self):
        pass

    def seed(self, key, action):
        self.tasks.append(dict(action, id=key))
        self.facts[key] = [action]

    def offer(self, key, action):
        thread = {tid for tid, facts in self.facts.items() if action.get('thread_id') and any(
            a.get('source') == action.get('source') and a.get('thread_id') == action['thread_id']
            for a in facts)}
        target = mail_tasks.best_match(self.tasks, action, False, thread,
                                      history=lambda t: self.facts[t['id']], minimum=0.6)
        if target is not None:
            self.facts[target].append(action)
            return target, set()
        # Mail has no duplicates endpoint. Count potential review links on retained
        # items separately from the actual decision to suppress an incoming item.
        visible = {tid for tid, facts in self.facts.items()
                   if any(same_event.compare(a, action)[0] != 'different' for a in facts)}
        self.seed(key, action)
        return None, visible
