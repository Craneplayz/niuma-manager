"""Real HTTP/SQLite checks for replay, CAS, account boundaries and atomic receipts."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from http.cookiejar import CookieJar
from urllib.request import build_opener, HTTPCookieProcessor, Request
from urllib.error import HTTPError

import app
import task_operations


class AccountHttpFixture:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        app.DB = Path(self.tmp.name) / 'tasks.sqlite3'
        app.initialize()
        with app.connection() as db:
            for uid in ('alice', 'bob'):
                db.execute('INSERT INTO users VALUES(?,?,?,?,?)', (uid, uid+'@test.local', uid, '00'*16, 'unused'))
                db.execute('INSERT INTO sessions VALUES(?,?,?)', (hashlib.sha256(uid.encode()).hexdigest(), uid, time.time()+3600))
        self.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.url = 'http://127.0.0.1:'+str(self.server.server_port)+'/api'
        self.task = dict(id='a', title='合成任务', status='not_started', plans=[], subtasks=[], due=None)
        self.operation = dict(id='0123456789abcdef', owner='alice', intent=dict(kind='save', draft=dict(title='合成任务')))

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.worker.join(); self.tmp.cleanup()

    def call(self, path, body=None, user='alice', method='POST'):
        request = Request(self.url+path, None if body is None else json.dumps(body).encode(),
                          {'Cookie': app.runtime_environment.cookie_name()+'='+user, 'Content-Type': 'application/json'},
                          method='GET' if body is None else method)
        try: response = build_opener().open(request)
        except HTTPError as error: response = error
        with response: return response.status, json.loads(response.read())

    def write(self, version=0, operation=None, tasks=None, user='alice'):
        return self.call('/data/tasks', dict(value=tasks if tasks is not None else [self.task], version=version,
                        operation=operation or self.operation), user, 'PUT')


class TaskOperationTests(AccountHttpFixture, unittest.TestCase):
    def test_shared_write_checks_owner_generation_and_version_and_rejects_invalid_changes(self):
        guard = dict(owner='alice', generation=0, version=0)
        for change, status in [({'owner':'bob'}, 409), ({'generation':1}, 409),
                               ({'version':1}, 409), ({'version':False}, 400), ({}, 400)]:
            with self.subTest(change=change), self.assertRaises(app.ApiError) as raised, app.connection() as db:
                with task_operations.task_write(db, 'alice', app.ApiError, expected={**guard, **change}) as (saved, previous):
                    saved['value'].append(dict(self.task, subtasks=None))
            self.assertEqual(raised.exception.status, status)
        with app.connection() as db:
            with task_operations.task_write(db, 'alice', app.ApiError, expected=guard) as (saved, previous):
                self.assertEqual(saved, dict(value=[], version=0))
                saved['value'].append(self.task)
            self.assertEqual(saved['version'], 1)
        self.assertEqual(previous, [])
        with app.connection() as db:
            with task_operations.task_write(db, 'alice', app.ApiError, expected=dict(guard, version=1)) as (saved, previous):
                self.assertEqual(saved['value'], [self.task])
                self.assertEqual(previous, [self.task])
            self.assertEqual(saved['version'], 1)

    def test_workspace_and_updates_keep_json_types_and_account_scoped_sync_receipts(self):
        values = [dict(self.task, title='引号 "、换行\n和表情 📚', extra=[True, False, 3.5, None, '{"x":1}'])]
        self.assertEqual(self.write(tasks=values)[0], 200)
        receipt = dict(state='succeeded', detail='检查完成')
        with app.connection() as db:
            db.execute('INSERT INTO source_sync_checks VALUES(?,?)', ('alice', json.dumps(receipt)))
            db.execute('INSERT INTO source_sync_runs VALUES(?,?,?,?,?,?)',
                       ('alice', 'run', 'request', 'fixture', 'queued', '{}'))
            task_operations.write_tasks(db, 'bob', [dict(self.task, title='他人任务')], 1)
        self.assertEqual(self.call('/workspace')[1], dict(taskWriteOwner='alice', taskWriteGeneration=0,
            taskWriteDelta=True, taskUpdates=True, tasks=dict(value=values, version=1)))
        path = '/workspace/task-updates?generation=0&version='
        idle = dict(owner='alice', generation=0, version=1, active=True, last_check=receipt)
        self.assertEqual(self.call(path+'1'), (200, idle))
        self.assertEqual(self.call(path+'0'), (200, dict(idle, tasks=values)))
        self.assertEqual(self.call(path+'1', user='bob')[1],
                         dict(owner='bob', generation=0, version=1, active=False, last_check=None))

    def test_full_workspace_pins_generation_and_rows_across_a_reset(self):
        self.assertEqual(self.write()[0], 200)
        with app.connection() as db:
            db.execute('PRAGMA journal_mode=WAL')
        read_generation = task_operations.generation

        def reset_after_generation(db, uid):
            epoch = read_generation(db, uid)
            with app.connection() as writer:
                task_operations.invalidate_pending(writer, uid)
                task_operations.write_tasks(writer, uid, [], 1)
            return epoch

        with patch.object(task_operations, 'generation', reset_after_generation):
            current = self.call('/workspace')[1]
        self.assertEqual((current['taskWriteGeneration'], current['tasks']['value']), (0, [self.task]))
        reset = self.call('/workspace/task-updates?version=1&generation=0')[1]
        self.assertEqual((reset['generation'], reset['version'], reset['tasks']), (1, 1, []))
        self.assertNotIn('tasks', self.call('/workspace/task-updates?version=1&generation=1')[1])

    def test_reset_before_the_first_read_returns_only_the_new_generation(self):
        self.assertEqual(self.write()[0], 200)
        with app.connection() as db:
            db.execute("PRAGMA journal_mode=WAL").fetchone()
        generation = task_operations.generation

        def reset_before_generation(reader, uid):
            with app.connection() as writer:
                writer.execute("DELETE FROM workspace WHERE user_id=?", (uid,))
                task_operations.invalidate_pending(writer, uid)
            return generation(reader, uid)

        with patch.object(task_operations, 'generation', reset_before_generation):
            status, snapshot = self.call('/workspace')
        self.assertEqual(status, 200)
        # The optimized path reads the generation before the rows. The reset
        # here commits before either read; the preceding test covers the reverse.
        self.assertNotIn('tasks', snapshot)
        self.assertEqual(snapshot['taskWriteGeneration'], 1)
        fresh = self.call('/workspace')[1]
        self.assertNotIn('tasks', fresh)
        self.assertEqual(fresh['taskWriteGeneration'], 1)

    def test_conditional_task_read_is_account_and_generation_scoped(self):
        self.assertTrue(self.call('/workspace')[1]['taskUpdates'])
        self.assertEqual(self.write()[0], 200)
        path = '/workspace/task-updates?version=1&generation=0'
        current = self.call(path)[1]
        self.assertEqual(current, dict(owner='alice', version=1, generation=0, active=False, last_check=None))
        self.assertEqual(self.call('/workspace/task-updates?version=0&generation=0')[1]['tasks'], [self.task])
        other = self.call(path, user='bob')[1]
        self.assertEqual((other['owner'], other['tasks']), ('bob', []))
        with app.connection() as db:
            task_operations.invalidate_pending(db, 'alice')
        reset = self.call(path)[1]
        self.assertEqual((reset['generation'], reset['tasks']), (1, [self.task]))

    def test_panel_reads_return_only_current_account_data_and_recheck_task_generation(self):
        self.assertEqual(self.write()[0], 200)
        path = '/workspace?panel=focus&version=1&generation=0'
        self.assertEqual(self.call(path)[1], dict(taskWriteOwner='alice', tasksUnchanged=True))
        self.assertEqual(self.call(path, user='bob')[1], dict(taskWriteOwner='bob', tasks=dict(version=0, value=[])))
        self.assertEqual(self.call('/workspace?panel=availability')[1], dict(taskWriteOwner='alice'))
        with app.connection() as db:
            task_operations.invalidate_pending(db, 'alice')
        self.assertEqual(self.call(path)[1]['tasks']['value'], [self.task])

    def test_minutes_contract_reads_one_task_and_cas_preserves_other_feedback(self):
        from jsonschema import Draft202012Validator
        base = Path(__file__).resolve().parents[1] / 'contracts/personal-review'
        schema = json.loads((base / 'minutes-schema.json').read_text())
        samples = json.loads((base / 'minutes-examples.json').read_text())
        Draft202012Validator.check_schema(schema)

        def check(name, value):
            Draft202012Validator(dict(schema, **{'$ref': '#/$defs/'+name})).validate(value)
        for name, sample in samples.items():
            check(name, sample)
        tasks = [dict(self.task, status='completed', id=i) for i in ('a', 'b')]
        self.assertEqual(self.write(tasks=tasks)[0], 200)
        path = '/workspace?panel=preferences'
        self.assertEqual(self.call(path), (200, samples['preferences']))
        self.assertEqual(self.call('/data/preferences', samples['savePreferences'], method='PUT')[0], 200)
        check('preferences', self.call(path)[1])
        url = '/completion-minutes'
        self.assertEqual(self.call(url+'?taskId=a'), (200, samples['minutes']))
        self.assertEqual(self.call(url+'?taskId=a', user='bob')[0], 404)
        self.assertEqual(self.call(url+'?taskId=a&taskId=b')[0], 400)
        self.assertEqual(self.call(url, samples['minutes'], method='PUT')[0], 400)
        self.assertEqual(self.call(url, samples['saveMinutes'], 'bob', 'PUT')[0], 409)
        status, saved = self.call(url, samples['saveMinutes'], method='PUT')
        self.assertEqual((status, saved), (200, dict(samples['saveMinutes'], feedbackVersion=1)))
        check('minutes', saved)
        self.assertEqual(self.call(url, samples['saveMinutes'], method='PUT')[0], 409)
        self.assertEqual(self.call(url, dict(saved, taskId='b', actualMinutes=5), method='PUT')[0], 200)
        self.assertEqual(self.call(url, dict(saved, actualMinutes=7), method='PUT')[0], 409)
        current = self.call(url+'?taskId=a')[1]
        self.assertEqual(current, dict(saved, feedbackVersion=2))
        self.assertEqual(self.call(url, dict(current, actualMinutes=7), method='PUT')[0], 200)
        self.assertEqual(self.call(url+'?taskId=b')[1]['actualMinutes'], 5)
        self.assertEqual(len(self.call('/workspace')[1]['feedback']['value']), 2)
        self.assertEqual(set(self.call(path)[1]), {'taskWriteOwner','preferences'})

    def test_minutes_reject_notice_trash_stale_task_and_reopen(self):
        tasks = [dict(self.task, status='completed'), dict(self.task, status='completed', id='n', content_type='notice'),
                 dict(self.task, status='completed', id='t', recycleBin={'at':'yesterday'})]
        self.assertEqual(self.write(tasks=tasks)[0], 200)
        for key, code in [('n',409), ('t',404)]:
            self.assertEqual(self.call('/completion-minutes?taskId='+key)[0], code)
            feedback = dict(value=[dict(taskId=key, actualMinutes=5)], version=0)
            self.assertEqual(self.call('/data/feedback',feedback,method='PUT')[0], 400)
        write = dict(self.call('/completion-minutes?taskId=a')[1], actualMinutes=10)
        for field, value, code in [('generation',1,409), ('version',0,409), ('feedbackVersion',False,400),
                                   ('actualMinutes',True,400), ('actualMinutes',0,400), ('actualMinutes',100001,400)]:
            self.assertEqual(self.call('/completion-minutes', {**write,field:value},method='PUT')[0], code)
        self.assertEqual(self.call('/data/tasks',dict(value=[self.task],version=1),method='PUT')[0], 200)
        self.assertEqual(self.call('/completion-minutes',write,method='PUT')[0], 409)
        self.assertEqual(self.call('/completion-minutes?taskId=a')[0], 409)
        self.assertNotIn('feedback', self.call('/workspace')[1])

    def test_lost_ack_replays_once_even_after_other_writes(self):
        self.assertEqual(self.write()[1], dict(version=1, operationId=self.operation['id']))
        other = dict(self.operation, id='1111111111111111', intent=dict(kind='status', next='completed'))
        updated = dict(self.task, status='completed', serverMetadata='retained')
        self.assertEqual(self.write(1, other, [updated])[0], 200)
        status, replay = self.write()  # Old full payload/version must never overwrite the second write.
        self.assertEqual(status, 200); self.assertEqual(replay['version'], 2)
        self.assertTrue(replay['replayed']); self.assertEqual(replay['value'], [updated])
        status, recovery = self.call('/tasks/reconcile', dict(owner='alice', operations=[self.operation, other]))
        self.assertEqual(status, 200); self.assertEqual(len(recovery['applied']), 2)
        self.assertEqual(recovery['tasks'], dict(value=[updated], version=2))

    def test_changed_intent_or_wrong_account_is_rejected(self):
        self.assertEqual(self.call('/workspace')[1]['taskWriteOwner'], 'alice')
        self.assertEqual(self.call('/workspace', user='bob')[1]['taskWriteOwner'], 'bob')
        self.assertEqual(self.write()[0], 200)
        changed = dict(self.operation, intent=dict(kind='trash', ids=['a']))
        self.assertEqual(self.write(operation=changed)[0], 409)
        self.assertEqual(self.write(user='bob')[0], 409)
        self.assertEqual(self.call('/tasks/reconcile', dict(owner='alice', operations=[self.operation]), 'bob')[0], 409)
        self.assertNotIn('tasks', self.call('/workspace', user='bob')[1])

    def test_conflict_and_transaction_failure_do_not_create_receipts(self):
        self.assertEqual(self.write(99)[0], 409)
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM task_write_receipts').fetchone()[0], 0)
            db.execute("CREATE TRIGGER reject_receipt BEFORE INSERT ON task_write_receipts BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        self.assertGreaterEqual(self.write()[0], 500)
        self.assertNotIn('tasks', self.call('/workspace')[1])
        with app.connection() as db:
            db.execute('DROP TRIGGER reject_receipt')
        self.assertEqual(self.write()[0], 200)

    def test_same_operation_id_is_independent_for_another_user(self):
        self.assertEqual(self.write()[0], 200)
        self.assertEqual(self.write(operation=dict(self.operation, owner='bob'), user='bob')[0], 200)
        self.assertEqual(self.call('/tasks/reconcile', dict(owner='bob', operations=[dict(self.operation, owner='bob')]), 'bob')[1]['applied'], [self.operation['id']])

    def test_reset_rejects_unsent_old_operations_but_can_acknowledge_already_committed_ones(self):
        self.assertEqual(self.write()[0], 200)
        with app.connection() as db:
            task_operations.invalidate_pending(db, 'alice')
            db.execute('UPDATE workspace SET value="[]",version=2 WHERE user_id="alice" AND name="tasks"')
        unknown = dict(self.operation, id='2222222222222222')
        self.assertEqual(self.write(2, unknown)[0], 409)
        self.assertEqual(self.write()[1]['value'], [])
        fresh = dict(unknown, intent=dict(unknown['intent'], workspaceGeneration=1))
        self.assertEqual(self.write(2, fresh)[0], 200)

    def test_obsolete_quick_create_cannot_save_a_placeholder(self):
        operation = dict(self.operation, intent=dict(kind='save', expected=None, draft=dict(id=self.task['id']),
                         quickRecognition=dict(text='另约时间', localOnly=False)))
        status, result = self.write(operation=operation)
        self.assertEqual(status, 400)
        self.assertIn('刷新', result['error'])
        self.assertEqual(self.call('/workspace')[1].get('tasks', {}).get('value', []), [])
        with app.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='quick_task_jobs'").fetchone())

    def test_upgrade_retires_old_queue_and_preserves_saved_task_and_original(self):
        task = dict(self.task, quickRecognition=dict(text='明天一起讨论', status='pending'))
        with app.connection() as db:
            db.execute('CREATE TABLE quick_task_jobs (state TEXT)')
            db.execute("INSERT INTO quick_task_jobs VALUES ('queued')")
            db.execute("INSERT INTO workspace VALUES(?,?,?,?)", ('alice', 'tasks', json.dumps([task]), 1))
        app.initialize()
        with app.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='quick_task_jobs'").fetchone())
        self.assertEqual(self.call('/workspace')[1]['tasks'], {'value':[task], 'version':1})

    def delta(self, operation, version, changes, user='alice'):
        return self.call('/tasks/delta', dict(version=version, operation=operation, changes=changes), user, 'PUT')

    def test_one_delta_decodes_only_the_target_and_bulk_delta_preserves_order(self):
        tasks = [dict(self.task, id=key, extra=[None, False, '中文📅', {'keep': 1.25}])
                 for key in ('prefix', '编号.$[3]"', 'last')]
        # Legacy snapshots escape non-ASCII IDs. A path must come from the matched array index.
        with app.connection() as db:
            db.execute('INSERT INTO workspace VALUES(?,?,?,?)', ('alice', 'tasks', json.dumps(tasks), 1))
            task_operations.write_tasks(db, 'bob', tasks, 1)
        original = self.call('/workspace', user='bob')[1]['tasks']
        change = dict(tasks[1], title='新的标题', due=dict(date='2026-12-12', precision='date'))
        op = dict(id='delta-middle-task', owner='alice', intent=dict(kind='deadline', id=change['id']))
        with patch.object(task_operations, 'workspace', side_effect=AssertionError('decoded full array')):
            self.assertEqual(self.delta(op, 1, [change])[0], 200)
        self.assertEqual(self.call('/workspace', user='bob')[1]['tasks'], original)
        tasks[1] = change
        self.assertEqual(self.call('/workspace')[1]['tasks'], dict(version=2, value=tasks))
        for index in (2, 0):
            tasks[index] = dict(tasks[index], status='cancelled', recycleBin={'status': 'not_started'})
        multi = dict(id='delta-several-tasks', owner='alice', intent=dict(kind='trash', ids=['last','prefix']))
        self.assertEqual(self.delta(multi, 2, [tasks[2], tasks[0]])[0], 200)
        self.assertEqual(self.call('/workspace')[1]['tasks'], dict(version=3, value=tasks))

    def test_two_concurrent_deltas_have_one_winner_and_one_replayable_receipt(self):
        self.assertEqual(self.write()[0], 200)
        changes = [dict(self.task, status=status) for status in ('in_progress', 'completed')]
        ops = [dict(id=f'concurrent-delta-{i}', owner='alice', intent=dict(kind='status', id='a',
                    next=change['status'])) for i, change in enumerate(changes)]
        with ThreadPoolExecutor(max_workers=2) as workers:
            statuses = list(workers.map(lambda i: self.delta(ops[i], 1, [changes[i]])[0], range(2)))
        self.assertEqual(sorted(statuses), [200, 409])
        winner = statuses.index(200)
        expected = dict(value=[changes[winner]], version=2)
        self.assertEqual(self.call('/workspace')[1]['tasks'], expected)
        self.assertEqual(self.delta(ops[winner], 1, [changes[winner]])[1],
                         dict(expected, operationId=ops[winner]['id'], replayed=True))

    def test_delta_preserves_other_rows_and_shares_legacy_receipts(self):
        original = [self.task, dict(self.task, id='other', serverMetadata={'keep': True})]
        self.assertEqual(self.write(tasks=original)[0], 200)
        self.assertTrue(self.call('/workspace')[1]['taskWriteDelta'])
        operation = dict(id='delta-operation-1234', owner='alice', intent=dict(kind='status', id='a'))
        change = dict(self.task, status='completed', completedAt='2026-12-02')
        self.assertEqual(self.delta(operation, 1, [change]), (200, dict(version=2, operationId=operation['id'])))
        self.assertEqual(self.call('/workspace')[1]['tasks'], dict(value=[change, original[1]], version=2))
        replay = self.write(1, operation, original)[1]
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['value'], [change, original[1]])
        self.assertEqual(self.delta(operation, 1, [change])[1], replay)
        added = dict(id='delta-operation-5678', owner='alice', intent=dict(kind='save', draft=dict(id='new'), expected=None))
        new_task = dict(self.task, id='new')
        self.assertEqual(self.delta(added, 2, [new_task])[0], 200)
        self.assertEqual([task['id'] for task in self.call('/workspace')[1]['tasks']['value']], ['a', 'other', 'new'])

    def test_delta_stale_owner_scope_and_receipt_failure_leave_original_tasks(self):
        self.assertEqual(self.write()[0], 200)
        operation = dict(id='delta-operation-1234', owner='alice', intent=dict(kind='deadline', id='a'))
        change = dict(self.task, due=dict(date='2026-12-06', precision='date'))
        self.assertEqual(self.delta(operation, 0, [change])[0], 409)
        self.assertEqual(self.delta(operation, 1, [change], user='bob')[0], 409)
        self.assertEqual(self.delta(operation, 1, [change, dict(change, id='extra')])[0], 400)
        with app.connection() as db:
            db.execute("CREATE TRIGGER reject_receipt BEFORE INSERT ON task_write_receipts BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        self.assertGreaterEqual(self.delta(operation, 1, [change])[0], 500)
        self.assertEqual(self.call('/workspace')[1]['tasks'], dict(version=1, value=[self.task]))
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM task_write_receipts').fetchone()[0], 1)

    def test_shared_contract_example_matches_server_validation(self):
        from jsonschema import Draft202012Validator
        contracts = Path(__file__).resolve().parents[1] / 'contracts'
        schema = json.loads((contracts/'schemas/task-writes-v0.1.schema.json').read_text())
        examples = json.loads((contracts/'examples/task-writes-v01.json').read_text())
        for name in ('operation','reconcile','delta'): Draft202012Validator(schema).validate(examples[name])
        operation = examples['operation']
        self.assertEqual(task_operations.identity(operation, operation['owner'], app.ApiError)[0], operation['id'])
        for bad in (dict(operation, id='short'), dict(operation, intent=dict(kind='other')),
                    dict(operation, intent=dict(kind='status', workspaceGeneration=True))):
            self.assertFalse(Draft202012Validator(schema).is_valid(bad))
            with self.assertRaises(app.ApiError): task_operations.identity(bad, operation['owner'], app.ApiError)


if __name__ == '__main__': unittest.main()
