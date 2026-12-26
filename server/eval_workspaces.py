"""Offline workspace evaluation. Only the scorer has access to expected identities."""
from contextlib import closing
from itertools import permutations
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from server.eval_publisher import Publisher, mail_selector


def parse(text, unique_object):
    directory = Path(__file__).resolve().parents[1] / 'contracts' / 'schemas'
    path = directory / 'same-event-workspace-v0.1.schema.json'
    base = directory / 'same-event-v0.1.schema.json'
    registry = Registry().with_resource(base.as_uri(), Resource.from_contents(json.loads(base.read_text('utf-8'))))
    schema = json.loads(path.read_text('utf-8'))
    schema['$id'] = path.as_uri()
    validator = Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())
    data = json.loads(text, object_pairs_hook=unique_object)
    error = next(validator.iter_errors(data), None)
    if error:
        raise ValueError(f'{error.json_path}: {error.message}')
    rows = data['scenarios']
    if len({row['id'] for row in rows}) != len(rows):
        raise ValueError('duplicate scenario id')
    return rows


def counts():
    return dict(scenarios=0, runs=0, steps=0, positives=0, negatives=0, auto_matched=0, false_merges=0,
                wrong_target=0, missed=0, review=0, review_positive=0, review_negative=0, different=0)


def replay(events, order, seed_count, out, select=None):
    # An initial workspace can already contain independent tasks with equal
    # titles. Do not deduplicate seeds, or feed expected labels to the publisher.
    groups = {}
    out['runs'] += 1
    with closing(Publisher(select)) as pub:
        for step, index in enumerate(order):
            key = str(index)
            action = events[index]['action']
            if step < seed_count:
                pub.seed(key, action)
                groups[key] = {index}
                continue
            target, visible = pub.offer(key, action)
            expected = events[index]['identity']
            correct = {tid for tid, members in groups.items()
                       if all(events[n]['identity'] == expected for n in members)}
            positive = any(events[n]['identity'] == expected for members in groups.values() for n in members)
            out['steps'] += 1
            out['positives' if positive else 'negatives'] += 1
            if target is not None:
                out['auto_matched' if target in correct else 'false_merges'] += 1
                if positive and target not in correct:
                    out['wrong_target'] += 1
                groups[target].add(index)
            else:
                if visible and (not positive or visible & correct):
                    out['review'] += 1
                    out['review_positive' if positive else 'review_negative'] += 1
                else:
                    out['missed' if positive else 'different'] += 1
                groups[key] = {index}
    return frozenset(frozenset(members) for members in groups.values())


def score(rows, *, mail=False):
    select = mail_selector() if mail else None
    groups = {name: counts() for name in ('single', 'multiple', 'no_target', 'arrival')}
    unstable = 0
    for row in rows:
        events = row['events']
        order = range(len(events))
        if row['mode'] == 'arrival':
            out = groups['arrival']
            partitions = {replay(events, perm, 1, out, select) for perm in permutations(order)}
            unstable += len(partitions) > 1
        else:
            found = any(e['identity'] == events[-1]['identity'] for e in events[:-1])
            group = 'no_target' if not found else 'single' if len(events) == 2 else 'multiple'
            out = groups[group]
            replay(events, order, len(events) - 1, out, select)
        out['scenarios'] += 1
    for out in groups.values():
        for name, denom in [('auto_matched', 'positives'), ('missed', 'positives'),
                            ('false_merges', 'steps'), ('review', 'steps')]:
            rate = 'false_merge_rate' if name == 'false_merges' else name + '_rate'
            out[rate] = out[name] / out[denom] if out[denom] else None
    return dict(engine='mail_tasks' if mail else 'event_store', total=len(rows),
                order_sensitive=unstable, groups=groups)
