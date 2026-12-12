#!/usr/bin/env python3
"""Measure synthetic account flows over loopback HTTP and emit a single JSON report."""
import argparse
from collections import defaultdict
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, time as clock, timedelta, timezone
import hashlib
from http.client import HTTPConnection
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'server')]
TZ = timezone(timedelta(hours=8))
SIZES = (100, 1000, 5000)
SUMMARY = '/tasks/duplicates/summary'


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def fixture(size, monday):
    """Exactly size bookings. Ten tasks need estimates, ten have two bookings."""
    tasks = []
    courses = ('数算', '线代', '编译', '高数', '计网')
    for i in range(size):
        # One duplicate pair per twenty tasks, with distinct IDs and bookings.
        number = i - 1 if i % 20 == 19 else i
        group = i // 10
        offset = group if group < 90 else 89 - group
        day = monday + timedelta(days=offset if group else 100 + i)
        plans = []
        for slot in ([i - 10, i] if group == 1 else [i] if group else []):
            date = day if slot == i else monday
            start = datetime.combine(date, clock(16), TZ) + timedelta(minutes=30 * (slot % 10))
            plans.append(dict(id=f'p{slot}', startAt=start.isoformat(),
                              endAt=(start + timedelta(minutes=30)).isoformat(), isLocked=slot % 4 == 0))
        task = dict(id=f't{i}', title=f'第{number + 1}次实验报告', course=courses[number % len(courses)],
                    status='not_started', due=dict(date=day.isoformat(), precision='date'),
                    source='手动添加', plans=plans, subtasks=[])
        if group and offset < 7 and i % 3:
            task.update(status='completed', completedAt=day.isoformat())
        tasks.append(task)
    return tasks


def seed(app, uid, tasks):
    # This is a fresh temporary database. Setup is outside measured requests.
    with app.connection() as db:
        db.execute('INSERT INTO users VALUES(?,?,?,?,?)', (uid, uid+'@example.test', uid, '00'*16, 'unused'))
        db.execute('INSERT INTO sessions VALUES(?,?,?)',
                   (hashlib.sha256(uid.encode()).hexdigest(), uid, time.time() + 3600))
        if not tasks:
            return
        app.task_operations.write_tasks(db, uid, tasks, 1)
        app.event_store.manual_write(db, uid, [], tasks, app.ApiError)
        completed = [t for t in tasks if t['status'] == 'completed']
        feedback = [dict(taskId=t['id'], actualMinutes=30, recordedAt=t['plans'][-1]['endAt']) for t in completed]
        db.execute("INSERT INTO workspace VALUES(?, 'feedback', ?, 1)", (uid, json.dumps(feedback)))
        for version, task in enumerate(sorted(completed, key=lambda t: t['completedAt']), 1):
            start = int(datetime.fromisoformat(task['plans'][-1]['startAt']).timestamp() * 1000)
            db.execute('INSERT INTO focus_segments VALUES(?,?,?,?,?,?,?)',
                       (uid, version, version, task['id'], task['course'], start, start + 1500000))


@contextmanager
def local_api():
    with TemporaryDirectory() as directory, open(os.devnull, 'w') as sink, redirect_stdout(sink):
        db_path = Path(directory) / 'synthetic.sqlite3'
        env = dict(NIUMA_ENVIRONMENT='test', NIUMA_DB=str(db_path), NIUMA_ENABLE_WECHAT='0',
                   NIUMA_STUB_MODEL='1', NIUMA_BACKGROUND_RECOVERY='0', PATH=os.environ.get('PATH', ''))
        with patch.dict(os.environ, env, clear=True):
            import app
            # Also isolate callers that had already imported app before starting this run.
            with patch.object(app, 'DB', db_path):
                app.initialize(recover=False)
                check(app.runtime_environment.stub_model() is not None, 'Local model stub required')
                with app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler) as server:
                    server.daemon_threads = False  # Join request metrics writers before deleting SQLite files.
                    worker = threading.Thread(target=server.serve_forever, args=(0.05,))
                    worker.start()
                    try:
                        yield app, server.server_port
                    finally:
                        server.shutdown()
                        worker.join()


def request(port, uid, path, data=None, method=None):
    body = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode() if data is not None else None
    headers = {'Cookie': 'niuma_session_test=' + uid, 'Content-Type': 'application/json'}
    conn = HTTPConnection('127.0.0.1', port, timeout=120)
    try:
        start = time.perf_counter_ns()
        conn.request(method or ('POST' if body else 'GET'), '/api' + path, body, headers)
        response = conn.getresponse()
        raw = response.read()
        elapsed = (time.perf_counter_ns() - start) / 1e6
    finally:
        conn.close()
    check(response.status == 200, f'{path} returned HTTP {response.status}: {raw[:240].decode(errors="replace")}')
    check(len(raw) == int(response.getheader('Content-Length')), f'{path} incomplete response')
    return json.loads(raw), dict(ms=round(elapsed, 3), requestBytes=len(body or b''), responseBytes=len(raw))


def metrics(samples):
    times = sorted(s['ms'] for s in samples)
    return dict(medianMs=round(statistics.median(times), 3), p95Ms=times[math.ceil(.95 * len(times)) - 1],
                medianResponseBytes=statistics.median(s['responseBytes'] for s in samples), samples=samples)


def verify_summary_cache(app, port, monday):
    """Untimed checks on two other accounts, including a reset that reuses the version."""
    first, other = 'cache-first', 'cache-other'
    seed(app, first, fixture(100, monday))
    seed(app, other, fixture(100, monday)[:1])
    initial, _ = request(port, first, SUMMARY)
    check(initial['items'] and initial['tasks_version'] == 1, 'Expected a nonempty initial summary')
    with patch.object(app.event_store.Registry, 'summary', side_effect=AssertionError('cache miss')):
        check(request(port, first, SUMMARY)[0] == initial, 'Same version missed the summary cache')
    isolated, _ = request(port, other, SUMMARY)
    check(isolated['owner'] == other and not isolated['items'] and isolated['tasks_version'] == 1,
          'Same version leaked a summary across accounts')
    with app.connection() as db:
        app.task_operations.invalidate_pending(db, first)
        app.task_operations.write_tasks(db, first, [], 1)
    reset, _ = request(port, first, SUMMARY)
    check(reset['generation'] == 1 and reset['tasks_version'] == 1 and not reset['items'],
          'Reset reused an obsolete summary')


def measure(app, port, size, repeats, monday, summary):
    uid = f'src-{size:04d}'
    tasks = fixture(size, monday)
    seed(app, uid, tasks)
    samples = defaultdict(list)

    def call(name, path, data=None, method=None, owner=uid):
        result, sample = request(port, owner, path, data, method)
        samples[name].append(sample)
        return result

    for n in range(repeats):
        workspace = call('workspace', '/workspace')
        version = workspace['tasks']['version']
        generation = workspace['taskWriteGeneration']
        check(workspace['taskWriteOwner'] == uid and workspace['tasks']['value'] == tasks and
              workspace['taskUpdates'] and workspace['taskWriteDelta'], 'Invalid workspace')
        guard = dict(owner=uid, generation=generation, version=version)
        updates = f'/workspace/task-updates?generation={generation}&version={version}'
        poll = call('pollUnchanged', updates)
        check('tasks' not in poll and guard.items() <= poll.items(), 'Unexpected full or stale idle poll')

        tasks[0]['status'] = 'in_progress' if n % 2 == 0 else 'not_started'
        op = dict(id=f'bench-operation-{n:06d}', owner=uid, intent=dict(kind='status', id=tasks[0]['id'],
                  next=tasks[0]['status'], workspaceGeneration=generation))
        saved = call('delta', '/tasks/delta', dict(version=version, changes=tasks[:1], operation=op), 'PUT')
        guard['version'] += 1
        check(saved == dict(operationId=op['id'], version=guard['version']), 'Invalid delta receipt')
        changed = call('pollChanged', updates)
        check(guard.items() <= changed.items() and changed['tasks'] == tasks, 'Changed poll lost a task')

        if summary:
            # A new version each round must miss, then hit, the account's summary cache.
            cold = call('summaryCold', SUMMARY)
            hot = call('summaryHot', SUMMARY)
            check(cold == hot and cold['owner'] == uid and cold['generation'] == generation
                  and cold['tasks_version'] == guard['version'] and cold['items'], 'Stale or empty summary')

        review = call('weekly', f'/review/weekly?week={monday}')
        totals = review['totals']
        check(review['owner'] == uid and totals['completed'] and totals['stillOverdue']
              and totals['actualMinutes'] and totals['focusSeconds'], 'Weekly fixture was not counted')
        proposal = call('proposalStub', '/planning/proposals', dict(guard, taskIds=[t['id'] for t in tasks[:10]]))
        check(guard.items() <= proposal.items() and proposal['estimates'] == {t['id']: 90 for t in tasks[:10]}
              and proposal['blocks'],
              'Stub proposal failed')

        exported = call('backupExport', '/backup/export', dict(owner=uid))
        check(len(exported['tasks']) == size, 'Incomplete backup')
        dest = f'dst-{size:04d}-{n:03d}'
        seed(app, dest, [])
        upload = dict(owner=dest, file=json.dumps(exported, ensure_ascii=False, separators=(',', ':')))
        preview = call('backupPreview', '/backup/preview', upload, owner=dest)
        check(preview['counts'] == dict(new=size, conflict=0, duplicate=0), 'Restore would skip tasks')
        result = call('backupApply', '/backup/apply', dict(upload, previewToken=preview['previewToken']), owner=dest)
        check(result['imported'] == dict(tasks=size, timetables=0), 'Partial restore')
        restored, _ = request(port, dest, '/workspace')
        check(app.task_backup.backup_format.portable_tasks(restored['tasks']['value']) == exported['tasks'],
              'Restored data differs from the exported file')
    with app.connection() as db:
        stored = db.execute("SELECT length(CAST(value AS BLOB)) FROM workspace WHERE user_id=? AND name='tasks'",
                            (uid,)).fetchone()[0]
    return dict(tasks=size, plans=sum(len(t['plans']) for t in tasks), taskStorageBytes=stored,
                selectedForPlanning=10, weeklyTotals=totals, summaryItems=len(cold['items']) if summary else None,
                http={name: metrics(rows) for name, rows in samples.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sizes', nargs='+', type=int, choices=SIZES, default=SIZES)
    parser.add_argument('--repeats', type=int, default=5)
    parser.add_argument('--require-summary', action='store_true', help='Fail on a server without the W1 summary route')
    parser.add_argument('--frontend', action='store_true', help='Also run Node pure functions (no browser)')
    args = parser.parse_args()
    if args.repeats < 1 or len(set(args.sizes)) != len(args.sizes):
        parser.error('Use positive repeats and distinct sizes')
    today = datetime.now(TZ).date()
    monday = today - timedelta(days=today.weekday() + 7)
    with local_api() as (app, port):
        summary = hasattr(app.event_api, 'summary')
        check(summary or not args.require_summary, 'Missing GET /api' + SUMMARY)
        if summary:
            verify_summary_cache(app, port, monday)
        report = dict(python=platform.python_version(), sqlite=sqlite3.sqlite_version, platform=platform.system(),
                      revision=app.runtime_environment.revision(), repeats=args.repeats, week=str(monday),
                      measurement='Loopback HTTP to last byte, uncompressed JSON bodies, local model stub',
                      duplicateSummary='measured' if summary else 'unavailable: GET /api' + SUMMARY,
                      summaryCacheChecks=['hit', 'account', 'generation'] if summary else [],
                      results=[measure(app, port, size, args.repeats, monday, summary) for size in args.sizes])
    if args.frontend:
        for row in report['results']:
            data = dict(tasks=fixture(row['tasks'], monday), repeats=args.repeats, today=today.isoformat())
            row['node'] = json.loads(subprocess.check_output(
                ['node', str(Path(__file__).with_name('benchmark_calendar.mjs'))],
                text=True, input=json.dumps(data, ensure_ascii=False)))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
