"""Measure duplicate handling without a model or network. Run with PYTHONPATH=.:server."""
import argparse
from datetime import date, timedelta
import json
import sqlite3
from statistics import median
from time import perf_counter

from server import event_store


def measure(count, repeat, span, batch_size=1):
    def task(i):
        day = date(2032, 1, 1) + timedelta(days=i % span)
        return dict(id=str(i), title=f'第{i + 1}次实验报告', course='数据结构', source='教学网',
                    due=dict(date=str(day), precision='date'), status='not_started')
    records = [task(i) for i in range(count)]
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    event_store.initialize(db)
    for item in records:
        event_store.remember(db, 'student', item, event_store.projection(item))
    times = []
    for n in range(repeat):
        db.execute('SAVEPOINT publication')
        tasks = records.copy()
        cache = event_store.PublicationCache() if batch_size > 1 else None
        start = perf_counter()
        for i in range(count, count + batch_size):
            new = task(i)
            event_store.publish(db, 'student', tasks, new, event_store.projection(new), publication_cache=cache)
        times.append((perf_counter() - start) * 1000)
        assert len(tasks) == count + batch_size
        db.execute('ROLLBACK TO publication')
        db.execute('RELEASE publication')
    start = perf_counter()
    items = event_store.Registry(db, 'student', records).summary()
    elapsed = perf_counter() - start
    db.close()
    return dict(tasks=count, days=span, batch_size=batch_size, publish_median_ms=round(median(times), 2),
                uncached_summary_ms=round(elapsed * 1000, 2), flagged=len(items))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--count', type=int, default=500)
    parser.add_argument('--repeat', type=int, default=11)
    parser.add_argument('--span', type=int, default=60)
    parser.add_argument('--batch-size', type=int, default=1)
    args = parser.parse_args()
    if min(args.count, args.repeat, args.span, args.batch_size) < 1:
        parser.error("all counts must be positive")
    print(json.dumps(measure(args.count, args.repeat, args.span, args.batch_size)))
